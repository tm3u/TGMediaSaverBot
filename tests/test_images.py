"""照片、圖片檔與混合相簿。所有 Telegram 收送都使用本機模擬資料。"""
import json
import tempfile
import unittest
from datetime import timedelta
from io import BytesIO
from pathlib import Path
from unittest.mock import AsyncMock, patch

from PIL import Image
from telethon import types, utils, functions
from test_menu import DAY, FakeClient, FakeBot, jpeg, sample
from test_saver import command
from catalog import media_page, describe
from jobs import Jobs
from menu import Menu
from preview import thumbnail
from shared import Notice
import main
import media
import transfer


def photo(n=41, data=None):
    image = types.Photo(n, n * 2, b"ref", DAY, [
        types.PhotoSize("m", 320, 180, 180),
        types.PhotoSizeProgressive("x", 1280, 720, [250, len(data or jpeg())])
    ], 1)
    return types.Message(n, types.PeerChannel(456), date=DAY + timedelta(minutes=n),
                         message="旅行照片", media=types.MessageMediaPhoto(photo=image))


def image_file(n=43, mime="image/png", name="旅行備份.png"):
    item = sample(n, native=False, title="原始圖片檔")
    doc = item.document
    doc.mime_type = mime
    doc.attributes = [types.DocumentAttributeFilename(name), types.DocumentAttributeImageSize(600, 900)]
    return item


class Gallery(FakeClient):
    def __init__(self):
        super().__init__()
        self.peer.noforwards = False
        self.items = {41: photo(), 42: sample(42), 43: image_file()}
        for item in self.items.values():
            item.grouped_id = 777

    async def __call__(self, request):
        bytes(request)
        self.sent.append(request)
        if isinstance(request.media, types.InputMediaUploadedDocument):
            received = image_file(97).media
        else:
            received = self.items[request.media.id.id].media
        msg = types.Message(200 + len(self.saved), types.PeerUser(10), media=received, out=True, date=DAY)
        self.saved.insert(0, msg)
        return types.Updates([types.UpdateNewMessage(msg, 1, 1)], [], [], DAY, 0)


class Images(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for module in (transfer, media):
            self.enterContext(patch.object(module, "WORK", self.root))
        self.enterContext(patch.object(transfer, "DATA", self.root))
        self.c, self.b = Gallery(), FakeBot()
        self.jobs = Jobs(self.root / "jobs.json")
        self.menu = Menu(self.c, self.b, 10, self.jobs)

    async def click(self, *labels):
        for label in labels:
            await self.menu.callback(self.b.query(label))

    async def browse(self):
        await self.menu.receive(command(text="/menu"))
        await self.click("瀏覽群組", "群組 ｜ 旅行社團")

    async def submit(self, batch):
        await batch.batch(batch.pending[0], self.c, self.b, 10, self.c.tdl, main.problem)

    async def test_album_auto_all_in_order_and_deduplicated(self):
        for n in [40, 44]:
            self.c.items[n] = photo(n)
        text = "https://t.me/c/456/41\nt.me/c/456/42\nt.me/c/456/43"
        await main.process(self.c, command(text=text), self.b, 10, self.c.tdl)
        self.assertEqual([media.media_id(m) for m in reversed(self.c.saved)],
                         ["photo:41", 42, "image:43"])
        self.assertEqual(self.c.tdl.run.await_count, 1)
        self.assertIn("--single", self.c.tdl.run.await_args.args)
        self.assertEqual(len(self.c.sent), 2)
        self.assertTrue(all(isinstance(r.peer, types.InputPeerSelf) for r in self.c.sent))
        self.assertTrue(all(not r.message for r in self.c.sent))
        self.c.download_media.assert_not_awaited()
        self.assertIn("2 張圖片、1 部影片", self.b.notify.await_args.args[1])
        self.assertEqual(self.b.notify.await_args.args[0], 10)

    async def test_one_video_link_saves_whole_mixed_album(self):
        await main.process(self.c, command(text="t.me/c/456/42"), self.b, 10, self.c.tdl)
        self.assertEqual([media.media_id(m) for m in reversed(self.c.saved)],
                         ["photo:41", 42, "image:43"])
        self.assertIn("2 張圖片、1 部影片", self.b.notify.await_args.args[1])

    async def test_album_reports_partial_success_and_continues(self):
        self.c.items[41].noforwards = True
        self.c.tdl.download = AsyncMock(side_effect=Notice("無法讀取圖片"))
        await main.process(self.c, command(text="t.me/c/456/41"), self.b, 10, self.c.tdl)
        self.assertEqual([media.media_id(m) for m in reversed(self.c.saved)], [42, "image:43"])
        report = self.b.notify.await_args.args[1]
        self.assertIn("1 張圖片、1 部影片", report)
        self.assertIn("無法讀取圖片", report)
        self.assertFalse(list(self.root.glob("task-*")))

    async def test_single_public_link_does_not_expand_album(self):
        await main.process(self.c, command(text="https://t.me/testgroup/41?single"), self.b, 10, self.c.tdl)
        self.assertEqual(len(self.c.saved), 1)
        self.assertIsInstance(self.c.sent[0].media, types.InputMediaPhoto)
        self.assertEqual(self.c.sent[0].media.id.id, 41)
        self.assertIn("1 張圖片", self.b.notify.await_args.args[1])

    async def test_direct_media_and_caption_while_searching(self):
        await self.browse()
        await self.click("關鍵字搜尋")
        for n in [41, 43]:
            dm = command(n, "https://t.me/c/456/42")
            dm.media = self.c.items[n].media
            self.assertFalse(await self.menu.receive(dm))
            await main.process(self.c, dm, self.b, 10, self.c.tdl)
        self.assertEqual([r.media.id.id for r in self.c.sent], [41, 43])
        self.assertIsInstance(self.c.sent[1].media, types.InputMediaDocument)
        self.assertEqual(self.menu.prompt, "keyword")
        self.c.tdl.run.assert_not_awaited()

    async def test_switch_filter_and_persist_mixed_selection(self):
        await self.browse()
        self.assertEqual([m.id for m in self.menu.items], [43, 42, 41])
        self.assertIn("1280×720", self.b.text)
        self.assertEqual(Image.open(BytesIO(self.b.image)).size, (800, 500))
        await self.click("圖片", "本頁全選", "影片")
        self.assertEqual([m.id for m in self.menu.items], [42])
        await self.click("1", "全部", "檢視已選媒體（3）", "存入我的收藏（3 項）")
        self.assertEqual(len(self.jobs.pending), 1)
        self.assertNotIn("旅行", self.jobs.path.read_text())
        await self.submit(Jobs(self.jobs.path))
        self.assertEqual([media.media_id(m) for m in self.c.saved], [42, "photo:41", "image:43"])
        self.assertIn("圖片 2 張，影片 1 部", self.b.notify.await_args.args[1])

    async def test_only_selected_photo_and_other_user_rejected(self):
        await self.menu.receive(command(text="/start"))
        await self.click("最近圖片", "群組 ｜ 旅行社團")
        self.assertEqual([m.id for m in self.menu.items], [43, 41])
        await self.click("2", "檢視已選圖片（1）")
        submit = self.b.query("存入我的收藏（1 張）")
        submit["from"]["id"] = 55
        await self.menu.callback(submit)
        self.assertEqual(self.jobs.pending, [])
        await self.click("存入我的收藏（1 張）")
        await self.submit(self.jobs)
        self.assertEqual([media.media_id(m) for m in self.c.saved], ["photo:41"])
        self.assertIn("1 / 1 張", self.b.notify.await_args.args[1])
        await self.click("最近影片")
        self.assertEqual([m.id for m in self.menu.items], [42])

    async def test_keyword_date_and_paging(self):
        self.c.items.update({n: photo(n) for n in range(44, 49)})
        self.c.items[48].date += timedelta(days=1)
        args = {"period": (DAY.date(), DAY.date()), "kind": "image", "keyword": "旅行"}
        first, more = await media_page(self.c, self.c.peer, **args)
        second, end = await media_page(self.c, self.c.peer, more, **args)
        self.assertEqual([m.id for m in first + second], [47, 46, 45, 44, 43, 41])
        self.assertEqual(end, 0)
        result, _ = await media_page(self.c, self.c.peer, keyword="備份.PNG", kind="image")
        self.assertEqual([m.id for m in result], [43])

    async def test_replacement_same_number_different_type_rejected(self):
        await self.browse()
        await self.click("3", "檢視已選圖片（1）", "存入我的收藏（1 張）")
        self.c.items[41] = image_file(41)
        await self.submit(self.jobs)
        self.assertFalse(self.c.sent)
        self.assertIn("刪除或更換", self.b.notify.await_args.args[1])

    async def test_legacy_video_queue_still_works(self):
        self.jobs.selection([[utils.get_peer_id(self.c.peer), 42, 42]])
        await self.submit(Jobs(self.jobs.path))
        self.assertEqual(self.c.saved[0].document.id, 42)
        self.assertIn("1 / 1 部", self.b.notify.await_args.args[1])

    async def test_thumbnail_is_not_the_saved_image(self):
        msg = photo()
        await thumbnail(self.c, msg)
        self.assertEqual(self.c.download_media.await_args.kwargs["thumb"].type, "m")
        msg.photo.sizes = msg.photo.sizes[-1:]
        await thumbnail(self.c, msg)
        self.assertEqual(self.c.download_media.await_args.kwargs["thumb"], "x")
        msg.photo.sizes = []
        self.assertIsNone(await thumbnail(self.c, msg))
        self.assertIn("圖片", describe(msg, 1))
        self.assertEqual(self.c.download_media.await_count, 2)

    async def test_unsupported_and_ephemeral_not_transferred(self):
        sticker = image_file(mime="image/webp")
        sticker.document.attributes.append(types.DocumentAttributeSticker("", types.InputStickerSetEmpty()))
        emoji = image_file(mime="image/webp")
        emoji.document.attributes.append(types.DocumentAttributeCustomEmoji("", types.InputStickerSetEmpty()))
        expired = photo()
        expired.media.ttl_seconds = 5
        paid = command(15, "")
        paid.media = types.MessageMediaPaidMedia(99, [])
        link = command()
        link.media = types.MessageMediaWebPage(types.WebPageEmpty(100))
        for item in (sticker, emoji, expired, paid, link):
            with self.assertRaises(Notice):
                await media.save_image(self.c, item, 45, self.c.tdl)
        self.assertFalse(self.c.sent)
        self.c.tdl.run.assert_not_awaited()
        self.assertTrue(media.is_image(image_file(mime="application/octet-stream", name="original.HEIC")))

    async def test_incomplete_image_transfer_cleans_temp(self):
        item = photo()
        item.noforwards = True
        async def broken(folder, *args):
            (Path(folder) / "source.bin").write_bytes(b"partial")
        self.c.tdl.run.side_effect = broken
        with self.assertRaisesRegex(Notice, "圖片下載不完整"):
            await media.save_image(self.c, item, 1, self.c.tdl)
        self.assertFalse(self.c.sent)
        self.assertEqual(list(self.root.glob("task-*")), [])

    async def test_original_jpeg_uploaded_unchanged_when_file_needed(self):
        raw = jpeg()
        item = photo(data=raw)
        item.noforwards = True
        async def download(folder, *args):
            self.assertEqual(args[:3], ("download", "--url", "https://t.me/c/456/41"))
            (Path(folder) / "source.bin").write_bytes(raw)
        async def upload(path, file_name):
            self.assertEqual(Path(path).read_bytes(), raw)
            self.assertEqual(file_name, "photo.jpg")
            return types.InputFileBig(100, 1, file_name)
        self.c.tdl.run.side_effect = download
        self.c.upload_file = AsyncMock(side_effect=upload)
        with patch("media.prepare", side_effect=AssertionError("圖片不應轉檔")):
            await media.save_image(self.c, item, 1, self.c.tdl)
        self.assertTrue(self.c.sent[0].media.force_file)
        self.assertEqual(self.c.sent[0].media.mime_type, "image/jpeg")
        self.assertEqual(list(self.root.glob("task-*")), [])

    async def test_without_link_basic_group_photo(self):
        msg = types.Message(31, types.PeerChat(999), date=DAY, media=photo().media)
        flag, path = transfer.source_arg(msg, self.root)
        data = json.loads(Path(path).read_text())
        self.assertEqual(flag, "--file")
        self.assertEqual(data["id"], 999)
        self.assertEqual(data["messages"], [{"type":"message", "id":31, "photo":"photo.jpg"}])

"""模擬 Telegram 私訊與對話資料，透過實際按鈕資料測試選取和收藏。"""
import asyncio
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from PIL import Image
from telethon import errors, types, utils
from test_saver import Client, command, video
import catalog
import main
import transfer
from jobs import Jobs
from menu import Menu
from shared import Notice

DAY = datetime(2026, 4, 15, tzinfo=catalog.TAIPEI)


def sample(n, group=456, title=None, native=True):
    msg = video(n, group=group, native=native, name=f"Movie-{n}.mp4")
    msg.message = title or f"旅行影片 {n}"
    msg.date = (DAY + timedelta(minutes=n)).astimezone(timezone.utc)
    return msg


def jpeg(color="#aa5912"):
    data = BytesIO()
    Image.new("RGB", (100, 70), color).save(data, "JPEG")
    return data.getvalue()


class FakeClient(Client):
    def __init__(self):
        super().__init__()
        self.peer.title = "旅行社團"
        self.peer.noforwards = True
        self.basic = types.Chat(999, "私人群組", types.ChatPhotoEmpty(), 5, None, 1, noforwards=True)
        self.dialogs = [self.peer, self.basic, types.User(10)]
        self.items = {x: sample(x) for x in range(41, 48)}
        self.basic_video = types.Message(77, types.PeerChat(999), date=DAY, message="私人影片",
                                         media=sample(77).media, noforwards=True)
        self.download_media.return_value = jpeg()
        self.basic_sources = []

    async def iter_dialogs(self, **kw):
        for peer in self.dialogs:
            yield SimpleNamespace(entity=peer)

    async def iter_messages(self, peer, **kw):
        if peer.id == 20:
            for msg in self.history:
                if msg.id > kw["min_id"]:
                    yield msg
            return
        items = self.items.values() if peer.id == 456 else [self.basic_video]
        for msg in sorted(items, key=lambda m: m.id, reverse=True):
            if kw.get("offset_id") and msg.id >= kw["offset_id"]:
                continue
            if kw.get("offset_date") and msg.date >= kw["offset_date"]:
                continue
            match = types.InputMessagesFilterVideo if msg.video else types.InputMessagesFilterDocument
            if msg.photo:
                match = types.InputMessagesFilterPhotos
            if isinstance(kw["filter"], match):
                yield msg

    async def get_messages(self, peer, ids=None, **kw):
        if "offset_date" in kw:
            items = [self.basic_video] if peer is self.basic else self.items.values()
            return sorted((m for m in items if m.date < kw["offset_date"]),
                          key=lambda m: m.id, reverse=True)[:1]
        if peer is self.basic:
            return self.basic_video
        if getattr(peer, "id", None) == 20:
            return next((m for m in self.history if m.id == ids), None)
        return await super().get_messages(peer, ids=ids, **kw)

    async def run_tdl(self, folder, *args, **kw):
        src = args[args.index("--from") + 1]
        if not src.endswith(".json"):
            return await super().run_tdl(folder, *args, **kw)
        self.basic_sources.append(json.loads(Path(src).read_text()))
        self.saved.insert(0, types.Message(200 + len(self.saved), types.PeerUser(10), out=True,
                                           media=self.basic_video.media))


class FakeBot:
    def __init__(self):
        self.calls = []
        self.notify = AsyncMock(return_value=321)
        self.msg = 100
        self.rows = []
        self.text = ""
        self.image = None
        self.reject_photo = False

    async def call(self, method, **args):
        self.calls.append((method, args))
        if self.reject_photo and "_image" in args:
            raise Notice("縮圖不可用")
        if "reply_markup" in args:
            self.rows = args["reply_markup"]["inline_keyboard"]
            if method != "editMessageReplyMarkup":
                self.text = args.get("text") or args.get("caption") or args["media"]["caption"]
                self.image = args.get("_image")
        if method.startswith("send"):
            self.msg += 1
        return {"message_id": self.msg, "photo": bool(self.image)}

    def query(self, label):
        for row in self.rows:
            for button in row:
                if button["text"] == label:
                    return {"id": "1234", "from": {"id": 10}, "data": button["callback_data"],
                            "message": {"message_id": self.msg, "chat": {"id": 10, "type": "private"}}}
        raise AssertionError(f"找不到按鈕 {label}，畫面為 {self.text}，按鈕為 {self.rows}")


class MenuTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.enterContext(patch.object(transfer, "WORK", self.root))
        self.enterContext(patch.object(transfer, "DATA", self.root))
        self.c, self.b = FakeClient(), FakeBot()
        self.peer = types.User(20, bot=True, access_hash=12)
        self.jobs = Jobs(self.root / "jobs.json")
        self.menu = Menu(self.c, self.b, 10, self.jobs)

    async def click(self, *labels):
        for label in labels:
            await self.menu.callback(self.b.query(label))

    async def enter(self, text="/menu"):
        self.assertTrue(await self.menu.receive(command(text=text)))

    async def browse(self):
        await self.enter("/start")
        await self.click("瀏覽群組", "群組 ｜ 旅行社團")

    async def run_until_idle(self, jobs):
        worker = asyncio.create_task(jobs.run(self.c, self.peer, self.b, 10, self.c.tdl,
                                              main.problem))
        try:
            async with asyncio.timeout(8):
                while jobs.pending:
                    if worker.done():
                        worker.result()
                    await asyncio.sleep(0.01)
        finally:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)

    async def test_cross_page_group_and_restart(self):
        await self.browse()
        self.assertIn("旅行影片 47", self.b.text)
        await self.click("1", "3", "下一頁", "2")
        self.assertEqual([m for _, m in self.menu.selected], [47, 45, 42])
        await self.click("上一頁", "已選 3", "選擇群組", "群組 ｜ 私人群組", "1", "檢視已選影片（3）")
        self.assertIn("私人群組", self.b.text)
        submit = self.b.query("存入我的收藏（3 部）")
        self.assertFalse(self.c.saved)
        for _ in range(2):
            await self.menu.callback(submit)
        self.assertEqual(len(self.jobs.pending), 1)
        self.assertNotIn("旅行", self.jobs.path.read_text())
        await self.click("我的任務")
        self.assertIn("0 / 3", self.b.text)
        await self.run_until_idle(Jobs(self.jobs.path))
        self.assertEqual([m.document.id for m in self.c.saved], [77, 42, 47])
        self.assertEqual(self.c.basic_sources[0]["id"], 999)
        self.assertEqual(self.c.basic_sources[0]["messages"][0]["id"], 77)
        self.assertIn("3 / 3", self.b.notify.await_args.args[1])
        self.assertEqual(list(self.root.glob("task-*")), [])
        self.assertEqual(Jobs(self.jobs.path).pending, [])

    async def test_keyword_filename_date_and_clear(self):
        self.c.items[48] = sample(48, native=False, title="原始檔案")
        self.c.items[48].date = DAY + timedelta(days=1)
        self.c.items[41].date = DAY - timedelta(seconds=1)
        await self.enter()
        await self.click("日期搜尋", "群組 ｜ 旅行社團")
        await self.enter("2026-02-31")
        self.assertEqual(self.menu.prompt, "date")
        self.assertIn("有效日期", self.b.notify.await_args.args[1])
        await self.enter("2026-04-15")
        await self.click("關鍵字搜尋")
        await self.enter("ｍＯViＥ-4")
        self.assertEqual([m.id for m in self.menu.items], [47, 46, 45, 44])
        await self.click("下一頁")
        self.assertEqual([m.id for m in self.menu.items], [43, 42])
        await self.click("清除日期", "清除關鍵字")
        self.assertEqual(self.menu.items[0].id, 48)
        await self.click("關鍵字搜尋")
        await self.enter("原始檔")
        self.assertEqual([m.id for m in self.menu.items], [48])
        await self.click("關鍵字搜尋")
        await self.enter("不存在")
        self.assertIn("找不到符合的影片", self.b.text)

    async def test_hidden_deleted_replaced_and_lost_access(self):
        await self.browse()
        await self.click("本頁全選", "檢視已選影片（4）", "移除 4", "存入我的收藏（3 部）")
        del self.c.items[47]
        self.c.items[46].document.id += 500
        self.c.items[45].media.ttl_seconds = 6
        await self.run_until_idle(self.jobs)
        self.assertFalse(self.c.saved)
        self.assertIn("已刪除或更換", self.b.notify.await_args.args[1])
        self.assertIn("閱後即焚", self.b.notify.await_args.args[1])
        self.c.dialogs = []
        self.jobs.selection([[utils.get_peer_id(self.c.peer), 44, 44]])
        await self.run_until_idle(self.jobs)
        self.assertIn("讀取權限", self.b.notify.await_args.args[1])

    async def test_preview_and_fallback(self):
        self.c.items[47].document.thumbs = [types.PhotoSize("m", 320, 200, 5000)]
        self.c.items[46].document.thumbs = [types.PhotoSize("m", 320, 200, 5000)]
        self.c.items[46].media.spoiler = True
        await self.browse()
        self.c.download_media.assert_awaited_once()
        self.assertIsInstance(self.c.download_media.await_args.kwargs["thumb"], types.PhotoSize)
        self.assertIs(self.c.download_media.await_args.kwargs["file"], bytes)
        self.assertEqual(Image.open(BytesIO(self.b.image)).size, (800, 500))
        self.assertTrue(self.b.calls[-2][1]["protect_content"])
        await self.click("1", "已選 1")
        self.c.download_media.assert_awaited_once()
        await self.click("重新整理")
        self.assertEqual(self.b.calls[-1][0], "editMessageMedia")
        self.c.download_media.side_effect = OSError()
        await self.click("重新整理")
        self.assertIsNone(self.b.image)
        self.assertIn("旅行影片 47", self.b.text)
        self.c.download_media.side_effect = None
        self.b.reject_photo = True
        await self.click("重新整理", "1")
        self.assertEqual(len(self.menu.selected), 1)

    async def test_only_private_owner_current_buttons(self):
        await self.browse()
        for change in ["from", "chat", "type", "message_id", "data"]:
            q = self.b.query("1")
            if change == "from":
                q["from"]["id"] = 99
            elif change == "chat":
                q["message"]["chat"]["id"] = 99
            elif change == "type":
                q["message"]["chat"]["type"] = "group"
            elif change == "message_id":
                q["message"]["message_id"] -= 1
            else:
                q["data"] = self.menu.panel.tag + ":submit"
            await self.menu.callback(q)
        old = self.b.query("1")
        await self.click("下一頁")
        await self.menu.callback(old)
        self.assertFalse(self.menu.selected)
        self.assertTrue(all(len(b["callback_data"].encode()) <= 64 for row in self.b.rows for b in row))

    async def test_group_paging_and_search(self):
        self.c.dialogs.extend([types.Chat(i, f"測試{i}", types.ChatPhotoEmpty(), 1, None, 1)
                               for i in range(1, 11)])
        self.c.dialogs[-1].left = True
        await self.enter("/browse")
        self.assertIn("11 個", self.b.text)
        await self.click("下一頁", "上一頁", "搜尋群組名稱")
        await self.enter("私人")
        self.assertIn("1 個", self.b.text)
        await self.click("群組 ｜ 私人群組", "1")
        await self.enter("/cancel")
        self.assertFalse(self.menu.selected)

    async def test_drain_keeps_existing_link_and_direct_forward(self):
        await self.browse()
        await self.click("關鍵字搜尋")
        direct = command(5, "")
        direct.media = video(52).media  # 與連結指向不同影片，同一媒體會由去重測試涵蓋。
        self.c.history = [command(2), direct, command(6, "旅行影片 42")]
        path = self.root / "cursor.json"
        cursor = await main.drain(self.c, self.peer, self.b, 10, 1, path, self.c.tdl, self.menu)
        self.assertEqual(cursor, 6)
        self.assertEqual([m.id for m in self.menu.items], [42])
        self.assertEqual(len(self.jobs.pending), 2)
        await self.run_until_idle(Jobs(self.jobs.path))
        self.assertEqual(len(self.c.saved), 1)
        self.assertEqual(len(self.c.sent), 1)
        self.assertIsInstance(self.c.sent[0].peer, types.InputPeerSelf)

    async def test_resume_incomplete_batch(self):
        await self.browse()
        await self.click("1", "2", "檢視已選影片（2）", "存入我的收藏（2 部）")
        original = self.c.tdl.run
        async def stop(client, item, request_id, tdl):
            if item.id == 46:
                raise asyncio.CancelledError()
            return await tdl.copy_video(client, item, request_id)
        with patch("jobs.save_video", side_effect=stop), self.assertRaises(asyncio.CancelledError):
            await self.jobs.batch(self.jobs.pending[0], self.c, self.b, 10, self.c.tdl, main.problem)
        restored = Jobs(self.jobs.path)
        self.assertEqual(restored.pending[0]["done"], 1)
        await self.run_until_idle(restored)
        self.assertEqual(original.await_count, 2)
        self.assertEqual([m.document.id for m in self.c.saved], [46, 47])

    async def test_rate_limit_keeps_current_and_following_selections(self):
        await self.browse()
        await self.click("1", "2", "3", "檢視已選影片（3）", "存入我的收藏（3 部）")
        attempts = []
        async def send(client, item, request_id, tdl):
            attempts.append(item.id)
            if len(attempts) == 2:
                raise errors.FloodWaitError(None, capture=0)
            return await tdl.copy_video(client, item, request_id)
        with patch("jobs.save_video", side_effect=send):
            await self.run_until_idle(self.jobs)
        self.assertEqual(attempts, [47, 46, 46, 45])
        self.assertEqual(len(self.c.saved), 3)
        self.assertIn("3 / 3", self.b.notify.await_args.args[1])

    async def test_network_error_invalidates_old_number(self):
        await self.browse()
        stale = self.b.query("1")
        with patch.object(self.b, "call", side_effect=OSError()):
            await self.click("下一頁")
        await self.menu.callback(stale)
        self.assertFalse(self.menu.selected)
        self.assertIn("/menu", self.b.notify.await_args.args[1])

    async def test_basic_video_file_uses_one_message_without_url(self):
        self.c.tdl.run.side_effect = None
        await self.c.tdl.download(self.c.basic_video, self.root / "source.bin")
        args = self.c.tdl.run.await_args.args
        self.assertIn("--file", args)
        self.assertNotIn("--url", args)
        exported = json.loads(Path(args[args.index("--file") + 1]).read_text())
        self.assertEqual((exported["id"], [m["id"] for m in exported["messages"]]), (999, [77]))

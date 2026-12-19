"""使用真的 Telethon 訊息型別，離線模擬收送。"""
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
from telethon import TelegramClient, errors, functions, types
import links
import login
import main
import media
import transfer
from shared import Bot, Notice, PROTECTED


def video(n=42, native=True, group=456, name="video.mkv", size=10):
    attrs = [types.DocumentAttributeFilename(name)]
    if native:
        attrs.append(types.DocumentAttributeVideo(1, 160, 90))
    doc = types.Document(n, n * 3, b"abc", None, "video/mp4" if native else "video/x-matroska",
                         size, 1, attrs)
    return types.Message(n, types.PeerChannel(group), media=types.MessageMediaDocument(document=doc))


def command(n=1, text="https://t.me/c/456/42"):
    return types.Message(n, types.PeerUser(20), out=True, from_id=types.PeerUser(10), message=text)


class Client:
    def __init__(self):
        self.peer = types.Channel(456, "group", types.ChatPhotoEmpty(), None, megagroup=True)
        self.items = {42: video()}
        self.sent = []
        self.get_entity = AsyncMock(return_value=self.peer)
        self.download_media = AsyncMock()
        self.history = []
        self.saved = []
        self.tdl = transfer.Tdl("saver-1234567890abcdef")
        self.tdl.run = AsyncMock(side_effect=self.run_tdl)

    async def get_peer_id(self, peer):
        assert peer == "me"
        return 10

    async def run_tdl(self, folder, *args, **kwargs):
        url = args[args.index("--from") + 1]
        item = self.items[int(url.rsplit("/", 1)[1])]
        saved = types.Message(200 + len(self.saved), types.PeerUser(10), out=True, media=item.media)
        self.saved.insert(0, saved)

    async def get_messages(self, peer, ids=None, min_id=0, limit=None):
        if peer == "me":
            if isinstance(ids, int):
                return next((m for m in self.saved if m.id == ids), None)
            return [m for m in self.saved if m.id > min_id][:limit]
        if isinstance(ids, list):
            return [self.items.get(n) for n in ids]
        return self.items.get(ids)

    async def iter_messages(self, peer, min_id, reverse):
        for msg in self.history:
            if msg.id > min_id:
                yield msg

    async def iter_dialogs(self):
        yield SimpleNamespace(entity=self.peer)

    async def __call__(self, request):
        # 序列化檢查，避免只驗證 Python 物件而漏掉 Telegram 型別錯誤。
        bytes(request)
        self.sent.append(request)
        sent = (video(request.media.id.id).media if isinstance(request.media, types.InputMediaDocument)
                else self.items[42].media)
        return types.UpdateShortSentMessage(999, 1, 1, None, out=True, media=sent)


class Saver(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.enterContext(patch.object(transfer, "WORK", Path(tmp.name)))
        self.enterContext(patch.object(transfer, "DATA", Path(tmp.name)))
        self.client = Client()
        self.bot = SimpleNamespace(notify=AsyncMock(return_value=88))

    def report(self):
        return self.bot.notify.await_args.args[1]

    def test_link_forms(self):
        cases = {
            "https://t.me/c/12345/9/42?single&t=5": (12345, 42, True, None),
            "https://t.me/s/GroupName/15": ("groupname", 15, False, None),
            "t.me/c/123/46?thread=9": (123, 46, False, None),
            "http://telegram.me/GroupName/9/42?comment=100": ("groupname", 42, False, 100),
        }
        for text, expect in cases.items():
            self.assertEqual(links.parse_link(text), links.Link(*expect))

    def test_invalid_links(self):
        for link in ("https://other.test/t.me/c/123/4", "file:///tmp/a", "t.me/+invite",
                     "t.me/c/12/0", "https://t.me@evil.org/g/1", "t.me/c/55/x",
                     "t.me/test/12?comment=0", "t.me/c/55/9999999999999"):
            with self.assertRaises(Notice, msg=link):
                links.parse_link(link)

    async def test_private_first_lookup_and_native_copy(self):
        self.client.get_entity.side_effect = [ValueError(), self.client.peer]
        await main.process(self.client, command(), self.bot, 10, self.client.tdl)
        self.assertEqual(len(self.client.saved), 1, self.report())
        self.assertIn("https://t.me/c/456/42", self.client.tdl.run.await_args.args)
        self.assertIn("--single", self.client.tdl.run.await_args.args)
        self.assertNotIn("--to", self.client.tdl.run.await_args.args)
        self.client.download_media.assert_not_called()
        self.assertIn("原畫質", self.report())

    async def test_direct_forward_no_link(self):
        item = command(22, "")
        item.media = video().media
        await main.process(self.client, item, self.bot, 10, self.client.tdl)
        self.client.tdl.run.assert_not_awaited()
        self.assertEqual(len(self.client.sent), 1, self.report())
        req = self.client.sent[0]
        self.assertIsInstance(req, functions.messages.SendMediaRequest)
        self.assertIsInstance(req.peer, types.InputPeerSelf)
        self.assertIsInstance(req.media, types.InputMediaDocument)
        self.assertEqual(req.media.id.id, 42)
        self.client.download_media.assert_not_called()
        self.assertIn("原畫質", self.report())

    async def test_group_and_individual_protection(self):
        for number, flag in enumerate(("group", "message"), 1):
            c = Client()
            c.peer.noforwards = flag == "group"
            c.items[42].noforwards = flag == "message"
            await main.process(c, command(number), self.bot, 10, c.tdl)
            self.assertEqual(len(c.saved), 1, self.report())
            self.assertIn("clone", c.tdl.run.await_args.args)
            self.assertEqual(c.saved[0].media.document.id, 42)
            self.assertEqual(c.saved[0].peer_id, types.PeerUser(10))
            self.assertIn("原畫質", self.report())

    async def test_ephemeral_or_paid(self):
        self.client.items[42].media.ttl_seconds = 7
        await main.process(self.client, command(), self.bot, 10, self.client.tdl)
        self.assertIn("閱後即焚", self.report())
        self.client.items[42].media = types.MessageMediaPaidMedia(5, [])
        await main.process(self.client, command(), self.bot, 10, self.client.tdl)
        self.assertIn("付費", self.report())
        self.client.tdl.run.assert_not_awaited()

    async def test_restricted_response(self):
        self.client.tdl.run.side_effect = errors.ChatForwardsRestrictedError(None)
        await main.process(self.client, command(), self.bot, 10, self.client.tdl)
        self.assertIn(PROTECTED, self.report())
        self.client.download_media.assert_not_called()

    async def test_inaccessible_and_missing(self):
        self.client.get_entity.side_effect = errors.ChannelPrivateError(None)
        await main.process(self.client, command(text="t.me/publicgroup/42"), self.bot, 10, self.client.tdl)
        self.assertIn(links.NO_ACCESS, self.report())
        self.client.get_entity.side_effect = None
        await main.process(self.client, command(text="t.me/publicgroup/47"), self.bot, 10, self.client.tdl)
        self.assertIn(links.MISSING, self.report())
        self.assertFalse(self.client.sent)

    async def test_album_single_multiple_and_duplicate(self):
        self.client.items[43] = video(43)
        self.client.items[44] = video(44)
        self.client.items[42].grouped_id = self.client.items[43].grouped_id = 3
        await main.process(self.client, command(text="t.me/name/42?single"), self.bot, 10, self.client.tdl)
        self.assertEqual(len(self.client.saved), 1)
        msg = command(2, "t.me/name/42\nt.me/name/43\nt.me/name/44\nhttps://t.me/name/44")
        await main.process(self.client, msg, self.bot, 10, self.client.tdl)
        self.assertEqual([x.media.document.id for x in reversed(self.client.saved)], [42, 42, 43, 44])
        self.assertIn("3 部", self.report())

    async def test_own_messages_only_and_restart(self):
        forwarded = command(5, "t.me/ignore_caption/47")
        forwarded.media = video().media
        history = [command(n) for n in range(1, 5)] + [forwarded]
        history[1].out = False
        history[2] = types.Message(3, types.PeerUser(66), out=True, message="t.me/chat/42")
        history[3] = types.Message(4, types.PeerUser(20), from_id=types.PeerUser(33),
                                   out=True, message="t.me/chat/42")
        self.client.history = history
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "cursor.json"
            peer = SimpleNamespace(id=20)
            await main.drain(self.client, peer, self.bot, 10, 1, path, self.client.tdl)
            self.assertEqual(json.loads(path.read_text()), 5)
            await main.drain(self.client, peer, self.bot, 10, 5, path, self.client.tdl)
        self.client.get_entity.assert_not_called()
        self.assertEqual(len(self.client.sent), 1)
        self.assertEqual({call.args[0] for call in self.bot.notify.await_args_list}, {10})

    async def test_start_and_not_video(self):
        await main.process(self.client, command(text="/start"), self.bot, 10, self.client.tdl)
        self.assertEqual(self.report(), main.HELP)
        self.client.items[42] = command(42, "not a movie")
        await main.process(self.client, command(), self.bot, 10, self.client.tdl)
        self.assertIn(links.NOT_VIDEO, self.report())
        self.assertFalse(self.client.sent)

    async def test_notification_failure_without_resending(self):
        bot = Bot("123456:" + "x" * 35)
        bot.call = AsyncMock(side_effect=ConnectionError())
        with patch("builtins.print"):
            await main.process(self.client, command(), bot, 10, self.client.tdl)
        self.assertEqual(len(self.client.saved), 1)

    async def test_unconfirmed(self):
        self.client.tdl.run.side_effect = None
        with patch("transfer.asyncio.sleep", AsyncMock()):
            await main.process(self.client, command(), self.bot, 10, self.client.tdl)
        self.assertIn("未在", self.report())
        self.assertNotIn("已存入", self.report())

    async def test_telethon_private_history_without_from_id(self):
        incoming = types.Message(11, types.PeerUser(20), out=False, message="status")
        outgoing = types.Message(12, types.PeerUser(20), out=True, media=video().media)
        class LocalClient(TelegramClient):
            async def get_peer_id(self, peer, *args, **kwargs):
                if peer == "me":
                    return 10
                return await super().get_peer_id(peer, *args, **kwargs)

            async def __call__(self, request, **kwargs):
                if isinstance(request, functions.messages.GetHistoryRequest):
                    self.offset = request.offset_id
                    return types.messages.Messages([outgoing, incoming], [], [], [])
                if isinstance(request, functions.messages.SendMediaRequest):
                    self.sent = request
                    response = types.Message(15, types.PeerUser(10), out=True, media=outgoing.media)
                    return types.Updates([types.UpdateNewMessage(response, 1, 1)], [], [], None, 0)
                raise AssertionError(type(request).__name__)
        client = LocalClient(None, 1, "test")
        peer = types.User(20, bot=True, access_hash=123)
        with tempfile.TemporaryDirectory() as folder:
            end = await main.drain(client, peer, self.bot, 10, 10, Path(folder) / "progress.json", self.client.tdl)
        self.assertEqual(client.offset, 11)
        self.assertEqual(end, 12)
        self.assertIsInstance(client.sent.peer, types.InputPeerSelf)
        self.assertIn("已存入", self.report())

    async def test_setup_and_persistence(self):
        client = AsyncMock()
        client.get_me.return_value = types.User(10, is_self=True)
        client.get_messages.return_value = [command(150)]
        client.session = SimpleNamespace(save=lambda: "example-session")
        bot = types.User(20, username="examplebot", bot=True)
        client.get_entity.return_value = bot
        qr = SimpleNamespace(url="tg://login?token=example", wait=AsyncMock())
        client.qr_login.return_value = qr
        with (tempfile.TemporaryDirectory() as folder,
              patch("login.ACCOUNT", Path(folder) / "account.json"),
              patch("login.READY", Path(folder) / "ready.json"),
              patch.object(transfer.Tdl, "login", AsyncMock()) as tdl_login,
              patch("login.client_for", return_value=client),
              patch.object(Bot, "call", AsyncMock(return_value={"username": "examplebot", "id": 20})),
              patch("builtins.input", side_effect=["12345", ""]),
              patch("login.hidden", side_effect=["a" * 32, "123456:" + "A" * 35]),
              patch("builtins.print"), patch("qrcode.QRCode.print_ascii")):
            await login.setup()
            tdl_login.assert_awaited_once_with(10)
            cfg = json.loads(login.ACCOUNT.read_text())
            self.assertEqual((cfg["owner"], cfg["bot"], cfg["start_id"]), (10, 20, 150))
            self.assertEqual(cfg["session"], "example-session")
            self.assertEqual(list(Path(folder).iterdir()), [login.ACCOUNT])
        client.disconnect.assert_awaited_once()

    async def test_login_qr_second_factor(self):
        client = AsyncMock()
        client.qr_login.return_value = SimpleNamespace(
            url="tg://login?token=example", wait=AsyncMock(side_effect=errors.SessionPasswordNeededError(None)))
        with (patch("builtins.input", return_value=""), patch("builtins.print"),
              patch("login.hidden", return_value="example"), patch("qrcode.QRCode.print_ascii")):
            await login.authorize(client)
        client.sign_in.assert_awaited_once_with(password="example")


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "需要 FFmpeg")
class Movies(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        self.source, self.output = self.root / "test.mkv", self.root / "video.mp4"

    def make(self, video_codec="libx264", audio="aac"):
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                        "testsrc2=size=160x90:rate=12:duration=1",
                        "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
                        "-c:v", video_codec, "-threads", "1", "-c:a", audio,
                        str(self.source)], check=True)

    def digest(self, path, stream):
        return subprocess.check_output(["ffmpeg", "-v", "error", "-i", str(path), "-map", stream,
                                        "-c", "copy", "-f", "hash", "-hash", "sha256", "-"])

    async def test_copy_lossless(self):
        self.make()
        attr, result = await media.prepare(self.source, self.output)
        self.assertIn("僅重新封裝", result)
        self.assertEqual((attr.w, attr.h), (160, 90))
        for stream in ("0:v:0", "0:a:0"):
            self.assertEqual(self.digest(self.source, stream), self.digest(self.output, stream))
        raw = self.output.read_bytes()
        self.assertLess(raw.index(b"moov"), raw.index(b"mdat"))

    async def test_original_mp4_through_tdl(self):
        self.make()
        await media.prepare(self.source, self.output)
        raw = self.output.read_bytes()
        client = Client()
        item = video(native=False, name="original.mp4", size=len(raw))
        item.noforwards = True

        async def download(folder, *args):
            self.assertEqual(args[:3], ("download", "--url", "https://t.me/c/456/42"))
            target = Path(folder) / args[args.index("--template") + 1]
            target.write_bytes(raw)

        async def upload(path):
            self.assertEqual(Path(path).read_bytes(), raw)
            return types.InputFileBig(123, 1, "video.mp4")

        client.tdl.run.side_effect = download
        client.upload_file = AsyncMock(side_effect=upload)
        with patch.object(media, "WORK", self.root):
            result = await media.save_video(client, item, 9, client.tdl)
        self.assertIn("未轉檔", result.label)
        client.download_media.assert_not_called()
        client.upload_file.assert_awaited_once()
        self.assertIsInstance(client.sent[0].peer, types.InputPeerSelf)
        self.assertFalse(list(self.root.glob("task-*")))

    async def test_only_audio(self):
        self.make(audio="libopus")
        _, result = await media.prepare(self.source, self.output)
        self.assertIn("只轉換音訊", result)
        self.assertEqual(self.digest(self.source, "0:v"), self.digest(self.output, "0:v"))
        _, audio, _ = await media.probe(self.output)
        self.assertEqual(audio, ["aac"])

    async def test_encode_incompatible(self):
        self.make("libvpx-vp9", "libopus")
        _, result = await media.prepare(self.source, self.output)
        self.assertIn("H.264", result)
        data, audio, duration = await media.probe(self.output)
        self.assertEqual((data["codec_name"], data["width"], data["height"]), ("h264", 160, 90))
        self.assertEqual(audio, ["aac"])
        self.assertAlmostEqual(duration, 1, delta=0.1)

    async def test_upload_and_cleanup(self):
        self.make()
        client = Client()
        item = video(native=False, size=self.source.stat().st_size)
        client.download_media.side_effect = lambda msg, file: shutil.copyfile(self.source, file)
        client.upload_file = AsyncMock(return_value=types.InputFileBig(123, 1, "video.mp4"))
        with patch.object(media, "WORK", self.root):
            await media.save_video(client, item, 1)
            self.assertEqual(list(self.root.glob("task-*")), [])
            uploaded = client.sent[0].media
            self.assertIsInstance(uploaded, types.InputMediaUploadedDocument)
            self.assertTrue(uploaded.attributes[-1].supports_streaming)
            client.upload_file.side_effect = ConnectionError()
            with self.assertRaises(ConnectionError):
                await media.save_video(client, item, 2)
            self.assertEqual(list(self.root.glob("task-*")), [])
            self.assertEqual(len(client.sent), 1)

    async def test_bad_input_cleanup(self):
        client = Client()
        item = video(native=False, size=10)
        client.download_media.side_effect = lambda msg, file: Path(file).write_bytes(b"x" * 10)
        with patch.object(media, "WORK", self.root), self.assertRaises(Notice):
            await media.save_video(client, item, 1)
        self.assertFalse(client.sent)
        self.assertEqual(list(self.root.iterdir()), [])


if __name__ == "__main__":
    unittest.main()

"""tdl 授權、實際指令介面與復原行為。全程不需要連到 Telegram。"""
import asyncio
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from test_saver import Client, video
import login
import transfer
from shared import Notice, PROTECTED, save_json
from transfer import MISMATCH, PeerMissing, Tdl, same_video


class Transfer(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.enterContext(patch.object(transfer, "DATA", self.root))
        self.enterContext(patch.object(transfer, "WORK", self.root))
        self.enterContext(patch.object(transfer, "READY", self.root / "ready.json"))
        self.enterContext(patch.object(login, "READY", transfer.READY))
        self.enterContext(patch.object(login, "ACCOUNT", self.root / "account.json"))
        self.client = Client()
        self.tdl = self.client.tdl

    async def test_upgrade_keeps_previous_login(self):
        original = {"owner": 10, "bot": 20, "start_id": 50, "session": "old"}
        save_json(login.ACCOUNT, original)
        with (patch("login.setup_assistant", AsyncMock()) as setup,
              patch.object(Tdl, "login", AsyncMock()) as tdl_login, patch("builtins.print")):
            await login.setup()
        setup.assert_not_awaited()
        tdl_login.assert_awaited_once_with(10)
        self.assertEqual(json.loads(login.ACCOUNT.read_text()), original)

    async def test_account_mismatch_at_login_and_startup(self):
        async def export(folder, *args, **kwargs):
            if args[0] == "login":
                self.assertTrue(kwargs["interactive"])
                return
            self.assertEqual(args[:6], ("chat", "export", "-T", "last", "-i", "0"))
            Path(args[-1]).write_text('{"id":10,"messages":[]}', encoding="utf-8")

        with (patch.object(Tdl, "run", AsyncMock(side_effect=export)),
              patch("builtins.print"), patch("builtins.input", return_value="")):
            with self.assertRaisesRegex(Notice, MISMATCH):
                await Tdl.login(11)
            self.assertFalse(transfer.READY.exists())
            await Tdl.login(10)
            self.assertIsInstance(await Tdl.open(10), Tdl)
            with self.assertRaisesRegex(Notice, MISMATCH):
                await Tdl.open(11)
        self.assertFalse(list(self.root.glob("task-*")))

    async def test_missing_peer_refreshed_once(self):
        self.tdl.run.side_effect = [PeerMissing("peer"), None, None]
        await self.tdl.download(video(), self.root / "source.bin")
        attempts = self.tdl.run.await_args_list
        self.assertEqual(len(attempts), 3)
        self.assertEqual(attempts[0], attempts[2])
        self.assertEqual(attempts[1].args[1:], ("chat", "ls", "--filter", "false"))
        self.tdl.run.reset_mock()
        self.tdl.run.side_effect = Notice("error")
        with self.assertRaisesRegex(Notice, "error"):
            await self.tdl.download(video(), self.root / "source.bin")
        self.tdl.run.assert_awaited_once()

    async def test_interrupted_after_send(self):
        async def break_after_send(*args):
            await self.client.run_tdl(*args)
            raise asyncio.CancelledError()

        self.tdl.run.side_effect = break_after_send
        with self.assertRaises(asyncio.CancelledError):
            await self.tdl.copy_video(self.client, video(), 12)
        self.assertFalse(list(self.root.glob("task-*")))
        restored = Tdl(self.tdl.namespace)
        restored.run = AsyncMock(side_effect=self.client.run_tdl)
        for _ in range(2):
            self.assertEqual((await restored.copy_video(self.client, video(), 12)).label, "原畫質")
        restored.run.assert_not_awaited()
        self.assertEqual(len(self.client.saved), 1)
        await restored.copy_video(self.client, video(), 13)
        restored.run.assert_awaited_once()
        self.assertEqual(len(self.client.saved), 2)

    async def test_interrupted_before_send(self):
        self.tdl.run.side_effect = asyncio.CancelledError()
        with self.assertRaises(asyncio.CancelledError):
            await self.tdl.copy_video(self.client, video(), 15)
        self.tdl.run.side_effect = self.client.run_tdl
        await self.tdl.copy_video(self.client, video(), 15)
        self.assertEqual(len(self.client.saved), 1)

    async def test_command_failure_after_delivery(self):
        async def lost_reply(*args):
            await self.client.run_tdl(*args)
            raise Notice("tdl 傳輸失敗")

        self.tdl.run.side_effect = lost_reply
        self.assertEqual((await self.tdl.copy_video(self.client, video(), 16)).label, "原畫質")
        self.assertEqual(len(self.client.saved), 1)
        self.tdl.run.assert_awaited_once()

    async def test_rejection_cannot_count_an_old_saved_copy(self):
        self.client.saved.append(video(42))
        reason = transfer.failure(b"RPC ERROR: CHAT_FORWARDS_RESTRICTED")
        self.tdl.run.side_effect = Notice(reason)
        with patch("transfer.asyncio.sleep", AsyncMock()), self.assertRaisesRegex(Notice, PROTECTED):
            await self.tdl.copy_video(self.client, video(), 17)
        self.tdl.run.assert_awaited_once()

    def test_reuploaded_video_verification(self):
        self.assertTrue(same_video(video(), video(n=55)))
        self.assertFalse(same_video(video(), video(n=55, size=1)))
        self.assertFalse(same_video(video(), video(n=55, native=False)))
        different = video(n=55)
        different.document.attributes[-1].duration += 3
        self.assertFalse(same_video(video(), different))

    @unittest.skipUnless(shutil.which("tdl"), "需要 tdl")
    async def test_tdl_cli_accepts_commands_without_login(self):
        cli = Tdl(self.tdl.namespace)
        for args in [
            ("login", "-T", "qr"),
            ("login", "-T", "code"),
            ("chat", "export", "-T", "last", "-i", "0", "-o", "owner.json"),
            ("chat", "ls", "--filter", "false"),
            ("forward", "--from", "https://t.me/c/456/42", "--single", "--mode", "clone",
             "--edit", '""'),
            ("download", "--url", "https://t.me/c/456/42", "--restart",
             "--dir", str(self.root), "--template", "source.bin"),
            ("download", "--file", "source.json", "--restart", "--dir", str(self.root),
             "--template", "source.bin"),
            ("forward", "--from", "source.json", "--single", "--mode", "clone", "--edit", '""'),
        ]:
            with self.subTest(args=args):
                await cli.run(self.root, *args, "--help", timeout=60)


if __name__ == "__main__":
    unittest.main()

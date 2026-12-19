"""使用本機資料測試任務重試、收藏確認和搜尋翻頁。"""
import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from telethon import errors, functions, types

from test_images import Gallery
from test_menu import FakeBot, sample
from test_saver import command, video
import main
import media
import transfer
from history import History
from jobs import Jobs
from menu import Menu
from shared import Notice, Receipt


class Regression(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for module in (transfer, media):
            self.enterContext(patch.object(module, "WORK", self.root))
        self.enterContext(patch.object(transfer, "DATA", self.root))
        self.client = Gallery()
        self.bot = FakeBot()
        self.peer = types.User(20, bot=True)
        self.jobs = Jobs(self.root / "jobs-10-20.json")

    async def drain(self):
        work = asyncio.create_task(self.jobs.run(
            self.client, self.peer, self.bot, 10, self.client.tdl, main.problem))
        try:
            async with asyncio.timeout(10):
                while self.jobs.pending:
                    if work.done():
                        work.result()
                    await asyncio.sleep(0.01)
        finally:
            work.cancel()
            await asyncio.gather(work, return_exceptions=True)

    async def test_all_slots_reject_edits_not_just_first(self):
        original = command(100, "t.me/testgroup/41?single\nt.me/testgroup/42?single")
        self.client.history = [original]
        self.client.get_entity.side_effect = errors.ChannelPrivateError(None)
        self.jobs.command(original)
        await self.drain()
        self.assertEqual(self.jobs.failed[0]["items"], [0, 1])
        self.client.get_entity.side_effect = None
        self.client.get_entity.reset_mock()
        original.message = "t.me/testgroup/41?single\nt.me/testgroup/43?single"
        self.jobs.retry(self.jobs.failed[0]["key"])
        await self.drain()
        self.assertFalse(self.client.saved)
        self.client.get_entity.assert_not_awaited()
        self.assertIn("原指令已修改", self.bot.notify.await_args.args[1])

    async def test_queued_link_and_direct_media_cannot_change_on_restart(self):
        link = command(100, "t.me/c/456/41?single")
        direct = command(101, "")
        direct.media = self.client.items[41].media
        self.client.history = [link, direct]
        for msg in self.client.history:
            self.jobs.command(msg)
        link.message = "t.me/c/456/42?single"
        direct.media = self.client.items[43].media
        self.jobs = Jobs(self.jobs.path)
        await self.drain()
        self.assertFalse(self.client.saved)
        self.assertEqual(sum("已修改" in c.args[1] for c in self.bot.notify.await_args_list), 2)
        self.assertNotIn("t.me", self.jobs.path.read_text())

    async def test_cancel_before_worker_wakes_keeps_queue_running(self):
        worker = asyncio.create_task(self.jobs.run(
            self.client, self.peer, self.bot, 10, self.client.tdl, main.problem))
        try:
            await asyncio.sleep(0)
            self.jobs.command(command(100))
            self.jobs.cancel(self.jobs.pending[0]["key"])
            await asyncio.sleep(0)
            if worker.done():
                worker.result()
            self.jobs.command(command(101, "t.me/c/456/43?single"))
            async with asyncio.timeout(5):
                while self.jobs.pending:
                    if worker.done():
                        worker.result()
                    await asyncio.sleep(0.01)
            self.assertEqual([media.media_id(m) for m in self.client.saved], ["image:43"])
        finally:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)

    async def test_rejected_tdl_copy_cannot_confirm_unrelated_video(self):
        async def rejected(*args):
            self.client.saved.insert(0, types.Message(
                902, types.PeerUser(10), out=True, media=video(77).media))
            raise Notice("傳輸已拒絕")
        self.client.tdl.run.side_effect = rejected
        with patch("transfer.asyncio.sleep", AsyncMock()), self.assertRaisesRegex(Notice, "已拒絕"):
            await self.client.tdl.copy_video(self.client, video(42), 99)

    async def test_failed_filter_change_cannot_page_with_old_cursor(self):
        self.client.items.update({n: sample(n) for n in range(44, 49)})
        menu = Menu(self.client, self.bot, 10, self.jobs)
        await menu.home()
        for label in ("瀏覽群組", "群組 ｜ 旅行社團"):
            await menu.callback(self.bot.query(label))
        old_next = self.bot.query("下一頁")
        with patch("menu.media_page", side_effect=ConnectionError()):
            await menu.callback(self.bot.query("圖片"))
        await menu.callback(old_next)
        self.assertEqual(menu.offsets, [0])
        self.assertIn("/menu", self.bot.notify.await_args.args[1])
        await menu.receive(command(180, "/menu"))
        await menu.callback(self.bot.query("最近圖片"))
        self.assertEqual([m.id for m in menu.items], [43, 41])

    async def test_exact_match_has_priority_over_lookalike(self):
        async def delivered(*args):
            self.client.saved = [types.Message(
                902 - i, types.PeerUser(10), out=True, media=video(n).media) for i, n in enumerate((77, 42))]
        self.client.tdl.run.side_effect = delivered
        receipt = await self.client.tdl.copy_video(self.client, video(42), 88)
        self.assertEqual((receipt.message_id, receipt.media_key), (901, 42))

    async def test_reupload_must_match_all_file_parts(self):
        source, saved = video(42), video(77)
        parts = [types.FileHash(0, 5, b"a" * 32), types.FileHash(5, 5, b"b" * 32)]
        copy = parts.copy()

        async def hashes(request):
            self.assertIsInstance(request, functions.upload.GetFileHashesRequest)
            bytes(request)
            if request.location.id == 42:
                return parts
            self.assertEqual(request.location.id, 77)
            return [p for p in copy if p.offset == request.offset]

        self.assertIs(await transfer.confirmed_copy(hashes, source, [saved], 0), saved)
        copy[1] = types.FileHash(5, 5, b"c" * 32)
        self.assertIsNone(await transfer.confirmed_copy(hashes, source, [saved], 0))
        copy.pop()
        with self.assertRaisesRegex(Notice, "未在"):
            await transfer.confirmed_copy(hashes, source, [saved], 0)

    async def test_invalid_or_incomplete_hash_ranges_cannot_confirm_delivery(self):
        for offset, length in [(1, 9), (0, 0), (0, 11)]:
            hashes = AsyncMock(return_value=[types.FileHash(offset, length, b"a" * 32)])
            with self.subTest(offset=offset, length=length), self.assertRaises(Notice):
                await transfer.confirmed_copy(hashes, video(42), [video(77)], 0)

    async def test_dm_or_different_media_is_not_a_receipt(self):
        for peer, media_id in [(80, 42), (10, 99)]:
            other = types.Message(771, types.PeerUser(peer), out=True, media=video(media_id).media)
            client = AsyncMock(return_value=types.Updates([types.UpdateNewMessage(other, 1, 1)], [], [], None, 0))
            client.get_peer_id.return_value = 10
            with self.subTest(peer=peer, media_id=media_id), self.assertRaisesRegex(Notice, "未收到"):
                await media.save_video(client, video(42), 101)

    async def test_foreign_update_mapping_does_not_confirm_request(self):
        other = types.Message(877, types.PeerUser(10), out=True, media=video(42).media)
        updates = [types.UpdateMessageID(877, 4321), types.UpdateNewMessage(other, 1, 1)]
        client = AsyncMock(return_value=types.Updates(updates, [], [], None, 0))
        client.get_peer_id.return_value = 10
        with self.assertRaisesRegex(Notice, "未收到"):
            await media.save_video(client, video(42), 102)

    async def test_matching_receipt_after_unrelated_updates(self):
        async def reply(request):
            messages = [types.Message(mid, types.PeerUser(10), out=True, media=video(42).media)
                        for mid in (771, 772)]
            updates = [types.UpdateMessageID(772, request.random_id),
                       types.UpdateMessageID(771, 1234)]
            updates.extend(types.UpdateNewMessage(m, 1, 1) for m in messages)
            return types.Updates(updates, [], [], None, 0)
        client = AsyncMock(side_effect=reply)
        client.get_peer_id.return_value = 10
        receipt = await media.save_video(client, video(42), 102)
        self.assertEqual(receipt.message_id, 772)

    async def test_short_uploaded_receipt_remembers_new_media_id(self):
        remote = AsyncMock(return_value=types.UpdateShortSentMessage(99, 1, 1, None, out=True))
        remote.get_messages.return_value = types.Message(99, types.PeerUser(10), out=True, media=video(77).media)
        uploaded = types.InputMediaUploadedDocument(
            file=types.InputFileBig(456, 1, "video.mp4"), mime_type="video/mp4", attributes=[])
        receipt = await media.send_to_self(remote, video(42, native=False), 55, uploaded, "原畫質")
        index = History(self.root / "saved.sqlite3")
        index.record(42, receipt)
        self.assertTrue(await index.exists(remote, 42))
        self.assertTrue(await index.exists(remote, 77))
        remote.get_messages.return_value = types.Message(99, types.PeerUser(10), media=video(50).media)
        self.assertFalse(await index.exists(remote, 42))

    async def test_short_receipt_does_not_match_edited_copy(self):
        remote = AsyncMock(return_value=types.UpdateShortSentMessage(99, 1, 1, None, out=True))
        receipt = await media.save_video(remote, video(42), 55)
        index = History(self.root / "saved.sqlite3")
        index.record(42, receipt)
        remote.get_messages.return_value = types.Message(99, types.PeerUser(10), media=video(42).media)
        self.assertTrue(await index.exists(remote, 42))
        remote.get_messages.return_value = types.Message(99, types.PeerUser(10), media=video(50).media)
        self.assertFalse(await index.exists(remote, 42))

    async def test_existing_history_without_media_id_only_matches_original(self):
        index = History(self.root / "saved.sqlite3")
        index.record(42, Receipt("原畫質", 99, None))
        remote = AsyncMock()
        for key in (42, 99):
            remote.get_messages.return_value = types.Message(99, types.PeerUser(10), media=video(key).media)
            self.assertEqual(await index.exists(remote, 42), key == 42)

    async def test_failed_receipt_lookup_does_not_resend_upload(self):
        remote = AsyncMock(return_value=types.UpdateShortSentMessage(99, 1, 1, None, out=True))
        remote.get_messages.side_effect = TimeoutError()
        uploaded = types.InputMediaUploadedDocument(
            file=types.InputFileBig(456, 1, "video.mp4"), mime_type="video/mp4", attributes=[])
        with self.assertRaisesRegex(Notice, "已收件"):
            await media.send_to_self(remote, video(42, native=False), 55, uploaded, "原畫質")
        remote.assert_awaited_once()

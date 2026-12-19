"""以完整佇列測試斷線續傳、重試、取消、去重與新舊格式相容性。"""
import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from telethon import errors, types, utils

from test_images import Gallery, photo
from test_menu import FakeBot, sample
from test_saver import command
import jobs
import main
import media
import transfer
from jobs import Jobs
from menu import Menu
from shared import Transient, save_json


class Pipeline(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for mod in (transfer, media):
            self.enterContext(patch.object(mod, "WORK", self.root))
        self.enterContext(patch.object(transfer, "DATA", self.root))
        self.enterContext(patch.object(jobs, "BACKOFF", (0, 0, 0)))
        self.c, self.b = Gallery(), FakeBot()
        self.peer = types.User(20, username="examplebot", bot=True)
        self.gid = utils.get_peer_id(self.c.peer)
        self.path = self.root / "jobs-10-20.json"
        self.startup()

    def startup(self):
        self.q = Jobs(self.path)
        self.menu = Menu(self.c, self.b, 10, self.q)

    async def click(self, *labels):
        for label in labels:
            await self.menu.callback(self.b.query(label))

    def enqueue(self, n=100, text="https://t.me/c/456/42"):
        msg = command(n, text)
        self.c.history.append(msg)
        self.q.command(msg)
        return msg

    def pick(self, *numbers):
        self.q.selection([[self.gid, n, media.media_id(self.c.items[n])] for n in numbers])

    async def run_worker(self):
        await self.q.run(self.c, self.peer, self.b, 10, self.c.tdl, main.problem)

    async def idle(self, worker=None):
        worker = worker or asyncio.create_task(self.run_worker())
        try:
            async with asyncio.timeout(10):
                while self.q.pending:
                    if worker.done():
                        worker.result()
                    await asyncio.sleep(0.01)
        finally:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)

    def saved(self):
        return [media.media_id(m) for m in reversed(self.c.saved)]

    def notice(self):
        return self.b.notify.await_args.args[1]

    async def test_album_flood_wait_and_following_link(self):
        self.c.items[44] = photo(44)
        self.enqueue(text="t.me/c/456/42\nt.me/c/456/44")
        with patch("jobs.save_video") as call:
            async def flood_then_ok(*a):
                if call.await_count == 1:
                    raise errors.FloodWaitError(None, capture=0)
                return await media.save_video(*a)
            call.side_effect = flood_then_ok
            await self.idle()
        self.assertEqual(call.await_count, 2)
        self.assertEqual(self.saved(), ["photo:41", 42, "image:43", "photo:44"])
        self.assertEqual(self.q.failed, [])
        self.assertTrue(any("Telegram 要求等待" in c.args[1] for c in self.b.notify.await_args_list))

    async def test_restart_mid_album_no_repeat(self):
        self.enqueue()
        with patch("jobs.save_video", side_effect=asyncio.CancelledError()), self.assertRaises(asyncio.CancelledError):
            await self.run_worker()
        self.assertEqual(self.saved(), ["photo:41"])
        self.startup()
        self.assertEqual(self.q.pending[0]["done"], 1)
        self.assertIn("33%", self.q.view()[0])
        self.assertNotIn("t.me", self.path.read_text())
        self.c.history.clear()
        await self.idle()
        self.assertEqual(self.saved(), ["photo:41", 42, "image:43"])

    async def test_multiple_albums_resolved_before_progress(self):
        for n in [44, 45, 46]:
            self.c.items[n] = photo(n)
            self.c.items[n].grouped_id = 999
        self.enqueue(text="t.me/c/456/41\nt.me/c/456/45\nt.me/c/456/43")
        seen = []
        async def track(*args):
            seen.append(jobs.progress(self.q.pending[0]))
            return await media.save_image(*args)
        with patch("jobs.save_image", side_effect=track):
            await self.idle()
        self.assertEqual(self.saved(), ["photo:41", 42, "image:43", "photo:44", "photo:45", "photo:46"])
        self.assertTrue(all("/ 6 " in entry for entry in seen))
        self.assertIn("83%", seen[-1])

    async def test_persistent_retry_only_failing_member(self):
        self.enqueue()
        with patch("jobs.save_video", side_effect=ConnectionResetError()) as call:
            await self.idle()
        self.assertEqual(call.await_count, 4)
        self.assertEqual(self.saved(), ["photo:41", "image:43"])
        self.assertIn("第 2 項", self.notice())
        self.startup()
        await self.menu.home()
        await self.click("我的任務")
        self.assertIn("待重試", self.b.text)
        stale = self.b.query("重試失敗項目 1")
        await self.menu.callback(stale)
        await self.menu.callback(stale)
        self.assertEqual(len(self.q.pending), 1)
        self.assertEqual([i[1] for i in self.q.pending[0]["items"]], [42])
        await self.idle()
        self.assertEqual(self.saved(), ["photo:41", "image:43", 42])
        self.assertFalse(Jobs(self.path).failed)

    async def test_transient_link_resolution_and_download(self):
        self.enqueue()
        self.c.get_entity.side_effect = [TimeoutError(), self.c.peer, self.c.peer]
        with patch("jobs.save_image", wraps=media.save_image) as save:
            async def flaky(*args):
                if save.await_count == 1:
                    raise Transient("下載不完整")
                return await media.save_image(*args)
            save.side_effect = flaky
            await self.idle()
        self.assertEqual(self.saved(), ["photo:41", 42, "image:43"])
        self.assertFalse(self.q.failed)

    async def test_permanent_link_error_and_user_retry(self):
        self.enqueue(text="t.me/testgroup/42\nt.me/c/456/41?single")
        self.c.get_entity.side_effect = [errors.ChannelPrivateError(None), self.c.peer]
        await self.idle()
        self.assertEqual(self.c.get_entity.await_count, 2)
        self.assertEqual(self.saved(), ["photo:41"])
        self.c.get_entity.side_effect = None
        self.q.retry(self.q.failed[0]["key"])
        await self.idle()
        self.assertEqual(self.saved(), ["photo:41", 42, "image:43"])
        self.assertIn("略過 1 項", self.notice())

    async def test_edited_source_not_substituted_on_retry(self):
        msg = self.enqueue()
        self.c.get_entity.side_effect = errors.ChannelPrivateError(None)
        await self.idle()
        self.c.get_entity.side_effect = None
        msg.message = "https://t.me/c/456/43?single"
        self.q.retry(self.q.failed[0]["key"])
        await self.idle()
        self.assertEqual(self.saved(), [])
        self.assertIn("已修改", self.notice())

    async def test_dedup_across_link_direct_selection_restart_and_repost(self):
        self.enqueue()
        await self.idle()
        self.startup()
        dm = self.enqueue(101, "")
        dm.media = self.c.items[41].media
        self.c.items[50] = sample(50)
        self.c.items[50].document.id = 42
        self.pick(50, 43)
        await self.idle()
        self.assertEqual(self.saved(), ["photo:41", 42, "image:43"])
        self.assertEqual(len(self.c.sent), 2)
        self.assertEqual(self.c.tdl.run.await_count, 1)
        self.assertIn("略過 2 項", self.notice())
        self.c.saved.pop(0)
        self.pick(43)
        await self.idle()
        self.assertEqual(len(self.c.sent), 3)
        self.assertIn("已存入", self.notice())

    async def test_deleted_or_replaced_before_retry_does_not_record_receipt(self):
        self.pick(41)
        self.c.items[41].photo.id += 100
        await self.idle()
        self.assertIn("已刪除或更換", self.notice())
        self.assertTrue(self.q.failed)
        self.c.items[41] = photo()
        self.q.retry(self.q.failed[0]["key"])
        await self.idle()
        self.assertEqual(self.saved(), ["photo:41"])

    async def test_direct_expired_reference_gets_refreshed_without_retrying_whole_command(self):
        msg = self.enqueue(102, "")
        msg.media = self.c.items[41].media
        with patch("jobs.save_image") as call:
            async def expired(*args):
                if call.await_count == 1:
                    raise errors.FileReferenceExpiredError(None)
                return await media.save_image(*args)
            call.side_effect = expired
            await self.idle()
        self.assertEqual(call.await_count, 2)
        self.assertEqual(self.saved(), ["photo:41"])

    async def test_edited_saved_copy_does_not_block_later_save(self):
        self.pick(41)
        await self.idle()
        self.c.saved[0].media = photo(70).media
        self.pick(41)
        await self.idle()
        self.assertEqual(self.saved(), ["photo:70", "photo:41"])

    async def test_cancel_waiting_and_running_by_owner(self):
        self.pick(41, 42, 43)
        self.pick(43)
        started = asyncio.Event()
        release = asyncio.Event()
        async def block(*args):
            started.set()
            await release.wait()
            return await media.save_video(*args)
        with patch("jobs.save_video", side_effect=block):
            worker = asyncio.create_task(self.run_worker())
            await asyncio.wait_for(started.wait(), 4)
            await self.menu.home()
            await self.click("我的任務")
            self.assertIn("33%", self.b.text)
            q = self.b.query("取消任務 2")
            q["from"]["id"] = 11
            await self.menu.callback(q)
            self.assertEqual(len(self.q.pending), 2)
            await self.click("取消任務 2", "取消任務 1")
            self.assertEqual(len(self.q.pending), 1)
            self.assertIn("完成本項後取消", self.b.text)
            release.set()
            await self.idle(worker)
        self.assertEqual(self.saved(), ["photo:41", 42])
        self.assertIn("已取消", self.notice())
        self.assertFalse(Jobs(self.path).pending)

    async def test_cancel_flood_wait_persists_cooldown(self):
        self.pick(42, 43)
        with patch("jobs.save_video", side_effect=errors.FloodWaitError(None, capture=90)):
            worker = asyncio.create_task(self.run_worker())
            async with asyncio.timeout(5):
                while not self.q.cooldown:
                    await asyncio.sleep(0.01)
            self.q.cancel(self.q.pending[0]["key"])
            await self.idle(worker)
        self.assertFalse(self.saved())
        self.assertEqual(Jobs(self.path).cooldown, self.q.cooldown)

    async def test_legacy_pending_selection_and_message(self):
        self.c.history.append(command(120, "t.me/c/456/42"))
        save_json(self.path, [{"message": 120}, {"key": "pick-old", "items": [[self.gid,42,42]],
                  "done": 0, "saved": 0, "errors": [], "labels": []}])
        self.startup()
        await self.idle()
        self.assertEqual(self.saved(), ["photo:41", 42, "image:43"])
        self.assertIn("略過 1 項", self.notice())

    async def test_queue_page_and_invalidated_buttons(self):
        for _ in range(9):
            self.pick(41)
        await self.menu.home()
        await self.click("我的任務", "下一頁")
        stale = self.b.query("取消任務 7")
        self.q.cancel(self.q.pending[6]["key"])
        await self.menu.callback(stale)
        self.assertEqual(len(self.q.pending), 8)
        await self.click("更新進度")
        self.assertTrue(all(len(b["callback_data"].encode()) <= 64 for row in self.b.rows for b in row))

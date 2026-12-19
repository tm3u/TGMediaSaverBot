"""只在暫存目錄驗證機器人切換、快取及健康檢查。"""
import asyncio
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from telethon import types

from test_menu import FakeBot, FakeClient, sample
from test_saver import command
import health
import login
import main
import menu
from jobs import Jobs
from shared import Bot, Notice, save_json


class Operations(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for mod, name, filename in [(login, "ACCOUNT", "account.json"), (login, "READY", "tdl-ready.json"),
                                    (main, "ACCOUNT", "account.json"), (health, "PULSE", "pulse")]:
            self.enterContext(patch.object(mod, name, self.root / filename))
        self.enterContext(patch.object(health, "DATA", self.root))
        self.user = {"owner": 10, "bot": 20, "username": "examplebot", "token": "old",
                     "api_id": 123, "api_hash": "dummy", "start_id": 1234, "session": "previous"}
        self.new = {"is_bot": True, "id": 30, "username": "newbot"}
        save_json(login.ACCOUNT, self.user)
        save_json(login.READY, {"owner": 10, "namespace": "local"})
        self.tdl = login.READY.read_bytes()

    async def change(self, result, answer="YES"):
        key = "987654:" + "T" * 35
        with (patch.object(Bot, "call", AsyncMock(side_effect=result)),
              patch("builtins.input", side_effect=["bot", answer]),
              patch("builtins.print") as output, patch("login.hidden", return_value=key),
              patch("login.client_for", side_effect=AssertionError("不應建立第二個個人連線")),
              patch("login.Tdl.login", side_effect=AssertionError("不應重新登入 tdl"))):
            await login.setup()
        self.assertNotIn(key, str(output.call_args_list))
        self.assertEqual(login.READY.read_bytes(), self.tdl)
        return json.loads(login.ACCOUNT.read_text())

    async def test_change_bot_without_new_sessions_or_old_messages(self):
        data = await self.change([self.new, {"url": ""}])
        for k in ["owner", "session", "api_id", "api_hash"]:
            self.assertEqual(data[k], self.user[k])
        self.assertEqual(data["bot"], 30)
        self.assertEqual(data["username"], "newbot")
        self.assertIsNone(data["start_id"])
        self.assertNotEqual(data["token"], "old")
        client = AsyncMock()
        client.get_messages.return_value = [command(59)]
        path = self.root / "cursor-10-30.json"
        self.assertEqual(await main.command_cursor(client, 30, data, path), 59)
        save_json(path, 65)
        reread = json.loads(login.ACCOUNT.read_text())
        self.assertEqual(await main.command_cursor(client, 30, reread, path), 65)
        client.get_messages.assert_awaited_once()

    async def test_token_rotation_and_cancel(self):
        self.assertEqual(await self.change([self.new, {}], ""), self.user)
        rotated = await self.change([dict(self.new, id=20), {}])
        self.assertEqual(rotated["start_id"], 1234)
        self.assertNotEqual(rotated["token"], self.user["token"])

    async def test_change_refuses_invalid_token_webhook_busy_or_wrong_owner(self):
        for results in ([Notice("權杖無效")], [{"is_bot": False}], [self.new, {"url": "set"}]):
            with self.assertRaises(Notice):
                await self.change(results)
            self.assertEqual(json.loads(login.ACCOUNT.read_text()), self.user)
        for state in ([{"message": 1}], {"pending": [{"message": 1}]}):
            save_json(self.root / "jobs-10-20.json", state)
            with self.assertRaisesRegex(Notice, "未完成任務"):
                await self.change([self.new, {}])
        save_json(login.READY, {"owner": 99})
        with self.assertRaisesRegex(Notice, "不一致"):
            await self.change([self.new, {}])
        self.assertEqual(json.loads(login.ACCOUNT.read_text()), self.user)

    async def test_heartbeat_ready_stale_or_unconfigured(self):
        self.assertIsNotNone(health.check())
        h = SimpleNamespace(last_read=time.monotonic(), panel=SimpleNamespace(last_poll=time.monotonic()))
        client = SimpleNamespace(is_connected=lambda: True)
        task = asyncio.create_task(health.monitor(client, h))
        try:
            await asyncio.sleep(0)
            self.assertIsNone(health.check())
            os.utime(health.PULSE, (1, 1))
            self.assertIn("逾時", health.check())
            h.panel.last_poll -= 91
            self.assertFalse(health.ready(client, h))
            h.panel.last_poll = time.monotonic()
            h.last_read -= 301
            self.assertFalse(health.ready(client, h))
            h.last_read = time.monotonic()
            client.is_connected = lambda: False
            self.assertFalse(health.ready(client, h))
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self.assertFalse(health.PULSE.exists())
        login.READY.unlink()
        self.assertIn("等待登入", health.check())

    async def test_page_cache_hits_refresh_ttl_and_filters(self):
        c = FakeClient()
        c.items[47].document.thumbs = [types.PhotoSize("m", 320, 200, 5000)]
        b = FakeBot()
        m = menu.Menu(c, b, 10, Jobs(self.root / "jobs.json"))
        async def click(*buttons):
            for label in buttons:
                await m.callback(b.query(label))
        with (patch("menu.media_page", wraps=menu.media_page) as get,
              patch("menu.preview", wraps=menu.preview) as preview):
            await m.receive(command(text="/browse"))
            await click("群組 ｜ 旅行社團", "1", "下一頁", "上一頁")
            self.assertEqual(get.await_count, 2)
            self.assertEqual(preview.await_count, 2)
            self.assertEqual(c.download_media.await_count, 1)
            await click("圖片", "全部")
            self.assertEqual(get.await_count, 3)
            c.items[50] = sample(50)
            await click("重新整理")
            self.assertEqual(m.items[0].id, 50)
            self.assertEqual(get.await_count, 4)
            self.assertTrue(m.selected)
            m.cache = type(m.cache)((k, (0, *v[1:])) for k, v in m.cache.items())
            await click("全部")
            self.assertEqual(get.await_count, 5)
            await click("關鍵字搜尋")
            await m.receive(command(text="旅行影片 41"))
            self.assertEqual([x.id for x in m.items], [41])
            await click("清除關鍵字", "關鍵字搜尋")
            await m.receive(command(text="旅行影片 41"))
            self.assertEqual(get.await_count, 6)
            self.assertEqual([x.id for x in m.items], [41])
        self.assertFalse(list(self.root.glob("*.jpg")))

    async def test_cache_is_bounded_and_lost_access_evicts_group(self):
        c = FakeClient()
        m = menu.Menu(c, FakeBot(), 10, Jobs())
        await m.choose("browse")
        m.gid = next(iter(m.peers))
        for before in range(1, menu.CACHE_PAGES + 5):
            await m.results(c.peer, before, False)
        self.assertEqual(len(m.cache), menu.CACHE_PAGES)
        c.dialogs = []
        await m.choose("browse")
        self.assertFalse(m.cache)

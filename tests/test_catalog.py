"""直接測試 Telethon 查詢序列化、Bot API 內容及日期範圍，無須登入。"""
import asyncio
import json
import unittest
from datetime import date, timedelta
from email import policy
from email.parser import BytesParser
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from telethon import TelegramClient, functions, types
from test_menu import DAY, FakeClient, FakeBot, jpeg, sample
from catalog import dates, media_page
from panel import Panel
from preview import grid
from shared import Bot, Notice


class CatalogAndAPI(unittest.IsolatedAsyncioTestCase):
    async def test_real_telethon_private_video_queries(self):
        sent = []

        class LocalClient(TelegramClient):
            async def __call__(self, request, **kwargs):
                bytes(request)
                sent.append(request)
                if isinstance(request, functions.messages.GetHistoryRequest):
                    entries = [sample(47)]
                elif isinstance(request, functions.messages.SearchRequest):
                    entries = [sample(i) for i in range(47, 40, -1) if i < request.offset_id]
                    if not isinstance(request.filter, types.InputMessagesFilterVideo):
                        entries = []
                else:
                    raise AssertionError(type(request).__name__)
                return types.messages.Messages(entries, [], [peer], [])

        client = LocalClient(None, 1, "test")
        peer = types.Channel(456, "群組", types.ChatPhotoEmpty(), None, access_hash=33, megagroup=True)
        period = dates("2026-04-15")
        first, cursor = await media_page(client, peer, period=period)
        second, end = await media_page(client, peer, cursor, period, "旅行")
        self.assertEqual([m.id for m in first + second], list(range(47, 40, -1)))
        self.assertEqual((cursor, end), (44, 0))
        self.assertEqual(len([r for r in sent if isinstance(r, functions.messages.GetHistoryRequest)]), 1)
        self.assertEqual(sent[0].offset_date, DAY + timedelta(days=1))
        self.assertTrue(all(r.peer.channel_id == 456 for r in sent))

    def test_invalid_or_reversed_periods(self):
        for bad in ["2025-02-29", "2026-05-02 2026-05-01", "", "2026-04-11 2026-04-12 extra"]:
            with self.assertRaises(Notice):
                dates(bad)
        self.assertEqual(dates("2024/02/29 2024/03/01"), (date(2024, 2, 29), date(2024, 3, 1)))

    async def test_boundaries_and_mixed_media(self):
        c = FakeClient()
        c.items = {n: sample(n, native=n%2 == 0) for n in range(40, 44)}
        for n, seconds in [(40, -1), (41, 0), (42, 86399), (43, 86400)]:
            c.items[n].date = DAY + timedelta(seconds=seconds)
        page, more = await media_page(c, c.peer, period=dates("2026-04-15"))
        self.assertEqual([m.id for m in page], [42, 41])
        self.assertEqual(more, 0)
        self.assertEqual((await media_page(c, c.peer, period=dates("2026-03-01")))[0], [])

    async def test_new_posts_do_not_shift_next_page(self):
        c = FakeClient()
        page, more = await media_page(c, c.peer)
        c.items[48] = sample(48)
        next_page, end = await media_page(c, c.peer, more)
        self.assertEqual([m.id for m in page + next_page], list(range(47, 40, -1)))
        self.assertEqual(end, 0)

    async def test_continue_rare_keyword_no_fixed_cutoff(self):
        c = FakeClient()
        c.items = {n: sample(n) for n in range(1, 407)}
        c.items[6].message = "行程"
        page, more = await media_page(c, c.peer, keyword="行程")
        self.assertEqual((page, more), ([], 7))
        page, more = await media_page(c, c.peer, more, keyword="行程")
        self.assertEqual(([m.id for m in page], more), ([6], 0))

    async def test_no_preview_when_corrupt(self):
        self.assertIsNone(grid([b"bad", None]))
        self.assertTrue(grid([jpeg(), None, b"bad"]).startswith(b"\xff\xd8"))

    async def test_real_multipart_body_for_send_and_edit(self):
        image = jpeg()
        requests = []
        class Connection:
            def __init__(self, host, timeout):
                self.host = host

            def request(self, method, path, body, headers):
                data = b"Content-Type: " + headers["Content-Type"].encode() + b"\r\n\r\n" + body
                msg = BytesParser(policy=policy.default).parsebytes(data)
                fields = {p.get_param("name", header="Content-Disposition"): p.get_payload(decode=True)
                          for p in msg.iter_parts()}
                requests.append((path.rsplit("/", 1)[1], fields))

            def getresponse(self):
                return SimpleNamespace(status=200, read=lambda:
                    b'{"ok":true,"result":{"message_id":11,"photo":[{}]}}')

            def close(self):
                pass

        ui = Panel(Bot("123456:" + "x"*35), 10)
        with patch("shared.HTTPSConnection", Connection):
            await ui.show("第一頁", [[("選取", "pick")]], image)
            await ui.show("第二頁", [[("選取", "pick")]], image)
        self.assertEqual([s[0] for s in requests], ["sendPhoto", "editMessageMedia"])
        for _, data in requests:
            self.assertEqual(data["preview"], image)
            self.assertEqual(data["chat_id"], b"10")
            label = json.loads(data["reply_markup"])["inline_keyboard"][0][0]["text"]
            self.assertEqual(label, "選取")
        self.assertEqual(requests[0][1]["photo"], b"attach://preview")
        self.assertEqual(requests[0][1]["protect_content"], b"true")
        self.assertEqual(json.loads(requests[1][1]["media"])["caption"], "第二頁")

    async def test_poll_answers_stale_buttons_and_advances_offset(self):
        bot = FakeBot()
        panel = Panel(bot, 10)
        await panel.show("選擇", [[("下一頁", "next")]])
        valid = bot.query("下一頁")
        stale = {**valid, "id": "7", "data": "invalid:next"}
        updates = [{"update_id": 71, "callback_query": stale},
                   {"update_id": 72, "callback_query": valid}]
        bot.call = AsyncMock(side_effect=[updates, True, True, asyncio.CancelledError()])
        handler = AsyncMock()
        with self.assertRaises(asyncio.CancelledError):
            await panel.poll(handler)
        handler.assert_awaited_once_with(valid)
        calls = bot.call.await_args_list
        self.assertEqual(calls[0].kwargs["allowed_updates"], ["callback_query"])
        self.assertEqual(calls[-1].kwargs["offset"], 73)
        self.assertEqual([c.args[0] for c in calls[1:3]], ["answerCallbackQuery"] * 2)

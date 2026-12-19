"""單一帳號的私訊選單。未送出的選取、搜尋內容與頁面只放在記憶體。"""
import asyncio
import time
from collections import OrderedDict
from datetime import datetime, timedelta

from telethon import errors, types

from catalog import (GROUP_PAGE, PAGE, TAIPEI, clean, dates, day_label, describe,
                     fold, groups, media_page)
from jobs import Jobs
from links import parse_link
from media import is_image, media_id, selection_label
from panel import Panel
from preview import preview
from shared import Notice

HOME = ("主選單", "home")
PICK_GROUP = ("選擇群組", "browse")
KINDS = {"all": "全部", "video": "影片", "image": "圖片"}
CACHE_SECONDS = 60
CACHE_PAGES = 12
PROMPTS = {
    "group": "請輸入群組或頻道名稱的一部分。",
    "keyword": "請輸入要搜尋的貼文說明或檔名，可和日期一起篩選。",
    "date": ("請輸入台灣日期，例如 2026-04-15。\n搜尋一段期間，請用空格分隔起訖日，"
             "例如 2026-04-01 2026-04-15。"),
}


def nav(page, more, prefix):
    row = []
    if page:
        row.append(("上一頁", prefix + "-"))
    if more:
        row.append(("下一頁", prefix + "+"))
    return row


class Menu:
    def __init__(self, client, bot, owner, jobs: Jobs):
        self.client, self.jobs = client, jobs
        self.last_read = None
        self.panel = Panel(bot, owner)
        self.lock = asyncio.Lock()
        self.peers = {}
        self.gid = None
        self.selected = {}
        self.prompt = None
        self.intent = "browse"
        self.group_query = ""
        self.group_page = 0
        self.period = None
        self.keyword = ""
        self.offsets = [0]
        self.items = []
        self.kind = "all"
        self.more = 0
        self.review_page = 0
        self.cache = OrderedDict()

    def review_button(self):
        if self.selected:
            kind, _ = selection_label(ref for ref, _ in self.selected.values())
            return [(f"檢視已選{kind}（{len(self.selected)}）", "review")]
        return []

    async def home(self, note="", fresh=False):
        self.prompt = None
        title = ("TG 收藏助手\n選擇群組後可找圖片和影片，也可以直接轉傳或貼訊息連結，每行一個。"
                 "\n相簿連結會收藏整組圖片和影片。\n只儲存有權保存的內容，不處理付費及閱後即焚媒體。")
        if note:
            title = f"{note}\n\n{title}"
        rows = [[("瀏覽群組", "browse")],
                [("最近圖片", "photos"), ("最近影片", "recent")],
                [("日期搜尋", "date"), ("關鍵字搜尋", "keyword")],
                self.review_button(), [("我的任務", "jobs")]]
        await self.panel.show(title, rows, fresh=fresh)

    async def choose(self, intent):
        self.peers = await groups(self.client)
        for key in list(self.cache):
            if key[0] not in self.peers:
                del self.cache[key]
        self.intent, self.group_query = intent, ""
        await self.list_groups(0)

    async def list_groups(self, page):
        self.prompt, self.group_page = None, page
        matches = [gid for gid, peer in self.peers.items()
                   if fold(self.group_query) in fold(peer.title)]
        start = page * GROUP_PAGE
        text = f"選擇群組或頻道 ｜ 共 {len(matches)} 個"
        if self.group_query:
            text += f"\n名稱含「{clean(self.group_query, 40)}」"
        if not matches:
            text += "\n找不到符合的群組或頻道。"
        else:
            text += f"\n第 {page + 1} / {(len(matches) + GROUP_PAGE - 1) // GROUP_PAGE} 頁"
        rows = []
        for gid in matches[start:start + GROUP_PAGE]:
            peer = self.peers[gid]
            kind = "頻道" if getattr(peer, "broadcast", False) else "群組"
            rows.append([(f"{kind} ｜ {clean(peer.title, 32)}", f"g{gid}")])
        rows += [nav(page, start + GROUP_PAGE < len(matches), "groups"),
                 [("搜尋群組名稱", "ask_group"), ("全部群組", "groups")],
                 self.review_button(), [HOME]]
        await self.panel.show(text, rows)

    async def ask(self, kind):
        self.prompt = kind
        rows = []
        if kind == "date":
            rows.append([("今天", "today"), ("昨天", "yesterday"), ("近七天", "week")])
        if kind == "group":
            rows.append([("回群組清單", "groups"), HOME])
        else:
            rows.append([("回媒體清單", "videos"), HOME])
        context = "" if kind == "group" else clean(self.peers[self.gid].title, 40) + "\n"
        await self.panel.show(context + PROMPTS[kind], rows)

    def media_buttons(self):
        picks = []
        for number, item in enumerate(self.items, 1):
            key = (self.gid, item.id)
            label = f"已選 {number}" if key in self.selected else str(number)
            picks.append((label, f"pick{number}"))
        paging = nav(len(self.offsets) - 1, self.more, "video")
        if not self.items and self.more:
            paging[-1] = ("繼續搜尋較早的媒體", "video+")
        rows = [picks, paging, self.review_button()]
        if self.items:
            all_picked = all((self.gid, m.id) in self.selected for m in self.items)
            rows.append([("取消本頁全選" if all_picked else "本頁全選", "all")])
        rows.append([(label, "kind_" + kind) for kind, label in KINDS.items()])
        rows.append([("日期搜尋", "ask_date"), ("關鍵字搜尋", "ask_keyword")])
        clear = []
        if self.period:
            clear.append(("清除日期", "no_date"))
        if self.keyword:
            clear.append(("清除關鍵字", "no_keyword"))
        return rows + [clear, [PICK_GROUP, ("重新整理", "reload"), HOME]]

    async def results(self, peer, before, refresh):
        now = time.monotonic()
        for key, entry in list(self.cache.items()):
            if entry[0] <= now or (refresh and key[0] == self.gid):
                del self.cache[key]
        key = (self.gid, before, self.period, fold(self.keyword), self.kind)
        if key in self.cache:
            self.cache.move_to_end(key)
            return self.cache[key][1:]
        items, more = await media_page(self.client, peer, before, self.period, self.keyword, self.kind)
        image = await preview(self.client, items)
        self.cache[key] = (now + CACHE_SECONDS, items, more, image)
        if len(self.cache) > CACHE_PAGES:
            self.cache.popitem(last=False)
        return items, more, image

    async def page(self, offsets=None, refresh=False):
        # 篩選條件已切換。若讀取新頁失敗，舊按鈕不能再套用上一頁的位置。
        self.panel.actions.clear()
        self.prompt = None
        offsets = offsets or [0]
        peer = self.peers[self.gid]
        items, more, image = await self.results(peer, offsets[-1], refresh)
        lines = [f"{clean(peer.title, 42)} ｜ {KINDS[self.kind]} ｜ 第 {len(offsets)} 頁",
                 f"{day_label(self.period)} ｜ 台灣時間"]
        if self.keyword:
            lines.append(f"關鍵字「{clean(self.keyword, 40)}」")
        if items:
            lines += [describe(m, i) for i, m in enumerate(items, 1)]
            lines.append("點編號勾選或取消，切換類型或翻頁會保留已選項目。")
        else:
            label = "影片或圖片" if self.kind == "all" else KINDS[self.kind]
            lines.append(f"這一段沒有符合的{label}，還能往前找。" if more else f"找不到符合的{label}。")
        self.offsets, self.items, self.more = offsets, items, more
        await self.panel.show("\n\n".join(lines), self.media_buttons(), image)

    async def select(self, action):
        batch = self.items if action == "all" else [self.items[int(action[4:]) - 1]]
        remove = all((self.gid, m.id) in self.selected for m in batch)
        for item in batch:
            key = self.gid, item.id
            if remove:
                self.selected.pop(key)
            else:
                kind = "圖片" if is_image(item) else "影片"
                name = clean(item.message or item.file.name, 34)
                group = clean(self.peers[self.gid].title, 24)
                stamp = item.date.astimezone(TAIPEI).strftime("%m/%d %H:%M")
                self.selected[key] = media_id(item), f"{group} ｜ {stamp}\n{kind} {name}".rstrip()
        await self.panel.show("", self.media_buttons(), keys_only=True)

    async def review(self, page=0):
        if not self.selected:
            await self.home("已清空選取。")
            return
        count = len(self.selected)
        self.review_page = min(page, (count - 1) // PAGE)
        start = self.review_page * PAGE
        _, unit = selection_label(ref for ref, _ in self.selected.values())
        lines = [f"已選 {count} {unit} ｜ 第 {self.review_page + 1} 頁",
                 "確認後會儲存所有已勾選的項目，包含其他頁和群組。"]
        remove = []
        for i, (_, label) in enumerate(list(self.selected.values())[start:start + PAGE], start + 1):
            lines.append(f"{i}. {label}")
            remove.append((f"移除 {i}", f"remove{i}"))
        rows = [remove, nav(self.review_page, start + PAGE < count, "review"),
                [(f"存入我的收藏（{count} {unit}）", "submit")],
                [("清空已選", "clear"), ("繼續挑選", "resume")], [HOME]]
        await self.panel.show("\n\n".join(lines), rows)

    async def submit(self):
        if not self.selected:
            raise Notice("尚未勾選圖片或影片。")
        refs = [[gid, mid, doc] for (gid, mid), (doc, _) in self.selected.items()]
        self.jobs.selection(refs)
        self.selected.clear()
        self.panel.actions.clear()
        label, unit = selection_label(ref[2] for ref in refs)
        await self.home(f"已排入 {len(refs)} {unit}{label}，可到「我的任務」查看進度。")

    async def dispatch(self, action):
        self.prompt = None
        if action == "home":
            return await self.home()
        if action == "jobs" or action.startswith(("tasks:", "stop:", "retry:")):
            op, _, arg = action.partition(":")
            if op == "stop":
                self.jobs.cancel(arg)
            if op == "retry":
                self.jobs.retry(arg)
            text, rows = self.jobs.view(int(arg) if op == "tasks" else 0)
            return await self.panel.show(text, rows + [[HOME]])
        if action == "reload":
            return await self.page(refresh=True)
        if action.startswith("kind_"):
            self.kind = action[5:]
            return await self.page()
        if action in ("browse", "recent", "photos", "date", "keyword"):
            self.kind = {"recent": "video", "photos": "image"}.get(action, "all")
            if action in ("recent", "photos") and self.gid in self.peers:
                self.period, self.keyword = None, ""
                return await self.page(refresh=True)
            return await self.choose(action)
        if action.startswith("groups"):
            if action == "groups":
                self.group_query = ""
                return await self.list_groups(0)
            return await self.list_groups(self.group_page + (1 if action.endswith("+") else -1))
        if action.startswith("g"):
            self.gid = int(action[1:])
            self.period, self.keyword, self.offsets = None, "", [0]
            if self.intent in ("keyword", "date"):
                return await self.ask(self.intent)
            return await self.page()
        if action.startswith("ask_"):
            return await self.ask(action[4:])
        if action.startswith("pick") or action == "all":
            return await self.select(action)
        if action.startswith("review"):
            delta = {"review": -self.review_page, "review+": 1, "review-": -1}[action]
            return await self.review(self.review_page + delta)
        if action.startswith("remove"):
            self.selected.pop(list(self.selected)[int(action[6:]) - 1])
            return await self.review(self.review_page)
        if action == "clear":
            self.selected.clear()
            return await self.home("已清空選取。")
        if action == "submit":
            return await self.submit()
        if action == "resume" and self.gid not in self.peers:
            return await self.choose("browse")
        if action in ("videos", "resume"):
            return await self.page(self.offsets)
        if action == "video+":
            return await self.page(self.offsets + [self.more])
        if action == "video-":
            return await self.page(self.offsets[:-1])
        if action in ("today", "yesterday", "week"):
            today = datetime.now(TAIPEI).date()
            end = today - timedelta(days=action == "yesterday")
            self.period = (end - timedelta(days=6 if action == "week" else 0), end)
        if action == "no_keyword":
            self.keyword = ""
        if action == "no_date":
            self.period = None
        await self.page()

    async def input(self, text):
        if text in ("/menu", "/help", "/start", "/cancel", "/browse"):
            if text == "/cancel":
                self.selected.clear()
            if text == "/browse":
                return await self.dispatch("browse")
            return await self.home("已取消未送出的選取。" if text == "/cancel" else "", fresh=True)
        if len(text) > 100 or not text:
            raise Notice("請輸入 1 至 100 字。")
        if self.prompt == "group":
            self.group_query = text
            return await self.list_groups(0)
        if self.prompt == "date":
            self.period = dates(text)
        else:
            self.keyword = text
        await self.page()

    async def safe(self, operation):
        try:
            await operation
            return
        except Notice as exc:
            reason = str(exc)
        except errors.FloodWaitError as exc:
            reason = f"Telegram 要求等待 {exc.seconds} 秒，請稍後再試。"
        except (errors.ChannelInvalidError, errors.ChannelPrivateError):
            reason = "無法讀取該群組，請重新整理群組清單。"
        except Exception as exc:
            reason = f"操作未完成（{type(exc).__name__}），請傳送 /menu 重新開啟。"
        if not self.panel.actions and "/menu" not in reason:
            reason += " 請傳送 /menu 重新開啟。"
        await self.panel.bot.notify(self.panel.owner, reason)

    async def receive(self, message):
        if isinstance(message.media, (types.MessageMediaDocument, types.MessageMediaPhoto)):
            return False
        text = (message.message or "").strip()
        command = text.split(" ", 1)[0].lower()
        async with self.lock:
            if command in ("/menu", "/start", "/help", "/browse", "/cancel"):
                await self.safe(self.input(command))
                return True
            if not self.prompt or not text or text.startswith("/"):
                return False
            if message.media and not isinstance(message.media, (types.MessageMediaEmpty, types.MessageMediaWebPage)):
                return False
            try:
                parse_link(text.split()[0])
                return False
            except Notice:
                pass
            await self.safe(self.input(text))
            return True

    async def callback(self, query):
        async with self.lock:
            action = self.panel.action(query)
            if action:
                await self.safe(self.dispatch(action))

    async def listen(self):
        await self.panel.poll(self.callback)

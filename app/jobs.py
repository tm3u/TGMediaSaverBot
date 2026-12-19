"""單一傳輸佇列。每完成一項就記錄進度，只有失敗的項目會進入手動重試清單。"""
import asyncio
import errno
import json
import secrets
import time
from datetime import datetime

from telethon import errors

from catalog import TAIPEI
from history import History
from media import is_image, save_image, save_video, selection_label
from shared import Notice, Transient, save_json
from sources import Sources, checked_requests

BACKOFF = (2, 4, 8)
PAGE_SIZE = 6
FAILED_LIMIT = 20


class Stopped(Exception):
    """使用者取消。容器關機的 CancelledError 必須向外傳遞以便續傳。"""


def temporary(exc):
    if isinstance(exc, (Transient, ConnectionError, TimeoutError, errors.ServerError,
                        errors.TimedOutError, errors.FileReferenceExpiredError)):
        return True
    return isinstance(exc, OSError) and exc.errno in {
        None, errno.ENETDOWN, errno.ENETUNREACH, errno.EHOSTUNREACH, errno.ETIMEDOUT}


def new_job(**fields):
    return dict(key="pick-" + secrets.token_hex(12), created=datetime.now(TAIPEI).strftime("%m/%d %H:%M"),
                done=0, saved=0, labels=[], errors=[], failed=[], **fields)


def normalize(job):
    # 私訊任務可能只有 message，從選單送出的任務則已經有 items 和 done。
    if "key" not in job:
        job = new_job(**job)
    job.setdefault("failed", [])
    return job


def unit(job):
    if any(isinstance(ref, int) for ref in job["items"]):
        return "項"
    return selection_label(ref[2] for ref in job["items"])[1]


def progress(job):
    total = len(job.get("items", []))
    if not total:
        return "解析指令中"
    if any(isinstance(r, int) and i not in job["failed"] for i, r in enumerate(job["items"])):
        return "正在統計相簿與連結的項目"
    done = job["done"]
    return f"{done} / {total} {unit(job)}（{100 * done // total}%）"


def report(job):
    lines = []
    total = len(job.get("items", []))
    count = job["saved"]
    photos = job.get("photos", 0)
    if job.get("cancel"):
        lines.append(f"任務已取消，已處理 {job['done']} / {total} 項。已收藏的內容會保留。")
    if count:
        lines.append(f"已存入「我的收藏」{count} / {total} {unit(job)}。")
        counts = []
        if photos:
            counts.append(f"{photos} 張圖片")
        if count > photos:
            counts.append(f"{count - photos} 部影片")
        if "message" in job:
            lines.append("、".join(counts))
        elif unit(job) == "項":
            lines.append(f"圖片 {photos} 張，影片 {count - photos} 部。")
        if job["labels"]:
            lines.append("、".join(job["labels"]))
    if job.get("skipped"):
        lines.append(f"「我的收藏」已有相同媒體，略過 {job['skipped']} 項。")
    lines.extend(job["errors"])
    if job["failed"]:
        lines.append(f"有 {len(job['failed'])} 項未完成。可到「我的任務」只重試失敗項目。")
    return "\n".join(lines) or "沒有需要收藏的項目。"


class Jobs:
    def __init__(self, path=None):
        self.path = path
        data = json.loads(path.read_text(encoding="utf-8")) if path and path.exists() else {}
        if isinstance(data, list):
            data = {"pending": data}
        self.pending = [normalize(j) for j in data.get("pending", [])]
        self.failed = data.get("failed", [])
        self.cooldown = data.get("cooldown", 0)
        self.wake = asyncio.Event()
        self.abort = asyncio.Event()
        self.messages = {}
        self.current = None
        self.peer = None

    def persist(self):
        if self.path:
            save_json(self.path, {"pending": self.pending, "failed": self.failed,
                                  "cooldown": self.cooldown})

    def add(self, job):
        self.pending.append(job)
        try:
            self.persist()
        except Exception:
            self.pending.pop()
            raise
        self.wake.set()

    def command(self, message):
        if not any(j.get("message") == message.id for j in self.pending):
            job = new_job(message=message.id)
            try:
                checked_requests(message, job)
            except Notice:
                # 不支援的指令仍由佇列依序回覆，避免中斷後續私訊。
                pass
            self.add(job)
        self.messages[message.id] = message

    def selection(self, items):
        self.add(new_job(items=items))

    def cancel(self, key):
        job = next((j for j in self.pending if j["key"] == key), None)
        if job is None:
            raise Notice("任務已結束，請更新進度。")
        if job is self.current:
            job["cancel"] = True
            self.abort.set()
        else:
            self.pending.remove(job)
            self.messages.pop(job.get("message"), None)
        self.persist()

    def retry(self, key):
        job = next((j for j in self.failed if j["key"] == key), None)
        if job is None:
            raise Notice("這批項目已經重新排入或已過期。")
        self.failed.remove(job)
        try:
            self.add(job)
        except Exception:
            self.failed.insert(0, job)
            raise

    def view(self, page=0):
        entries = self.pending + self.failed
        page = max(0, min(page, (len(entries) - 1) // PAGE_SIZE))
        start = page * PAGE_SIZE
        rows = []
        lines = [f"進行或等待中 {len(self.pending)} 筆，待重試 {len(self.failed)} 筆。"]
        if not entries:
            lines = ["目前沒有等待或進行中的任務。"]
        for i, job in enumerate(entries[start:start + PAGE_SIZE], start + 1):
            key = job["key"]
            stamp = job.get("created", "舊版任務")
            if i > len(self.pending):
                lines.append(f"{i}. {stamp} ｜ 待重試 {len(job.get('items', [None]))} 項")
                rows.append([(f"重試失敗項目 {i}", "retry:" + key)])
                continue
            state = "處理中" if i == 1 else "等待中"
            delay = int(max(job.get("until", 0), self.cooldown) - time.time())
            if delay > 0 and i == 1:
                state = f"等待 {delay} 秒"
            if job.get("cancel"):
                state = "完成本項後取消"
            else:
                rows.append([(f"取消任務 {i}", "stop:" + key)])
            lines.append(f"{i}. {stamp} ｜ {state} ｜ {progress(job)}")
        paging = []
        if page:
            paging.append(("上一頁", f"tasks:{page-1}"))
        if start + PAGE_SIZE < len(entries):
            paging.append(("下一頁", f"tasks:{page+1}"))
        rows += [paging, [("更新進度", f"tasks:{page}")]]
        return "\n".join(lines), rows

    async def wait(self, job):
        delay = max(job.get("until", 0), self.cooldown) - time.time()
        if delay > 0 and not job.get("cancel"):
            try:
                await asyncio.wait_for(self.abort.wait(), timeout=delay)
            except TimeoutError:
                pass
        if job.get("cancel"):
            raise Stopped()

    async def attempt(self, job, operation, bot, owner):
        while True:
            await self.wait(job)
            try:
                return await operation()
            except errors.FloodWaitError as exc:
                delay = exc.seconds + 1
                self.cooldown = time.time() + delay
                reason = f"Telegram 要求等待 {delay} 秒"
            except Exception as exc:
                index = job.get("attempts", 0)
                if not temporary(exc) or index >= len(BACKOFF):
                    raise
                delay = BACKOFF[index]
                job.update(attempts=index + 1, until=time.time() + delay)
                reason = f"連線或傳輸暫時失敗，{delay} 秒後重試（{index+1}/{len(BACKOFF)}）"
            self.persist()
            await bot.notify(owner, f"{reason}，會從未完成的項目繼續。\n{progress(job)}", job.get("status"))

    async def run(self, client, peer, bot, owner, tdl, problem):
        self.peer = peer
        while True:
            while not self.pending:
                self.wake.clear()
                await self.wake.wait()
            job = self.current = self.pending[0]
            self.abort.clear()
            await self.batch(job, client, bot, owner, tdl, problem)
            self.pending.pop(0)
            self.messages.pop(job.get("message"), None)
            self.current = None
            if job["failed"]:
                retry = new_job()
                retry["key"] = job["key"]
                for field in ("message", "source_hash", "source_media", "created"):
                    if field in job:
                        retry[field] = job[field]
                if "items" in job:
                    retry["items"] = [job["items"][i] for i in sorted(job["failed"])]
                self.failed.insert(0, retry)
                del self.failed[FAILED_LIMIT:]
            self.persist()

    async def batch(self, job, client, bot, owner, tdl, problem):
        incoming = self.messages.get(job.get("message"))
        source = Sources(client, self.peer, owner, job, incoming)
        history = History(self.path.with_name(f"saved-{owner}.sqlite3")) if self.path else None
        if not job.get("status"):
            job["status"] = await bot.notify(owner, "正在收藏，完成後會更新這則訊息。")
            self.persist()
        try:
            if "items" not in job:
                tasks = await self.attempt(job, source.command, bot, owner)
                job["items"] = list(range(len(tasks)))
                self.checkpoint(job)
            await self.plan(job, source, bot, owner, problem)
            await self.transfer(job, source, history, bot, owner, tdl, problem)
        except Stopped:
            pass
        except Exception as exc:
            if "items" in job:
                raise
            job["errors"] = [problem(exc)]
            if not isinstance(exc, Notice) or isinstance(exc, Transient):
                job["failed"] = [0]
        await bot.notify(owner, report(job), job.get("status"))

    def checkpoint(self, job):
        job.pop("until", None)
        job.pop("attempts", None)
        self.persist()

    @staticmethod
    def fail(job, index, reason):
        job["failed"].append(index)
        if len(job["errors"]) < 10:
            job["errors"].append(f"第 {index+1} 項｜{reason}")

    async def plan(self, job, source, bot, owner, problem):
        # 先展開所有相簿再顯示百分比，避免後面的連結改變分母。
        items = job["items"]
        known = {tuple(r[:2]) for r in items if isinstance(r, list)}
        i = job["done"]
        while i < len(items):
            slot = items[i]
            if not isinstance(slot, int) or i in job["failed"]:
                i += 1
                continue
            try:
                expanded = await self.attempt(job, lambda: source.expand(slot), bot, owner)
            except Stopped:
                raise
            except Exception as exc:
                self.fail(job, i, problem(exc))
                i += 1
            else:
                fresh = [r for r in expanded if tuple(r[:2]) not in known]
                known.update(tuple(r[:2]) for r in fresh)
                items[i:i+1] = fresh
                i += len(fresh)
            self.checkpoint(job)

    async def transfer(self, job, source, history, bot, owner, tdl, problem):
        items = job["items"]
        for i in range(job["done"], len(items)):
            ref = items[i]
            if isinstance(ref, list):
                try:
                    receipt = await self.attempt(
                        job, lambda: self.save_one(job, ref, source, history, tdl), bot, owner)
                except Stopped:
                    raise
                except Exception as exc:
                    self.fail(job, i, problem(exc))
                else:
                    self.complete(job, ref, receipt, history)
            job["done"] = i + 1
            self.checkpoint(job)

    @staticmethod
    def complete(job, ref, receipt, history):
        if receipt is None:
            job["skipped"] = job.get("skipped", 0) + 1
            return
        if history:
            history.record(ref[2], receipt)
        job["saved"] += 1
        if isinstance(ref[2], str):
            job["photos"] = job.get("photos", 0) + 1
        if receipt.label not in job["labels"]:
            job["labels"].append(receipt.label)

    async def save_one(self, job, ref, source, history, tdl):
        item = await source.fetch(ref)
        if history and await history.exists(source.client, ref[2]):
            return None
        if job.get("cancel"):
            raise Stopped()
        save = save_image if is_image(item) else save_video
        return await save(source.client, item, job.get("message", job["key"]), tdl if ref[0] < 0 else None)

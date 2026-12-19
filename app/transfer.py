"""tdl 的登入與傳輸。一次處理一項，目的地限登入者的「我的收藏」。"""
import asyncio
import hashlib
import json
import os
import re
import secrets
import shutil
import tempfile
from pathlib import Path

from telethon import errors, functions, types, utils

from shared import DATA, PROTECTED, WORK, Notice, Receipt, Transient, save_json

READY = DATA / "tdl-ready.json"
AUTH_FAILED = "tdl 授權無效。請在容器終端機執行 python /app/login.py，選擇重新登入 tdl。"
MISMATCH = "tdl 和收藏助手登入的 Telegram 帳號不一致，已停止。請用同一帳號重新設定 tdl。"
UNCONFIRMED = "未在「我的收藏」確認收到原影片。請先檢查收藏，再決定是否重送。"
TRANSFER_FAILED = "tdl 傳輸失敗，請檢查網路、來源權限及登入狀態。"


class PeerMissing(Notice):
    """tdl 在開始傳輸前無法辨識群組。"""


def source_url(item):
    if not isinstance(item.peer_id, types.PeerChannel) or item.id <= 0:
        raise Notice("無法辨識來源群組及訊息編號。")
    # 用已解析的群組與訊息重新組網址，不把私訊原文傳給外部程式。
    username = getattr(item.chat, "username", None)
    if username and re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_]{2,31}", username):
        return f"https://t.me/{username}/{item.id}"
    return f"https://t.me/c/{item.peer_id.channel_id}/{item.id}"


def source_arg(item, folder):
    if not isinstance(item.peer_id, types.PeerChat):
        return "--url", source_url(item)
    # 一般群組沒有 t.me/c 連結。依 tdl 匯出格式只列出本次指定的一則訊息。
    if item.peer_id.chat_id <= 0 or item.id <= 0:
        raise Notice("無法辨識來源群組及訊息編號。")
    path = Path(folder) / "source.json"
    entry = {"type": "message", "id": item.id}
    if isinstance(item.media, types.MessageMediaPhoto):
        entry["photo"] = "photo.jpg"
    else:
        entry["file"] = "source.bin"
    save_json(path, {"id": item.peer_id.chat_id, "messages": [entry]})
    return "--file", str(path)


def failure(output):
    if any(x in output for x in (b"AUTH_KEY", b"SESSION_REVOKED", b"NOT AUTHORIZED",
                                 b"PLEASE LOGIN", b"SESSION_EXPIRED")):
        return AUTH_FAILED
    if b"CHANNEL_PRIVATE" in output or b"CHANNEL_INVALID" in output or b"INPUT PEER" in output:
        return "tdl 無法讀取群組。請確認該帳號仍能開啟原訊息。"
    if b"CHAT_FORWARDS_RESTRICTED" in output:
        return PROTECTED
    if b"MESSAGE_ID_INVALID" in output or b"MESSAGE MAY BE DELETED" in output:
        return "找不到來源媒體，訊息可能已刪除。"
    if b"FLOOD_WAIT" in output:
        return "Telegram 已限制操作頻率，請稍後再試。"
    if b"NO SPACE LEFT" in output:
        return "容器暫存空間不足，請先釋出 NAS 空間。"
    if b"FILE_PARTS_INVALID" in output:
        return "檔案可能超過此帳號的上傳上限。"
    return TRANSFER_FAILED


def same_video(source, saved):
    """只篩選可能的副本。編號不同時，仍要核對完整檔案。"""
    if not isinstance(getattr(saved, "media", None), types.MessageMediaDocument):
        return False
    doc = saved.media.document
    original = source.media.document
    if not isinstance(doc, types.Document) or doc.size != original.size:
        return False
    if doc.id == original.id:
        return True
    # 重新上傳後 Telegram 會分配新的文件編號。
    def dimensions(document):
        return next(((a.w, a.h, round(a.duration, 2)) for a in document.attributes
                     if isinstance(a, types.DocumentAttributeVideo)), None)

    expected = dimensions(original)
    return bool(expected and dimensions(doc) == expected)


async def file_hashes(client, document):
    """只向 Telegram 索取連續區段的校驗值，避免重新下載兩份影片。"""
    _, location = utils.get_input_location(document)
    offset = 0
    while offset < document.size:
        parts = await client(functions.upload.GetFileHashesRequest(location, offset))
        if not parts:
            raise Notice(UNCONFIRMED)
        for part in parts:
            if part.offset != offset or not 0 < part.limit <= document.size - offset or len(part.hash) != 32:
                raise Notice(UNCONFIRMED)
            yield part.offset, part.limit, part.hash
            offset += part.limit


async def confirmed_copy(client, source, recent, anchor, *, reuploaded=True):
    candidates = [m for m in recent if m.id > anchor and same_video(source, m)]
    for msg in candidates:
        if msg.document.id == source.document.id:
            return msg
    if not reuploaded or not candidates or not source.document.size:
        return None
    for msg in candidates:
        saved = file_hashes(client, msg.document)
        async for part in file_hashes(client, source.document):
            if part != await anext(saved, None):
                break
        else:
            return msg
    return None


class Tdl:
    def __init__(self, namespace):
        if not re.fullmatch(r"saver-[0-9a-f]{16}", namespace):
            raise Notice(AUTH_FAILED)
        self.namespace = namespace

    async def run(self, folder, *args, interactive=False, timeout=86400):
        # 僅資料庫持久化。tdl 日誌、原檔及上傳前的暫存檔都留在同一個工作目錄。
        env = dict(os.environ, HOME=str(folder), USERPROFILE=str(folder),
                   TMPDIR=str(folder), TMP=str(folder), TEMP=str(folder))
        cmd = ("tdl", "--storage", f"type=bolt,path={DATA / 'tdl'}",
               "--ns", self.namespace, "--disable-progress-ps", *args)
        with tempfile.TemporaryFile(dir=folder) as report:
            proc = await asyncio.create_subprocess_exec(
                *cmd, cwd=folder, env=env, stdin=None if interactive else asyncio.subprocess.DEVNULL,
                stdout=None if interactive else report,
                stderr=None if interactive else report)
            try:
                await asyncio.wait_for(proc.wait(), timeout)
            except asyncio.TimeoutError:
                raise Transient("tdl 逾時，請檢查網路與登入狀態。") from None
            finally:
                if proc.returncode is None:
                    proc.kill()
                    await proc.wait()
            if proc.returncode:
                report.seek(max(0, report.seek(0, os.SEEK_END) - 16384))
                output = report.read(16384).upper()
                wait = re.search(rb"FLOOD_WAIT[_ (]+(\d{1,7})\b", output)
                if wait:
                    raise errors.FloodWaitError(None, capture=int(wait[1]))
                if b"FAILED TO GET RESULT FROM" in output:
                    raise PeerMissing(failure(output))
                if any(sig in output for sig in (b"TIMEOUT", b"DEADLINE EXCEEDED", b"UNEXPECTED EOF",
                                                 b"CONNECTION RESET", b"NETWORK IS UNREACHABLE",
                                                 b"BROKEN PIPE", b"CONNECTION REFUSED", b"TEMPORARY FAILURE")):
                    raise Transient("tdl 連線中斷。")
                reason = failure(output)
                if reason == TRANSFER_FAILED and args[0] in ("download", "forward"):
                    raise Transient(reason)
                raise Notice(reason)

    async def verify(self, owner):
        # 匯出零則訊息，只讀取「我的收藏」所屬的帳號編號。
        with tempfile.TemporaryDirectory(dir=WORK, prefix="task-") as folder:
            output = Path(folder) / "owner.json"
            await self.run(folder, "chat", "export", "-T", "last", "-i", "0",
                           "-o", str(output), timeout=120)
            if not output.is_file():
                raise Notice(AUTH_FAILED)
            if json.loads(output.read_text(encoding="utf-8")).get("id") != owner:
                raise Notice(MISMATCH)

    @classmethod
    async def open(cls, owner):
        cfg = json.loads(READY.read_text(encoding="utf-8"))
        if cfg.get("owner") != owner:
            raise Notice(MISMATCH)
        tdl = cls(cfg["namespace"])
        await tdl.verify(owner)
        return tdl

    @classmethod
    async def login(cls, owner):
        print("請用剛才的 Telegram 帳號登入 tdl。若開啟兩步驟驗證，請照提示輸入密碼。")
        choice = input("按 Enter 顯示 tdl 的 QR Code，或輸入 2 使用手機驗證碼：").strip()
        session = cls("saver-" + secrets.token_hex(8))
        try:
            with tempfile.TemporaryDirectory(dir=WORK, prefix="task-") as folder:
                await session.run(folder, "login", "-T", "code" if choice == "2" else "qr",
                                  interactive=True, timeout=600)
            await session.verify(owner)
            save_json(READY, {"owner": owner, "namespace": session.namespace})
        except (Exception, asyncio.CancelledError):
            (DATA / "tdl" / session.namespace).unlink(missing_ok=True)
            raise

    async def _transfer(self, folder, *args):
        try:
            await self.run(folder, *args)
        except PeerMissing:
            # 新加入的私人群組可能尚未登錄在 tdl。只在解析階段失敗時更新清單一次。
            await self.run(folder, "chat", "ls", "--filter", "false", timeout=300)
            await self.run(folder, *args)

    async def download(self, item, target):
        await self._transfer(target.parent, "download", *source_arg(item, target.parent), "--restart",
                             "--dir", str(target.parent), "--template", target.name)

    async def copy_video(self, client, item, request_id):
        path = DATA / "transfer-progress.json"
        state = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        command = f"{self.namespace}/{request_id}"
        if state.get("command") != command:
            state = {"command": command, "done": []}
        origin = (f"chat/{item.peer_id.chat_id}/{item.id}" if isinstance(item.peer_id, types.PeerChat)
                  else source_url(item))
        key = hashlib.sha256(f"{origin}/{item.document.id}".encode()).hexdigest()

        def delivered(message):
            state["done"].append(key)
            state.setdefault("receipts", {})[key] = [message.id, message.document.id]
            save_json(path, state)
            return Receipt("原畫質", message.id, message.document.id)

        if key in state["done"]:
            return Receipt("原畫質", *state.get("receipts", {}).get(key, [None, None]))
        if state.get("pending") == key:
            anchor = state["anchor"]
            recent = await client.get_messages("me", min_id=anchor, limit=100)
            match = await confirmed_copy(client, item, recent, anchor)
            if match:
                return delivered(match)
        previous = await client.get_messages("me", limit=1)
        anchor = previous[0].id if previous else 0
        state.update(pending=key, anchor=anchor)
        save_json(path, state)
        problem = None
        with tempfile.TemporaryDirectory(dir=WORK, prefix="task-") as folder:
            protected = item.noforwards or getattr(item.chat, "noforwards", False)
            if protected and shutil.disk_usage(folder).free < item.document.size + 64 * 1024**2:
                raise Notice("容器暫存空間不足，請先釋出 NAS 空間。")
            # 目的地固定為「我的收藏」。相簿已由助手逐項篩選，移除來源說明。
            try:
                _, source = source_arg(item, folder)
                await self._transfer(folder, "forward", "--from", source,
                                     "--single", "--mode", "clone", "--edit", '""')
            except Notice as exc:
                # 伺服器可能已收件，只有最後的傳輸確認遺失。先查收藏，再回報錯誤。
                problem = exc
        for delay in (0, 1, 3):
            if delay:
                await asyncio.sleep(delay)
            recent = await client.get_messages("me", min_id=anchor, limit=20)
            match = await confirmed_copy(client, item, recent, anchor,
                                         reuploaded=problem is None or isinstance(problem, Transient))
            if match:
                return delivered(match)
        raise problem or Notice(UNCONFIRMED)

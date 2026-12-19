import asyncio
import json
import logging
import os
import re
import secrets
from dataclasses import dataclass
from http.client import HTTPSConnection
from pathlib import Path

from telethon import TelegramClient
from telethon.sessions import StringSession

DATA = Path("/data")
ACCOUNT = DATA / "account.json"
WORK = Path("/work")
PROTECTED = "Telegram 拒絕這次傳送。請確認媒體可供儲存，或向發文者索取原檔。"


class Notice(Exception):
    """可直接顯示給使用者的提示。"""


class Transient(Notice):
    """可安全重試的暫時性傳輸錯誤。"""


@dataclass(frozen=True)
class Receipt:
    label: str
    message_id: int | None
    media_key: int | str | None


def private_runtime():
    os.umask(0o077)
    # 套件的錯誤訊息可能包含個人資料，只記錄程式自訂的狀態。
    logging.disable(logging.CRITICAL)


def save_json(path, data):
    staging = path.with_suffix(".new")
    with staging.open("w", encoding="utf-8") as out:
        json.dump(data, out)
        out.flush()
        os.fsync(out.fileno())
    staging.replace(path)


def client_for(settings):
    return TelegramClient(
        StringSession(settings.get("session")),
        settings["api_id"], settings["api_hash"],
        device_model="TG Saver NAS", system_version="Linux",
        app_version="1.0.0", flood_sleep_threshold=30,
        connection_retries=3, request_retries=3,
    )


def multipart(fields, photo):
    """只上傳記憶體內的 JPEG 預覽，不把帳號資料交給圖床。"""
    boundary = "tg" + secrets.token_hex(16)
    parts = []
    for name, value in fields.items():
        text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        parts.append((f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"'
                      f'\r\n\r\n{text}\r\n').encode())
    parts.extend([
        (f'--{boundary}\r\nContent-Disposition: form-data; name="preview"; '
         'filename="preview.jpg"\r\nContent-Type: image/jpeg\r\n\r\n').encode(),
        photo, f"\r\n--{boundary}--\r\n".encode(),
    ])
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


class Bot:
    def __init__(self, token):
        if not re.fullmatch(r"[1-9][0-9]{4,15}:[A-Za-z0-9_-]{25,100}", token):
            raise Notice("Bot Token 格式錯誤，請從自己的 @BotFather 複製完整內容。")
        self.token = token

    def _post(self, method, data):
        conn = HTTPSConnection("api.telegram.org", timeout=40 if method == "getUpdates" else 20)
        try:
            photo = data.pop("_image", None)
            if photo:
                body, mime = multipart(data, photo)
            else:
                body, mime = json.dumps(data).encode(), "application/json"
            conn.request("POST", "/bot" + self.token + "/" + method, body, {"Content-Type": mime})
            response = conn.getresponse()
            if response.status in (401, 404):
                raise Notice("Bot Token 無效，請確認 @BotFather 提供的權杖。")
            info = json.loads(response.read())
            if not info.get("ok"):
                if response.status == 409:
                    raise Notice("按鈕收訊衝突。請確認此機器人未與其他程式或 Webhook 共用。")
                if "message is not modified" in str(info.get("description", "")):
                    return True
                if response.status == 429:
                    raise SlowDown(int(info.get("parameters", {}).get("retry_after", 5)))
                raise Notice("機器人連線失敗，請確認已按「開始」且未封鎖機器人。")
            return info["result"]
        finally:
            conn.close()

    async def call(self, method, **data):
        try:
            return await asyncio.to_thread(self._post, method, data.copy())
        except SlowDown as exc:
            if exc.seconds > 20 or method == "answerCallbackQuery":
                raise
            await asyncio.sleep(exc.seconds + 1)
            return await asyncio.to_thread(self._post, method, data)

    async def notify(self, owner_id, text, edit_id=None):
        # 通知失敗時不可重送媒體。
        try:
            args = dict(chat_id=owner_id, text=text)
            if edit_id:
                await self.call("editMessageText", message_id=edit_id, **args)
                return edit_id
            result = await self.call("sendMessage", **args)
            return result["message_id"]
        except Exception as exc:
            print(f"回報進度失敗（{type(exc).__name__}），請直接查看「我的收藏」。")
            return None


class SlowDown(Notice):
    def __init__(self, seconds):
        self.seconds = seconds
        super().__init__(f"Telegram 要求等待 {seconds} 秒，請稍後再試。")


async def find_bot(client, bot):
    info = await bot.call("getMe")
    peer = await client.get_entity("@" + info["username"])
    if not getattr(peer, "bot", False) or peer.id != info["id"]:
        raise Notice("機器人帳號與權杖不符，請核對設定。")
    return peer

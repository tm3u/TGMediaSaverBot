"""Bot API 私訊按鈕。只接受登入者在目前這一頁按下的按鈕。"""
import asyncio
import secrets
import time

from shared import Notice, SlowDown


class Panel:
    def __init__(self, bot, owner):
        self.bot = bot
        self.owner = owner
        self.message_id = None
        self.tag = ""
        self.actions = set()
        self.photo = False
        self.last_poll = None

    async def show(self, text, rows, image=None, *, fresh=False, keys_only=False):
        # 畫面更新失敗時，舊頁上的編號不可對應到新頁的媒體。
        self.actions.clear()
        tag = self.tag if keys_only else secrets.token_hex(6)
        buttons = [[{"text": label, "callback_data": f"{tag}:{action}"}
                    for label, action in row] for row in rows if row]
        args = {"chat_id": self.owner, "reply_markup": {"inline_keyboard": buttons}}
        old = self.message_id
        replace = old and not fresh and (keys_only or self.photo == bool(image))
        result = None
        if replace:
            try:
                result = await self.edit(old, args, text, image, keys_only)
            except SlowDown:
                raise
            except Notice:
                if keys_only:
                    raise Notice("選單已失效，請傳送 /menu 重新開啟。") from None
        if not result:
            result = await self.send(args, text, image)
            self.message_id = result["message_id"]
            self.photo = bool(result.get("photo"))
        self.actions = {action for row in rows for _, action in row}
        self.tag = tag
        if old and old != self.message_id:
            # 只移除機器人上一次送出的選單，不動使用者訊息與完成通知。
            try:
                await self.bot.call("deleteMessage", chat_id=self.owner, message_id=old)
            except Exception:
                pass

    async def send(self, args, text, image):
        if image:
            try:
                return await self.bot.call("sendPhoto", **args, photo="attach://preview",
                                           _image=image, caption=text, protect_content=True)
            except SlowDown:
                raise
            except Notice:
                pass
        return await self.bot.call("sendMessage", **args, text=text, protect_content=True,
                                   link_preview_options={"is_disabled": True})

    async def edit(self, old, args, text, image, keys_only):
        if keys_only:
            return await self.bot.call("editMessageReplyMarkup", message_id=old, **args)
        if image:
            media = {"type": "photo", "media": "attach://preview", "caption": text}
            return await self.bot.call("editMessageMedia", message_id=old, media=media,
                                       _image=image, **args)
        return await self.bot.call("editMessageText", message_id=old, text=text, **args,
                                   link_preview_options={"is_disabled": True})

    def action(self, query):
        message = query.get("message") or {}
        chat = message.get("chat") or {}
        if (query.get("from", {}).get("id") != self.owner
                or chat.get("id") != self.owner or chat.get("type") != "private"
                or not self.message_id or message.get("message_id") != self.message_id):
            return None
        tag, _, action = query.get("data", "").partition(":")
        if tag == self.tag and action in self.actions:
            return action
        return None

    async def poll(self, handle):
        offset = 0
        while True:
            try:
                updates = await self.bot.call("getUpdates", offset=offset, timeout=12,
                                              allowed_updates=["callback_query"])
                self.last_poll = time.monotonic()
                for update in updates:
                    offset = update["update_id"] + 1
                    query = update.get("callback_query")
                    if not query:
                        continue
                    action = self.action(query)
                    try:
                        await self.bot.call("answerCallbackQuery", callback_query_id=query["id"],
                                            text="" if action else "選單已失效，請傳送 /menu。")
                    except Exception:
                        pass
                    if action:
                        await handle(query)
            except Exception as exc:
                print(str(exc) if isinstance(exc, Notice) else
                      f"按鈕收訊暫停（{type(exc).__name__}），稍後自動重試。")
                await asyncio.sleep(exc.seconds + 1 if isinstance(exc, SlowDown) else 5)

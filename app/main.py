import asyncio
import json
import shutil
import signal
import time

from telethon import errors, events, types

import health
from jobs import Jobs
from links import NO_ACCESS
from sources import HELP, own_message
from menu import Menu
from shared import (ACCOUNT, DATA, WORK, PROTECTED, Bot, Notice, client_for,
                    find_bot, private_runtime, save_json)
from transfer import READY, Tdl

AUTH_ERRORS = (errors.UnauthorizedError, errors.AuthKeyDuplicatedError,
               errors.AuthKeyNotFound, errors.SessionRevokedError)


def problem(exc):
    if isinstance(exc, AUTH_ERRORS):
        raise exc
    if isinstance(exc, Notice):
        return str(exc)
    if isinstance(exc, errors.ChatForwardsRestrictedError):
        return PROTECTED
    if isinstance(exc, (errors.ChannelPrivateError, errors.ChannelInvalidError)):
        return NO_ACCESS
    if isinstance(exc, errors.FloodWaitError):
        return f"Telegram 要求等待 {exc.seconds} 秒，請稍後重送。"
    if isinstance(exc, errors.RandomIdDuplicateError):
        return "Telegram 已收過這項請求，請查看「我的收藏」。"
    if isinstance(exc, (errors.FilePartsInvalidError, errors.FilePartInvalidError)):
        return "無法上傳，請檢查檔案大小是否超過此帳號的上傳限制。"
    return f"無法完成（{type(exc).__name__}）。請先查看「我的收藏」再重試。"


async def process(client, message, bot, owner, tdl):
    """單次操作也使用相同的相簿與傳輸流程。"""
    jobs = Jobs()
    jobs.peer = types.User(message.chat_id)
    jobs.command(message)
    await jobs.batch(jobs.pending[0], client, bot, owner, tdl, problem)


async def drain(client, peer, bot, owner, cursor, path, tdl, menu=None):
    # 指令與轉傳的媒體都從登入者自己的對話讀取，避免混用機器人和使用者的訊息編號。
    async for message in client.iter_messages(peer, min_id=cursor, reverse=True):
        if message.id <= cursor or message.chat_id != peer.id:
            continue
        if own_message(message, peer, owner):
            if menu is None:
                await process(client, message, bot, owner, tdl)
            elif not await menu.receive(message):
                menu.jobs.command(message)
        cursor = message.id
        save_json(path, cursor)
    return cursor


async def read_commands(client, peer, bot, owner, cursor, path, tdl, menu):
    wake = asyncio.Event()

    @client.on(events.NewMessage(chats=peer, outgoing=True))
    async def pending(event):
        wake.set()

    while client.is_connected():
        wake.clear()
        cursor = await drain(client, peer, bot, owner, cursor, path, tdl, menu)
        menu.last_read = time.monotonic()
        try:
            await asyncio.wait_for(wake.wait(), timeout=180)
        except asyncio.TimeoutError:
            pass


async def command_cursor(client, peer, settings, path):
    cursor = settings["start_id"]
    if cursor is None:
        latest = await client.get_messages(peer, limit=1)
        cursor = latest[0].id if latest else 0
        if json.loads(ACCOUNT.read_text(encoding="utf-8")) != settings:
            raise Notice("機器人設定已變更，稍後重新載入。")
        settings["start_id"] = cursor
        save_json(ACCOUNT, settings)
    if path.exists():
        cursor = max(cursor, json.loads(path.read_text(encoding="utf-8")))
    return cursor


async def serve(settings):
    client = client_for(settings)
    bot = Bot(settings["token"])
    await client.connect()
    try:
        me = await client.get_me()
        if not me or me.bot or me.id != settings["owner"]:
            raise Notice("登入已失效，請在容器終端機執行 python login.py。")
        peer = await find_bot(client, bot)
        if peer.id != settings["bot"]:
            raise Notice("機器人帳號已變更，請重新設定。")
        tdl = await Tdl.open(me.id)
        path = DATA / f"cursor-{me.id}-{peer.id}.json"
        cursor = await command_cursor(client, peer, settings, path)
        jobs = Jobs(DATA / f"jobs-{me.id}-{peer.id}.json")
        menu = Menu(client, bot, me.id, jobs)
        print(f"已就緒。請到 @{peer.username} 按「開始」或傳送 /menu。")
        tasks = [
            asyncio.create_task(menu.listen()),
            asyncio.create_task(health.monitor(client, menu)),
            asyncio.create_task(jobs.run(client, peer, bot, me.id, tdl, problem)),
            asyncio.create_task(read_commands(client, peer, bot, me.id, cursor, path, tdl, menu)),
        ]
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
    finally:
        await client.disconnect()


async def main():
    private_runtime()
    health.PULSE.unlink(missing_ok=True)
    if not WORK.is_dir() or not DATA.is_dir():
        raise SystemExit("容器資料夾不存在，請確認使用隨附的部署檔。")
    for old in WORK.glob("task-*"):
        if old.is_dir() and not old.is_symlink():
            shutil.rmtree(old)
    loop = asyncio.get_running_loop()
    loop.add_signal_handler(signal.SIGTERM, asyncio.current_task().cancel)
    if not ACCOUNT.exists() or not READY.exists():
        print("等待登入收藏助手與 tdl。請開啟容器 Bash 終端機，或執行 python /app/login.py。")
    while not ACCOUNT.exists() or not READY.exists():
        await asyncio.sleep(2)
    while True:
        version = ACCOUNT.stat().st_mtime_ns
        delay = 20
        try:
            await serve(json.loads(ACCOUNT.read_text(encoding="utf-8")))
        except AUTH_ERRORS:
            print("Telegram 授權失效，請在容器終端機重新執行 python login.py。")
            while ACCOUNT.stat().st_mtime_ns == version:
                await asyncio.sleep(3)
            continue
        except Notice as exc:
            print(str(exc))
            delay = 60
        except errors.FloodWaitError as exc:
            delay = exc.seconds + 1
        except Exception as exc:
            print(f"服務暫停（{type(exc).__name__}），稍後會自動重試。")
        await asyncio.sleep(delay)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass

"""僅在 NAS 的互動式容器終端機執行。"""
import asyncio
import getpass
import json
import re
import sys
import warnings

import qrcode
from telethon import errors

from shared import ACCOUNT, Bot, Notice, client_for, find_bot, private_runtime, save_json
from transfer import READY, Tdl


def hidden(prompt):
    return getpass.getpass(prompt)


async def qr_login(client):
    qr = await client.qr_login()
    for attempt in range(4):
        if attempt:
            await qr.recreate()
        print("\033[2J\033[H手機 Telegram → 設定 → 裝置 → 連結桌面裝置。掃描下方 QR Code。")
        code = qrcode.QRCode(border=3, error_correction=qrcode.constants.ERROR_CORRECT_L)
        code.add_data(qr.url)
        code.print_ascii(tty=True)
        try:
            await qr.wait()
            return
        except asyncio.TimeoutError:
            continue
    raise Notice("掃描時間已過，請重跑 python login.py。也可選擇手機驗證碼。")


async def authorize(client):
    choice = input("按 Enter 掃描 QR Code，或輸入 2 使用手機驗證碼：").strip()
    try:
        if choice == "2":
            phone = hidden("手機號碼（含國碼，例如 +8869…）：").strip()
            if not re.fullmatch(r"\+[0-9]{7,15}", phone):
                raise Notice("請使用含國碼的完整手機號碼。")
            await client.send_code_request(phone)
            code = hidden("Telegram 驗證碼：").strip()
            await client.sign_in(phone=phone, code=code)
        else:
            await qr_login(client)
    except errors.SessionPasswordNeededError:
        await client.sign_in(password=hidden("Telegram 兩步驟驗證密碼："))


async def setup_assistant():
    print("TG 收藏助手｜首次設定\n請只在自己的 NAS 輸入資料。隱藏欄位貼上後直接按 Enter。")
    print("1. 在 my.telegram.org → API development tools 取得自己的 API ID 和 API Hash。")
    print("2. 在 Telegram 向 @BotFather 使用 /newbot 建立專用機器人。")
    app_id = input("API ID：").strip()
    api_hash = hidden("API Hash（隱藏）：").strip()
    if not app_id.isascii() or not app_id.isdigit() or not 0 < int(app_id) < 2**31:
        raise Notice("API ID 應為正整數。")
    if not re.fullmatch(r"[a-fA-F0-9]{32}", api_hash):
        raise Notice("API Hash 應為 32 位十六進位字元。")
    token = hidden("Bot Token（隱藏）：").strip()
    bot = Bot(token)
    info = await bot.call("getMe")
    print(f"請核對專用機器人 @{info['username']}。若不符請按 Ctrl+C 離開。")
    settings = dict(api_id=int(app_id), api_hash=api_hash, token=token)
    client = client_for(settings)
    await client.connect()
    ready = False
    try:
        await authorize(client)
        me = await client.get_me()
        if not me or me.bot:
            raise Notice("請使用個人帳號登入。")
        peer = await find_bot(client, bot)
        latest = await client.get_messages(peer, limit=1)
        settings.update(owner=me.id, bot=peer.id, username=peer.username, session=client.session.save(),
                        start_id=latest[0].id if latest else 0)
        ready = True
    finally:
        if not ready and await client.is_user_authorized():
            await client.log_out()
        await client.disconnect()
    save_json(ACCOUNT, settings)
    return settings


async def change_bot():
    settings = json.loads(ACCOUNT.read_text(encoding="utf-8"))
    if json.loads(READY.read_text(encoding="utf-8")).get("owner") != settings["owner"]:
        raise Notice("兩個登入的帳號不一致，請先檢查 tdl。")
    token = hidden("新 Bot Token（隱藏）：").strip()
    bot = Bot(token)
    info = await bot.call("getMe")
    if not info.get("is_bot") or not info.get("username") or not info.get("id"):
        raise Notice("無法驗證新機器人，原設定已保留。")
    if (await bot.call("getWebhookInfo")).get("url"):
        raise Notice("新機器人正在使用 Webhook，請先確認沒有其他服務使用它。")
    changed = info["id"] != settings["bot"]
    print(f"目前機器人 @{settings.get('username', '')}，新機器人 @{info['username']}。")
    if input("輸入 YES 套用設定，直接按 Enter 取消：").strip() != "YES":
        print("已取消，原設定已保留。")
        return
    if json.loads(ACCOUNT.read_text(encoding="utf-8")) != settings:
        raise Notice("設定已變更，請重新執行登入指令。")
    if changed:
        path = ACCOUNT.parent / f"jobs-{settings['owner']}-{settings['bot']}.json"
        if path.exists():
            jobs = json.loads(path.read_text(encoding="utf-8"))
            pending = jobs if isinstance(jobs, list) else jobs.get("pending")
            if pending:
                raise Notice("還有未完成任務，請先完成或取消後再更換機器人。")
        # 由原服務重啟時讀取新對話的最新訊息，避免在終端機重複使用同一份個人登入。
        settings["start_id"] = None
    settings.update(token=token, bot=info["id"], username=info["username"])
    save_json(ACCOUNT, settings)
    print(f"已保留個人帳號與 tdl 登入。請重新啟動容器，看到已就緒後向 @{info['username']} 傳送 /start。")


async def setup():
    choice = ""
    if ACCOUNT.exists() and READY.exists():
        print("已完成登入。只更換機器人或更新權杖時，請保留兩個登入。")
        choice = input("更換機器人輸入 BOT，只重設 tdl 輸入 TDL，全部重設輸入 RESET，離開按 Enter：").strip().upper()
        if choice == "BOT":
            await change_bot()
            return
        if choice not in {"TDL", "RESET"}:
            return
    if ACCOUNT.exists() and choice != "RESET":
        print("已保留收藏助手的登入和機器人設定。")
        settings = json.loads(ACCOUNT.read_text(encoding="utf-8"))
    else:
        settings = await setup_assistant()
        READY.unlink(missing_ok=True)
    print("下一步是 tdl 的獨立授權。兩個登入必須使用同一個 Telegram 個人帳號。")
    await Tdl.login(settings["owner"])
    target = "@" + settings["username"] if settings.get("username") else "原本的機器人"
    if choice:
        print("請在 Container Manager 重新啟動容器以套用變更。")
    print(f"設定完成。請到{target}按「開始」或傳送 /start，收到回覆後即可使用。")


if __name__ == "__main__":
    private_runtime()
    warnings.simplefilter("error", getpass.GetPassWarning)
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        sys.exit("請在 Container Manager 開啟互動式終端機。")
    try:
        asyncio.run(setup())
    except (KeyboardInterrupt, EOFError):
        sys.exit("已取消。")
    except Notice as exc:
        sys.exit(str(exc))
    except errors.FloodWaitError as exc:
        sys.exit(f"Telegram 要求等待 {exc.seconds} 秒，請稍後再試。")
    except (errors.PhoneCodeInvalidError, errors.PhoneCodeExpiredError, errors.PasswordHashInvalidError):
        sys.exit("驗證碼過期或密碼錯誤，請重新執行 python login.py。")
    except errors.ApiIdInvalidError:
        sys.exit("API ID 或 API Hash 錯誤，請核對後再試。")
    except Exception as exc:
        sys.exit(f"設定失敗（{type(exc).__name__}）。請檢查網路、NAS 時間與資料後重試。")

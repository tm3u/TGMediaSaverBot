"""只讀取本機健康訊號。檢查時不登入 Telegram，也不讀取憑證內容。"""
import asyncio
import time
from pathlib import Path

PULSE = Path("/work/saver-ready")
DATA = Path("/data")


def check():
    if not all((DATA / name).is_file() for name in ("account.json", "tdl-ready.json")):
        return "等待登入收藏助手與 tdl"
    try:
        age = time.time() - PULSE.stat().st_mtime
    except OSError:
        return "等待 Telegram 連線、私訊和按鈕收訊就緒"
    if not -5 <= age < 75:
        return "健康訊號已逾時，請查看容器日誌"
    return None


def ready(client, menu):
    now = time.monotonic()
    return (client.is_connected() and menu.panel.last_poll is not None and
            now - menu.panel.last_poll < 90 and menu.last_read is not None and
            now - menu.last_read < 300)


async def monitor(client, menu):
    try:
        while True:
            if ready(client, menu):
                PULSE.touch(mode=0o600)
            else:
                PULSE.unlink(missing_ok=True)
            await asyncio.sleep(15)
    finally:
        PULSE.unlink(missing_ok=True)


if __name__ == "__main__":
    reason = check()
    if reason:
        raise SystemExit(reason)

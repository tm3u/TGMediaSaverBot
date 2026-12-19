"""從登入者的群組或頻道讀取單一對話的圖片與影片。"""
import asyncio
import re
import unicodedata
from datetime import date, datetime, time, timedelta, timezone

from telethon import types, utils

from links import allowed
from media import is_image, is_video
from shared import Notice

TAIPEI = timezone(timedelta(hours=8))
PAGE = 4
GROUP_PAGE = 8
VIDEO_FILTERS = (types.InputMessagesFilterVideo, types.InputMessagesFilterRoundVideo,
                 types.InputMessagesFilterGif)
PHOTO_FILTERS = (types.InputMessagesFilterPhotos,)
FILTERS = {
    "all": VIDEO_FILTERS + PHOTO_FILTERS + (types.InputMessagesFilterDocument,),
    "video": VIDEO_FILTERS + (types.InputMessagesFilterDocument,),
    "image": PHOTO_FILTERS + (types.InputMessagesFilterDocument,),
}


def clean(text, size):
    text = " ".join((text or "").split())
    return text if len(text) <= size else text[:size-1] + "…"


def fold(text):
    return unicodedata.normalize("NFKC", text or "").casefold()


def dates(text):
    parts = text.strip().replace("/", "-").split()
    try:
        if not 1 <= len(parts) <= 2 or any(not re.fullmatch(r"\d{4}-\d{2}-\d{2}", x) for x in parts):
            raise ValueError()
        start, end = date.fromisoformat(parts[0]), date.fromisoformat(parts[-1])
        if start > end:
            raise ValueError()
    except ValueError:
        raise Notice("請輸入有效日期，例如 2026-04-15。日期區間請由早到晚，以空格分隔。") from None
    return start, end


def day_label(period):
    if not period:
        return "全部日期"
    a, b = period
    return str(a) if a == b else f"{a} 至 {b}"


async def groups(client):
    result = {}
    async for dialog in client.iter_dialogs(ignore_migrated=True):
        peer = dialog.entity
        if not isinstance(peer, (types.Chat, types.Channel)):
            continue
        if any(getattr(peer, name, False) for name in
               ("left", "kicked", "min", "deactivated", "migrated_to")):
            continue
        result[utils.get_peer_id(peer)] = peer
    return result


def matches(item, keyword, kind):
    try:
        allowed(item)
    except Notice:
        return False
    if not ((kind != "video" and is_image(item)) or (kind != "image" and is_video(item))):
        return False
    return not keyword or keyword in fold(item.message) or keyword in fold(item.file.name)


async def media_page(client, peer, before=0, period=None, keyword="", kind="all"):
    """合併各媒體類別，使用訊息編號翻頁，避免新貼文造成偏移。"""
    if period and (period[1].year < 1970 or period[0] > datetime.now(TAIPEI).date()):
        return [], 0
    if period and not before and period[1] < datetime.now(TAIPEI).date():
        until = datetime.combine(period[1] + timedelta(days=1), time.min, TAIPEI)
        # 只定位一次區間上界，避免每個媒體類別各重查一次歷史訊息。
        latest = await client.get_messages(peer, limit=1, offset_date=until)
        if not latest:
            return [], 0
        before = latest[0].id + 1
    streams = [aiter(client.iter_messages(peer, offset_id=before, filter=f())) for f in FILTERS[kind]]
    heads = await asyncio.gather(*(anext(stream, None) for stream in streams))
    found = []
    keyword = fold(keyword)
    last = before
    # 罕見關鍵字分次搜尋，避免長時間佔用私訊選單。
    for _ in range(400):
        newest = max((m for m in heads if m), key=lambda m: m.id, default=None)
        if not newest:
            return found, 0
        if period and newest.date.astimezone(TAIPEI).date() < period[0]:
            return found, 0
        if ((not period or newest.date.astimezone(TAIPEI).date() <= period[1])
                and matches(newest, keyword, kind)):
            if len(found) == PAGE:
                return found, found[-1].id
            found.append(newest)
        last = newest.id
        for i, item in enumerate(heads):
            if item and item.id == last:
                heads[i] = await anext(streams[i], None)
    return found, last if any(heads) else 0


def describe(item, number):
    stamp = item.date.astimezone(TAIPEI).strftime("%Y/%m/%d %H:%M")
    kind = "圖片" if is_image(item) else "影片"
    name = clean(item.message or item.file.name, 38)
    info = [stamp]
    if item.file.duration:
        length = int(item.file.duration)
        info.append(f"{length // 60}:{length % 60:02d}")
    if (not item.photo or item.photo.sizes) and item.file.width and item.file.height:
        info.append(f"{item.file.width}×{item.file.height}")
    size = item.file.size
    if size:
        info.append(f"{size / 1024**2:.1f} MB" if size >= 1024**2 else f"{max(1, size // 1024)} KB")
    title = f"{kind} ｜ {name}" if name else kind
    return f"{number}. {title}\n{' ｜ '.join(info)}"

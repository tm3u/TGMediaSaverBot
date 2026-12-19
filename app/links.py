import re
from dataclasses import dataclass
from urllib.parse import parse_qs, urlsplit

from telethon import errors, types

from shared import Notice

BAD_LINK = "請貼上 Telegram 訊息連結，或直接轉傳圖片或影片。邀請連結無法指定媒體。"
NO_ACCESS = "找不到來源或沒有讀取權限。請用登入的帳號確認能開啟該訊息。"
MISSING = "找不到訊息，可能已刪除或無法讀取。"
NOT_VIDEO = "這則訊息沒有可處理的影片或圖片。"


@dataclass(frozen=True)
class Link:
    peer: str | int
    post: int
    single: bool
    comment: int | None


def number(value, maximum=2**31 - 1):
    if not re.fullmatch(r"[0-9]{1,16}", value) or not 0 < int(value) <= maximum:
        raise Notice(BAD_LINK)
    return int(value)


def parse_link(text):
    text = text.strip().strip("<>「」()（）。，,")
    if "://" not in text:
        text = "https://" + text
    try:
        url = urlsplit(text)
    except ValueError:
        raise Notice(BAD_LINK) from None
    args = parse_qs(url.query, keep_blank_values=True)
    if url.scheme not in {"https", "http"} or url.netloc.lower() not in {
        "t.me", "telegram.me", "telegram.dog", "www.t.me"
    }:
        raise Notice(BAD_LINK)
    path = url.path.strip("/").split("/")
    if path[0] == "s":
        path = path[1:]
    if path and path[0] == "c" and len(path) >= 3:
        peer = number(path[1], 2**52 - 1)
        tail = path[2:]
    elif path and re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_]{2,31}", path[0]):
        peer = path[0].lower()
        tail = path[1:]
    else:
        raise Notice(BAD_LINK)
    if len(tail) == 2:
        number(tail[0])  # 討論主題，不影響訊息編號。
    elif len(tail) != 1:
        raise Notice(BAD_LINK)
    comment = number(args["comment"][0]) if "comment" in args else None
    return Link(peer, number(tail[-1]), "single" in args, comment)


async def channel(client, key):
    try:
        if isinstance(key, str):
            peer = await client.get_entity("@" + key)
        else:
            try:
                peer = await client.get_entity(types.PeerChannel(key))
            except (ValueError, errors.ChannelInvalidError, errors.ChannelPrivateError):
                # 新登入時還沒有私人群組識別資料，只取得對話清單來比對 ID。
                async for dialog in client.iter_dialogs():
                    if isinstance(dialog.entity, types.Channel) and dialog.entity.id == key:
                        peer = await client.get_entity(dialog.entity)
                        break
                else:
                    raise Notice(NO_ACCESS)
    except (ValueError, errors.ChannelPrivateError, errors.ChannelInvalidError,
            errors.UsernameInvalidError, errors.UsernameNotOccupiedError):
        raise Notice(NO_ACCESS) from None
    if not isinstance(peer, types.Channel) or peer.min:
        raise Notice(NO_ACCESS)
    return peer


def allowed(message):
    if not isinstance(message, types.Message):
        raise Notice(MISSING)
    if getattr(message.media, "ttl_seconds", None):
        raise Notice("不處理限時或閱後即焚的媒體。")
    if isinstance(message.media, types.MessageMediaPaidMedia):
        raise Notice("不處理付費媒體。")


async def resolve(client, link):
    peer = await channel(client, link.peer)
    item = await client.get_messages(peer, ids=link.post)
    allowed(item)
    if link.comment:
        group_id = getattr(item.replies, "channel_id", None)
        if not group_id:
            raise Notice("無法辨識留言所在的討論群組，請直接轉傳圖片或影片。")
        peer = await channel(client, group_id)
        item = await client.get_messages(peer, ids=link.comment)
        allowed(item)
    if link.single or not item.grouped_id:
        return [item]
    # 相簿最多十則，只選取相同 grouped_id 的項目。
    ids = list(range(max(1, item.id - 9), min(2**31, item.id + 10)))
    nearby = await client.get_messages(peer, ids=ids)
    same = [m for m in nearby if isinstance(m, types.Message) and m.grouped_id == item.grouped_id]
    if not same:
        raise Notice(MISSING)
    for member in same:
        allowed(member)
    return same

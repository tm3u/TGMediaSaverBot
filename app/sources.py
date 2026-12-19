"""將私訊及勾選轉成可續傳的來源編號，不將連結或說明寫入工作檔。"""
import hashlib

from telethon import types, utils

from catalog import groups
from links import BAD_LINK, NO_ACCESS, NOT_VIDEO, allowed, channel, parse_link, resolve
from media import media_id
from shared import Notice

HELP = ("請貼上群組或頻道的訊息連結（可一行一個），或直接轉傳圖片或影片。\n"
        "相簿連結會收藏整組圖片和影片。傳送 /menu 可自行勾選。\n"
        "只儲存你有權保存的媒體，不處理付費或閱後即焚媒體。")


def own_message(message, peer, owner):
    return (isinstance(message, types.Message) and message.chat_id == peer.id and message.out
            and message.sender_id in (owner, None) and not message.action)


def requests(message):
    allowed(message)
    if isinstance(message.media, (types.MessageMediaDocument, types.MessageMediaPhoto)):
        return [None]
    if message.media and not isinstance(message.media, (types.MessageMediaWebPage, types.MessageMediaEmpty)):
        raise Notice(NOT_VIDEO)
    text = (message.message or "").strip()
    if text.split(" ", 1)[0].lower() in {"/start", "/help"}:
        raise Notice(HELP)
    if not text:
        raise Notice(BAD_LINK)
    return list(dict.fromkeys(text.split()))


def checked_requests(message, job):
    tasks = requests(message)
    # 直接傳送的媒體共用相同的指令摘要，還要核對原始媒體編號。
    fingerprint = hashlib.sha256(str(tasks).encode()).hexdigest()
    if job.setdefault("source_hash", fingerprint) != fingerprint:
        raise Notice("原指令已修改，請重新傳送。")
    if tasks == [None]:
        key = media_id(message)
        if job.setdefault("source_media", key) != key:
            raise Notice("原媒體已修改，請重新傳送。")
    return tasks


class Sources:
    def __init__(self, client, peer, owner, job, original):
        self.client, self.peer, self.owner = client, peer, owner
        self.job, self.original = job, original
        self.tasks = None
        self.cache = {}
        self.peers = None

    async def command(self):
        if self.original is None:
            self.original = await self.client.get_messages(self.peer, ids=self.job["message"])
        if not own_message(self.original, self.peer, self.owner):
            raise Notice("找不到原本的指令，請重新傳送。")
        if self.tasks is None:
            self.tasks = checked_requests(self.original, self.job)
        return self.tasks

    async def expand(self, index):
        # 尚未解析的項目只存連結在原指令中的位置。解析後改存群組、訊息、媒體編號。
        task = (await self.command())[index]
        messages = [self.original] if task is None else await resolve(self.client, parse_link(task))
        refs = []
        for msg in messages:
            key = media_id(msg)
            if key is not None:
                refs.append([msg.chat_id, msg.id, key, index])
                self.cache[msg.chat_id, msg.id] = msg
        if not refs:
            raise Notice(NOT_VIDEO)
        return refs

    async def fetch(self, ref):
        gid, mid, key = ref[:3]
        item = self.cache.pop((gid, mid), None)
        if item is None:
            item = await self.reload(ref)
        if (not isinstance(item, types.Message) or item.chat_id != gid or item.id != mid
                or not key or media_id(item) != key):
            raise Notice("媒體已刪除或更換，請重新選擇。")
        allowed(item)
        return item

    async def reload(self, ref):
        gid, mid = ref[:2]
        if "message" not in self.job:
            if self.peers is None:
                self.peers = await groups(self.client)
            if gid not in self.peers:
                raise Notice(NO_ACCESS)
            return await self.client.get_messages(self.peers[gid], ids=mid)
        if gid == self.peer.id:
            self.original = None
            await self.command()
            return self.original
        # 重新啟動後公開頻道可能尚未在本機快取，必要時從原連結取得識別資料。
        channel_id, _ = utils.resolve_id(gid)
        try:
            peer = await channel(self.client, channel_id)
        except Notice:
            await self.expand(ref[3])
            return self.cache.pop((gid, mid), None)
        return await self.client.get_messages(peer, ids=mid)

"""每個登入帳號共用一份索引，只記媒體編號和確認收到的收藏訊息編號。"""
import sqlite3
from contextlib import closing

from telethon import types

from media import media_id


class History:
    def __init__(self, path):
        self.path = path
        with closing(sqlite3.connect(path)) as db:
            db.execute("CREATE TABLE IF NOT EXISTS saved (source TEXT PRIMARY KEY, "
                       "message_id INTEGER NOT NULL, media_key TEXT)")

    async def exists(self, client, source):
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute("SELECT message_id, media_key FROM saved WHERE source = ?",
                             (str(source),)).fetchone()
        if row is None:
            return False
        mid, key = row
        saved = await client.get_messages("me", ids=mid)
        if not isinstance(saved, types.Message) or saved.id != mid:
            return False
        current = media_id(saved)
        return current is not None and str(current) == (key if key is not None else str(source))

    def record(self, source, receipt):
        if not receipt.message_id:
            return
        # 轉檔或以檔案重傳後可能取得另一個編號，兩個都指向已確認的同一份副本。
        keys = {str(source)}
        if receipt.media_key is not None:
            keys.add(str(receipt.media_key))
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executemany("INSERT OR REPLACE INTO saved VALUES (?, ?, ?)",
                           [(key, receipt.message_id, receipt.media_key) for key in keys])

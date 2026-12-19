import asyncio
import hashlib
import json
import math
import shutil
import tempfile
from pathlib import Path

from telethon import errors, functions, types, utils

from links import NOT_VIDEO, allowed
from shared import WORK, Notice, Receipt, Transient

EXTENSIONS = {".mp4", ".m4v", ".mov", ".mkv", ".avi", ".webm", ".mpg", ".mpeg",
              ".mts", ".m2ts", ".ts", ".3gp", ".flv", ".wmv", ".ogv"}
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".heic", ".heif",
                    ".avif", ".bmp", ".tif", ".tiff", ".jxl", ".dng"}
# 限制探測和轉檔的輸入格式，禁止讀取網路串流、播放清單與指令檔。
INPUT_OPTIONS = [
    "-protocol_whitelist", "file", "-format_whitelist",
    "mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,avi,asf,mpegts,mpeg,flv,ogg,h264,hevc",
]


def is_video(item):
    if not isinstance(item.media, types.MessageMediaDocument):
        return False
    doc = item.media.document
    if not isinstance(doc, types.Document) or item.sticker:
        return False
    return bool(item.video or item.media.video or doc.mime_type.startswith("video/") or
                Path(item.file.name or "").suffix.lower() in EXTENSIONS)


def is_image(item):
    # 網頁預覽和群組大頭貼也可能有 photo 屬性。只收藏真正的媒體訊息。
    if isinstance(item.media, types.MessageMediaPhoto):
        return isinstance(item.media.photo, types.Photo)
    if not isinstance(item.media, types.MessageMediaDocument):
        return False
    doc = item.media.document
    if not isinstance(doc, types.Document) or item.sticker or item.video or item.media.video:
        return False
    if any(isinstance(attr, types.DocumentAttributeCustomEmoji) for attr in doc.attributes):
        return False
    mime = doc.mime_type.lower()
    return mime.startswith("image/") or (
        mime in ("", "application/octet-stream") and
        Path(item.file.name or "").suffix.lower() in IMAGE_EXTENSIONS)


def media_id(item):
    # 影片使用文件編號，照片與圖片檔加上類型，避免不同媒體碰巧同號。
    if is_image(item):
        return f"photo:{item.photo.id}" if item.photo else f"image:{item.document.id}"
    if is_video(item):
        return item.document.id
    return None


def selection_label(keys):
    kinds = {isinstance(key, str) for key in keys}
    if kinds == {True}:
        return "圖片", "張"
    if kinds == {False}:
        return "影片", "部"
    return "媒體", "項"


async def run_tool(*cmd, timeout):
    process = await asyncio.create_subprocess_exec(
        *cmd, stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    try:
        result, _ = await asyncio.wait_for(process.communicate(), timeout)
    except asyncio.TimeoutError:
        raise Notice("影片處理逾時，請檢查檔案或 NAS 負載。") from None
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
    if process.returncode:
        raise Notice("無法讀取或轉換影片，請檢查格式、檔案完整性及容器可用空間。")
    return result


async def probe(path):
    result = await run_tool(
        "ffprobe", "-v", "error", *INPUT_OPTIONS, "-show_entries",
        "format=duration:stream=codec_type,codec_name,width,height,pix_fmt,duration:"
        "stream_disposition=attached_pic:stream_side_data=rotation",
        "-of", "json", str(path), timeout=120)
    data = json.loads(result)
    streams = data.get("streams", [])
    video = next((s for s in streams if s["codec_type"] == "video" and
                  not s.get("disposition", {}).get("attached_pic")), None)
    if not video or not video.get("width") or not video.get("height"):
        raise Notice(NOT_VIDEO)
    audio = [s["codec_name"] for s in streams if s["codec_type"] == "audio"]
    duration = float(video.get("duration") or data.get("format", {}).get("duration") or 0)
    return video, audio, duration


def streamable_mp4(path):
    # 只查看 MP4 的頂層區塊，避免把整部影片讀進記憶體。
    size = path.stat().st_size
    with path.open("rb") as file:
        header = file.read(12)
        if header[4:8] != b"ftyp" or header[8:12] not in {
                b"isom", b"iso2", b"mp41", b"mp42", b"avc1", b"M4V "}:
            return False
        offset = 0
        for _ in range(64):
            file.seek(offset)
            box = file.read(8)
            length = int.from_bytes(box[:4], "big")
            if length == 1:
                length = int.from_bytes(file.read(8), "big")
            if length < 8 or offset + length > size or box[4:] == b"mdat":
                return False
            if box[4:] == b"moov":
                return True
            offset += length
    return False


def video_attribute(info, length):
    w, h = info["width"], info["height"]
    rotation = next((s["rotation"] for s in info.get("side_data_list", []) if "rotation" in s), 0)
    if rotation % 180:
        w, h = h, w
    return types.DocumentAttributeVideo(length, w, h, supports_streaming=True)


async def prepare(source, output):
    video, audio, before = await probe(source)
    codec = video["codec_name"]
    copy_video = codec in {"h264", "hevc"} or (
        codec == "mpeg4" and video.get("pix_fmt") == "yuv420p")
    video_args = ["-c:v", "copy"]
    if codec == "hevc":
        video_args += ["-tag:v", "hvc1"]
    if not copy_video:
        video_args = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "17",
                      "-pix_fmt", "yuv420p", "-vf", "pad=ceil(iw/2)*2:ceil(ih/2)*2",
                      "-threads", "2"]
    audio_args = ["-c:a", "copy"]
    for index, audio_codec in enumerate(audio):
        if audio_codec not in {"aac", "mp3", "alac"}:
            audio_args += [f"-c:a:{index}", "aac", f"-b:a:{index}", "192k"]
    if (copy_video and len(audio_args) == 2 and math.isfinite(before) and before > 0
            and streamable_mp4(source)):
        source.rename(output)
        return video_attribute(video, before), "原始 MP4，未轉檔"
    await run_tool(
        "ffmpeg", "-v", "error", "-nostdin", "-xerror", *INPUT_OPTIONS,
        "-threads", "2", "-i", str(source), "-map", "0:V:0", "-map", "0:a?",
        *video_args, *audio_args, "-movflags", "+faststart", str(output), timeout=86400)
    info, tracks, length = await probe(output)
    if (not math.isfinite(length) or length <= 0 or
            (before > 0 and length < before - max(1, before * 0.01)) or len(tracks) != len(audio)):
        raise Notice("輸出影片長度或音軌不完整，已取消上傳。")
    attr = video_attribute(info, length)
    if not copy_video:
        return attr, "已轉為 H.264 影片"
    if len(audio_args) > 2:
        return attr, "保留影像，只轉換音訊"
    return attr, "原畫質，僅重新封裝"


async def upload_document(client, item, tdl=None):
    with tempfile.TemporaryDirectory(dir=WORK, prefix="task-") as folder:
        source = Path(folder) / "source.bin"
        output = Path(folder) / "video.mp4"
        size = item.media.document.size
        if shutil.disk_usage(folder).free < size * 2 + 64 * 1024**2:
            raise Notice("NAS 暫存空間不足，請先釋出空間再重新傳送。")
        if tdl is None:
            await client.download_media(item, file=str(source))
        else:
            await tdl.download(item, source)
        if not source.is_file() or source.stat().st_size != size:
            raise Transient("來源影片下載不完整，請稍後重試。")
        attr, label = await prepare(source, output)
        uploaded = await client.upload_file(str(output))
        media = types.InputMediaUploadedDocument(
            file=uploaded, mime_type="video/mp4",
            attributes=[types.DocumentAttributeFilename("video.mp4"), attr],
            spoiler=item.media.spoiler, nosound_video=True)
        return media, label


async def save_video(client, item, request_id, tdl=None):
    allowed(item)
    if not is_video(item):
        raise Notice(NOT_VIDEO)
    if item.video or item.media.video or item.media.round:
        if tdl is not None:
            return await tdl.copy_video(client, item, request_id)
        media, label = utils.get_input_media(item.media), "原畫質"
    else:
        media, label = await upload_document(client, item, tdl)
    return await send_to_self(client, item, request_id, media, label)


async def save_image(client, item, request_id, tdl=None):
    allowed(item)
    if not is_image(item):
        raise Notice("這則訊息沒有可處理的圖片。")
    if tdl is not None and (item.noforwards or getattr(item.chat, "noforwards", False)):
        # 必須重新上傳時以檔案送出，避免把原始圖片交給 Telegram 再壓縮一次。
        return await upload_image(client, item, request_id, tdl)
    return await send_to_self(client, item, request_id, utils.get_input_media(item.media),
                              "原照片" if item.photo else "原始圖片檔")


async def upload_image(client, item, request_id, tdl):
    size = item.file.size
    if not size:
        raise Notice("無法確認圖片大小，已取消上傳。")
    with tempfile.TemporaryDirectory(dir=WORK, prefix="task-") as folder:
        if shutil.disk_usage(folder).free < size + 64 * 1024**2:
            raise Notice("NAS 暫存空間不足，請先釋出空間。")
        source = Path(folder) / "source.bin"
        await tdl.download(item, source)
        if not source.is_file() or source.stat().st_size != size:
            raise Transient("圖片下載不完整，已取消上傳。")
        name = item.file.name or ("photo.jpg" if item.photo else "image" + (item.file.ext or ""))
        media = types.InputMediaUploadedDocument(
            file=await client.upload_file(str(source), file_name=name),
            mime_type=item.file.mime_type or "application/octet-stream",
            attributes=[types.DocumentAttributeFilename(name)], force_file=True,
            spoiler=item.media.spoiler)
        return await send_to_self(client, item, request_id, media, "圖片以檔案保存，未轉檔")


async def send_to_self(client, item, request_id, media, label):
    # 重啟後同一指令使用相同的 Telegram random_id，降低重送機會。
    key = f"tg-saver/{request_id}/{item.chat_id}/{item.id}".encode()
    random_id = int.from_bytes(hashlib.blake2b(key, digest_size=8).digest(), "little", signed=True)
    result = await client(functions.messages.SendMediaRequest(
        peer=types.InputPeerSelf(), media=media, message="", random_id=random_id))
    expected = (types.MessageMediaPhoto if isinstance(media, types.InputMediaPhoto)
                else types.MessageMediaDocument)
    # 沿用原媒體時，收到的媒體編號必須一致。重新上傳則由 Telegram 配發新編號。
    original = media_id(item) if isinstance(media, (types.InputMediaPhoto, types.InputMediaDocument)) else None

    def matches(sent):
        if not isinstance(sent, types.Message) or not isinstance(sent.media, expected):
            return False
        if original is not None:
            return media_id(sent) == original
        return is_image(sent) if is_image(item) else is_video(sent)

    if isinstance(result, types.UpdateShortSentMessage):
        if result.media is not None:
            sent = types.Message(result.id, types.PeerUser(0), media=result.media)
        elif original is not None:
            return Receipt(label, result.id, original)
        else:
            # 已收件，補查新媒體編號失敗時不可自動重送。
            try:
                sent = await client.get_messages("me", ids=result.id)
            except (OSError, errors.RPCError):
                raise Notice("Telegram 已收件，但無法核對新媒體編號，請先查看「我的收藏」。") from None
        if matches(sent) and sent.id == result.id:
            return Receipt(label, result.id, media_id(sent))
    updates = getattr(result, "updates", ())
    mapping = {u.random_id: u.id for u in updates if isinstance(u, types.UpdateMessageID)}
    target = mapping.get(random_id)
    owner = await client.get_peer_id("me") if updates else None
    messages = (u.message for u in updates if isinstance(u, types.UpdateNewMessage))
    candidates = [m for m in messages if matches(m) and m.out and m.peer_id == types.PeerUser(owner)
                  and (not mapping or target == m.id)]
    if len(candidates) == 1:
        sent = candidates[0]
        return Receipt(label, sent.id, media_id(sent))
    raise Notice("未收到儲存確認，請先查看「我的收藏」再決定是否重送。")

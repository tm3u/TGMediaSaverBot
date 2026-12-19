"""僅向 Telegram 請求靜態縮圖，組成對照表後直接從記憶體送出。"""
import asyncio
from io import BytesIO

from PIL import Image, ImageDraw, ImageFont, ImageOps
from telethon import types


async def thumbnail(client, item):
    if item.media.spoiler:
        return None
    thumbs = item.photo.sizes if item.photo else item.document.thumbs
    sizes = [s for s in (thumbs or [])
             if isinstance(s, (types.PhotoSize, types.PhotoCachedSize, types.PhotoStrippedSize,
                               types.PhotoSizeProgressive))
             and max(getattr(s, "sizes", []), default=getattr(s, "size", 0)) <= 1024 * 1024]
    if not sizes:
        return None
    thumb = min(sizes, key=lambda s: abs(getattr(s, "w", 0) - 400))
    if isinstance(thumb, types.PhotoSizeProgressive):
        thumb = thumb.type
    try:
        async with asyncio.timeout(7):
            return await client.download_media(item, file=bytes, thumb=thumb)
    except Exception:
        return None


def grid(images):
    if not any(images):
        return None
    width, height = 400, 250
    columns = min(2, len(images))
    rows = (len(images) + 1) // 2
    sheet = Image.new("RGB", (width * columns, height * rows), "#101820")
    draw = ImageDraw.Draw(sheet)
    font = ImageFont.load_default(size=24)
    visible = False
    for index, raw in enumerate(images):
        x, y = index % columns * width, index // columns * height
        draw.rectangle((x + 2, y + 2, x + width - 3, y + height - 3), fill="#25313c")
        if raw:
            try:
                with Image.open(BytesIO(raw), formats=["JPEG", "PNG", "WEBP"]) as image:
                    if image.width * image.height <= 4_000_000:
                        tile = ImageOps.contain(image.convert("RGB"), (width - 4, height - 4))
                        sheet.paste(tile, (x + (width - tile.width)//2, y + (height - tile.height)//2))
                        visible = True
            except (OSError, ValueError, Image.DecompressionBombError):
                pass
        draw.rounded_rectangle((x + 12, y + 12, x + 56, y + 52), radius=10, fill="#0a5b71")
        draw.text((x + 34, y + 32), str(index + 1), anchor="mm", font=font, fill="white")
    if not visible:
        return None
    output = BytesIO()
    sheet.save(output, format="JPEG", quality=86)
    return output.getvalue()


async def preview(client, items):
    images = await asyncio.gather(*(thumbnail(client, m) for m in items))
    return await asyncio.to_thread(grid, images)

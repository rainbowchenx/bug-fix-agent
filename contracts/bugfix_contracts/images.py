"""票面和反馈附件共享的图片格式识别。"""

from typing import Optional

MAX_ATTACHMENT_BYTES = 32 * 1024 * 1024


def sniff_image(data: bytes) -> Optional[str]:
    """按文件头判断图片类型；不是图片返回 ``None``。

    不能信响应头：irdmspro 的附件地址回的是 ``application/force-download``。
    """
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "gif"
    if data.startswith(b"BM"):
        return "bmp"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    if data.startswith((b"II*\x00", b"MM\x00*")):
        return "tiff"
    return None

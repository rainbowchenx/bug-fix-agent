"""将工作簿中的图片转成现有 Agent3 截图引用。"""

from __future__ import annotations

import hashlib
import http.client
import ipaddress
import socket
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import quote, urljoin, urlsplit
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile

from openpyxl.packaging.relationship import get_dependents, get_rels_path
from openpyxl.utils import get_column_letter

from bugfix_contracts.images import MAX_ATTACHMENT_BYTES, sniff_image
from bugfix_platform.sdk.screenshots import MAX_SCREENSHOTS_PER_TICKET

_REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"


def sheet_images(archive: ZipFile, sheet_path: str, column: int, last_row: int):
    """按浮动图左上角定位行。直接读原始媒体，避免依赖 Pillow 或重新编码。"""
    pictures: dict[int, list[str]] = {}
    errors: dict[int, str] = {}
    links: dict[str, str] = {}
    rels_path = get_rels_path(sheet_path)
    if rels_path not in archive.namelist():
        return pictures, links, errors
    rels = get_dependents(archive, rels_path)
    sheet = ET.fromstring(archive.read(sheet_path))
    for link in sheet.findall(".//{*}hyperlink"):
        key = link.get(_REL + "id")
        if key:
            target = rels.get(key).target
            if target.lower().startswith(("https://", "http://")):
                links[link.get("ref")] = target
    for drawing in sheet.findall("{*}drawing"):
        part = rels.get(drawing.get(_REL + "id")).target
        media = get_dependents(archive, get_rels_path(part))
        for anchor in ET.fromstring(archive.read(part)):
            if anchor.find("{*}pic") is None:
                continue
            row = int(anchor.findtext("{*}from/{*}row", "-1")) + 1
            col = int(anchor.findtext("{*}from/{*}col", "-1")) + 1
            if not 2 <= row <= last_row:
                errors[row] = "图片没有对应缺陷，请将左上角放在该票的补充图片单元格内"
                continue
            if col != column:
                errors[row] = f"图片左上角应放在 {get_column_letter(column)}{row}，请移动图片后重试"
                continue
            blip = anchor.find(".//{*}blip")
            key = blip.get(_REL + "embed") if blip is not None else None
            if not key or media.get(key).TargetMode == "External":
                errors[row] = "无法读取链接图片，请直接粘贴截图或填写图片直链"
                continue
            pictures.setdefault(row, []).append(media.get(key).target)
    return pictures, links, errors


def _download(url: str, redirects: int = 3) -> bytes:
    parts = urlsplit(url)
    host = parts.hostname
    if parts.scheme not in ("http", "https") or not host or parts.username is not None:
        raise ValueError("仅支持无需登录的 HTTP(S) 图片直链")
    port = parts.port or (443 if parts.scheme == "https" else 80)
    addresses = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    if not addresses:
        raise ValueError("图片域名无法解析")
    for info in addresses:
        ip = ipaddress.ip_address(info[4][0])
        if not ip.is_global or ip.is_multicast or ip.is_reserved:
            raise ValueError("内网或本机链接请改用截图或本地文件")
    # 固定本次解析所得地址，保留原主机名用于 TLS 证书校验和 Host。
    cls = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
    conn = cls(host, port, timeout=10)
    conn._create_connection = lambda _, *args, **kw: socket.create_connection(addresses[0][4][:2], *args, **kw)
    try:
        target = parts.path or "/"
        if parts.query:
            target += "?" + parts.query
        conn.request("GET", quote(target, safe="/?%&=:+,;@!$'()*~-"))
        response = conn.getresponse()
        if redirects and response.status in (301, 302, 303, 307, 308) and response.getheader("Location"):
            return _download(urljoin(url, response.getheader("Location")), redirects - 1)
        if response.status != 200:
            raise ValueError(f"下载失败（HTTP {response.status}），请改用直接粘贴")
        return response.read(MAX_ATTACHMENT_BYTES + 1)
    except (OSError, http.client.HTTPException) as exc:
        raise ValueError("图片下载失败，请检查链接或直接粘贴截图") from exc
    finally:
        conn.close()


def _read_source(ref: str, source: Path, work: Path) -> bytes:
    if ref.lower().startswith(("https://", "http://")):
        return _download(ref)
    if ref.replace("\\", "/").startswith("//") or "://" in ref:
        raise ValueError("仅支持本地文件或 HTTP(S) 直链")
    path = (source.parent / ref).resolve()
    if not any(path.is_relative_to(base) for base in (source.parent.resolve(), work)):
        raise ValueError("请把图片放在反馈表所在目录或业务工作目录下")
    if not path.is_file():
        raise ValueError("本地图片不存在，请检查路径")
    with path.open("rb") as stream:
        return stream.read(MAX_ATTACHMENT_BYTES + 1)


def feedback_images(root: Path, source: Path, work: Path, defect_id: str,
                    embedded: list[str], refs: list[str]) -> list[str]:
    count = len(embedded) + len(refs)
    if not count:
        return []
    if count > MAX_SCREENSHOTS_PER_TICKET:
        raise ValueError(f"每票每次最多补充 {MAX_SCREENSHOTS_PER_TICKET} 张图片，请精简后重试")
    folder = root / "feedback-images" / defect_id
    if not folder.resolve().is_relative_to(root.resolve()):
        raise ValueError("图片目录不属于当前批次")
    folder.mkdir(parents=True, exist_ok=True)
    paths = []
    for index, ref in enumerate([*embedded, *refs], 1):
        try:
            if index <= len(embedded):
                with ZipFile(source) as archive, archive.open(ref) as stream:
                    data = stream.read(MAX_ATTACHMENT_BYTES + 1)
            else:
                data = _read_source(ref, source, work)
            if len(data) > MAX_ATTACHMENT_BYTES:
                raise ValueError("图片超过 32 MiB")
            ext = sniff_image(data)
            if not ext or ext == "tiff" or len(data) < 16:
                raise ValueError("未识别为可用截图，请提供 PNG、JPEG、GIF、BMP 或 WebP")
            path = folder / f"{hashlib.sha256(data).hexdigest()}.{ext}"
            if not path.resolve().is_relative_to(folder.resolve()):
                raise ValueError("图片路径超出本票目录")
            if not path.is_file() or path.read_bytes() != data:
                with NamedTemporaryFile(dir=folder, delete=False) as tmp:
                    tmp.write(data)
                Path(tmp.name).replace(path)
            paths.append(path.resolve().as_posix())
        except (KeyError, OSError, ValueError, BadZipFile, RuntimeError) as exc:
            raise ValueError(f"第 {index} 张图片读取失败：{exc}") from exc
    return list(dict.fromkeys(paths))

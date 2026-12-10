"""把票面截图链接落到 ``{work_dir}/.bugfix-runs/attachments/{defectId}/`` 并改写 ``attachmentRefs``。

为什么在 Agent-1 做：截图是定位证据，而下游 Agent-3 把 ``attachmentRefs`` 当
``Path(work_dir)/ref`` 读（``platform/bugfix_platform/agents/analyst/attempt.py``），
URL 在那里永远读不到。让模型自己 curl 也不可靠——一次真实运行里模型直接假定
「需要登录」而一张图都没下。下载是机械活，放进可执行文件才能复现。

目录沿用平台的 ``.bugfix-runs``（复数）：平台在 ``cartographer/architecture.py``、
``cartographer/match.py``、``workspace_fingerprint.py`` 按这个名字跳过扫描，目录
自带 ``.gitignore``，截图因此不会进代码搜索，也不会改变仓的 source digest。
Agent-1 与平台禁止互相 import，所以这里复刻 ``platform/bugfix_platform/run_artifacts.py``
的约定；``attachments/`` 这一层是为了不和 ``{runId}`` 目录抢命名空间。
"""

from __future__ import annotations

import re
import shutil
import subprocess
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from bugfix_contracts.defect_batch import DefectBatch, validate_defect_batch

RUNS_DIR_NAME = ".bugfix-runs"
ATTACHMENTS_DIR_NAME = "attachments"
MAX_ATTACHMENT_BYTES = 32 * 1024 * 1024
DEFAULT_TIMEOUT = 60.0

# 与 platform/bugfix_platform/run_artifacts.py 保持一致：git 与 ripgrep 都别看见这里。
_GITIGNORE = (
    "# bug-fix run artifacts: local only. Ignored by git and by ripgrep (Claude Code Grep),\n"
    "# so the run's own transcripts never show up in code search results.\n"
    "*\n"
    "!.gitignore\n"
)

IMAGE_EXTS = ("png", "jpg", "gif", "bmp", "webp", "tiff")
_UNSAFE_SEGMENT_RE = re.compile(r"[^A-Za-z0-9._-]+")
_MAX_SEGMENT_LEN = 120


class AttachmentFetchError(RuntimeError):
    """一次下载失败（网络、证书、HTTP 状态、非图片内容）。"""


@dataclass(frozen=True)
class AttachmentOutcome:
    """一条 ``attachmentRefs`` 的处理结果。"""

    defectId: str
    url: str
    status: str  # downloaded | existing | failed
    path: Optional[str] = None  # work_dir 相对 POSIX 路径
    error: Optional[str] = None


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


def safe_defect_dir(defect_id: str) -> str:
    """把 defectId 变成一个不会越出附件根的目录名。"""
    name = _UNSAFE_SEGMENT_RE.sub("_", (defect_id or "").strip()).strip("._")
    return name[:_MAX_SEGMENT_LEN] or "ticket"


def _stem(index: int, url: str) -> str:
    digest = f"{zlib.crc32(url.encode('utf-8')):08x}"
    return f"{index:02d}-{digest}"


def attachment_name(index: int, url: str, ext: str) -> str:
    """``01-3f9a2c1d.png``：链接序号 + URL 摘要。

    摘要让「已下载过」按 URL 认：导出换了链接而序号没变时，不会把上一次的截图
    当成这一次的证据。
    """
    return f"{_stem(index, url)}.{ext}"


def _is_http_url(ref: str) -> bool:
    return ref.strip().lower().startswith(("http://", "https://"))


def _is_stored_ref(ref: str) -> bool:
    """是否是本命令自己写下的路径（只有这些才值得回头查文件在不在）。"""
    return ref.replace("\\", "/").startswith(f"{RUNS_DIR_NAME}/{ATTACHMENTS_DIR_NAME}/")


def _fetch_with_curl(url: str, *, timeout: float, extra: tuple[str, ...] = ()) -> bytes:
    cmd = [
        "curl", "-fsSL",
        "--max-time", str(max(1, int(timeout))),
        "--max-filesize", str(MAX_ATTACHMENT_BYTES),
        *extra,
        url,
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=timeout + 15)
    except (OSError, subprocess.TimeoutExpired) as err:
        raise AttachmentFetchError(f"curl failed: {err}") from err
    if proc.returncode != 0:
        lines = proc.stderr.decode("utf-8", "replace").strip().splitlines()
        raise AttachmentFetchError(f"curl exit {proc.returncode}: {lines[-1] if lines else 'no stderr'}")
    data = proc.stdout
    if len(data) > MAX_ATTACHMENT_BYTES:
        raise AttachmentFetchError(f"attachment larger than {MAX_ATTACHMENT_BYTES} bytes")
    return data


def fetch_bytes(url: str, *, timeout: float = DEFAULT_TIMEOUT) -> bytes:
    """下载一个链接，返回字节。

    只走 ``curl``：交付包的 exe 故意排除了 ``ssl`` / ``_ssl``（``packaging/build.py`` 的
    ``AGENT1_PYINSTALLER_EXCLUDES``），塞回 OpenSSL 会把单文件 exe 撑过体积上限；而在
    本机这张证书链上，Python 的校验过不去、curl 能拿到图。证书校验不放松，只有吊销
    检查失败（CRYPT_E_NO_REVOCATION_CHECK）时退到 ``--ssl-revoke-best-effort``。
    """
    if not shutil.which("curl"):
        raise AttachmentFetchError(
            "curl not found on PATH; fetch-attachments needs curl (Windows 10+ ships curl.exe)"
        )
    try:
        return _fetch_with_curl(url, timeout=timeout)
    except AttachmentFetchError as err:
        text = str(err)
        if "CRYPT_E_NO_REVOCATION_CHECK" not in text and "revocation" not in text.lower():
            raise
        return _fetch_with_curl(url, timeout=timeout, extra=("--ssl-revoke-best-effort",))


def ensure_attachments_root(work_dir: str | Path) -> Path:
    """返回 ``{work_dir}/.bugfix-runs/attachments``，并保证 runs root 带 ``.gitignore``。

    ``work_dir`` 必须已经存在：它是下游 ``bugfix-platform run --work-dir`` 指向的
    目录，猜错地方会把截图写进无关目录。

    Raises:
        FileNotFoundError: ``work_dir`` 不存在。
    """
    work = Path(work_dir).resolve()
    if not work.is_dir():
        raise FileNotFoundError(f"work-dir does not exist: {work}")
    runs = work / RUNS_DIR_NAME
    runs.mkdir(parents=True, exist_ok=True)
    marker = runs / ".gitignore"
    if not marker.exists():
        try:
            marker.write_text(_GITIGNORE, encoding="utf-8")
        except OSError:
            pass
    root = runs / ATTACHMENTS_DIR_NAME
    root.mkdir(parents=True, exist_ok=True)
    return root


def _existing_image(ticket_dir: Path, index: int, url: str) -> Optional[Path]:
    stem = _stem(index, url)
    for ext in IMAGE_EXTS:
        candidate = ticket_dir / f"{stem}.{ext}"
        if not candidate.is_file():
            continue
        try:
            with candidate.open("rb") as handle:
                head = handle.read(32)
        except OSError:
            continue
        if sniff_image(head):
            return candidate
    return None


def fetch_attachments(
    batch: DefectBatch,
    work_dir: str | Path,
    *,
    fetch: Optional[Callable[[str], bytes]] = None,
    force: bool = False,
    timeout: float = DEFAULT_TIMEOUT,
) -> tuple[DefectBatch, list[AttachmentOutcome]]:
    """下载票面截图并把 ``attachmentRefs`` 改写成 work_dir 相对路径。

    已下载的截图复用（重跑不再请求），``force=True`` 才重下。下载失败或拿到的不是
    图片时**保留原 URL**，不写一个永远读不到的本地路径——下游会把读不到的一律记成
    未读附件，一个假路径比留 URL 更糟。

    Args:
        batch: 已校验的批次。
        work_dir: 下游工作目录（``bugfix-platform run --work-dir``）。
        fetch: 单链接下载器，缺省用 :func:`fetch_bytes`。
        force: 忽略已存在的截图，强制重下。
        timeout: 单个链接超时秒数。

    Returns:
        ``(改写并重新校验过的批次, 每条链接的结果)``。

    Raises:
        FileNotFoundError: ``work_dir`` 不存在。
        ValueError: 缺陷目录解析后跑出了附件根。
    """
    work = Path(work_dir).resolve()
    root = ensure_attachments_root(work)
    downloader = fetch or (lambda url: fetch_bytes(url, timeout=timeout))
    outcomes: list[AttachmentOutcome] = []
    tickets = []

    for ticket in batch.tickets:
        refs = list(ticket.attachmentRefs or [])
        if not refs:
            tickets.append(ticket)
            continue
        ticket_dir = root / safe_defect_dir(ticket.defectId)
        if not ticket_dir.resolve().is_relative_to(root.resolve()):
            raise ValueError(f"attachment dir escapes attachments root: {ticket.defectId!r}")
        new_refs: list[str] = []
        for index, ref in enumerate(refs, start=1):
            if not _is_http_url(ref):
                new_refs.append(ref)  # 已是本地路径或取不到的内部引用，原样保留
                if _is_stored_ref(ref) and not (work / ref).is_file():
                    # 上一轮写下的路径但文件没了：说出来，别让下游拿一个读不到的路径。
                    outcomes.append(AttachmentOutcome(ticket.defectId, ref, "failed",
                                                      error="stored screenshot missing"))
                continue
            stored = None if force else _existing_image(ticket_dir, index, ref)
            if stored is not None:
                outcomes.append(AttachmentOutcome(ticket.defectId, ref, "existing",
                                                  stored.relative_to(work).as_posix()))
                new_refs.append(stored.relative_to(work).as_posix())
                continue
            try:
                data = downloader(ref)
            except Exception as err:  # noqa: BLE001 - 任何下载错误都归一成一条失败记录
                outcomes.append(AttachmentOutcome(ticket.defectId, ref, "failed",
                                                  error=f"{type(err).__name__}: {err}"))
                new_refs.append(ref)
                continue
            ext = sniff_image(data)
            if ext is None:
                outcomes.append(AttachmentOutcome(ticket.defectId, ref, "failed",
                                                  error=f"not an image ({len(data)} bytes)"))
                new_refs.append(ref)
                continue
            ticket_dir.mkdir(parents=True, exist_ok=True)
            target = ticket_dir / attachment_name(index, ref, ext)
            tmp = ticket_dir / attachment_name(index, ref, "part")
            tmp.write_bytes(data)
            tmp.replace(target)
            for other in IMAGE_EXTS:  # 同一链接换了类型时，别留下两个候选
                stale = ticket_dir / attachment_name(index, ref, other)
                if stale != target and stale.is_file():
                    try:
                        stale.unlink()
                    except OSError:
                        pass
            rel = target.relative_to(work).as_posix()
            outcomes.append(AttachmentOutcome(ticket.defectId, ref, "downloaded", rel))
            new_refs.append(rel)
        tickets.append(ticket.model_copy(update={"attachmentRefs": new_refs or None}))

    updated = batch.model_copy(update={"tickets": tickets})
    return validate_defect_batch(updated.model_dump()), outcomes

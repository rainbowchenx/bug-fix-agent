"""Upload screenshots embedded in run logs to Langfuse's Media object storage.

v4 Media API flow (all best-effort, never blocks log shipping):

1. ``POST /api/public/media`` with content metadata → ``{mediaId, uploadUrl}``;
   ``uploadUrl`` is ``None`` when the project already stores identical content
   (deduplicated by content type + sha256).
2. ``PUT <uploadUrl>`` with the raw bytes (``x-amz-checksum-sha256`` header).
3. ``PATCH /api/public/media/<mediaId>`` records the upload status.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import urllib.request
from datetime import datetime, timezone
from typing import Any

from bugfix_platform.sdk.langfuse_export import LangfuseConfig

SUPPORTED_MEDIA_TYPES = ("image/png", "image/jpeg", "image/webp", "image/gif")
DEFAULT_MAX_BYTES = 25 * 1024 * 1024
_ALIASES = {"image/jpg": "image/jpeg"}


def media_token(media_type: str, media_id: str) -> str:
    return f"@@@langfuseMedia:type={media_type}|id={media_id}|source=bytes@@@"


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _default_max_bytes() -> int:
    raw = (os.environ.get("BUGFIX_LANGFUSE_MEDIA_MAX_BYTES") or "").strip()
    try:
        value = int(raw) if raw else DEFAULT_MAX_BYTES
    except ValueError:
        value = DEFAULT_MAX_BYTES
    return value if value > 0 else DEFAULT_MAX_BYTES


def normalize_media_type(content_type: str | None) -> str:
    value = (content_type or "").split(";")[0].strip().lower()
    return _ALIASES.get(value, value)


class LangfuseMedia:
    """Best-effort media uploader; counts outcomes in :meth:`stats`."""

    def __init__(self, config: LangfuseConfig, *, max_bytes: int | None = None, timeout: float = 20.0) -> None:
        self.config = config
        self.base_url = config.base_url.rstrip("/")
        self.max_bytes = max_bytes if max_bytes is not None else _default_max_bytes()
        self.timeout = timeout
        self._cache: dict[tuple[str, str], str] = {}
        self._counts = {"uploaded": 0, "reused": 0, "failed": 0, "skipped": 0}

    def stats(self) -> dict[str, int]:
        return dict(self._counts)

    def upload(self, trace_id: str, field: str, content_type: str, raw: bytes) -> str | None:
        media_type = normalize_media_type(content_type)
        if not raw or media_type not in SUPPORTED_MEDIA_TYPES or len(raw) > self.max_bytes:
            self._counts["skipped"] += 1
            return None
        digest = hashlib.sha256(raw).hexdigest()
        key = (media_type, digest)
        cached = self._cache.get(key)
        if cached:
            self._counts["reused"] += 1
            return cached
        try:
            media_id = self._create_and_upload(trace_id, field, media_type, raw)
        except Exception:  # noqa: BLE001 — media upload must never block log shipping
            self._counts["failed"] += 1
            return None
        if media_id is None:
            self._counts["failed"] += 1
            return None
        self._cache[key] = media_id
        return media_id

    def _create_and_upload(self, trace_id: str, field: str, media_type: str, raw: bytes) -> str | None:
        sha_b64 = base64.b64encode(hashlib.sha256(raw).digest()).decode("ascii")
        body = json.dumps({
            "traceId": trace_id,
            "contentType": media_type,
            "contentLength": len(raw),
            "sha256Hash": sha_b64,
            "field": field,
        }).encode("utf-8")
        request = urllib.request.Request(
            f"{self.base_url}/api/public/media", data=body, method="POST",
            headers={**self.config.auth_headers(), "Content-Type": "application/json", "Accept": "application/json"},
        )
        with urllib.request.urlopen(request, timeout=self.timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
        media_id = _media_id(payload)
        if not media_id:
            return None
        upload_url = payload.get("uploadUrl") if isinstance(payload, dict) else None
        if not upload_url:
            self._counts["reused"] += 1
            return media_id
        put = urllib.request.Request(
            str(upload_url), data=raw, method="PUT",
            headers={"Content-Type": media_type, "x-amz-checksum-sha256": sha_b64},
        )
        with urllib.request.urlopen(put, timeout=self.timeout) as response:
            status = int(getattr(response, "status", 200) or 200)
            response.read()
        if status not in (200, 201, 204):
            return None
        self._patch_status(media_id, status)
        self._counts["uploaded"] += 1
        return media_id

    def _patch_status(self, media_id: str, status: int) -> None:
        body = json.dumps({
            "uploadedAt": _now_iso(),
            "uploadHttpStatus": status,
            "uploadHttpError": None,
        }).encode("utf-8")
        request = urllib.request.Request(
            f"{self.base_url}/api/public/media/{media_id}", data=body, method="PATCH",
            headers={**self.config.auth_headers(), "Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                response.read()
        except Exception:  # noqa: BLE001 — status patch is advisory
            pass


def _media_id(payload: Any) -> str | None:
    if not isinstance(payload, dict):
        return None
    value = payload.get("mediaId") or payload.get("id")
    return str(value) if value else None

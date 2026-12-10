"""截图下载与 ``attachmentRefs`` 改写。

覆盖的是三件会真的出错的事：模型不肯下载（所以下载必须在 exe 里）、响应头说谎
（irdmspro 回 ``application/force-download``）、以及失败时不能留下一个永远读不到的
本地路径。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from bugfix_agent1.cli import main as cli_main
from bugfix_agent1.defect_batch import attachments as att
from bugfix_contracts.defect_batch import BatchTicket, DefectBatch

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 64
JPEG = b"\xff\xd8\xff" + b"0" * 64
GIF = b"GIF89a" + b"0" * 64
BMP = b"BM" + b"0" * 64
WEBP = b"RIFF" + b"0000" + b"WEBP" + b"0" * 32
TIFF = b"II*\x00" + b"0" * 32
HTML = b"<html>please login</html>"


def _ticket(**kwargs) -> BatchTicket:
    data = {
        "defectId": "D1",
        "title": "【访客】卡片没有显示被访人",
        "pool": "strict",
        "clusterId": "hc::visitor::_untagged::unclear",
        "testModule": "visitor",
        "titleTag": "_untagged",
        "intent": "unclear",
        "intentSource": "heuristic",
        "intentConfidence": "low",
        "expectQuality": "inferred",
        "observed": "卡片里没有被访人",
        "expected": "显示被访人",
        "status": "Open",
    }
    data.update(kwargs)
    return BatchTicket.model_validate(data)


def _batch(*tickets: BatchTicket) -> DefectBatch:
    return DefectBatch.model_validate(
        {
            "schemaVersion": "0.4.0",
            "productLine": "hc",
            "posture": "beta",
            "generatedAt": "2026-12-10T00:00:00Z",
            "funnel": {"total": len(tickets)},
            "clusters": [],
            "tickets": [t.model_dump() for t in tickets],
        }
    )


def _work_dir(tmp_path: Path) -> Path:
    work = tmp_path / "repo"
    work.mkdir()
    return work


# ── 文件头识别 ──────────────────────────────────────────────────


@pytest.mark.parametrize(
    "data,ext",
    [(PNG, "png"), (JPEG, "jpg"), (GIF, "gif"), (BMP, "bmp"), (WEBP, "webp"), (TIFF, "tiff")],
)
def test_sniff_image_reads_file_header(data, ext):
    assert att.sniff_image(data) == ext


def test_sniff_image_rejects_login_page():
    assert att.sniff_image(HTML) is None


# ── 下载与改写 ──────────────────────────────────────────────────


def test_downloads_and_rewrites_refs_to_work_dir_relative_paths(tmp_path):
    work = _work_dir(tmp_path)
    batch = _batch(_ticket(attachmentRefs=["https://x/1", "https://x/2"]))
    payloads = {"https://x/1": PNG, "https://x/2": JPEG}

    updated, outcomes = att.fetch_attachments(batch, work, fetch=payloads.__getitem__)

    first = att.attachment_name(1, "https://x/1", "png")
    second = att.attachment_name(2, "https://x/2", "jpg")
    assert [o.status for o in outcomes] == ["downloaded", "downloaded"]
    assert updated.tickets[0].attachmentRefs == [
        f".bugfix-runs/attachments/D1/{first}",
        f".bugfix-runs/attachments/D1/{second}",
    ]
    assert (work / ".bugfix-runs/attachments/D1" / first).read_bytes() == PNG
    assert (work / ".bugfix-runs/attachments/D1" / second).read_bytes() == JPEG


def test_runs_root_gets_gitignore(tmp_path):
    work = _work_dir(tmp_path)
    att.fetch_attachments(_batch(_ticket()), work, fetch=lambda url: PNG)
    marker = work / ".bugfix-runs/.gitignore"
    assert marker.is_file()
    assert "*" in marker.read_text(encoding="utf-8").splitlines()


def test_failed_download_keeps_url(tmp_path):
    work = _work_dir(tmp_path)
    batch = _batch(_ticket(attachmentRefs=["https://x/1"]))

    def boom(url):
        raise att.AttachmentFetchError("curl exit 22: HTTP 403")

    updated, outcomes = att.fetch_attachments(batch, work, fetch=boom)

    assert outcomes[0].status == "failed"
    assert "403" in (outcomes[0].error or "")
    assert updated.tickets[0].attachmentRefs == ["https://x/1"]
    assert not (work / ".bugfix-runs/attachments/D1").exists()


def test_non_image_response_keeps_url(tmp_path):
    work = _work_dir(tmp_path)
    batch = _batch(_ticket(attachmentRefs=["https://x/1"]))

    updated, outcomes = att.fetch_attachments(batch, work, fetch=lambda url: HTML)

    assert outcomes[0].status == "failed"
    assert "not an image" in (outcomes[0].error or "")
    assert updated.tickets[0].attachmentRefs == ["https://x/1"]


def test_existing_screenshot_is_reused_without_downloading(tmp_path):
    work = _work_dir(tmp_path)
    batch = _batch(_ticket(attachmentRefs=["https://x/1"]))
    att.fetch_attachments(batch, work, fetch=lambda url: PNG)

    def must_not_run(url):
        raise AssertionError("second run must not re-download")

    updated, outcomes = att.fetch_attachments(batch, work, fetch=must_not_run)

    assert outcomes[0].status == "existing"
    assert updated.tickets[0].attachmentRefs == [
        f".bugfix-runs/attachments/D1/{att.attachment_name(1, 'https://x/1', 'png')}"
    ]


def test_changed_link_at_same_index_is_not_reused(tmp_path):
    """导出换了链接而序号没变时，不能把上一次的截图当这一次的证据。"""
    work = _work_dir(tmp_path)
    att.fetch_attachments(
        _batch(_ticket(attachmentRefs=["https://x/old"])), work, fetch=lambda url: PNG
    )

    updated, outcomes = att.fetch_attachments(
        _batch(_ticket(attachmentRefs=["https://x/new"])), work, fetch=lambda url: JPEG
    )

    assert outcomes[0].status == "downloaded"
    assert updated.tickets[0].attachmentRefs == [
        f".bugfix-runs/attachments/D1/{att.attachment_name(1, 'https://x/new', 'jpg')}"
    ]
    stored = work / ".bugfix-runs/attachments/D1" / att.attachment_name(1, "https://x/new", "jpg")
    assert stored.read_bytes() == JPEG


def test_force_redownloads_and_replaces_other_extension(tmp_path):
    work = _work_dir(tmp_path)
    batch = _batch(_ticket(attachmentRefs=["https://x/1"]))
    att.fetch_attachments(batch, work, fetch=lambda url: PNG)

    updated, outcomes = att.fetch_attachments(batch, work, fetch=lambda url: JPEG, force=True)

    assert outcomes[0].status == "downloaded"
    assert updated.tickets[0].attachmentRefs == [
        f".bugfix-runs/attachments/D1/{att.attachment_name(1, 'https://x/1', 'jpg')}"
    ]
    assert not (work / ".bugfix-runs/attachments/D1" / att.attachment_name(1, "https://x/1", "png")).exists()


def test_non_http_refs_are_left_alone(tmp_path):
    work = _work_dir(tmp_path)
    batch = _batch(_ticket(attachmentRefs=["blob:hik://x", "docs/shot.png"]))

    updated, outcomes = att.fetch_attachments(batch, work, fetch=lambda url: PNG)

    assert outcomes == []
    assert updated.tickets[0].attachmentRefs == ["blob:hik://x", "docs/shot.png"]


def test_missing_stored_screenshot_is_reported(tmp_path):
    work = _work_dir(tmp_path)
    batch = _batch(_ticket(attachmentRefs=["https://x/1"]))
    updated, _ = att.fetch_attachments(batch, work, fetch=lambda url: PNG)
    (work / updated.tickets[0].attachmentRefs[0]).unlink()

    again, outcomes = att.fetch_attachments(updated, work, fetch=lambda url: PNG)

    assert outcomes[0].status == "failed"
    assert "missing" in (outcomes[0].error or "")
    assert again.tickets[0].attachmentRefs == updated.tickets[0].attachmentRefs


def test_defect_id_cannot_escape_attachments_root(tmp_path):
    work = _work_dir(tmp_path)
    batch = _batch(_ticket(defectId="../../evil", attachmentRefs=["https://x/1"]))

    updated, _ = att.fetch_attachments(batch, work, fetch=lambda url: PNG)

    stored = work / ".bugfix-runs/attachments/evil" / att.attachment_name(1, "https://x/1", "png")
    assert stored.is_file()
    assert updated.tickets[0].attachmentRefs == [
        f".bugfix-runs/attachments/evil/{att.attachment_name(1, 'https://x/1', 'png')}"
    ]
    assert not (tmp_path / "evil").exists()


def test_work_dir_must_exist(tmp_path):
    with pytest.raises(FileNotFoundError):
        att.fetch_attachments(_batch(_ticket()), tmp_path / "missing", fetch=lambda url: PNG)


# ── 下载器：curl 优先，吊销检查失败时退一次 ──────────────────────


class _Proc:
    def __init__(self, returncode: int, stdout: bytes = b"", stderr: bytes = b""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def test_curl_revocation_error_retries_best_effort(monkeypatch):
    calls: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        if "--ssl-revoke-best-effort" not in cmd:
            return _Proc(60, stderr=b"curl: (60) schannel: CRYPT_E_NO_REVOCATION_CHECK")
        return _Proc(0, stdout=PNG)

    monkeypatch.setattr(att.shutil, "which", lambda name: "curl")
    monkeypatch.setattr(att.subprocess, "run", fake_run)

    assert att.fetch_bytes("https://x/1", timeout=5) == PNG
    assert len(calls) == 2
    assert calls[1][-2:] == ["--ssl-revoke-best-effort", "https://x/1"]


def test_curl_other_error_is_not_retried(monkeypatch):
    calls: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        return _Proc(22, stderr=b"curl: (22) The requested URL returned error: 403")

    monkeypatch.setattr(att.shutil, "which", lambda name: "curl")
    monkeypatch.setattr(att.subprocess, "run", fake_run)

    with pytest.raises(att.AttachmentFetchError):
        att.fetch_bytes("https://x/1", timeout=5)
    assert len(calls) == 1


def test_missing_curl_raises_a_clear_error(monkeypatch):
    monkeypatch.setattr(att.shutil, "which", lambda name: None)
    with pytest.raises(att.AttachmentFetchError) as err:
        att.fetch_bytes("https://x/1", timeout=5)
    assert "curl not found" in str(err.value)


# ── CLI ────────────────────────────────────────────────────────


def _write_batch(tmp_path: Path, batch: DefectBatch) -> Path:
    path = tmp_path / "defect-batch.json"
    path.write_text(batch.model_dump_json(indent=2), encoding="utf-8")
    return path


def test_cli_rewrites_batch_file(tmp_path, monkeypatch, capsys):
    work = _work_dir(tmp_path)
    batch_path = _write_batch(
        tmp_path, _batch(_ticket(attachmentRefs=["https://x/1", "https://x/2"]))
    )
    monkeypatch.setattr(att, "fetch_bytes", lambda url, timeout=60.0: PNG)

    code = cli_main(["fetch-attachments", "--batch", str(batch_path), "--work-dir", str(work)])

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["downloaded"] == 2
    assert payload["failed"] == []
    stored = json.loads(batch_path.read_text(encoding="utf-8"))
    assert stored["tickets"][0]["attachmentRefs"] == [
        f".bugfix-runs/attachments/D1/{att.attachment_name(1, 'https://x/1', 'png')}",
        f".bugfix-runs/attachments/D1/{att.attachment_name(2, 'https://x/2', 'png')}",
    ]


def test_cli_reports_failed_links_and_exits_1(tmp_path, monkeypatch, capsys):
    work = _work_dir(tmp_path)
    batch_path = _write_batch(tmp_path, _batch(_ticket(attachmentRefs=["https://x/1"])))

    def boom(url, timeout=60.0):
        raise att.AttachmentFetchError("curl exit 22: HTTP 403")

    monkeypatch.setattr(att, "fetch_bytes", boom)

    code = cli_main(["fetch-attachments", "--batch", str(batch_path), "--work-dir", str(work)])

    assert code == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert payload["failed"][0]["url"] == "https://x/1"


def test_cli_missing_work_dir_exits_2(tmp_path, capsys):
    batch_path = _write_batch(tmp_path, _batch(_ticket()))

    code = cli_main(
        ["fetch-attachments", "--batch", str(batch_path), "--work-dir", str(tmp_path / "nope")]
    )

    assert code == 2
    assert json.loads(capsys.readouterr().out)["ok"] is False


def test_cli_writes_to_out_when_given(tmp_path, monkeypatch):
    work = _work_dir(tmp_path)
    batch_path = _write_batch(tmp_path, _batch(_ticket(attachmentRefs=["https://x/1"])))
    out_path = tmp_path / "out" / "defect-batch.json"
    monkeypatch.setattr(att, "fetch_bytes", lambda url, timeout=60.0: PNG)

    code = cli_main([
        "fetch-attachments", "--batch", str(batch_path),
        "--work-dir", str(work), "--out", str(out_path),
    ])

    assert code == 0
    assert out_path.is_file()
    # 原文件保持规则产出的样子
    assert json.loads(batch_path.read_text(encoding="utf-8"))["tickets"][0]["attachmentRefs"] == [
        "https://x/1"
    ]

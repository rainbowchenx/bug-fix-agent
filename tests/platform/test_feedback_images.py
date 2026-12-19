import base64
import json
from pathlib import Path

import pytest
from openpyxl import load_workbook
from openpyxl.drawing.image import Image

from bugfix_platform.agents.analyst import feedback_images as images
from bugfix_platform.agents.analyst.feedback_workbook import read_feedback_workbook
from bugfix_platform.sdk.screenshots import ticket_screenshots
from bugfix_platform.workflow.resume import resume_feedback_workbook
from tests.platform.test_workbook_resume import _place_run, _report, _ticket

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jRZkAAAAASUVORK5CYII="
)


class Screenshot(Image):
    """Write a real XLSX drawing without needing Pillow on the build machine."""
    width = height = 1
    format = "png"

    def __init__(self, data):
        self.data = data

    def _data(self):
        return self.data


@pytest.fixture
def batch(tmp_path):
    work = tmp_path / "repo"
    root = _place_run(work, "run", ["D1", "D2"], "batch")
    path = tmp_path / "user.xlsx"
    path.write_bytes((root / "defect-feedback.xlsx").read_bytes())
    return work, root, path


def test_pasted_only_multiple_images_content_dedup_and_retry(batch, monkeypatch):
    work, root, path = batch
    calls = []

    def analyst(**kwargs):
        assert kwargs["ticket_ids"] == ["D1"]
        revision = kwargs["revisions"]["D1"]
        refs = ticket_screenshots(work, revision.attachments)
        calls.append([Path(ref).read_bytes() for ref in refs])
        return _report([] if len(calls) == 1 else [_ticket("D1")], work)

    monkeypatch.setattr("bugfix_platform.agents.analyst.run.run_analyst", analyst)

    def paste(extra):
        book = load_workbook(next(root.glob("*-r1.xlsx")))
        for data in (PNG, PNG + extra):
            book.active.add_image(Screenshot(data), "I2")
        book.save(path)

    paste(b"two")
    assert resume_feedback_workbook(root, path, execute=True).failed
    retry = next(root.glob("*-r2.xlsx"))
    assert len(read_feedback_workbook(retry).rows[0].image_refs) == 2
    assert resume_feedback_workbook(root, retry, execute=True).processed == ["D1"]
    assert calls == [[PNG, PNG + b"two"]] * 2
    assert not resume_feedback_workbook(root, path, execute=True).processed
    assert len(calls) == 2
    paste(b"changed")
    assert resume_feedback_workbook(root, path, execute=True).processed == ["D1"]
    assert calls[-1][:2] == [PNG, PNG + b"changed"]
    assert "补充图片 2 张" in load_workbook(next(root.glob("*-r4.xlsx"))).active["G2"].value


def test_mixed_paths_url_and_text_prioritize_new_screenshots(batch, monkeypatch):
    work, root, path = batch
    (path.parent / "截图.png").write_bytes(PNG)
    local = work / "local.png"
    local.write_bytes(PNG + b"2")
    book = load_workbook(path)
    book.active["H2"] = "对比两次效果"
    book.active["I2"] = f"截图.png\n{local}\nhttps://example.org/view?id=1"
    book.active["I3"] = "已上传截图"
    book.active["I3"].hyperlink = "https://example.org/other.png"
    book.save(path)
    original = root / "defect-batch.json"
    batch_data = json.loads(original.read_text(encoding="utf8"))
    batch_data["tickets"][0]["attachmentRefs"] = ["old.png"]
    original.write_text(json.dumps(batch_data), encoding="utf8")
    (work / "old.png").write_bytes(PNG + b"old")
    urls = []

    def get(url):
        urls.append(url)
        return PNG + b"3"

    def analyst(**kwargs):
        revision = kwargs["revisions"]["D1"]
        assert revision.feedbackText == "对比两次效果"
        assert [Path(p).read_bytes() for p in ticket_screenshots(work, revision.attachments)] == [
            PNG, PNG + b"2", PNG + b"3",
        ]
        return _report([_ticket("D1"), _ticket("D2")], work)

    monkeypatch.setattr(images, "_download", get)
    monkeypatch.setattr("bugfix_platform.agents.analyst.run.run_analyst", analyst)
    assert resume_feedback_workbook(root, path, execute=True).processed == ["D1", "D2"]
    assert urls == ["https://example.org/view?id=1", "https://example.org/other.png"]


@pytest.mark.parametrize("bad", ["missing.png", "bad.png", "../outside.png", "https://127.0.0.1/p",
                                  "1\n2\n3\n4", "=DISPIMG(1)", "wrong_column"])
def test_bad_image_does_not_consume_partial_feedback(batch, monkeypatch, bad):
    work, root, path = batch
    book = load_workbook(path)
    book.active["H2"] = "需要看图"
    book.active["H3"] = "只看文字"
    (path.parent / "bad.png").write_bytes(b"<html>login</html>")
    if bad == "wrong_column":
        book.active.add_image(Screenshot(PNG), "H2")
    else:
        book.active["I2"] = bad
    book.save(path)

    def analyst(**kwargs):
        assert kwargs["ticket_ids"] == ["D2"]
        return _report([_ticket("D2")], work)

    monkeypatch.setattr("bugfix_platform.agents.analyst.run.run_analyst", analyst)
    result = resume_feedback_workbook(root, path, execute=True)
    assert result.processed == ["D2"]
    assert result.row_errors[0]["defectId"] == "D1"
    assert not (root / "defects/D1/feedback-latest.json").exists()


def test_old_text_template_still_readable(batch):
    _, _, path = batch
    book = load_workbook(path)
    book["_meta"]["B1"] = "1"
    book.active.delete_cols(9)
    book.active["H2"] = "旧版"
    book.save(path)
    parsed = read_feedback_workbook(path)
    assert not parsed.errors and parsed.rows[0].feedback == "旧版"


def test_download_pins_address_and_rechecks_redirect(monkeypatch):
    from io import BytesIO
    from unittest.mock import Mock

    connection = Mock()
    connection.getresponse.return_value.status = 200
    connection.getresponse.return_value.read.return_value = PNG
    factory = Mock(return_value=connection)
    monkeypatch.setattr(images.http.client, "HTTPSConnection", factory)
    monkeypatch.setattr(images.socket, "getaddrinfo", lambda host, port, **kwargs: [
        (None, None, None, None, ("93.184.216.34" if host == "example.org" else "127.0.0.1", port)),
    ])
    connect = Mock(return_value=BytesIO())
    monkeypatch.setattr(images.socket, "create_connection", connect)
    assert images._download("https://example.org/image?q=1") == PNG
    connection._create_connection(("example.org", 443), 10, None)
    connect.assert_called_once_with(("93.184.216.34", 443), 10, None)
    connection.getresponse.return_value.status = 302
    connection.getresponse.return_value.getheader.return_value = "https://localhost/image"
    with pytest.raises(ValueError, match="内网"):
        images._download("https://example.org/image")
    assert factory.call_count == 2

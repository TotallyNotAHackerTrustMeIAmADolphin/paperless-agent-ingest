import json

import anyio
import pymupdf
import pytest
from mcp import Client

from pipeline import mcp_server


def _pdf(path, pages):
    path.parent.mkdir(parents=True)
    doc = pymupdf.open()
    for text in pages:
        doc.new_page().insert_text((72, 72), text)
    doc.save(path)


@pytest.fixture
def work(tmp_path, monkeypatch):
    monkeypatch.setattr(mcp_server, "PROCESSED", tmp_path / "processed")
    monkeypatch.setattr(mcp_server, "CLASSIFICATIONS", tmp_path / "classifications.json")
    _pdf(tmp_path / "processed" / "7" / "ocr.pdf", ["eins", "zwei", "drei"])
    return tmp_path


def _call(name, args):
    async def go():
        async with Client(mcp_server.mcp) as c:
            return await c.call_tool(name, args)

    return anyio.run(go)


def test_tools_listed_with_write_annotations():
    async def go():
        async with Client(mcp_server.mcp) as c:
            return {t.name: t for t in (await c.list_tools()).tools}

    tools = anyio.run(go)
    assert {"fetch", "prepare", "apply", "split_pdf", "write_classifications", "render_page"} <= set(tools)
    assert tools["apply"].annotations.destructive_hint
    assert tools["report"].annotations.read_only_hint


def test_split_then_classify(work):
    r = _call("split_pdf", {"key": "7", "ranges": [[0, 0], [1, 2]], "out_keys": ["7a", "7b"]})
    assert not r.is_error, r.content
    assert pymupdf.open(work / "processed" / "7b" / "ocr.pdf").page_count == 2

    entry = {"doc_id": "7a", "source_doc_id": 7, "title": "Brief (X) - 01.02.2026", "tags": ["Wohnen"], "created": "2026-02-01"}
    assert not _call("write_classifications", {"entries": [entry]}).is_error
    assert json.loads((work / "classifications.json").read_text(encoding="utf-8")) == [entry]


def test_rejects_bad_input(work):
    assert _call("get_content", {"key": "../7"}).is_error
    assert _call("assemble_pages", {"key": "7", "pages": [0], "out_key": "7"}).is_error  # would overwrite
    bad_date = {"doc_id": "7", "title": "t", "created": "01.02.2026"}
    assert _call("write_classifications", {"entries": [bad_date]}).is_error
    assert _call("write_classifications", {"entries": [{**bad_date, "doc_id": "9", "created": "2026-02-01"}]}).is_error
    assert not (work / "classifications.json").exists()


def test_render_page_returns_png(work):
    r = _call("render_page", {"key": "7", "page": 1, "dpi": 50})
    assert r.content[0].mime_type == "image/png"


def test_fill_form_writes_out_key_and_rejects_incomplete_ops(work):
    found = _call("find_label", {"key": "7", "page": 0, "text": "eins"}).structured_content["result"]
    x0, y0, x1, y1 = found["raw"]
    ops = [
        {"kind": "text", "page": 0, "x": x1 + 10, "y": y1 - 3, "text": "Max Mustermann"},
        {"kind": "centered", "page": 1, "rect": [100, 100, 300, 130], "text": "01.02.2026"},
        {"kind": "checkbox", "page": 2, "x": 72, "y": 200},
    ]
    r = _call("fill_form", {"key": "7", "out_key": "7f", "ops": ops})
    assert not r.is_error, r.content
    with pymupdf.open(work / "processed" / "7f" / "ocr.pdf") as filled:  # closed: Windows locks open files
        assert "Max Mustermann" in filled[0].get_text() and "01.02.2026" in filled[1].get_text()
    with pymupdf.open(work / "processed" / "7" / "ocr.pdf") as source:
        assert "Max" not in source[0].get_text()
    assert _call("fill_form", {"key": "7", "out_key": "7f", "ops": ops}).is_error is False  # re-fill overwrites
    assert _call("fill_form", {"key": "7", "out_key": "7g", "ops": [{"kind": "centered", "page": 0}]}).is_error
    assert _call("fill_form", {"key": "7", "out_key": "7", "ops": ops}).is_error


def test_adobe_sign_fields(work):
    fields = [{"page": 0, "rect": [72, 600, 272, 640]}, {"page": 0, "rect": [300, 600, 400, 620], "signer": 2, "kind": "date"}]
    r = _call("add_sign_fields", {"key": "7", "out_key": "7s", "fields": fields, "mode": "acrobat_sign"})
    assert not r.is_error, r.content
    with pymupdf.open(work / "processed" / "7s" / "ocr.pdf") as doc:
        names = sorted(w.field_name for w in doc[0].widgets())
    assert names == ["Dte2_es_:signer2:date", "Sig1_es_:signer1:signature"]
    assert _call("add_sign_fields", {"key": "7", "out_key": "7t", "fields": [{**fields[0], "kind": "stamp"}], "mode": "acrobat_sign"}).is_error


def test_acrobat_signature_fields(work):
    fields = [{"page": 2, "rect": [72, 600, 272, 640], "name": "Eingang"}]
    assert not _call("add_sign_fields", {"key": "7", "out_key": "7s", "fields": fields}).is_error
    with pymupdf.open(work / "processed" / "7s" / "ocr.pdf") as doc:
        (w,) = doc[2].widgets()
        assert (w.field_name, w.field_type) == ("Eingang", pymupdf.PDF_WIDGET_TYPE_SIGNATURE)
    assert _call("add_sign_fields", {"key": "7", "out_key": "7t", "fields": [{"page": 0, "rect": [1, 1, 50, 20]}]}).is_error


def test_setup_form_saves_urls_and_token(tmp_path, monkeypatch):
    import requests

    from pipeline import set_token

    stored = {}
    monkeypatch.setattr(set_token, "ENV", tmp_path / ".env")
    monkeypatch.setattr(set_token, "check", lambda url, token: None if token == "good" else "HTTP 401")
    monkeypatch.setattr(set_token, "store", lambda token: stored.setdefault("token", token))
    monkeypatch.setattr(set_token.keyring, "get_password", lambda *a: None)
    monkeypatch.setattr(set_token, "_reachable", lambda url: False)
    for k in ("PAPERLESS_URL_LOCAL", "PAPERLESS_URL_REMOTE"):
        monkeypatch.delenv(k, raising=False)

    form = set_token.SetupForm()
    assert requests.get(form.url.rsplit("/", 1)[0] + "/wrong").status_code == 404
    data = {"local": "http://localhost:8000/", "remote": "https://p.example.org", "token": "bad"}
    assert "Nothing saved" in requests.post(form.url, data=data).text
    assert "Nothing saved" in requests.post(form.url, data={**data, "local": "ftp://x", "token": "good"}).text
    assert not stored and not set_token.ENV.exists()
    assert "saved" in requests.post(form.url, data={**data, "token": "good"}).text
    assert form.wait(1)
    assert stored == {"token": "good"}
    env = set_token.ENV.read_text()
    assert "PAPERLESS_URL_LOCAL=http://localhost:8000\n" in env and "PAPERLESS_URL_REMOTE=https://p.example.org" in env


def test_get_content_page_range_and_cap(work):
    md = "".join(f"--- Page {n} of 3 ---\nText {n} " + "x" * 50 + "\n" for n in (1, 2, 3))
    (work / "processed" / "7" / "content.md").write_text(md, encoding="utf-8")
    text = lambda **a: _call("get_content", {"key": "7", **a}).content[0].text  # noqa: E731
    assert "Text 2" in text(first_page=2, last_page=2) and "Text 3" not in text(first_page=2, last_page=2)
    capped = text(max_chars=100)
    assert "Text 1" in capped and "Text 2" not in capped and "first_page=2" in capped


def test_advertised_schemas_have_no_null():
    async def go():
        async with Client(mcp_server.mcp) as c:
            return [t.input_schema for t in (await c.list_tools()).tools]

    assert '"null"' not in json.dumps(anyio.run(go))


def test_plan_entries_dry_run(tmp_path, monkeypatch):
    from pipeline import cli, client, tools

    monkeypatch.setattr(cli, "INBOX", tmp_path / "inbox")
    monkeypatch.setattr(cli, "PROCESSED", tmp_path / "processed")
    monkeypatch.setattr(cli, "REVIEW", tmp_path / "review")
    for key in ("5", "6a", "6b"):
        _pdf(tmp_path / "processed" / key / "ocr.pdf", [key])
    (tmp_path / "inbox" / "5").mkdir(parents=True)
    (tmp_path / "inbox" / "5" / "original.pdf").write_bytes((tmp_path / "processed" / "5" / "ocr.pdf").read_bytes())
    (tmp_path / "processed" / "8").mkdir()
    (tmp_path / "review").mkdir()
    entries = [
        {"doc_id": 5, "title": "A", "tags": ["Wohnen"], "correspondent": "Neu GmbH"},
        {"doc_id": "6a", "source_doc_id": 6, "title": "B", "tags": []},
        {"doc_id": "6b", "source_doc_id": 6, "title": "C", "tags": ["wohnen"]},
        {"doc_id": 8, "title": "D", "tags": []},
    ]
    (tmp_path / "review" / "classifications.json").write_text(json.dumps(entries), encoding="utf-8")
    monkeypatch.setattr(client, "list_tags", lambda: [{"id": 1, "name": "Wohnen"}])
    monkeypatch.setattr(client, "list_correspondents", lambda: [])
    monkeypatch.setattr(client, "list_document_types", lambda: [])
    monkeypatch.setattr(client, "get_document", lambda i: {"title": "old", "created": "2026-01-01", "correspondent": None,
                                                           "document_type": None, "tags": [1]})
    monkeypatch.setattr(client.session, "get", lambda url: type("R", (), {"status_code": 200})())
    p = tools.plan_entries()
    assert [e["action"] for e in p["entries"]] == [
        "patch metadata of 5", "upload as new document", "upload as new document", "skip (no ocr.pdf - entry FAILS)"]
    assert p["entries"][0]["current"]["tags"] == ["Wohnen"]
    assert p["would_create"] == {"correspondent": ["Neu GmbH"]}
    assert p["would_delete"] == [6]  # 5 is final, 8 fails


def test_crop_pages_to_content(work, monkeypatch):
    monkeypatch.setattr(mcp_server.ocr, "run_ocr", lambda src, dst: src.replace(dst))  # no tesseract in CI
    r = _call("crop_pages", {"key": "7", "crops": [{"page": 0}], "out_key": "7c", "dpi": 72})
    assert not r.is_error, r.content
    with pymupdf.open(work / "processed" / "7c" / "ocr.pdf") as doc:
        assert doc[0].rect.width < 100  # only the word "eins", not the whole A4 page

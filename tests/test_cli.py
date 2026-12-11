from pathlib import Path

from pipeline import cli


def test_local_key_is_never_numeric_and_ascii():
    key = cli.local_key(Path("Prüfungsordnung Master (WiSe 26-27).pdf"), "20261019")
    assert key == "local-20261019-prufungsordnung-master-wise-26-27"
    assert not key.isdigit()


def test_local_key_falls_back_for_symbol_only_names():
    assert cli.local_key(Path("___.pdf"), "20261019") == "local-20261019-file"


def test_consume_skips_dotfiles_and_files_still_being_written(tmp_path, monkeypatch):
    import os
    import time

    monkeypatch.setattr(cli, "CONSUME", tmp_path)
    old = time.time() - 60
    for name in (".gitkeep", "scan.pdf", "fresh.pdf"):
        (tmp_path / name).write_bytes(b"%PDF-1.4")
    os.utime(tmp_path / ".gitkeep", (old, old))
    os.utime(tmp_path / "scan.pdf", (old, old))
    assert [p.name for p in cli._consume_files()] == ["scan.pdf"]


def test_unsupported_type_is_reported_before_any_api_call(tmp_path):
    doc = tmp_path / "Antrag.docx"
    doc.write_bytes(b"PK")
    assert cli._stage_one(doc, "20261019") == ("unsupported", None)


def _split_setup(tmp_path, monkeypatch, entries, fail_perms=False):
    import json

    import requests

    monkeypatch.setattr(cli, "PROCESSED", tmp_path / "processed")
    monkeypatch.setattr(cli, "REVIEW", tmp_path / "review")
    monkeypatch.setattr(cli, "INBOX", tmp_path / "inbox")
    cli.REVIEW.mkdir()
    for e in entries:
        (cli.PROCESSED / e["doc_id"]).mkdir(parents=True)
        (cli.PROCESSED / e["doc_id"] / "ocr.pdf").write_bytes(b"%PDF")
    (cli.REVIEW / "classifications.json").write_text(json.dumps(entries), encoding="utf-8")

    log = []
    new_ids = iter([101, 102])
    perms = {"view": {"users": [7], "groups": []}, "change": {"users": [], "groups": []}}
    c = cli.client
    monkeypatch.setattr(cli, "_resolve_fields", lambda entry: {"title": entry["title"], "tags": []})
    monkeypatch.setattr(c, "upload_document", lambda *a, **k: "task")
    monkeypatch.setattr(cli, "_wait_for_task", lambda t: next(new_ids))
    monkeypatch.setattr(c, "get_document", lambda i: {"tags": [], "owner": 1})
    monkeypatch.setattr(c, "get_permissions", lambda i: log.append(("get_perms", i)) or {"owner": 7, "permissions": perms})
    monkeypatch.setattr(c, "get_user_id", lambda name: {"private": 9}[name])

    def set_perms(ids, owner, p):
        if fail_perms:
            raise requests.exceptions.HTTPError("403")
        log.append(("set", ids, owner, p))

    monkeypatch.setattr(c, "set_permissions", set_perms)

    class _R:
        status_code = 200

    monkeypatch.setattr(c.session, "get", lambda url: _R())
    monkeypatch.setattr(c, "delete_document", lambda i: log.append(("delete", i)))
    return log, perms


def test_split_parts_get_source_owner_and_override_before_delete(tmp_path, monkeypatch, capsys):
    entries = [
        {"doc_id": "5a", "source_doc_id": 5, "title": "a"},
        {"doc_id": "5b", "source_doc_id": 5, "title": "b", "owner": "private"},
    ]
    log, perms = _split_setup(tmp_path, monkeypatch, entries)

    cli.apply()

    assert log == [("get_perms", 5), ("set", [101], 7, perms), ("set", [102], 9, perms), ("delete", 5)]
    out = capsys.readouterr().out
    assert "new document 101 ('a'), owner 7" in out and "new document 102 ('b'), owner 9" in out


def test_split_part_fails_and_source_kept_when_permissions_fail(tmp_path, monkeypatch, capsys):
    entries = [
        {"doc_id": "5a", "source_doc_id": 5, "title": "a"},
        {"doc_id": "5b", "source_doc_id": 5, "title": "b"},
    ]
    log, _ = _split_setup(tmp_path, monkeypatch, entries, fail_perms=True)

    cli.apply()

    assert ("delete", 5) not in log
    assert not (cli.PROCESSED / "5a" / "ocr.uploaded.pdf").exists()
    assert "NOT deleting original 5" in capsys.readouterr().out

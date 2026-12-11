import sys

from pipeline import cli, config, preflight


def test_prompt_built_from_stage_results(monkeypatch, capsys):
    results = {"stage": ["local-20261211-scan"], "fetch": [{"id": 5, "title": "Brief", "status": "fetched"}],
               "prepare": [5]}
    monkeypatch.setattr(cli, "run", lambda name, *a: results[name])
    monkeypatch.setattr(config, "resolve_url", lambda: ("http://p", "test"))
    monkeypatch.setattr(sys, "argv", ["preflight", "--dry-run"])
    assert preflight.main() == 0
    out = capsys.readouterr().out
    assert "1 untouched document(s): 5 Brief" in out
    assert "local-20261211-scan" in out and "with failures: 5" in out

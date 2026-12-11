"""Runs before the agent session: all deterministic startup checks and stages, then starts the
agent with a prompt that already says what was found. Saves the tokens an agent would spend on
connection checks, `fetch` and `prepare`.

Usage: python -m pipeline.preflight [--dry-run]   (agent command: $AGENT, default `claude`)

Picks local vs. remote Paperless URL, checks the token, runs `stage`, `fetch`, then `prepare`. With 0
untouched documents it starts the agent without a prompt (an empty session for questions). Exit codes: 0 done/started, 2 setup
problem (URL, token, unreachable), 3 a stage failed.
"""
import os
import shlex
import shutil
import subprocess
import sys

BASE_PROMPT = "Read docs/playbook.md and carry out the ingest run it describes (P1), completely."


def _agent(*prompt: str) -> int:
    agent = shlex.split(os.environ.get("AGENT", "claude"))
    agent[0] = shutil.which(agent[0]) or agent[0]  # claude is claude.cmd on Windows
    return subprocess.call(agent + list(prompt))


def main() -> int:
    from pipeline import config

    sys.stdout.reconfigure(errors="replace")  # document titles vs. a cp1252 console
    try:
        url, why = config.resolve_url()
        config.get_token()
    except Exception as e:  # missing .env entry, no keyring entry, no keyring backend
        print(f"preflight: {e}")
        return 2
    os.environ["PAPERLESS_URL"] = url  # the agent and its MCP server skip the probe
    print(f"preflight: Paperless via {why}: {url}")

    import requests

    from pipeline import cli  # after PAPERLESS_URL is set: client reads it at import

    try:
        staged = cli.run("stage")  # local intake from consume/, a no-op when empty
        docs = cli.run("fetch")
    except (requests.ConnectionError, requests.Timeout) as e:
        print(f"preflight: Paperless unreachable: {e}")
        return 2
    except Exception as e:  # incl. StageLocked
        print(f"preflight: {e}")
        return 3
    if not docs and not staged:
        print("preflight: 0 untouched documents, nothing to do, starting an empty agent session")
        return 0 if "--dry-run" in sys.argv else _agent()

    try:
        failed = cli.run("prepare")
        prepared = "`prepare` finished" + (f" with failures: {', '.join(map(str, failed))}" if failed else " cleanly")
    except Exception as e:
        print(f"preflight: prepare: {e}")
        prepared = f"`prepare` aborted ({e}), rerun it and read its output"
    summary = (
        f"Preflight already ran (do not repeat it): Paperless reached via {why} ({url}); `fetch` found "
        f"{len(docs)} untouched document(s): " + "; ".join(f"{d['id']} {d['title']}" for d in docs)
        + (f"; `stage` took in {len(staged)} local file(s): {', '.join(staged)}" if staged else "") + ". "
        + prepared
        + ". Continue at P1 step 2 (`report`, then read every content.md); the last `fetch` is still yours."
    )
    prompt = f"{BASE_PROMPT}\n\n{summary}"
    if "--dry-run" in sys.argv:
        print(prompt)
        return 0
    return _agent(prompt)


if __name__ == "__main__":
    sys.exit(main())

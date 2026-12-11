# paperless-agent-ingest

Clean up a [Paperless-ngx](https://docs.paperless-ngx.com/) archive full of unsorted scans with
a coding agent doing the reading.

The pipeline fetches every document that is still in the Paperless inbox, fixes it locally
(drops blank backs, straightens rotated pages, OCRs it, extracts the text page by page) and
writes a report. A coding agent (Claude Code, Codex, Cursor, Copilot, Gemini CLI, Aider, ...)
then reads the text, decides title, correspondent, document type, tags and date, splits bundled
scans and merges split ones, and the pipeline pushes the result back into Paperless as a new
file version of the same document. No LLM API call inside the pipeline, no separate classifier
to train: the agent you already use is the classifier.

```
Paperless inbox ──fetch──▶ work/inbox/<id>/original.pdf
                            │
                          prepare   (blank pages, rotation, OCR, per-page text, report)
                            │
                            ▼
                 work/processed/<id>/{fixed.pdf, ocr.pdf, content.md}
                 work/review/classification_report.json
                            │
                     the agent reads, splits, merges, decides
                            │
                            ▼
                 work/review/classifications.json
                            │
                          apply     (update_version / upload, PATCH metadata, leave inbox)
                            │
                            ▼
                     Paperless, classified
```

Built and tested against Paperless-ngx 3.1.0 and 3.2.1 (REST API v10, pinned in
`pipeline/client.py`).
German documents were the original use case, but nothing is German-specific except the
default OCR languages and title convention, both of which are configurable.

## Requirements

- Python 3.11 or newer
- [Tesseract](https://tesseract-ocr.github.io/) with the `osd` pack and every language in
  `OCR_LANGUAGES` (default `deu+eng`)
- [Ghostscript](https://ghostscript.com/) and poppler (`pdftoppm`) on `PATH` (used by ocrmypdf
  and pdf2image)
- A Paperless-ngx instance and an API token (Settings -> My Profile -> API Token)
- A coding agent that can read files and run shell commands in this directory, or any MCP
  client (see [MCP server](#mcp-server))

## Setup

```sh
git clone https://github.com/TotallyNotAHackerTrustMeIAmADolphin/paperless-agent-ingest
cd paperless-agent-ingest
python -m venv .venv
. .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env            # fill in the URL(s), then:
python -m pipeline.set_token    # API token into the OS keyring, not into .env
cp LOCAL.md.example LOCAL.md                     # optional: your instance's conventions
cp LOCAL_KNOWLEDGE.md.example LOCAL_KNOWLEDGE.md # optional: your correspondents/patterns
cp LOCAL_LOG.md.example LOCAL_LOG.md             # optional: incident log, read on demand only
python -m pipeline.check_connection
python -m pipeline.selftest     # exercises every write path with throwaway documents
```

### System packages

**Debian/Ubuntu**

```sh
sudo apt install tesseract-ocr tesseract-ocr-deu tesseract-ocr-eng tesseract-ocr-osd \
                 ghostscript poppler-utils
```

**macOS (Homebrew)**

```sh
brew install tesseract tesseract-lang ghostscript poppler
```

**Windows**

- Tesseract: `winget install --id UB-Mannheim.TesseractOCR -e`. The installer ships `eng`
  only. Put `deu.traineddata`, `eng.traineddata` and `osd.traineddata` (from
  [tessdata_fast](https://github.com/tesseract-ocr/tessdata_fast)) into a folder you own, copy
  Tesseract's `tessdata\configs` and `tessdata\tessconfigs` folders next to them, and set the
  user environment variable `TESSDATA_PREFIX` to that folder. Without the two config folders
  ocrmypdf fails with `TesseractConfigError: ... Can't open hocr`.
- Ghostscript: installer from
  [ghostpdl-downloads](https://github.com/ArtifexSoftware/ghostpdl-downloads/releases), then
  add its `bin` folder to `PATH`.
- poppler: `winget install poppler` (or any build that puts `pdftoppm.exe` on `PATH`).
- Environment changes reach only shells started afterwards.

### `.env`

| Variable          | Meaning                                                    |
|-------------------|------------------------------------------------------------|
| `PAPERLESS_URL_LOCAL`  | LAN base URL, used when its port answers (no trailing slash) |
| `PAPERLESS_URL_REMOTE` | Fallback base URL when the local one does not answer    |
| `PAPERLESS_URL`   | Optional override of both (preflight sets it for child processes) |
| `PAPERLESS_TOKEN` | Optional, headless only; normally the token is in the OS keyring (`python -m pipeline.set_token`) and wins last |
| `OCR_LANGUAGES`   | Tesseract language string for ocrmypdf, default `deu+eng`  |

## Running an ingest

Manually, stage by stage:

```sh
python -m pipeline.cli stage      # new files from consume/ (or: stage a.pdf scan.jpg), no raw upload
python -m pipeline.cli fetch      # inbox documents -> work/inbox/<id>/
python -m pipeline.cli prepare    # fix, OCR, extract text, write the report
python -m pipeline.cli report     # one block per document from that report
# ... the agent reads work/review/classification_report.json and work/processed/*/content.md,
#     splits/merges with pipeline.pdf_tools, writes work/review/classifications.json ...
python -m pipeline.cli apply      # push back to Paperless
# helpers: plan (dry run of apply), compare NEW OLD (same text as a filed document?), mark-duplicate NEW OLD
```

With an agent, unattended: `run_ingest.sh` (any agent with a CLI; set `AGENT`, default
`claude`) or `run_ingest.bat` (Claude Code on Windows). Both activate the venv and hand the
agent `docs/playbook.md`. For an agent without a CLI, open the repository in it and paste
that prompt.

The order of work, the tool for each step and what "finished" means are in `docs/playbook.md`,
which the agent reads first. The agent's rules live in `AGENTS.md`: the workflow, the classification rules (dates, names,
duplicates, missing pages, bundles), the pipeline reference and the Paperless behaviours the
pipeline depends on. `CLAUDE.md` just points at it. Everything specific to *your* instance and
*your* documents is gitignored and split across three files, so the agent isn't re-reading its
whole history on every run: `LOCAL.md` (standing conventions) and `LOCAL_KNOWLEDGE.md` (your
correspondents and document patterns) are read every run and are where the agent writes back
what it learns; `LOCAL_LOG.md` is a chronological incident log the agent only consults on
demand, not on every run.

## MCP server

`python -m pipeline.mcp_server` exposes the whole pipeline as an MCP server (stdio), so any MCP
client can drive it without writing Python snippets. `.mcp.json` registers it for Claude Code
when the repo is opened (start the client from the activated venv, or point `command` at
`.venv/bin/python` / `.venv\Scripts\python.exe`). Other clients: command `python`, args
`-m pipeline.mcp_server`, working directory this repo.

| Group | Tools |
|---|---|
| Setup / start | `setup` (local page for the local/remote address and the token), `preflight`, prompt `ingest` (playbook + LOCAL files) |
| Stages | `stage`, `fetch`, `prepare`, `plan_apply` (dry run: actions, current vs. proposed, creates, deletes), `apply` (same stage lock as the CLI) |
| Reading | `report`, `classification_report`, `get_content` (page range, size cap), `render_page` (PNG) |
| PDF edits | `split_pdf`, `assemble_pages`, `merge_pdfs`, `crop_pages` |
| Classifying | `list_names`, `write_classifications` (validated), `compare`, `mark_duplicate` |
| Forms | `find_label`, `detect_lines`, `fit_font_size`, `fill_form`, `add_sign_fields` (Acrobat signature fields, or Adobe Acrobat Sign field names) |

Documents are addressed by their folder key under `work/processed/`; PDF edits write to a new
key and never overwrite their source. Tools that write to Paperless (`apply`, `mark_duplicate`)
carry the MCP destructive hint; there is no raw delete/PATCH tool.

**Token.** `setup` opens a one-shot page on 127.0.0.1 (via MCP URL elicitation, or the browser)
that checks the token against Paperless and stores it in the OS keyring: Windows Credential
Manager, macOS Keychain, Linux Secret Service (GNOME Keyring/KWallet). The token never passes
through the chat. Headless Linux, containers and cloud sessions have no encrypted keyring: set
`PAPERLESS_TOKEN` and `PAPERLESS_URL_REMOTE` as environment variables/secrets there instead.

**Claude Code on the web (cloud).** Works if the environment can reach Paperless: set
`PAPERLESS_TOKEN` and `PAPERLESS_URL_REMOTE` (an address reachable from the internet, e.g.
behind a reverse proxy) as environment variables, allow that host in the environment's network
settings, and install the system packages in the setup script:

```sh
apt-get update && apt-get install -y tesseract-ocr tesseract-ocr-osd tesseract-ocr-deu ghostscript poppler-utils
pip install -r requirements.txt
```

`work/` lives in the cloud container and is gone with it; Paperless stays the source of truth.

## Filling in blank forms

Some inbox documents are not just scans to classify but blank forms - an onboarding
questionnaire, a self-disclosure form - that need answers written in before they go back into
Paperless. `pipeline/form_fill.py` overlays text, checkmarks and a signature onto a flat form (a
scanned image with an OCR text layer, or a born-digital layout with no fillable fields) without
hardcoding pixel coordinates by hand: `find_label` locates a field by its OCR text instead of a
guessed position, `fit_font_size`/`place_text` pick the largest font that still fits on one line,
`detect_row_lines` finds a scanned table's gridlines by looking for dark image rows (there are no
vector lines to find - the page is one embedded image), and `insert_signature` sizes a signature
from its own aspect ratio instead of a hand-picked box. There is no pipeline stage for this: it's
a library the agent calls from an interactive session (fill a field, `form_fill.preview` the
result, adjust, repeat, then `client.update_version` once it looks right). See `AGENTS.md` for
the full API, and keep a signature's reuse permission and any document-specific notes in
`LOCAL_KNOWLEDGE.md`, never in a committed file.

## Safety properties

- Nothing is ever deleted before its replacement is confirmed in Paperless. A fixed file
  becomes a new **version** of the same document (id and metadata stay, the old file stays
  retrievable). Only bundles that were split into several new documents are deleted, after
  every part succeeded, and only into Paperless's trash.
- Suspected duplicates are tagged, never deleted.
- `work/` keeps every original and is gitignored, as are `.env`, `LOCAL.md`,
  `LOCAL_KNOWLEDGE.md` and `LOCAL_LOG.md`. Do not commit them; they contain your documents and
  your token.
- Each stage takes a lock file so a scheduled run and an interactive session cannot corrupt
  each other's report.

## Repository layout

```
pipeline/
  cli.py              fetch / prepare / apply stages, stage lock, command dispatch
  tools.py            report / compare / mark-duplicate helper commands (no lock)
  client.py           the only HTTP code: Paperless REST API v10 wrapper
  pdf_tools.py        blank-page detection, rotation check, split/merge/assemble, rendering
  form_fill.py        overlay text/checkmarks/a signature onto a blank scanned or flat form
  ocr.py              ocrmypdf wrapper and per-page text extraction
  mcp_server.py       MCP server (stdio) over all of the above, plus the setup page and preflight
  set_token.py        token into the OS keyring; SetupForm behind the MCP `setup` tool
  selftest.py         live round-trip test of every write path (throwaway documents)
  check_connection.py smoke test for .env
tests/                offline tests for the pure helper functions
docs/
  playbook.md         processes, tool map, definition of done; also the runner prompt; read first every run
  playbook-documents.md  procedures P10-P15 for filling, cropping, signing, re-uploading a document
  agents/             issue tracker, triage labels and domain-doc conventions for agent skills
  review-2026-09-22.md  (German) Paperless 3.1 capabilities vs. this pipeline, design rationale
AGENTS.md             agent instructions (generic)
LOCAL.md.example                template for your standing conventions (copy to LOCAL.md)
LOCAL_KNOWLEDGE.md.example      template for correspondents/patterns (copy to LOCAL_KNOWLEDGE.md)
LOCAL_LOG.md.example            template for the incident log (copy to LOCAL_LOG.md)
run_ingest.sh / .bat  unattended runner
work/                 scratch: inbox/, processed/, review/ (gitignored)
```

## License

MIT, see `LICENSE`.

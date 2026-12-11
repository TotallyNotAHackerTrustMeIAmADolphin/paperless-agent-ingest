<div align="center">

# Paperless MCP Pro

**Years of unsorted scans in, a clean, classified [Paperless-ngx](https://docs.paperless-ngx.com/) archive out.**
**Your AI agent does the reading.**

[![CI](https://github.com/TotallyNotAHackerTrustMeIAmADolphin/paperless-mcp-pro/actions/workflows/ci.yml/badge.svg)](https://github.com/TotallyNotAHackerTrustMeIAmADolphin/paperless-mcp-pro/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)
![MCP](https://img.shields.io/badge/MCP-24%20tools-8A2BE2.svg)
![Paperless-ngx 3.x](https://img.shields.io/badge/Paperless--ngx-3.1%20to%203.6-17541f.svg)

</div>

---

You scanned everything. Double-sided, so every letter has a blank back. Half of it upside
down. Three letters in one PDF, one contract across two. Nothing titled, nothing tagged, and
Paperless's auto-matcher guessing wildly.

**Paperless MCP Pro** turns that pile into an archive you can search. It is an
[MCP](https://modelcontextprotocol.io/) server and a pipeline that fixes each scan locally,
hands the text to the agent you already use (Claude Code, Claude Desktop, Cursor, Codex, ...)
to read and decide, and pushes the result back into Paperless. **No extra LLM API key, no
classifier to train, no regex rules:** the agent reads the document the way you would.

## What it does

| | |
|---|---|
| 🧹 **Cleans every scan** | Drops blank backs, fixes upside-down and sideways pages (a rotation is accepted only if OCR confidence improves), OCRs, extracts text page by page. Born-digital PDFs are left alone. |
| 🧠 **Classifies by reading** | Title, correspondent, document type, tags and the document's *own* date (not the scan date, not a birthdate the date-guesser grabbed). It reuses your existing names before inventing new ones. |
| ✂️ **Untangles bundles** | Splits a scan that holds several letters, merges a document scanned in two goes, reorders shuffled pages, cuts two A4 pages out of one A3 scan. |
| 🔍 **Catches what scanners get wrong** | Missing pages (a jump in numbering, a sentence cut off), duplicates (byte-identical *and* re-rendered portal downloads), faint dot-matrix pages whose OCR came back empty. |
| 🛟 **Never loses a byte** | A fixed file becomes a new *version* of the same document. Nothing is deleted before its replacement is confirmed, and only into Paperless's trash. `plan_apply` shows every change before it happens. |
| ✍️ **Fills forms, prepares signatures** | Writes answers into scanned forms by finding labels and table cells (no guessed coordinates), adds Acrobat signature fields or Adobe Acrobat Sign fields. |
| 🔌 **Any MCP client, any OS** | 24 tools over stdio. Windows, macOS, Linux, Claude Code on the web. The token sits in your OS keychain and never passes through the chat. |
| 📚 **Learns your archive** | What it learns about your correspondents and conventions goes into local, gitignored files it reads at the start of every run. |

## Quick start

```sh
git clone https://github.com/TotallyNotAHackerTrustMeIAmADolphin/paperless-mcp-pro
cd paperless-mcp-pro
python -m venv .venv
. .venv/bin/activate              # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

Install Tesseract, Ghostscript and poppler ([one line per OS](#system-packages)), then open the
folder in Claude Code (from the activated venv). `.mcp.json` registers the server automatically.
Then just say:

> **"Run setup."** A local page opens for your Paperless address(es) and API token. The token
> is checked against Paperless and stored in your OS keychain.
>
> **"Start an ingest."** The agent runs `preflight`, reads every document, splits, merges,
> classifies, shows you the `plan_apply` dry run and applies it.

<details>
<summary><b>Other MCP clients</b> (Claude Desktop, Cursor, ...)</summary>

```json
{
  "mcpServers": {
    "paperless-mcp-pro": {
      "command": "/path/to/paperless-mcp-pro/.venv/bin/python",
      "args": ["-m", "pipeline.mcp_server"],
      "cwd": "/path/to/paperless-mcp-pro"
    }
  }
}
```

On Windows the command is `.venv\Scripts\python.exe`. The server changes into its own
folder on start, so `cwd` is optional where a client doesn't support it.
</details>

## How it works

```
┌─ preflight ──────────────────────────────────────────────────────────────┐
│ pick local/remote URL, check token, then:                                │
│                                                                          │
│ consume/ ─────────stage──┐                                               │
│                          ├──▶ work/inbox/<id>/original.pdf               │
│ Paperless inbox ──fetch──┘              │                                │
│                                      prepare   (blank pages, rotation,   │
│                                         │       OCR, per-page text)      │
│                                         ▼                                │
│            work/processed/<id>/{fixed.pdf, ocr.pdf, content.md}          │
│            work/review/classification_report.json                        │
└─────────────────────────────────────────┬────────────────────────────────┘
                                          │
                         the agent reads, splits, merges, decides
                                          │
                                          ▼
                          work/review/classifications.json
                                          │
                                plan_apply   (dry run: what apply would do)
                                          │
                                        apply   (update_version / upload,
                                          │        PATCH metadata, leave inbox)
                                          ▼
                                 Paperless, classified
```


Every step is both an MCP tool and a `python -m pipeline.cli` command. `preflight` runs the
first three in one go and reports what it found. The agent follows
[`docs/playbook.md`](docs/playbook.md), which sets the order of work and what "finished" means;
the rules it classifies by (dates, names, duplicates, missing pages, bundles) are in
[`AGENTS.md`](AGENTS.md). The `ingest` prompt hands both to any MCP client.

## The tools

| Group | Tools |
|---|---|
| **Setup / start** | `setup` (local page for addresses and token) · `preflight` · prompt `ingest` (playbook + your local rules) |
| **Pipeline** | `stage` · `fetch` · `prepare` · `plan_apply` (dry run: actions, current vs. proposed metadata, new names, deletions) · `apply` |
| **Reading** | `report` · `classification_report` · `get_content` (page range, size cap) · `render_page` (PNG, so the agent can *look*) |
| **PDF surgery** | `split_pdf` · `assemble_pages` (reorder, rotate) · `merge_pdfs` · `crop_pages` (A3 → 2× A4, or trim to the content, re-OCR'd) |
| **Classifying** | `list_names` · `write_classifications` (schema-validated) · `compare` · `mark_duplicate` |
| **Forms & signing** | `find_label` · `detect_lines` · `fit_font_size` · `fill_form` · `add_sign_fields` |

Documents are addressed by their folder key (`265`, `265a`, `local-20261019-scan`), never by a
free path, and every PDF edit writes to a new key instead of overwriting its source.

## Safety, by design

- **Versions, not replacements.** A fixed file becomes a new version of the same document: same
  id, metadata kept, old file still in Paperless.
- **Delete last, into the trash.** Only bundles that were split into new documents, and sources
  that were merged, are deleted, after every replacement succeeded, into Paperless's trash.
- **Look before you leap.** `plan_apply` lists every action, every new tag or correspondent and
  every deletion before `apply` runs. `LOCAL.md` can require your OK before `apply`.
- **No raw delete or PATCH tool.** Only `apply` and `mark_duplicate` write to Paperless, and both
  carry the MCP *destructive* hint so your client can ask first.
- **Duplicates are tagged, never deleted.** You decide in the Paperless UI.
- **The token never touches the chat.** `setup` collects it on a one-shot page on 127.0.0.1
  with a random path and stores it in Windows Credential Manager, macOS Keychain or Linux
  Secret Service.
- **Your documents stay yours.** `work/` keeps every original locally; it, `.env` and the
  `LOCAL*.md` files are gitignored.
- **One stage at a time.** A lock file keeps a scheduled run and an interactive session from
  overwriting each other's reports.

## Installation details

**Requirements:** Python 3.11+, a Paperless-ngx instance (tested with 3.1.0, 3.2.1 and 3.6.0, REST
API v10), [Tesseract](https://tesseract-ocr.github.io/) with the `osd` pack and every language in
`OCR_LANGUAGES` (default `deu+eng`), [Ghostscript](https://ghostscript.com/) and poppler
(`pdftoppm`) on `PATH`.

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

### Configuration

`setup` writes the addresses for you. To do it by hand, copy `.env.example` to `.env`:

| Variable | Meaning |
|---|---|
| `PAPERLESS_URL_LOCAL` | LAN base URL, used when its port answers (no trailing slash) |
| `PAPERLESS_URL_REMOTE` | Fallback when the local one does not answer (VPN, reverse proxy) |
| `PAPERLESS_URL` | Optional override of both (preflight sets it for child processes) |
| `PAPERLESS_TOKEN` | Headless only. Normally the token is in the OS keychain (`setup`, or `python -m pipeline.set_token`) |
| `OCR_LANGUAGES` | Tesseract languages for ocrmypdf, default `deu+eng` |

**Headless Linux and containers** have no encrypted keychain: set `PAPERLESS_TOKEN` and
`PAPERLESS_URL_REMOTE` as environment variables or secrets there. `setup` tells you so instead
of opening a page nobody can reach.

### Claude Code on the web

It works if the cloud environment can reach your Paperless:

1. Expose Paperless at an internet-reachable address (reverse proxy) and allow that host in the
   environment's network settings.
2. Set `PAPERLESS_TOKEN` and `PAPERLESS_URL_REMOTE` as environment variables.
3. Setup script:
   ```sh
   apt-get update && apt-get install -y tesseract-ocr tesseract-ocr-osd tesseract-ocr-deu ghostscript poppler-utils
   pip install -r requirements.txt
   ```

`work/` lives in the container and disappears with it; Paperless stays the source of truth.

## Without MCP

Everything also runs from a shell:

```sh
python -m pipeline.cli stage      # files from consume/ (or: stage a.pdf scan.jpg), classified before their first upload
python -m pipeline.cli fetch      # inbox documents -> work/inbox/<id>/
python -m pipeline.cli prepare    # fix, OCR, extract text, write the report
python -m pipeline.cli report     # one block per document
# ... the agent reads work/processed/*/content.md and writes work/review/classifications.json ...
python -m pipeline.cli plan       # dry run of apply
python -m pipeline.cli apply      # push back to Paperless
# helpers: compare NEW OLD, mark-duplicate NEW OLD
```

**Unattended:** `run_ingest.sh` (any agent CLI, set `AGENT`, default `claude`) or
`run_ingest.bat` (Windows). Both activate the venv, run the preflight and start the agent with
what it found.

## Forms and signatures

Some inbox documents are blank forms that need answers before they go back into Paperless: an
onboarding questionnaire, a self-disclosure form. The form tools fill a flat form (a scan with
an OCR text layer, or a born-digital layout without fillable fields) without hand-picked
coordinates:

- `find_label` locates a field by its printed label.
- `detect_lines` finds a scanned table's gridlines from the image itself, so `fill_form` can
  center a value in a cell whose four walls are known.
- `fit_font_size` chooses the largest font that still fits.
- `fill_form` places text, checkmarks and signature images. It always starts from the unfilled
  source, so "render, look, adjust, fill again" stays clean.
- `add_sign_fields` adds empty signature fields for Acrobat/Reader (`acrobat`), or fields named
  for **Adobe Acrobat Sign** (`acrobat_sign`, e.g. `Sig1_es_:signer1:signature`), which become
  signature, initials and date fields per recipient on upload.

A signature is only placed with the document owner's standing permission, and never on someone
else's document. Details: [`docs/playbook-documents.md`](docs/playbook-documents.md).

## Teaching it your archive

Everything specific to *your* instance stays local and gitignored, split so the agent doesn't
reread its whole history every run:

| File | Holds | Read |
|---|---|---|
| `LOCAL.md` | standing conventions: naming, duplicate tag, "ask before apply" | every run |
| `LOCAL_KNOWLEDGE.md` | your correspondents and document patterns (an employer's payroll bundle layout, a spelling) | every run |
| `LOCAL_LOG.md` | chronological incident log | only when investigating |

Copy them from their `*.example` templates; the agent writes back what it learns.

## Development

```sh
python -m pytest -q tests          # offline tests, including the MCP server in-process
python -m pipeline.selftest        # every write path against a live Paperless, throwaway documents
```

CI runs both: the offline tests, plus the selftest against fresh Paperless containers (3.2.1 and
latest), so an upgrade that breaks the API shows up before your archive notices.

<details>
<summary>Repository layout</summary>

```
pipeline/
  mcp_server.py       MCP server (stdio): every tool below, the setup page, preflight
  cli.py              stage / fetch / prepare / apply, stage lock, command dispatch
  tools.py            report / plan / compare / mark-duplicate (no lock)
  client.py           the only HTTP code: Paperless REST API v10 wrapper
  pdf_tools.py        blank pages, rotation check, split/merge/assemble/crop, rendering
  form_fill.py        text/checkmarks/signatures on flat forms, signature fields
  ocr.py              ocrmypdf wrapper and per-page text extraction
  preflight.py        startup checks + stage/fetch/prepare, then the agent
  set_token.py        OS keychain storage, the one-shot setup page
  selftest.py         live round trip of every write path
  check_connection.py smoke test for .env
tests/                offline tests
docs/
  playbook.md            order of work, tool map, definition of done (read first every run)
  playbook-documents.md  filling, cropping, signing, re-uploading a document
  agents/                issue tracker and triage conventions for agent skills
  review-2026-09-22.md   (German) Paperless 3.1 capabilities vs. this pipeline
AGENTS.md             agent rules (generic); CLAUDE.md points at it
LOCAL*.md.example     templates for your local conventions, knowledge and log
run_ingest.sh / .bat  unattended runner
.mcp.json             registers the MCP server for Claude Code
work/                 scratch: inbox/, processed/, review/ (gitignored)
```
</details>

## License

MIT, see [`LICENSE`](LICENSE). German documents were the original use case, but nothing is
German-specific except the default OCR languages and title convention, both configurable.

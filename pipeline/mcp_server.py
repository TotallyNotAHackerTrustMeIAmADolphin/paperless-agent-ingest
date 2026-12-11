"""MCP server over the pipeline: the same stages and helpers as `python -m pipeline.cli`, plus the
PDF edits and the classifications.json write that otherwise need ad-hoc Python. Run as
`python -m pipeline.mcp_server` (stdio); see README "MCP server" for registering it.

The four stages and `preflight` run as `python -m ...` subprocesses (stage lock, printed output
returned as the tool result): they drive ocrmypdf and pymupdf for minutes, and in-process that
would mean pymupdf (not thread-safe) used from two threads at once and child-process output on
the MCP stdio stream. Everything else, `tools` included, runs in-process. Documents are addressed by their folder
key under work/processed/ (`265`, `265a`, `local-20261019-x`), never by a free path.
"""
import io
import json
import os
import re
import subprocess
import sys
from datetime import date
from pathlib import Path
from typing import Annotated, Literal

import anyio
import pymupdf
from mcp.server.mcpserver import Context, Image, MCPServer
from mcp_types import ToolAnnotations
from pydantic import BaseModel, Field

ROOT = Path(__file__).resolve().parent.parent
os.chdir(ROOT)  # every pipeline path (work/..., docs/...) is relative to the repo root

# client is imported inside the tools that need it: it reads the token at import time, and the
# server must start without one so `setup` can store it.
from pipeline import config, form_fill, ocr, pdf_tools, set_token  # noqa: E402

PROCESSED = Path("work/processed")
CLASSIFICATIONS = Path("work/review/classifications.json")
KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
NAME = Annotated[str, Field(min_length=1, max_length=128)]

READ = ToolAnnotations(read_only_hint=True, destructive_hint=False)
LOCAL_WRITE = ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=False)
PAPERLESS_WRITE = ToolAnnotations(read_only_hint=False, destructive_hint=True, open_world_hint=True)

mcp = MCPServer(
    "paperless-mcp-pro",
    instructions="Clean up and classify untouched Paperless-ngx documents. Get the `ingest` prompt "
    "first: it is the operating manual (order of work, rules, definition of done).",
)


def _key(key: str) -> str:
    if not KEY_RE.match(key) or ".." in key:
        raise ValueError(f"invalid document key {key!r}")
    return key


def _source(key: str) -> Path:
    path = PROCESSED / _key(key) / "ocr.pdf"
    if not path.exists():
        raise ValueError(f"{path} missing - run prepare, or check the key")
    return path


def _target(key: str) -> Path:
    path = PROCESSED / _key(key) / "ocr.pdf"
    if path.exists():
        raise ValueError(f"{path} already exists - pick another key")
    return path


async def _cli(*args: str, module: str = "pipeline.cli") -> str:
    result = await anyio.run_process(
        [sys.executable, "-m", module, *args], check=False, stdin=subprocess.DEVNULL, cwd=ROOT  # never the MCP stdin
    )
    out = (result.stdout + result.stderr).decode("utf-8", errors="replace").strip()
    if result.returncode:
        raise RuntimeError(f"`{module} {' '.join(args)}` exited {result.returncode}:\n{out}")
    return out or "(no output)"


@mcp.tool(annotations=LOCAL_WRITE)
async def setup(ctx: Context, timeout_minutes: int = 10) -> str:
    """First-run / reconfiguration: opens a local setup page (127.0.0.1) where the user enters the
    local and remote Paperless address (saved to .env) and the API token (checked against
    Paperless, then stored encrypted in the OS keyring). The token never passes through this
    conversation; never ask the user to paste it here."""
    if not set_token.has_encrypted_keyring():
        return ("No encrypted OS keyring on this machine (headless Linux, container, cloud session), and "
                "a local setup page would not be reachable from the user's browser anyway. Ask the user to "
                "set PAPERLESS_TOKEN and PAPERLESS_URL_REMOTE (and/or PAPERLESS_URL_LOCAL) as environment "
                "variables or secrets of this environment, then restart the session. Never take the token "
                "in the chat.")
    form = set_token.SetupForm()
    message = "Enter the Paperless addresses and API token on this local page."
    try:
        answer = await ctx.elicit_url(message, form.url, elicitation_id=form.url.rsplit("/", 1)[1])
    except Exception:  # client without URL elicitation: open the browser ourselves
        import webbrowser

        webbrowser.open(form.url)
    else:
        if answer.action != "accept":
            form.wait(0)  # shuts the page down
            return f"setup {answer.action}ed by the user, nothing changed"
    if not await anyio.to_thread.run_sync(form.wait, timeout_minutes * 60):
        return f"setup page closed after {timeout_minutes} min without a saved setup ({form.url} is gone now)"
    config.resolve_url.cache_clear()
    config.get_token.cache_clear()
    if "pipeline.client" in sys.modules:  # it froze the old URL/token at import
        import importlib

        importlib.reload(sys.modules["pipeline.client"])
    url, why = config.resolve_url()
    return f"setup saved; Paperless reachable via {why}: {url}"


@mcp.tool(annotations=LOCAL_WRITE)
async def preflight() -> str:
    """Start of a run: picks local/remote URL, checks the token, runs stage, fetch and prepare,
    and returns a summary of what was found (where to continue in the playbook). On a setup
    problem (exit 2) run `setup`."""
    return await _cli("--dry-run", module="pipeline.preflight")


# shortcut: stages block until done with no progress notifications; a client with a short tool
# timeout gives up on a long prepare (the subprocess still finishes). Stream progress if that bites.
@mcp.tool(annotations=LOCAL_WRITE)
async def stage(files: list[str] | None = None) -> str:
    """Local intake for files not in Paperless yet: the consume/ folder when `files` is empty,
    else the named files (copied). Lands them in work/inbox/local-YYYYMMDD-<name>/."""
    return await _cli("stage", *(files or []))


@mcp.tool(annotations=LOCAL_WRITE)
async def fetch() -> str:
    """Download every untouched Paperless document into work/inbox/<id>/."""
    return await _cli("fetch")


@mcp.tool(annotations=LOCAL_WRITE)
async def prepare() -> str:
    """Blank-page drop, rotation fix, OCR and per-page text for every fetched/staged document;
    writes work/review/classification_report.json. Can take minutes per scanned document."""
    return await _cli("prepare")


@mcp.tool(annotations=PAPERLESS_WRITE)
async def apply() -> str:
    """Push work/review/classifications.json to Paperless (new versions, PATCH, split uploads,
    deletes bundles/merged sources after success). Run `plan_apply` first and read it. Honour
    LOCAL.md if it says to ask first."""
    return await _cli("apply")


@mcp.tool(annotations=READ)
def plan_apply() -> dict:
    """Dry run of `apply`: per entry the action (version / patch / upload / skip), the target's
    current metadata next to the proposed one, names apply would create, and the Paperless
    documents it would delete if every entry succeeds. Changes nothing."""
    from pipeline import tools

    return tools.plan_entries()


@mcp.tool(annotations=READ)
def report() -> str:
    """One block per document from the classification report (pages, flags, Paperless hints)."""
    from pipeline import tools

    return tools.report()


@mcp.tool(annotations=READ)
def compare(new_id: int, old_id: int) -> str:
    """Text similarity of work/processed/<new_id> against filed Paperless document old_id."""
    from pipeline import tools

    return tools.compare(new_id, old_id)


@mcp.tool(annotations=PAPERLESS_WRITE)
def mark_duplicate(new_id: int, old_id: int) -> str:
    """Tag and retitle the already-filed side (old_id) of a duplicate pair."""
    from pipeline import tools

    return tools.mark_duplicate(new_id, old_id)


@mcp.tool(annotations=READ)
def classification_report() -> list[dict]:
    """The full work/review/classification_report.json (page indices there are 0-indexed
    against the ORIGINAL file, before blank-page drops)."""
    return json.loads(Path("work/review/classification_report.json").read_text(encoding="utf-8"))


@mcp.tool(annotations=READ)
def get_content(key: str, first_page: int = 1, last_page: int = 0, max_chars: int = 60000) -> str:
    """Extracted text of work/processed/<key>/ocr.pdf, with a `--- Page N of M ---` line before
    every page (page N = index N-1 for the PDF tools). `first_page`/`last_page` are 1-based and
    inclusive (last_page 0 = to the end); text beyond `max_chars` is cut with a note saying
    which page to continue from."""
    md = PROCESSED / _key(key) / "content.md"
    text = md.read_text(encoding="utf-8") if md.exists() else ocr.extract_text(_source(key))
    pages = re.split(r"(?m)^(?=--- Page \d+ of \d+ ---$)", text)
    pages = [p for p in pages if p.strip()]
    chosen = pages[first_page - 1 : last_page or None]
    out, used = [], 0
    for i, page in enumerate(chosen):
        if used + len(page) > max_chars and out:
            return "".join(out) + f"\n[cut at max_chars: continue with first_page={first_page + i}]"
        out.append(page)
        used += len(page)
    return "".join(out) or f"(no pages in range {first_page}-{last_page or 'end'} of {len(pages)})"


@mcp.tool(annotations=READ)
def render_page(key: str, page: int, dpi: int = 100) -> Image:
    """Render one page (0-indexed) of work/processed/<key>/ocr.pdf as PNG, to look at stamps,
    faint or low-confidence pages. Raise dpi (150-300) for tiny page numbers."""
    buf = io.BytesIO()
    pdf_tools.render_page(_source(key), page, dpi=min(dpi, 300)).save(buf, format="PNG")
    return Image(data=buf.getvalue(), format="png")


@mcp.tool(annotations=LOCAL_WRITE)
def split_pdf(key: str, ranges: list[tuple[int, int]], out_keys: list[str]) -> list[str]:
    """Split work/processed/<key>/ocr.pdf into contiguous parts. `ranges` are 0-indexed
    inclusive (start, end); part i becomes work/processed/<out_keys[i]>/ocr.pdf."""
    if len(ranges) != len(out_keys):
        raise ValueError("one out_key per range")
    targets = [_target(k) for k in out_keys]
    tmp = PROCESSED / _key(key) / "_split"
    for part, target in zip(pdf_tools.split_pdf(_source(key), ranges, tmp), targets):
        target.parent.mkdir(parents=True, exist_ok=True)
        part.replace(target)
    tmp.rmdir()
    return [str(t) for t in targets]


@mcp.tool(annotations=LOCAL_WRITE)
def assemble_pages(key: str, pages: list[int], out_key: str, rotations: dict[int, int] | None = None) -> str:
    """New PDF from any (reordered) subset of 0-indexed pages of work/processed/<key>/ocr.pdf.
    `rotations` maps source page -> extra clockwise degrees."""
    return str(pdf_tools.assemble_pages(_source(key), pages, _target(out_key), rotations))


@mcp.tool(annotations=LOCAL_WRITE)
def merge_pdfs(keys: list[str], out_key: str) -> str:
    """Concatenate the ocr.pdf of several processed folders, in order, into one."""
    target = _target(out_key)
    pdf_tools.merge_pdfs([_source(k) for k in keys], target)
    return str(target)


class Crop(BaseModel):
    page: int = Field(ge=0, description="0-indexed source page")
    box: tuple[float, float, float, float] | Literal["content"] = Field(
        "content", description='left, top, right, bottom as fractions 0..1, or "content": the box around '
        "everything on the page (measured, drops empty margins)")
    rotate: int = Field(0, description="clockwise degrees after cropping")


@mcp.tool(annotations=LOCAL_WRITE)
def crop_pages(key: str, crops: list[Crop], out_key: str, dpi: int = 300) -> str:
    """Cut logical pages out of oversized scans (A3 tray, booklet scanned open), or trim a page
    to its content (box "content", the default): each crop becomes one page of a new, freshly
    OCR'd work/processed/<out_key>/ocr.pdf. Fractions only for splitting a page into parts."""
    source, target = _source(key), _target(out_key)
    images = [pdf_tools.crop_page(source, c.page, c.box, c.rotate, dpi) for c in crops]
    raster = pdf_tools.build_pdf_from_images(images, target.with_name("raster.pdf"), dpi)
    ocr.run_ocr(raster, target)
    return str(target)


@mcp.tool(annotations=READ)
def list_names() -> dict[str, list[str]]:
    """Existing tag, correspondent and document type names in Paperless - reuse their exact
    spelling before inventing a new one."""
    from pipeline import client

    return {
        "tags": sorted(t["name"] for t in client.list_tags()),
        "correspondents": sorted(c["name"] for c in client.list_correspondents()),
        "document_types": sorted(d["name"] for d in client.list_document_types()),
    }


@mcp.tool(annotations=READ)
def find_label(key: str, page: int, text: str, after_y: float = 0.0, case_sensitive: bool = False) -> dict | None:
    """Locate a printed label on a page by word match (form filling). Returns its rect in raw
    space (what `fill_form` kinds text/checkbox/signature/centered use) and in visible space
    (what renders, `detect_lines` and kind text_visible use; differs on /Rotate 90/270 scans).
    Short labels can match elsewhere first: use the longest exact substring and `after_y`."""
    with pymupdf.open(_source(key)) as doc:
        p = doc[page]
        rect = form_fill.find_label(p, text, case_sensitive=case_sensitive, after_y=after_y)
        if rect is None:
            return None
        return {"raw": list(rect), "visible": list(form_fill.to_visible(p, rect)), "rotation": p.rotation}


@mcp.tool(annotations=READ)
def detect_lines(
    key: str, page: int, axis: Literal["rows", "cols"], x_range: tuple[float, float], y_range: tuple[float, float]
) -> list[float]:
    """Gridline positions (PDF points, visible space) of a scanned table inside the given box:
    `rows` gives y values, `cols` x values. Rows crossed with cols give each cell's four walls
    for a `centered` fill. Check the count against a render before trusting it."""
    detect = form_fill.detect_row_lines if axis == "rows" else form_fill.detect_col_lines
    return detect(_source(key), page, x_range, y_range)


@mcp.tool(annotations=READ)
def fit_font_size(text: str, max_width: float, start: float = 9.0) -> dict:
    """Largest font size <= start at which `text` fits `max_width` points on one line. If
    `legible` is false, wrap onto a second line instead of shrinking further."""
    size = form_fill.fit_font_size(text, max_width, start=start)
    return {"size": size, "legible": form_fill.text_width(text, size) <= max_width}


class FillOp(BaseModel):
    kind: Literal["text", "text_visible", "centered", "checkbox", "signature"]
    page: int = Field(ge=0)
    x: float | None = Field(None, description="baseline start (text, text_visible, checkbox, signature)")
    y: float | None = Field(None, description="baseline (text, text_visible, checkbox, signature bottom)")
    rect: tuple[float, float, float, float] | None = Field(None, description="cell x0,y0,x1,y1 (centered)")
    text: str | None = Field(None, description="text, or checkbox mark (default X)")
    size: float | None = Field(None, description="font size; for text with max_width the start size")
    max_width: float | None = Field(None, description="text: shrink to fit this width")
    signature_path: str | None = Field(None, description="image file (signature)")
    height: float = Field(40.0, description="signature height in points")


@mcp.tool(annotations=LOCAL_WRITE)
def fill_form(key: str, out_key: str, ops: list[FillOp]) -> list[str]:
    """Overlay text, checkmarks and a signature onto a flat (scanned or born-digital) form.
    Always starts from work/processed/<key>/ocr.pdf and (over)writes
    work/processed/<out_key>/ocr.pdf, so the fill -> render_page(out_key) -> adjust loop just
    calls this again with corrected ops. Signatures only with the document owner's standing,
    explicit permission, and never one person's signature on another person's document."""
    if _key(out_key) == key:
        raise ValueError("out_key must differ from key: fills always start from the unfilled source")
    target = PROCESSED / out_key / "ocr.pdf"
    results = []
    with pymupdf.open(_source(key)) as doc:
        for i, op in enumerate(ops):
            p = doc[op.page]
            need = {"centered": ("rect", "text"), "signature": ("x", "y", "signature_path"),
                    "checkbox": ("x", "y")}.get(op.kind, ("x", "y", "text"))
            missing = [f for f in need if getattr(op, f) is None]
            if missing:
                raise ValueError(f"op {i} ({op.kind}) needs {', '.join(missing)}")
            if op.kind == "text":
                used = form_fill.place_text(p, op.x, op.y, op.text, size=op.size or 8.0, max_width=op.max_width)
                results.append(f"op {i}: size {used}")
            elif op.kind == "text_visible":
                form_fill.place_text_visible(p, op.x, op.y, op.text, size=op.size or 8.0)
                results.append(f"op {i}: placed")
            elif op.kind == "centered":
                used = form_fill.fill_centered(p, pymupdf.Rect(op.rect), op.text, max_size=op.size or 9.0)
                results.append(f"op {i}: size {used}")
            elif op.kind == "checkbox":
                form_fill.mark_checkbox(p, op.x, op.y, size=op.size or 9.0, mark=op.text or "X")
                results.append(f"op {i}: marked")
            else:
                sig = Path(op.signature_path)
                if not sig.is_file():
                    raise ValueError(f"op {i}: no signature image at {sig}")
                rect = form_fill.insert_signature(p, op.x, op.y, sig, height_pt=op.height)
                results.append(f"op {i}: signature at {list(rect)}")
        target.parent.mkdir(parents=True, exist_ok=True)
        doc.save(target, garbage=3, deflate=True)
    return results + [f"wrote {target}"]


class SignField(BaseModel):
    page: int = Field(ge=0)
    rect: tuple[float, float, float, float] = Field(description="x0,y0,x1,y1 in raw page space (find_label `raw`)")
    name: str | None = Field(None, description="field name, e.g. the signer's role; acrobat mode: required")
    signer: int = Field(1, ge=1, description="acrobat_sign: recipient order, 1 = first signer")
    kind: Literal[form_fill.SIGN_FIELD_KINDS] = Field("signature", description="acrobat_sign only")  # type: ignore[valid-type]


@mcp.tool(annotations=LOCAL_WRITE)
def add_sign_fields(
    key: str, out_key: str, fields: list[SignField], mode: Literal["acrobat", "acrobat_sign"] = "acrobat"
) -> list[str]:
    """Add signature fields. `acrobat` (default): empty AcroForm signature fields the signer
    clicks and signs in Acrobat/Reader with a digital ID. `acrobat_sign`: fields named in Adobe
    Acrobat Sign's syntax (`Sig1_es_:signer1:signature`), turned into signature/initials/date/...
    fields per recipient on upload (don't combine with printed {{...}} text tags). Starts from
    work/processed/<key>/ocr.pdf, (over)writes work/processed/<out_key>/ocr.pdf; check placement
    with render_page(out_key)."""
    if _key(out_key) == key:
        raise ValueError("out_key must differ from key")
    if mode == "acrobat" and any(not f.name for f in fields):
        raise ValueError("acrobat mode: give every field a name (e.g. the signer's role)")
    target = PROCESSED / out_key / "ocr.pdf"
    prefix = {"signature": "Sig", "initials": "Int", "date": "Dte", "fullname": "Name",
              "email": "Eml", "title": "Ttl", "company": "Cmp"}
    names = []
    with pymupdf.open(_source(key)) as doc:
        for i, f in enumerate(fields, 1):
            page, rect = doc[f.page], pymupdf.Rect(f.rect)
            if mode == "acrobat":
                names.append(form_fill.add_signature_field(page, rect, f.name))
            else:
                names.append(form_fill.add_sign_field(page, rect, f.signer, f.kind, f.name or f"{prefix[f.kind]}{i}"))
        target.parent.mkdir(parents=True, exist_ok=True)
        doc.save(target, garbage=3, deflate=True)
    return names + [f"wrote {target}"]


class Entry(BaseModel):
    doc_id: str | int = Field(description="processed folder key")
    source_doc_id: int | str | list[int | str] | None = Field(None, description="Paperless id(s) replaced; default doc_id if numeric")
    title: NAME
    correspondent: NAME | None = None
    document_type: NAME | None = None
    tags: list[NAME] = []
    created: date


@mcp.tool(annotations=LOCAL_WRITE)
def write_classifications(entries: list[Entry]) -> str:
    """Validate and write work/review/classifications.json (replaces the file), one entry per
    output document. Run `apply` afterwards."""
    for e in entries:
        _key(str(e.doc_id))
        if not any((PROCESSED / str(e.doc_id)).glob("ocr*.pdf")):
            raise ValueError(f"no work/processed/{e.doc_id}/ocr.pdf - split/prepare first")
    data = [e.model_dump(mode="json", exclude_none=True) for e in entries]
    CLASSIFICATIONS.parent.mkdir(parents=True, exist_ok=True)
    CLASSIFICATIONS.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return f"wrote {len(data)} entries to {CLASSIFICATIONS}"


@mcp.prompt()
def ingest() -> str:
    """The operating manual (docs/playbook.md) plus this instance's LOCAL.md and
    LOCAL_KNOWLEDGE.md, if present."""
    parts = [Path("docs/playbook.md").read_text(encoding="utf-8")]
    for name in ("LOCAL.md", "LOCAL_KNOWLEDGE.md"):
        if Path(name).exists():
            parts.append(f"# {name}\n\n" + Path(name).read_text(encoding="utf-8"))
    return "\n\n---\n\n".join(parts)


def _strip_null(schema):
    """`X | None` becomes plain X in the advertised schemas: some clients fill a nullable field
    with 0/false/"" instead of leaving it out, which turns "not given" into a real value. The
    server still accepts null and omission."""
    if isinstance(schema, dict):
        if "anyOf" in schema and {"type": "null"} in schema["anyOf"]:
            rest = [s for s in schema.pop("anyOf") if s != {"type": "null"}]
            schema.update(rest[0]) if len(rest) == 1 else schema.__setitem__("anyOf", rest)
            if schema.get("default", 0) is None:
                del schema["default"]
        for value in schema.values():
            _strip_null(value)
    elif isinstance(schema, list):
        for value in schema:
            _strip_null(value)
    return schema


for _tool in mcp._tool_manager._tools.values():  # shortcut: private attribute of mcp 2.x; pinned <3
    _strip_null(_tool.parameters)


if __name__ == "__main__":
    mcp.run()

"""Read-mostly helper commands used during classification. Run as
`python -m pipeline.cli <command>`; none of them take the stage lock because none writes to work/.

  report                    one line per document from work/review/classification_report.json
  compare NEW_ID OLD_ID     is the new document's text the same as an already-filed document?
  mark-duplicate NEW OLD    tag and retitle the already-filed side of a duplicate pair
  plan                      what `apply` would do with work/review/classifications.json, changing nothing

See docs/playbook.md for when to use which.
"""
import difflib
import json
import re
from pathlib import Path

from pipeline import client

REPORT = Path("work/review/classification_report.json")
PROCESSED = Path("work/processed")
DUPLICATE_TAG = "Duplikat-Verdacht"
SUFFIX_RE = re.compile(r"\s+-\s+Duplikat-Verdacht \(vgl\. Dok\. \d+\)\s*$")

# At or above this word-level similarity two texts count as the same document. Identical letters
# re-rendered by a portal score 0.95-1.0 (text extraction noise); a yearly follow-up letter with other dates scores lower
# because the dates and numbers differ, which is why the verdict is a hint, not an action.
SAME_THRESHOLD = 0.95
SIMILAR_THRESHOLD = 0.85


def normalize(text: str) -> list[str]:
    """Words of `text` without the `--- Page N of M ---` markers, whitespace collapsed."""
    text = re.sub(r"^--- Page \d+ of \d+ ---$", " ", text, flags=re.M)
    return text.split()


def similarity(a: str, b: str) -> float:
    wa, wb = normalize(a), normalize(b)
    if not wa and not wb:
        return 1.0
    return difflib.SequenceMatcher(None, wa, wb, autojunk=False).ratio()


def verdict(score: float) -> str:
    if score >= SAME_THRESHOLD:
        return "SAME"
    if score >= SIMILAR_THRESHOLD:
        return "SIMILAR (read both: rescan, other copy or follow-up letter)"
    return "DIFFERENT"


def with_duplicate_suffix(title: str, other_id: int) -> str:
    """Title with exactly one ` - Duplikat-Verdacht (vgl. Dok. N)` suffix, replacing an old one."""
    return SUFFIX_RE.sub("", title) + f" - {DUPLICATE_TAG} (vgl. Dok. {other_id})"


def report() -> str:
    if not REPORT.exists():
        raise FileNotFoundError(f"{REPORT} missing - run `prepare` first")
    lines = []
    for d in json.loads(REPORT.read_text(encoding="utf-8")):
        flags = []
        if d.get("dropped_pages"):
            flags.append(f"dropped {d['dropped_pages']}")
        if d.get("rotated_pages"):
            flags.append(f"rotated {d['rotated_pages']}")
        if d.get("low_confidence_pages"):
            flags.append(f"lowconf {d['low_confidence_pages']}")
        if d.get("exact_duplicate_of"):
            flags.append(f"EXACT DUP of {d['exact_duplicate_of']}")
        if d.get("possible_duplicates"):
            flags.append("maybe dup of " + ",".join(str(p["id"]) for p in d["possible_duplicates"]))
        s = d.get("suggestions", {})
        lines.append(f"{d['doc_id']}: {d['pages_before']}->{d['pages_kept']} pages  guess {d.get('created_guess')}")
        lines.append(f"    title: {d.get('original_title')}")
        lines.append(f"    paperless suggests: {s.get('correspondents')} {s.get('document_types')} {s.get('dates')}")
        if flags:
            lines.append(f"    flags: {'; '.join(flags)}")
    return "\n".join(lines) or "(report is empty)"


def compare(new_id: int, old_id: int) -> str:
    path = PROCESSED / str(new_id) / "content.md"
    if not path.exists():
        raise FileNotFoundError(f"{path} missing - run `prepare` first")
    new_text = path.read_text(encoding="utf-8")
    old = client.get_document(old_id)
    score = similarity(new_text, old.get("content", ""))
    return f"{new_id} vs {old_id} ({old['title']!r}): similarity {score:.3f} -> {verdict(score)}"


def mark_duplicate(new_id: int, old_id: int) -> str:
    """Tag + retitle the already-filed side. The new side is handled through its entry in
    classifications.json (tag `Duplikat-Verdacht`, same title suffix)."""
    old = client.get_document(old_id)
    tag_id = client.get_or_create_tag(DUPLICATE_TAG)
    tags = sorted(set(old["tags"]) | {tag_id})
    title = with_duplicate_suffix(old["title"], new_id)
    if title == old["title"] and tags == sorted(old["tags"]):
        done = f"{old_id}: already marked, nothing to do"
    else:
        client.update_document(old_id, title=title, tags=tags)
        done = f"{old_id}: retitled {title!r}, tags {tags}"
    return f"{done}\nfor the new document use suffix: {with_duplicate_suffix('', old_id).lstrip()}"


def plan_entries() -> dict:
    """Dry run of cli.apply(): per entry the action apply would take, the target document's current
    metadata next to the proposed one, names that apply would create, and the documents it would
    delete if every entry succeeds. Reads Paperless, writes nothing (no get_or_create).
    shortcut: mirrors apply()'s decision rules by hand; change both together."""
    from collections import Counter

    from pipeline import cli

    entries = json.loads((cli.REVIEW / "classifications.json").read_text(encoding="utf-8"))
    entries = [(e, cli._normalize_sources(e)) for e in entries]
    refs = Counter(s for _, sources in entries for s in sources)
    known = {
        "tags": {t["id"]: t["name"] for t in client.list_tags()},
        "correspondent": {c["id"]: c["name"] for c in client.list_correspondents()},
        "document_type": {d["id"]: d["name"] for d in client.list_document_types()},
    }
    lower = {k: {n.lower() for n in v.values()} for k, v in known.items()}
    out, new_names, outcome = [], {k: set() for k in known}, {}
    for entry, sources in entries:
        folder = cli.PROCESSED / str(entry["doc_id"])
        primary = sources[0] if sources and isinstance(sources[0], int) else None
        ok, final = True, False  # assuming every push succeeds, as the deletion pass would
        if not (folder / "ocr.pdf").exists():
            if (folder / "ocr.patched.pdf").exists() or (folder / "ocr.versioned.pdf").exists():
                action, final = "skip (already applied in place)", True
            elif (folder / "ocr.uploaded.pdf").exists():
                action = "skip (already uploaded)"
            else:
                action, ok = "skip (no ocr.pdf - entry FAILS)", False
        elif primary is None or refs[primary] > 1:
            action = "upload as new document"
        else:
            original = cli.INBOX / str(primary) / "original.pdf"
            same = original.exists() and client.sha256_of(original) == client.sha256_of(folder / "ocr.pdf")
            action = f"patch metadata of {primary}" if same else f"new file version of {primary} + patch"
            final = True
            if len(sources) > 1:
                action += f", merged from {sources[1:]}"
        for s in sources:
            outcome.setdefault(s, []).append((ok, final and s == primary))
        proposed = {k: entry.get(k) for k in ("title", "correspondent", "document_type", "tags", "created")}
        for kind, values in (("tags", entry.get("tags", [])), ("correspondent", [entry.get("correspondent")]),
                             ("document_type", [entry.get("document_type")])):
            new_names[kind] |= {v for v in values if v and v.lower() not in lower[kind]}
        row = {"doc_id": entry["doc_id"], "sources": sources, "action": action, "proposed": proposed}
        if action.startswith(("patch", "new file version")):
            doc = client.get_document(primary)
            row["current"] = {
                "title": doc["title"], "created": str(doc["created"])[:10],
                "correspondent": known["correspondent"].get(doc["correspondent"]),
                "document_type": known["document_type"].get(doc["document_type"]),
                "tags": sorted(known["tags"].get(t, str(t)) for t in doc["tags"]),
            }
        out.append(row)
    deletes = [s for s, results in outcome.items()
               if isinstance(s, int) and all(ok for ok, _ in results) and not any(f for _, f in results)]
    gone = [s for s in deletes if client.session.get(client._url(f"documents/{s}/")).status_code == 404]
    return {"entries": out, "would_create": {k: sorted(v) for k, v in new_names.items() if v},
            "would_delete": [s for s in deletes if s not in gone], "already_deleted": gone}


COMMANDS = {"plan": (plan_entries, 0), "report": (report, 0), "compare": (compare, 2), "mark-duplicate": (mark_duplicate, 2)}


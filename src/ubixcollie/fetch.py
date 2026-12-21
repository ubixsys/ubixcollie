"""Gather a collection's documents into data/<collection>/ and record what was gathered.

A document with a URL is downloaded; a local one is copied. manifest.json lists, per
document, where it came from, when, its type, size and SHA-256, so a later run (and the
index) can tell whether it changed.
"""

from __future__ import annotations

import hashlib
import json
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .files import write_atomic
from .sources import SUFFIXES, Collection, Source

USER_AGENT = "ubixcollie-fetch/0.1 (document indexer)"
MAX_BYTES = 64 * 1024 * 1024
TIMEOUT_S = 60


def _kind(body: bytes, content_type: str) -> str:
    if body.startswith(b"%PDF-"):
        return "pdf"
    ct = content_type.lower()
    if "html" in ct or body.lstrip()[:15].lower().startswith((b"<!doctype html", b"<html")):
        return "html"
    if "markdown" in ct or "text/plain" in ct:
        return "md"
    raise ValueError(f"not a PDF, HTML or Markdown document ({content_type or 'no type'})")


def _download(url: str) -> tuple[bytes, str]:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=TIMEOUT_S) as resp:
        body: bytes = resp.read(MAX_BYTES + 1)
        content_type = str(resp.headers.get("Content-Type", ""))
    if len(body) > MAX_BYTES:
        raise ValueError(f"{url}: larger than {MAX_BYTES} bytes")
    return body, _kind(body, content_type)


def _read(src: Source) -> tuple[bytes, str]:
    if src.path is not None:
        body = src.path.read_bytes()
        if len(body) > MAX_BYTES:
            raise ValueError(f"{src.path}: larger than {MAX_BYTES} bytes")
        return body, SUFFIXES[src.path.suffix.lower()]
    return _download(src.url)


def fetch_collection(coll: Collection, data_dir: Path, *, force: bool = False) -> dict[str, Any]:
    """Gather every document not already present (or all, with force); write the manifest.

    Local files are always read again, since they are cheap to check. A failure is
    recorded in the manifest with its error and does not stop the others.
    """
    out = data_dir / coll.name
    out.mkdir(parents=True, exist_ok=True)
    manifest_path = out / "manifest.json"
    old: dict[str, Any] = {}
    if manifest_path.exists():
        old = {d["id"]: d for d in json.loads(manifest_path.read_text())["documents"]}

    entries: list[dict[str, Any]] = []
    for src in coll.documents:
        prev = old.get(src.id)
        cached = prev and "file" in prev and (out / prev["file"]).exists()
        if not force and src.path is None and cached and prev and prev.get("url") == src.url:
            entries.append(dict(prev, title=src.title, access=list(src.access)))
            continue
        entry: dict[str, Any] = {
            "id": src.id,
            "title": src.title,
            "url": src.url,
            "source": src.citation,
            "access": list(src.access),
        }
        try:
            body, kind = _read(src)
        except Exception as e:  # recorded, not fatal: one dead link must not stop the rest
            entry["error"] = f"{type(e).__name__}: {e}"
        else:
            file = f"{src.id}.{kind}"
            write_atomic(out / file, body)
            entry.update(
                file=file,
                type=kind,
                fetched_at=datetime.now(UTC).isoformat(timespec="seconds"),
                bytes=len(body),
                sha256=hashlib.sha256(body).hexdigest(),
            )
        entries.append(entry)

    manifest = {"collection": coll.name, "description": coll.description, "documents": entries}
    write_atomic(manifest_path, json.dumps(manifest, indent=2) + "\n")
    return manifest

"""Command line: ``ubixcollie COMMAND COLLECTION``.

Indexing runs fetch, extract, chunk, then index (embed and store); report and eval
measure the result; search and serve use it. Settings come from the environment:

=============================  ====================================================
UBIXCOLLIE_DATA                Where fetched files and outputs go (default ./data)
UBIXCOLLIE_COLLECTIONS         Folder of collection files (default ./collections)
UBIXCOLLIE_DSN                 PostgreSQL connection string (index, search, eval, serve)
UBIXCOLLIE_EMBED_URL           OpenAI-compatible base URL; unset: offline hash vectors
UBIXCOLLIE_EMBED_MODEL         Embedding model name
UBIXCOLLIE_EMBED_API_KEY       Bearer token for the endpoint, if it needs one
UBIXCOLLIE_EMBED_*_PREFIX      Text put before queries (QUERY) or passages (DOCUMENT)
=============================  ====================================================
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import evals, report
from .chunk import ChunkConfig, chunk_document
from .embed import from_env
from .fetch import fetch_collection
from .files import write_atomic
from .formats import html_pages, markdown_pages
from .model import Chunk, Page
from .sources import load_collection


def _manifest(args: argparse.Namespace) -> dict[str, Any]:
    path: Path = args.data / args.collection / "manifest.json"
    if not path.exists():
        raise SystemExit(f"{path} not found: run `ubixcollie fetch {args.collection}` first")
    manifest: dict[str, Any] = json.loads(path.read_text())
    return manifest


def _ready(args: argparse.Namespace) -> list[dict[str, Any]]:
    """Manifest entries for documents that were gathered (not the failures)."""
    return [d for d in _manifest(args)["documents"] if "sha256" in d]


def _config(args: argparse.Namespace) -> ChunkConfig:
    return ChunkConfig(args.max_chars, args.min_chars, args.overlap)


def _store() -> Any:
    from .store import PgStore  # imported here so offline steps need no database driver

    dsn = os.environ.get("UBIXCOLLIE_DSN", "")
    if not dsn:
        raise SystemExit("UBIXCOLLIE_DSN is not set: give a PostgreSQL connection string")
    return PgStore(dsn)


def _indexed(store: Any, *collections: str) -> Any:
    """The store, once every named collection has documents in it."""
    for name in collections:
        if store.counts(name)[0] == 0:
            raise SystemExit(
                f"collection {name!r} has nothing indexed: run `ubixcollie index {name}` first"
            )
    return store


def _fetch(args: argparse.Namespace) -> int:
    coll = load_collection(args.collections / f"{args.collection}.toml")
    manifest = fetch_collection(coll, args.data, force=args.force)
    failed = 0
    for d in manifest["documents"]:
        if "error" in d:
            failed += 1
            print(f"FAILED {d['id']}: {d['error']}", file=sys.stderr)
        else:
            print(f"ok     {d['id']} ({d['type']}, {d['bytes']} bytes)")
    return 1 if failed == len(manifest["documents"]) else 0


def _extract(args: argparse.Namespace) -> int:
    from .extract import ExtractStats, extract_pdf

    base = args.data / args.collection
    (base / "pages").mkdir(exist_ok=True)
    for doc in _ready(args):
        kind, path = doc.get("type", "pdf"), base / doc.get("file", f"{doc['id']}.pdf")
        if kind == "pdf":
            ex = extract_pdf(path, doc["id"])
            pages, stats = ex.pages, ex.stats
        else:
            text = path.read_text(encoding="utf-8", errors="replace")
            pages = html_pages(text) if kind == "html" else markdown_pages(text)
            stats = ExtractStats(pages=1, chars=len(text))
        payload = {
            "document": doc["id"],
            "stats": asdict(stats),
            "pages": [asdict(p) for p in pages],
        }
        write_atomic(base / "pages" / f"{doc['id']}.json", json.dumps(payload, indent=1) + "\n")
        print(f"{doc['id']}: {kind}, {stats.pages} pages, {stats.tables_kept} tables")
    return 0


def _load_chunks(args: argparse.Namespace) -> dict[str, list[Chunk]]:
    out = {}
    for doc in _ready(args):
        with (args.data / args.collection / "chunks" / f"{doc['id']}.jsonl").open() as f:
            out[doc["id"]] = [Chunk(**json.loads(line)) for line in f]
    return out


def _chunk(args: argparse.Namespace) -> int:
    base = args.data / args.collection
    (base / "chunks").mkdir(exist_ok=True)
    for doc in _ready(args):
        payload = json.loads((base / "pages" / f"{doc['id']}.json").read_text())
        pages = [Page(p["number"], p["text"]) for p in payload["pages"]]
        chunks = chunk_document(doc["id"], pages, _config(args))
        lines = "".join(json.dumps(c.to_dict()) + "\n" for c in chunks)
        write_atomic(base / "chunks" / f"{doc['id']}.jsonl", lines)
        print(f"{doc['id']}: {len(chunks)} chunks")
    return 0


def _report(args: argparse.Namespace) -> int:
    base = args.data / args.collection
    stats = {
        d["id"]: json.loads((base / "pages" / f"{d['id']}.json").read_text())["stats"]
        for d in _ready(args)
    }
    text = report.render(
        args.collection, _manifest(args), stats, _load_chunks(args), args.max_chars
    )
    (base / "report.md").write_text(text)
    print(f"wrote {base / 'report.md'}")
    return 0


def _index(args: argparse.Namespace) -> int:
    from .store import index_collection

    # Access keys come from the collection file as it is now, not from the fetched
    # manifest, which may predate them: a stale manifest must not open a document.
    # Loading the file also enforces access = "required".
    coll = load_collection(args.collections / f"{args.collection}.toml")
    keys = {src.id: list(src.access) for src in coll.documents}
    docs = _ready(args)
    if stale := [d["id"] for d in docs if d["id"] not in keys]:
        raise SystemExit(f"not in the collection file any more: {stale}: run fetch again")
    docs = [dict(d, access=keys[d["id"]]) for d in docs]
    embedder = from_env()
    done = index_collection(_store(), embedder, args.collection, docs, _load_chunks(args))
    print(
        f"{args.collection} ({embedder.model}): {done['indexed']} documents indexed"
        f" ({done['chunks']} chunks), {done['unchanged']} unchanged, {done['removed']} removed"
        + (f", citation or access keys updated on {done['updated']}" if done["updated"] else "")
    )
    return 0


def _search(args: argparse.Namespace) -> int:
    from .search import search

    hits = search(
        _indexed(_store(), args.collection),
        from_env(),
        args.collection,
        args.query,
        limit=args.limit,
        mode=args.mode,
        access="all" if args.access == "all" else [k for k in args.access.split(",") if k],
    )
    if not hits:
        print("No passage matched.")
    for n, h in enumerate(hits, start=1):
        c = h.citation()
        ranks = ", ".join(f"{k} #{v}" for k, v in h.ranks.items())
        print(f"[{n}] {c['title']}, {c['section'] or '(no section)'}, p{c['pages']} ({ranks})")
        print(f"    {c['source']}")
        text = " ".join(h.text.split())
        print(f"    {text[:400]}{'...' if len(text) > 400 else ''}\n")
    return 0


def _eval(args: argparse.Namespace) -> int:
    path = args.evals / f"{args.collection}.jsonl"
    questions = evals.load_questions(path)
    embedder = from_env()
    results = evals.score(
        _indexed(_store(), args.collection), embedder, args.collection, questions, k=args.k
    )
    print(f"{len(questions)} questions, {embedder.model}, k={args.k}\n")
    print(evals.render(results, args.k))
    out = args.data / args.collection / "evals"
    out.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    run = {
        "at": stamp,
        "model": embedder.model,
        "chunking": asdict(_config(args)),
        "k": args.k,
        "questions": len(questions),
        "results": results,
    }
    (out / f"{stamp}.json").write_text(json.dumps(run, indent=1) + "\n")
    recall = results["hybrid"][f"hit@{args.k}"]
    if recall < args.min_recall:
        print(f"\nFAIL: hybrid hit@{args.k} {recall:.2f} is below the floor {args.min_recall:.2f}")
        return 1
    return 0


def _serve(args: argparse.Namespace) -> int:
    from .serve import build_server

    names = [args.collection, *args.more]
    descriptions = {n: load_collection(args.collections / f"{n}.toml").description for n in names}
    token = os.environ.get("UBIXCOLLIE_GATEWAY_TOKEN", "")
    keys = [k for k in args.access.split(",") if k]
    if args.http and keys:
        raise SystemExit("--access is for stdio; over HTTP the gateway sends each caller's keys")
    store = _indexed(_store(), *names)
    server = build_server(
        store,
        from_env(),
        descriptions,
        gateway_token=token,
        access=keys,
        ready=store.ping,
        mode=args.mode,
    )
    if args.http:
        server.run("streamable-http", host=args.host, port=args.port)
    else:
        server.run("stdio")
    return 0


def _all(args: argparse.Namespace) -> int:
    for step in (_fetch, _extract, _chunk, _report, _index):
        rc = step(args)
        if rc:
            return rc
    return 0


def main(argv: list[str] | None = None) -> int:
    env = os.environ.get
    parser = argparse.ArgumentParser(prog="ubixcollie", description=__doc__.split("\n\n")[0])
    parser.add_argument("--data", type=Path, default=Path(env("UBIXCOLLIE_DATA", "data")))
    parser.add_argument(
        "--collections", type=Path, default=Path(env("UBIXCOLLIE_COLLECTIONS", "collections"))
    )
    parser.add_argument("--evals", type=Path, default=Path(env("UBIXCOLLIE_EVALS", "evals")))
    sub = parser.add_subparsers(dest="cmd", required=True)
    steps = {
        "fetch": (_fetch, "gather a collection's documents and write manifest.json"),
        "extract": (_extract, "documents to page text (pages/<id>.json)"),
        "chunk": (_chunk, "page text to chunks (chunks/<id>.jsonl)"),
        "report": (_report, "write report.md on extraction and chunking"),
        "index": (_index, "embed changed documents and store them in PostgreSQL"),
        "all": (_all, "fetch, extract, chunk, report and index"),
        "search": (_search, "search a collection"),
        "eval": (_eval, "score retrieval against evals/<collection>.jsonl"),
        "serve": (_serve, "run the MCP server with one search tool per collection"),
    }
    defaults = ChunkConfig()
    for name, (fn, help_text) in steps.items():
        p = sub.add_parser(name, help=help_text)
        p.add_argument("collection")
        p.set_defaults(fn=fn)
        if name in ("fetch", "all"):
            p.add_argument("--force", action="store_true", help="download again")
        if name in ("chunk", "report", "index", "all", "eval"):
            p.add_argument("--max-chars", type=int, default=defaults.max_chars)
            p.add_argument("--min-chars", type=int, default=defaults.min_chars)
            p.add_argument("--overlap", type=int, default=defaults.overlap_chars)
        if name == "search":
            p.add_argument("query")
            p.add_argument("--limit", type=int, default=5)
            p.add_argument("--mode", choices=["hybrid", "vector", "keyword"], default="hybrid")
            p.add_argument(
                "--access", default="all", help='search as a caller with these keys: "hr,legal"'
            )
        if name == "eval":
            p.add_argument("-k", type=int, default=5)
            p.add_argument("--min-recall", type=float, default=0.0, help="fail below this")
        if name == "serve":
            p.add_argument("more", nargs="*", help="more collections")
            p.add_argument("--http", action="store_true", help="Streamable HTTP, not stdio")
            p.add_argument("--host", default="127.0.0.1")
            p.add_argument("--port", type=int, default=8000)
            p.add_argument("--access", default="", help="stdio: the user's keys, as hr,legal")
            p.add_argument(
                "--mode",
                choices=["hybrid", "vector", "keyword"],
                default="hybrid",
                help="how the tools search; pick by running eval on your own questions",
            )
    args = parser.parse_args(argv)
    try:
        rc: int = args.fn(args)
    except KeyboardInterrupt:
        return 130
    except Exception as e:
        # One line for the person at the terminal; the traceback when debugging.
        if env("UBIXCOLLIE_DEBUG"):
            raise
        print(f"ubixcollie: {type(e).__name__}: {e}", file=sys.stderr)
        print("  (set UBIXCOLLIE_DEBUG=1 for the traceback)", file=sys.stderr)
        return 2
    return rc


if __name__ == "__main__":
    sys.exit(main())

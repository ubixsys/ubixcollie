"""Collection files, fetching (with the network stubbed out), boilerplate removal, report."""

from __future__ import annotations

import hashlib
import json
import urllib.request
from pathlib import Path
from typing import ClassVar

import pytest

from ubixcollie import extract, fetch
from ubixcollie.extract import ExtractStats
from ubixcollie.model import Chunk
from ubixcollie.report import chunk_problems, render
from ubixcollie.sources import Collection, Source, load_collection

ROOT = Path(__file__).parent.parent


def test_shipped_collections_load() -> None:
    for path in (ROOT / "collections").glob("*.toml"):
        coll = load_collection(path)
        assert coll.name == path.stem
        assert all(d.url.startswith("https://") for d in coll.documents)


@pytest.mark.parametrize(
    ("body", "error"),
    [
        ('name = "Bad Name"\n', "lowercase id"),
        ('name = "c"\n', "no documents"),
        ('name = "c"\n[[document]]\nid = "a"\ntitle = "A"\nurl = "http://x"\n', "https"),
        (
            'name = "c"\n'
            '[[document]]\nid = "a"\ntitle = "A"\nurl = "https://x/a"\n'
            '[[document]]\nid = "a"\ntitle = "B"\nurl = "https://x/b"\n',
            "duplicate",
        ),
        (
            'name = "c"\n[[document]]\nid = "a"\ntitle = "A"\nurl = "https://x/a"\n'
            'access = ["HR"]\n',
            "lowercase keys",
        ),
        (
            'name = "c"\naccess = "closed"\n[[document]]\nid = "a"\ntitle = "A"\nurl = "https://x/a"\n',
            '"required"',
        ),
        (
            'name = "c"\naccess = "required"\n'
            '[[document]]\nid = "a"\ntitle = "A"\nurl = "https://x/a"\naccess = ["hr"]\n'
            '[[document]]\nid = "b"\ntitle = "B"\nurl = "https://x/b"\n',
            r"have no keys: \['b'\]",
        ),
    ],
)
def test_bad_collection_files_are_refused(tmp_path: Path, body: str, error: str) -> None:
    path = tmp_path / "c.toml"
    path.write_text(body)
    with pytest.raises(ValueError, match=error):
        load_collection(path)


def _collection() -> Collection:
    return Collection(
        "demo",
        (
            Source("one", "One", "https://example.test/one.pdf"),
            Source("two", "Two", "https://example.test/two.pdf"),
        ),
    )


def test_fetch_writes_files_and_manifest(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    def fake(url: str) -> tuple[bytes, str]:
        calls.append(url)
        if url.endswith("two.pdf"):
            raise OSError("HTTP Error 403: Forbidden")
        return b"%PDF-1.7 one", "pdf"

    monkeypatch.setattr(fetch, "_download", fake)
    manifest = fetch.fetch_collection(_collection(), tmp_path)

    one, two = manifest["documents"]
    assert (tmp_path / "demo" / "one.pdf").read_bytes() == b"%PDF-1.7 one"
    assert one["sha256"] == hashlib.sha256(b"%PDF-1.7 one").hexdigest()
    assert one["bytes"] == 12
    assert one["fetched_at"].endswith("+00:00")
    assert "403" in two["error"]
    assert not (tmp_path / "demo" / "two.pdf").exists()
    on_disk = json.loads((tmp_path / "demo" / "manifest.json").read_text())
    assert on_disk == manifest

    # A second run skips what it has and retries what failed.
    calls.clear()
    fetch.fetch_collection(_collection(), tmp_path)
    assert calls == ["https://example.test/two.pdf"]


@pytest.mark.parametrize(
    ("body", "content_type", "kind"),
    [
        (b"%PDF-1.7 x", "application/octet-stream", "pdf"),
        (b"<!DOCTYPE html><p>Hi</p>", "text/html; charset=utf-8", "html"),
        (b"<p>Hi</p>", "text/html", "html"),
        (b"# Title", "text/markdown", "md"),
        (b'{"a": 1}', "application/json", None),
    ],
)
def test_download_knows_the_document_type(
    monkeypatch: pytest.MonkeyPatch, body: bytes, content_type: str, kind: str | None
) -> None:
    class Resp:
        headers: ClassVar[dict[str, str]] = {"Content-Type": content_type}

        def __enter__(self) -> Resp:
            return self

        def __exit__(self, *a: object) -> None:
            return None

        def read(self, n: int) -> bytes:
            return body

    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout: Resp())
    if kind is None:
        with pytest.raises(ValueError, match="not a PDF, HTML or Markdown"):
            fetch._download("https://example.test/x")
    else:
        assert fetch._download("https://example.test/x") == (body, kind)


def test_local_files_and_folders(tmp_path: Path) -> None:
    docs = tmp_path / "help"
    (docs / "billing").mkdir(parents=True)
    (docs / "billing" / "refunds.md").write_text("# Refunds\nWithin 30 days.\n")
    (docs / "returns_policy.html").write_text("<h1>Returns</h1><p>Keep the receipt.</p>")
    (docs / "notes.docx").write_bytes(b"ignored")
    (tmp_path / "faq.md").write_text("# FAQ\n")
    coll_file = tmp_path / "help.toml"
    coll_file.write_text(
        'name = "help"\ndescription = "Customer help articles."\n'
        '[[document]]\nid = "faq"\ntitle = "FAQ"\npath = "faq.md"\n'
        'url = "https://help.example.test/faq"\n'
        '[[folder]]\npath = "help"\n'
    )
    coll = load_collection(coll_file)
    assert coll.description == "Customer help articles."
    assert [d.id for d in coll.documents] == ["faq", "billing-refunds", "returns-policy"]
    assert coll.documents[0].citation == "https://help.example.test/faq"
    assert coll.documents[1].citation == "file:refunds.md"
    assert coll.documents[2].title == "Returns policy"

    manifest = fetch.fetch_collection(coll, tmp_path / "data")
    kinds = {d["id"]: (d["type"], d["file"]) for d in manifest["documents"]}
    assert kinds["billing-refunds"] == ("md", "billing-refunds.md")
    assert kinds["returns-policy"] == ("html", "returns-policy.html")


def test_running_headers_footers_and_page_numbers_are_removed() -> None:
    # Numbered headings at the top of each page look alike once numbers are blanked;
    # they must survive, while the running title and the page numbers go.
    words = ["Purpose", "Roles", "Risk", "Review"]
    body = [[f"{w} is covered here.", f"More on {w.lower()}."] for w in words]
    pages = [
        ["Example Plan Policy", f"## Section {n}", *body[n - 1], f"Page {n} of 4"]
        for n in range(1, 5)
    ]
    pages[2].append("(This page left blank intentionally)")
    stats = ExtractStats()
    out = extract._strip_boilerplate(pages, stats)
    for n, lines in enumerate(out, start=1):
        assert lines == [f"## Section {n}", *body[n - 1]]
    assert stats.boilerplate_lines_removed == 9


def test_line_seen_on_few_pages_is_kept() -> None:
    pages = [["Intro", "Body"], ["Intro", "More"], ["Other", "Text"], ["Last", "Page"]]
    out = extract._strip_boilerplate(pages, ExtractStats())
    assert out[0] == ["Intro", "Body"]


def test_table_rows_drop_merged_cells() -> None:
    rows: list[list[str | None]] = [["Class", None, "Target"], ["Equity\nglobal", "", "50%"]]
    assert extract._render_table(rows) == ["Class | Target", "Equity global | 50%"]


def _chunk(text: str, **kw: object) -> Chunk:
    base: dict[str, object] = dict(
        document="d", index=0, section="S", page_start=1, page_end=1, text=text
    )
    base.update(kw)
    return Chunk(**base)  # type: ignore[arg-type]


def test_problem_flags() -> None:
    assert chunk_problems(_chunk("Short."), 2000) == ["tiny"]
    assert "no section" in chunk_problems(_chunk("x " * 200, section=""), 2000)
    assert "oversize clause or table" in chunk_problems(_chunk("y" * 3000, oversize=True), 2000)
    spaced = "A s s e t A l l o c a t i o n P o l i c y f o r t h e p l a n " * 3
    assert "broken words" in chunk_problems(_chunk(spaced), 2000)
    assert chunk_problems(_chunk("A plain sentence that reads well. " * 10), 2000) == []


def test_report_lists_failures_and_worst_chunks() -> None:
    manifest = {"documents": [{"id": "a"}, {"id": "b", "error": "HTTPError: 403"}]}
    stats = {
        "a": {
            "pages": 2,
            "tables_kept": 0,
            "tables_dropped_one_column": 0,
            "heading_lines": 1,
            "boilerplate_lines_removed": 0,
            "unreadable_lines": 0,
        }
    }
    chunks = {"a": [_chunk("Short."), _chunk("A plain sentence that reads well. " * 10)]}
    text = render("demo", manifest, stats, chunks, 2000)
    assert "`b`: HTTPError: 403" in text
    assert "| `a` | 2 |" in text
    assert "top 12 of 1 flagged" in text


def test_cli_reports_errors_in_one_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from ubixcollie.cli import main

    monkeypatch.delenv("UBIXCOLLIE_DEBUG", raising=False)
    rc = main(["--collections", str(tmp_path), "fetch", "nope"])
    err = capsys.readouterr().err
    assert rc == 2
    assert err.startswith("ubixcollie: ") and "Traceback" not in err


def test_access_keys_reach_the_manifest(tmp_path: Path) -> None:
    (tmp_path / "help").mkdir()
    (tmp_path / "help" / "refunds.md").write_text("# Refunds\nWithin 30 days.\n")
    (tmp_path / "pay.md").write_text("# Pay\nPaid monthly.\n")
    (tmp_path / "c.toml").write_text(
        'name = "c"\n'
        '[[document]]\nid = "pay"\ntitle = "Pay"\npath = "pay.md"\naccess = ["hr", "hr", "legal"]\n'
        '[[folder]]\npath = "help"\naccess = ["support"]\n'
    )
    coll = load_collection(tmp_path / "c.toml")
    assert {d.id: d.access for d in coll.documents} == {
        "pay": ("hr", "legal"),
        "refunds": ("support",),
    }
    manifest = fetch.fetch_collection(coll, tmp_path / "data")
    assert {d["id"]: d["access"] for d in manifest["documents"]} == {
        "pay": ["hr", "legal"],
        "refunds": ["support"],
    }


def _synced(tmp_path: Path, lines: list[str], extra: str = "") -> Path:
    """A collection whose documents come from a manifest an outside sync wrote."""
    (tmp_path / "export" / "docs").mkdir(parents=True)
    (tmp_path / "export" / "docs" / "leave.md").write_text("# Leave\nTwenty days a year.\n")
    (tmp_path / "export" / "docs" / "faq.html").write_text("<h1>FAQ</h1><p>Ask us.</p>")
    (tmp_path / "export" / "documents.jsonl").write_text("\n".join(lines) + "\n")
    (tmp_path / "c.toml").write_text(
        f'name = "c"\n{extra}[[manifest]]\npath = "export/documents.jsonl"\n'
    )
    return tmp_path / "c.toml"


def test_a_manifest_written_by_a_sync_lists_the_documents(tmp_path: Path) -> None:
    path = _synced(
        tmp_path,
        [
            '{"id": "leave", "title": "Leave policy", "path": "docs/leave.md",'
            ' "url": "https://docs.example.test/leave", "access": ["hr"]}',
            "",
            '{"id": "faq", "title": "FAQ", "path": "docs/faq.html"}',
        ],
    )
    coll = load_collection(path)
    leave, faq = coll.documents
    assert (leave.id, leave.title, leave.access) == ("leave", "Leave policy", ("hr",))
    assert leave.citation == "https://docs.example.test/leave"
    assert leave.path == (tmp_path / "export" / "docs" / "leave.md").resolve()
    assert (faq.citation, faq.access) == ("file:faq.html", ())
    manifest = fetch.fetch_collection(coll, tmp_path / "data")
    assert [d["access"] for d in manifest["documents"]] == [["hr"], []]
    assert all("sha256" in d for d in manifest["documents"])


@pytest.mark.parametrize(
    ("lines", "extra", "error"),
    [
        (['{"id": "leave", "title": "Leave"'], "", r"documents.jsonl:1: not JSON"),
        (['{"id": "ok", "title": "Ok", "path": "docs/leave.md"}', '{"id": "x", "title": "X"}'],
         "", r"documents.jsonl:2: a manifest line needs a 'path'"),
        (['{"id": "faq", "title": "FAQ", "path": "docs/faq.html"}'], 'access = "required"\n',
         r"have no keys: \['faq'\]"),
        (['{"id": "x", "title": "X", "path": "../outside.md"}'], "",
         r"documents.jsonl:1: 'path' must be inside the manifest's folder"),
        (['{"id": "x", "title": "X", "path": "/elsewhere/notes.md"}'], "",
         r"documents.jsonl:1: 'path' must be inside the manifest's folder"),
    ],
)  # fmt: skip
def test_bad_manifest_lines_are_refused_with_their_line(
    tmp_path: Path, lines: list[str], extra: str, error: str
) -> None:
    with pytest.raises(ValueError, match=error):
        load_collection(_synced(tmp_path, lines, extra))


def test_document_ids_may_keep_case_and_underscores(tmp_path: Path) -> None:
    (tmp_path / "a.md").write_text("# A\nText.\n")
    (tmp_path / "c.toml").write_text(
        'name = "c"\n[[document]]\nid = "1AbC_d-9"\ntitle = "A"\npath = "a.md"\n'
    )
    assert [d.id for d in load_collection(tmp_path / "c.toml").documents] == ["1AbC_d-9"]
    (tmp_path / "c.toml").write_text(
        'name = "c"\n[[document]]\nid = "Doc"\ntitle = "A"\npath = "a.md"\n'
        '[[document]]\nid = "doc"\ntitle = "B"\npath = "a.md"\n'
    )
    with pytest.raises(ValueError, match="duplicate document id 'doc' \\(ids ignore case\\)"):
        load_collection(tmp_path / "c.toml")


def test_a_failed_write_leaves_the_old_file_and_no_litter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ubixcollie.files import write_atomic

    path = tmp_path / "a.jsonl"
    write_atomic(path, "old\n")

    def full(self: Path, data: bytes) -> int:
        with self.open("wb") as f:
            f.write(data[:2])
        raise OSError("disk full")

    monkeypatch.setattr(Path, "write_bytes", full)
    with pytest.raises(OSError, match="disk full"):
        write_atomic(path, "new text\n")
    assert path.read_text() == "old\n"
    assert list(tmp_path.iterdir()) == [path]

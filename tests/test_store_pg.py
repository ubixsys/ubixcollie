"""PostgreSQL with pgvector, for real. Runs only when UBIXCOLLIE_TEST_DSN names a database
it may write to (CI starts a throwaway one); every table in it may be dropped."""

from __future__ import annotations

import asyncio
import json
import os
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from ubixcollie.chunk import ChunkConfig, chunk_document
from ubixcollie.embed import HashEmbedder
from ubixcollie.model import Chunk
from ubixcollie.search import search

from .conftest import pages_from

DSN = os.environ.get("UBIXCOLLIE_TEST_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="UBIXCOLLIE_TEST_DSN is not set")

POLICY = """\
1. Purpose
This statement sets out how the trustees invest the plan's assets.
2. Credit Quality
(a) At least 80% of bonds are rated investment grade, BBB- or better.
(b) No more than 10% of the portfolio is held in any single issuer.
3. Proxy Voting
Managers vote proxies in the members' interest and report each vote.
4. Liquidity
Cash covers six months of benefit payments.
"""
HELP = "## Passwords\nReset a password from the sign-in page.\n"
FEES = """\
1. Fees
Fund A fees are 10 bps and its fees are paid quarterly.
2. Fees
Fund B fees are 20 bps and its fees accrue daily.
3. Fees
Fund C fees are 30 bps and its fees are reviewed yearly.
4. Ticker
Fund D trades under the ticker PSCSX.
"""


@pytest.fixture
def store() -> Iterator[object]:
    import psycopg

    from ubixcollie.store import PgStore

    with psycopg.connect(DSN, autocommit=True) as conn:
        conn.execute("DROP TABLE IF EXISTS chunks, documents")
    s = PgStore(DSN)
    s.migrate()
    yield s


def _doc(doc_id: str, sha: str = "a" * 64) -> dict[str, str]:
    return {
        "id": doc_id,
        "title": doc_id.title(),
        "source": f"https://example.test/{doc_id}",
        "sha256": sha,
    }


def _chunks(doc_id: str, text: str) -> list[Chunk]:
    return chunk_document(doc_id, pages_from(text), ChunkConfig(min_chars=10))


def _index(
    store: object, docs: list[dict[str, Any]], collection: str = "policy", extra: str = ""
) -> dict[str, int]:
    from ubixcollie.store import PgStore, index_collection

    assert isinstance(store, PgStore)
    texts = {"policy": POLICY + extra, "help": HELP, "fees": FEES}
    chunks = {d["id"]: _chunks(d["id"], texts[d["id"]]) for d in docs}
    return index_collection(store, HashEmbedder(), collection, docs, chunks)


def test_exact_term_ranks_in_top_three(store: object) -> None:
    from ubixcollie.store import PgStore

    assert isinstance(store, PgStore)
    _index(store, [_doc("policy")])
    hits = search(store, HashEmbedder(), "policy", "What is the minimum rating, BBB-?", limit=3)
    assert any("BBB-" in h.text for h in hits)
    top = search(store, HashEmbedder(), "policy", "BBB-", limit=3, mode="keyword")
    assert top and "BBB-" in top[0].text
    assert top[0].section == "2. Credit Quality"
    assert top[0].source == "https://example.test/policy"


def test_a_rare_term_outweighs_common_ones(store: object) -> None:
    # "fees" is in three chunks, twice each; the ticker is in one. Ranking by how rare each
    # word is puts the ticker's chunk first; ranking by density alone does not.
    from ubixcollie.store import PgStore

    assert isinstance(store, PgStore)
    _index(store, [_doc("fees")], collection="fees")
    top = search(store, HashEmbedder(), "fees", "fees for PSCSX", limit=4, mode="keyword")
    assert top and "PSCSX" in top[0].text


def test_every_result_has_a_citation(store: object) -> None:
    from ubixcollie.store import PgStore

    assert isinstance(store, PgStore)
    _index(store, [_doc("policy")])
    for mode in ("vector", "keyword", "hybrid"):
        for h in search(store, HashEmbedder(), "policy", "proxy votes", mode=mode):
            c = h.citation()
            assert c["document"] and c["section"] and c["pages"] and c["source"]


def test_unchanged_documents_are_not_rewritten(store: object) -> None:
    from ubixcollie.store import PgStore

    assert isinstance(store, PgStore)
    first = _index(store, [_doc("policy")])
    assert first["indexed"] == 1 and first["chunks"] >= 4
    assert _index(store, [_doc("policy")]) == {
        "indexed": 0,
        "unchanged": 1,
        "chunks": 0,
        "removed": 0,
        "updated": 0,
    }
    changed = _index(store, [_doc("policy", sha="b" * 64)])
    assert changed["indexed"] == 1
    assert store.counts("policy") == (1, first["chunks"])
    # Same source, different chunks (a new chunker, say): indexed again.
    review = "5. Review\nThe trustees review this statement every year.\n"
    rechunked = _index(store, [_doc("policy", sha="b" * 64)], extra=review)
    assert rechunked["indexed"] == 1
    assert store.counts("policy") == (1, first["chunks"] + 1)


def test_collections_are_separate_and_removed_documents_go(store: object) -> None:
    from ubixcollie.store import PgStore

    assert isinstance(store, PgStore)
    _index(store, [_doc("policy")])
    _index(store, [_doc("help")], collection="help")
    assert search(store, HashEmbedder(), "help", "BBB- bonds", mode="keyword") == []
    assert search(store, HashEmbedder(), "help", "password")[0].document == "help"
    assert _index(store, [], collection="help")["removed"] == 1
    assert store.counts("help") == (0, 0)
    assert store.counts("policy")[0] == 1


def test_cli_refuses_a_collection_with_nothing_indexed(
    store: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ubixcollie.cli import main

    monkeypatch.setenv("UBIXCOLLIE_DSN", DSN)
    monkeypatch.delenv("UBIXCOLLIE_EMBED_URL", raising=False)
    with pytest.raises(SystemExit, match="'nope' has nothing indexed"):
        main(["search", "nope", "anything"])


@contextmanager
def _serving(tmp_path: Path, collection: str, extra_env: dict[str, str]) -> Iterator[int]:
    """The real `serve --http` command in its own process; yields its port."""
    (tmp_path / "policy.md").write_text("placeholder: the test indexes its own text\n")
    (tmp_path / f"{collection}.toml").write_text(
        f'name = "{collection}"\ndescription = "a test policy"\n'
        '[[document]]\nid = "policy"\ntitle = "Policy"\npath = "policy.md"\n'
    )
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    env = {k: v for k, v in os.environ.items() if not k.startswith("UBIXCOLLIE_")}
    env |= {"UBIXCOLLIE_DSN": DSN, **extra_env}
    cmd = [sys.executable, "-m", "ubixcollie", "--collections", str(tmp_path)]
    cmd += ["serve", collection, "--http", "--port", str(port)]
    proc = subprocess.Popen(cmd, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    try:
        deadline = time.monotonic() + 20
        while True:
            assert proc.poll() is None, proc.stderr.read().decode() if proc.stderr else ""
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.5).close()
                break
            except OSError:
                assert time.monotonic() < deadline, "server did not start listening"
                time.sleep(0.2)
        yield port
    finally:
        proc.terminate()
        proc.wait(timeout=10)


def test_serve_over_http_returns_cited_passages(store: object, tmp_path: Path) -> None:
    # The real command, in its own process, over Streamable HTTP: what a gateway would call.
    from mcp.client.client import Client

    _index(store, [_doc("policy")])
    with _serving(tmp_path, "policy", {}) as port:

        async def run() -> None:
            async with Client(f"http://127.0.0.1:{port}/mcp") as client:
                tools = [t.name for t in (await client.list_tools()).tools]
                assert tools == ["search_policy"]
                result = await client.call_tool("search_policy", {"query": "BBB-", "limit": 3})
                assert not result.is_error and result.structured_content is not None
                (top, *_) = result.structured_content["results"]
                assert "BBB-" in top["text"]
                assert top["citation"]["section"] == "2. Credit Quality"
                assert top["citation"]["source"] == "https://example.test/policy"
                assert top["score"] > 0

        asyncio.run(run())


def test_serve_over_http_takes_keys_only_from_the_gateway(store: object, tmp_path: Path) -> None:
    import httpx2
    from mcp.client.client import Client
    from mcp.client.streamable_http import streamable_http_client

    _index(store, [{**_doc("policy"), "access": ["investments"]}], collection="locked")

    async def ask(port: int, headers: dict[str, str]) -> tuple[bool, list[str]]:
        http = httpx2.AsyncClient(headers=headers)
        transport = streamable_http_client(f"http://127.0.0.1:{port}/mcp", http_client=http)
        async with http, Client(transport) as client:
            r = await client.call_tool("search_locked", {"query": "BBB-", "limit": 3})
            found = [
                h["citation"]["document"] for h in (r.structured_content or {}).get("results", [])
            ]
            return r.is_error, sorted(set(found))

    keys = {"X-Ubixcollie-Access": "investments"}
    with _serving(tmp_path, "locked", {"UBIXCOLLIE_GATEWAY_TOKEN": "s3cret"}) as port:
        assert asyncio.run(ask(port, {"Authorization": "Bearer s3cret", **keys})) == (
            False,
            ["policy"],
        )
        assert asyncio.run(ask(port, {"Authorization": "Bearer s3cret"})) == (False, [])
        assert asyncio.run(ask(port, keys))[0]  # no secret: refused
    with _serving(tmp_path, "locked", {}) as port:  # no secret configured: header ignored
        assert asyncio.run(ask(port, keys)) == (False, [])


def _post(port: int, path: str, body: object, headers: dict[str, str]) -> tuple[int, Any]:
    import urllib.error
    import urllib.request

    data = body if isinstance(body, bytes) else None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def test_plain_json_search_takes_the_same_keys_as_the_tools(store: object, tmp_path: Path) -> None:
    _index(store, [{**_doc("policy"), "access": ["investments"]}], collection="locked")
    ask = {"collection": "locked", "query": "BBB-", "limit": 3}
    ok = {"Authorization": "Bearer s3cret", "Content-Type": "application/json"}
    with _serving(tmp_path, "locked", {"UBIXCOLLIE_GATEWAY_TOKEN": "s3cret"}) as port:
        assert _post(port, "/health", None, {}) == (
            200,
            {"status": "ok", "collections": ["locked"]},
        )
        assert _post(port, "/ready", None, {}) == (
            200,
            {"status": "ready", "collections": ["locked"]},
        )
        status, out = _post(port, "/search", ask, {**ok, "X-Ubixcollie-Access": "investments"})
        assert status == 200 and out["results"]
        top = out["results"][0]
        assert top["citation"]["document"] == "policy" and top["score"] > 0
        assert set(top["matched"]) <= {"vector", "keyword"} and top["matched"]
        keyed = {**ok, "X-Ubixcollie-Access": "investments"}
        status, out = _post(port, "/search", {**ask, "mode": "vector"}, keyed)
        assert status == 200 and all(r["matched"] == ["vector"] for r in out["results"])
        assert all(-1 <= r["similarity"] <= 1 for r in out["results"])
        assert _post(port, "/search", {**ask, "mode": "fuzzy"}, keyed)[0] == 400
        assert "BBB-" in top["text"]
        status, out = _post(port, "/search", ask, ok)  # no keys: the document is hidden
        assert status == 200 and out["results"] == [] and out["note"]
        assert _post(port, "/search", ask, {"X-Ubixcollie-Access": "investments"})[0] == 401
        assert _post(port, "/search", {**ask, "collection": "other"}, ok)[0] == 404
        assert _post(port, "/search", {"collection": "locked"}, ok)[0] == 400
        for bad in ({**ask, "limit": "5"}, {**ask, "limit": True}, b"not json"):
            assert _post(port, "/search", bad, ok)[0] == 400
    broken = {"UBIXCOLLIE_EMBED_URL": "http://127.0.0.1:9/v1", "UBIXCOLLIE_EMBED_MODEL": "m"}
    with _serving(tmp_path, "locked", {"UBIXCOLLIE_GATEWAY_TOKEN": "s3cret", **broken}) as port:
        status, out = _post(port, "/search", ask, ok)  # the embedding endpoint is down
        assert status == 503 and out == {"error": "Search failed (URLError). Try again later."}


def test_tables_can_live_in_their_own_schema(store: object) -> None:
    import psycopg

    from ubixcollie.store import PgStore, index_collection

    with psycopg.connect(DSN, autocommit=True) as conn:
        conn.execute("DROP SCHEMA IF EXISTS collie CASCADE; CREATE SCHEMA collie")
    own = PgStore(DSN + " options='-csearch_path=collie,public'")
    chunks = {"policy": _chunks("policy", POLICY)}
    index_collection(own, HashEmbedder(), "apart", [_doc("policy")], chunks)
    assert search(own, HashEmbedder(), "apart", "BBB-", mode="hybrid")
    with psycopg.connect(DSN, autocommit=True) as conn:
        where = conn.execute(
            "SELECT table_schema FROM information_schema.tables WHERE table_name = 'chunks'"
        ).fetchall()
        conn.execute("DROP SCHEMA collie CASCADE")
    assert ("collie",) in [tuple(r) for r in where]


def test_access_keys_filter_search_before_ranking(store: object) -> None:
    from ubixcollie.store import PgStore

    assert isinstance(store, PgStore)
    docs: list[dict[str, Any]] = [{**_doc("policy"), "access": ["investments"]}, _doc("help")]
    _index(store, docs, collection="mixed")
    for mode in ("vector", "keyword", "hybrid"):
        # No keys: only the document without keys, even for a query that names the other.
        nobody = search(store, HashEmbedder(), "mixed", "BBB- bonds password", mode=mode)
        assert nobody and {h.document for h in nobody} == {"help"}
        wrong = search(store, HashEmbedder(), "mixed", "BBB- bonds", mode=mode, access=["hr"])
        assert {h.document for h in wrong} <= {"help"}
        right = search(
            store, HashEmbedder(), "mixed", "BBB- bonds", mode=mode, access=["hr", "investments"]
        )
        assert "policy" in {h.document for h in right}
        everyone = search(store, HashEmbedder(), "mixed", "BBB- bonds", mode=mode, access="all")
        assert "policy" in {h.document for h in everyone}
        # A key spelled "all", as a gateway could send it, is just a key.
        spelled = search(store, HashEmbedder(), "mixed", "BBB- bonds", mode=mode, access=["all"])
        assert {h.document for h in spelled} <= {"help"}


def test_hidden_documents_do_not_move_a_visible_score(store: object) -> None:
    from ubixcollie.store import PgStore

    assert isinstance(store, PgStore)
    # Keyword scores weigh words by rarity; that must be counted over visible chunks only.
    hidden = {**_doc("fees"), "access": ["finance"]}
    _index(store, [_doc("policy")], collection="alone")
    _index(store, [_doc("policy"), hidden], collection="beside")

    def scores(coll: str) -> list[tuple[str, int, float]]:
        hits = store.keyword_search(coll, "bonds issuer fees", 10, ())  # raw scores
        return [(h.document, h.chunk, round(h.score, 9)) for h in hits]

    assert scores("alone") and scores("beside") == scores("alone")


def test_a_new_citation_is_stored_without_embedding_again(store: object) -> None:
    from ubixcollie.store import PgStore

    assert isinstance(store, PgStore)
    _index(store, [_doc("policy")], collection="moved")
    moved = {**_doc("policy"), "source": "https://example.test/new-home"}
    done = _index(store, [moved], collection="moved")
    assert (done["indexed"], done["updated"]) == (0, 1)
    (top, *_) = search(store, HashEmbedder(), "moved", "BBB-", mode="keyword")
    assert top.source == "https://example.test/new-home"


def test_changing_only_access_keys_does_not_embed_again(store: object) -> None:
    from ubixcollie.store import PgStore

    assert isinstance(store, PgStore)
    _index(store, [_doc("policy")], collection="keys")
    assert search(store, HashEmbedder(), "keys", "BBB-", mode="keyword")
    done = _index(store, [{**_doc("policy"), "access": ["investments"]}], collection="keys")
    assert (done["indexed"], done["unchanged"], done["updated"]) == (0, 1, 1)
    assert search(store, HashEmbedder(), "keys", "BBB-", mode="keyword") == []
    hits = search(store, HashEmbedder(), "keys", "BBB-", mode="keyword", access=["investments"])
    assert hits and hits[0].document == "policy"


def test_index_takes_keys_from_the_collection_not_a_stale_manifest(
    store: object,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # A manifest fetched before keys were added must not open a restricted document.
    from ubixcollie.cli import main
    from ubixcollie.store import PgStore

    assert isinstance(store, PgStore)
    monkeypatch.setenv("UBIXCOLLIE_DSN", DSN)
    monkeypatch.delenv("UBIXCOLLIE_EMBED_URL", raising=False)
    (tmp_path / "pay.md").write_text("# Pay\nSalaries are paid on the last working day.\n")
    toml = tmp_path / "stale.toml"
    toml.write_text('name = "stale"\n[[document]]\nid = "pay"\ntitle = "Pay"\npath = "pay.md"\n')
    run = ["--collections", str(tmp_path), "--data", str(tmp_path / "data")]
    for step in ("fetch", "extract", "chunk", "index"):
        assert main([*run, step, "stale"]) == 0
    assert search(store, HashEmbedder(), "stale", "salaries", mode="keyword")
    toml.write_text(toml.read_text() + 'access = ["hr"]\n')  # keys added, no new fetch
    assert main([*run, "index", "stale"]) == 0
    assert search(store, HashEmbedder(), "stale", "salaries", mode="keyword") == []
    toml.write_text(
        toml.read_text().replace('name = "stale"', 'name = "stale"\naccess = "required"')
    )
    toml.write_text(toml.read_text().replace('access = ["hr"]\n', ""))  # strict mode, no keys
    assert main([*run, "index", "stale"]) != 0
    assert "have no keys" in capsys.readouterr().err


def test_ping_is_quick_and_fails_fast_when_the_database_is_gone(store: object) -> None:
    import psycopg

    from ubixcollie.store import PgStore

    assert isinstance(store, PgStore)
    store.ping()
    gone = PgStore("host=127.0.0.1 port=9 dbname=x user=x")  # nothing listens there
    start = time.monotonic()
    with pytest.raises(psycopg.OperationalError):
        gone.ping()
    assert time.monotonic() - start < 5


def test_a_second_index_run_of_a_collection_is_refused(store: object) -> None:
    from ubixcollie.store import PgStore

    assert isinstance(store, PgStore)

    class Overlapping(HashEmbedder):
        """Starts other index runs while this one is embedding."""

        def embed(self, texts: Any, *, query: bool = False) -> list[list[float]]:
            with pytest.raises(RuntimeError, match="another index run of 'busy' is in progress"):
                _index(store, [_doc("policy")], collection="busy")
            assert _index(store, [_doc("help")], collection="other")["indexed"] == 1
            return super().embed(texts, query=query)

    from ubixcollie.store import index_collection

    chunks = {"policy": _chunks("policy", POLICY)}
    done = index_collection(store, Overlapping(), "busy", [_doc("policy")], chunks)
    assert done["indexed"] == 1
    # The lock goes with the run, also when it fails.
    with pytest.raises(KeyError):
        index_collection(store, HashEmbedder(), "busy", [_doc("policy")], {})
    assert _index(store, [_doc("policy")], collection="busy")["unchanged"] == 1


def test_first_runs_can_create_the_tables_at_the_same_time(store: object) -> None:
    from concurrent.futures import ThreadPoolExecutor

    import psycopg

    from ubixcollie.store import PgStore

    assert isinstance(store, PgStore)
    for _ in range(5):
        with psycopg.connect(DSN, autocommit=True) as conn:
            conn.execute("DROP TABLE IF EXISTS chunks, documents")
        with ThreadPoolExecutor(8) as pool:
            for f in [pool.submit(store.migrate) for _ in range(8)]:
                f.result()

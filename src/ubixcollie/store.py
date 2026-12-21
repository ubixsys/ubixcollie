"""PostgreSQL with pgvector: chunks, their vectors and a full-text index.

The connection string comes from ``UBIXCOLLIE_DSN`` (any libpq form). Keep the password
out of it: libpq reads ``PGPASSWORD`` or ``~/.pgpass``. The ``vector`` extension must be
available; ``migrate`` creates it if the login may, otherwise an administrator runs
``CREATE EXTENSION vector`` once in the database.

Vectors are compared exactly (no approximate index), which is fast enough for tens of
thousands of chunks.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from typing import Any

import psycopg
from psycopg.rows import dict_row

from .embed import Embedder
from .model import Chunk
from .search import Hit

SCHEMA = """
CREATE EXTENSION IF NOT EXISTS vector;
CREATE TABLE IF NOT EXISTS documents (
    collection text NOT NULL,
    id text NOT NULL,
    title text NOT NULL,
    source text NOT NULL,
    sha256 text NOT NULL,
    index_key text NOT NULL,
    indexed_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (collection, id)
);
CREATE TABLE IF NOT EXISTS chunks (
    collection text NOT NULL,
    document text NOT NULL,
    idx integer NOT NULL,
    title text NOT NULL,
    section text NOT NULL,
    page_start integer NOT NULL,
    page_end integer NOT NULL,
    kind text NOT NULL,
    text text NOT NULL,
    embedding vector NOT NULL,
    embedding_model text NOT NULL,
    tsv tsvector GENERATED ALWAYS AS
        (to_tsvector('english', title || ' ' || section || ' ' || text)) STORED,
    PRIMARY KEY (collection, document, idx),
    FOREIGN KEY (collection, document) REFERENCES documents ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS chunks_tsv ON chunks USING gin (tsv);
-- Who may see a document: any one of these keys; empty means every caller.
ALTER TABLE documents ADD COLUMN IF NOT EXISTS access text[] NOT NULL DEFAULT '{}';
"""

# A caller's keys narrow every query, inside the SQL, before ranking: a document is seen
# when it has no keys or shares one with the caller. %(all)s is true only for "all".
_VISIBLE = "(%(all)s OR cardinality(d.access) = 0 OR d.access && %(keys)s::text[])"
_JOIN_DOC = "JOIN documents d ON d.collection = c.collection AND d.id = c.document"


def _who(access: Sequence[str] | None) -> dict[str, Any]:
    """Query parameters for a caller: None means every document (trusted tools only)."""
    return {"all": access is None, "keys": list(access or ())}


_HIT_COLUMNS = """
    c.document, c.idx AS chunk, d.title, d.source, c.section, c.page_start, c.page_end, c.text
"""


def _vector(v: Sequence[float]) -> str:
    return "[" + ",".join(f"{x:.7g}" for x in v) + "]"


def index_key(doc: dict[str, Any], chunks: Sequence[Chunk], model: str) -> str:
    """Changes when the document, its title, its chunks or the embedding model change.

    Keyed on the chunks themselves, so a new chunker or extractor re-indexes exactly the
    documents whose chunks it changed.
    """
    cs = [[c.kind, c.section, c.page_start, c.page_end, c.text] for c in chunks]
    raw = json.dumps([doc["sha256"], doc["title"], model, cs])
    return hashlib.sha256(raw.encode()).hexdigest()


def embedding_text(title: str, c: Chunk) -> str:
    """What is embedded: the passage with its document and section, for context."""
    return f"{title}\n{c.section}\n{c.text}"


class PgStore:
    def __init__(self, dsn: str) -> None:
        self.dsn = dsn

    @contextmanager
    def _conn(self) -> Iterator[psycopg.Connection[dict[str, Any]]]:
        with psycopg.connect(self.dsn, row_factory=dict_row) as conn:
            yield conn

    def ping(self) -> None:
        """One trivial query, giving up after a few seconds: for readiness probes."""
        with psycopg.connect(self.dsn, connect_timeout=3) as conn:
            conn.execute("SET statement_timeout = 3000")
            conn.execute("SELECT 1")

    def migrate(self) -> None:
        with self._conn() as conn:
            # IF NOT EXISTS alone can fail when two first runs create the same table.
            conn.execute("SELECT pg_advisory_xact_lock(hashtextextended('ubixcollie:schema', 0))")
            conn.execute(SCHEMA)

    @contextmanager
    def index_lock(self, collection: str) -> Iterator[None]:
        """One index run per collection at a time; a second one is refused, not queued.

        The lock belongs to a connection of its own, so the database frees it when the run
        ends, however it ends. It is per schema, as the tables are.
        """
        with psycopg.connect(self.dsn, autocommit=True) as conn:
            row = conn.execute(
                "SELECT pg_try_advisory_lock(hashtextextended("
                "concat_ws(':', 'ubixcollie:index', current_schema(), %s::text), 0))",
                (collection,),
            ).fetchone()
            if not (row and row[0]):
                raise RuntimeError(
                    f"another index run of {collection!r} is in progress: run this one again"
                    " when it ends"
                )
            yield

    def index_keys(self, collection: str) -> dict[str, tuple[str, list[str], str]]:
        """Each indexed document's index key, access keys and citation source."""
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT id, index_key, access, source FROM documents WHERE collection = %s",
                (collection,),
            ).fetchall()
        return {r["id"]: (r["index_key"], sorted(r["access"]), r["source"]) for r in rows}

    def set_details(self, collection: str, doc_id: str, access: Sequence[str], source: str) -> None:
        """Change a document's access keys and citation without embedding it again."""
        with self._conn() as conn:
            conn.execute(
                "UPDATE documents SET access = %s, source = %s WHERE collection = %s AND id = %s",
                (list(access), source, collection, doc_id),
            )

    def replace_document(
        self,
        collection: str,
        doc: dict[str, Any],
        key: str,
        chunks: Sequence[Chunk],
        vectors: Sequence[Sequence[float]],
        model: str,
    ) -> None:
        """Swap a document's chunks for new ones in one transaction."""
        with self._conn() as conn, conn.transaction():
            conn.execute(
                "DELETE FROM documents WHERE collection = %s AND id = %s", (collection, doc["id"])
            )
            conn.execute(
                "INSERT INTO documents (collection, id, title, source, sha256, index_key, access)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s)",
                (
                    collection,
                    doc["id"],
                    doc["title"],
                    doc["source"],
                    doc["sha256"],
                    key,
                    sorted(doc.get("access") or ()),
                ),
            )
            with conn.cursor() as cur:
                cur.executemany(
                    "INSERT INTO chunks (collection, document, idx, title, section, page_start,"
                    " page_end, kind, text, embedding, embedding_model)"
                    " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s::vector, %s)",
                    [
                        (collection, doc["id"], c.index, doc["title"], c.section, c.page_start,
                         c.page_end, c.kind, c.text, _vector(v), model)
                        for c, v in zip(chunks, vectors, strict=True)
                    ],
                )  # fmt: skip

    def remove_others(self, collection: str, keep: Sequence[str]) -> int:
        """Drop documents no longer in the collection; returns how many."""
        with self._conn() as conn:
            cur = conn.execute(
                "DELETE FROM documents WHERE collection = %s AND NOT (id = ANY(%s))",
                (collection, list(keep)),
            )
            return cur.rowcount

    def vector_search(
        self,
        collection: str,
        model: str,
        vector: list[float],
        limit: int,
        access: Sequence[str] | None = (),
    ) -> list[Hit]:
        sql = f"""
            SELECT {_HIT_COLUMNS}, 1 - (c.embedding <=> %(v)s::vector) AS similarity
            FROM chunks c JOIN documents d ON d.collection = c.collection AND d.id = c.document
            WHERE c.collection = %(coll)s AND c.embedding_model = %(model)s
              AND c.kind <> 'contents' AND {_VISIBLE}
            ORDER BY c.embedding <=> %(v)s::vector
            LIMIT %(n)s
        """
        params = {"v": _vector(vector), "coll": collection, "model": model, "n": limit}
        params |= _who(access)
        with self._conn() as conn:
            return [Hit(**r) for r in conn.execute(sql, params).fetchall()]

    def keyword_search(
        self, collection: str, query: str, limit: int, access: Sequence[str] | None = ()
    ) -> list[Hit]:
        # Any of the query's words may match. Each word a chunk contains scores by how rare
        # it is in the collection (BM25's idf), so a ticker or a rating found in one chunk
        # outweighs a word found in hundreds; ts_rank_cd only breaks ties. The document
        # title is indexed too, so naming the source helps. See docs/search.md. Rarity is
        # counted over the chunks the caller may see, so hidden text cannot move a score.
        sql = f"""
            WITH ql AS (SELECT DISTINCT lexeme FROM unnest(to_tsvector('english', %(q)s))),
            qt AS (
                SELECT ('''' || replace(replace(lexeme, '\\', '\\\\'), '''', '''''') || '''')
                       ::tsquery AS t
                FROM ql
            ),
            n AS (
                SELECT count(*)::float AS n FROM chunks c {_JOIN_DOC}
                WHERE c.collection = %(coll)s AND c.kind <> 'contents' AND {_VISIBLE}
            ),
            w AS (
                SELECT qt.t, ln(1 + (n.n - df.df + 0.5) / (df.df + 0.5)) AS idf
                FROM qt, n, LATERAL (
                    SELECT count(*)::float AS df FROM chunks c {_JOIN_DOC}
                    WHERE c.collection = %(coll)s AND c.kind <> 'contents' AND c.tsv @@ qt.t
                      AND {_VISIBLE}
                ) df
                WHERE df.df > 0
            ),
            q AS (SELECT string_agg(t::text, ' | ')::tsquery AS q FROM w)
            SELECT {_HIT_COLUMNS},
                   (SELECT sum(w.idf) FROM w WHERE c.tsv @@ w.t) AS score
            FROM q, chunks c {_JOIN_DOC}
            WHERE c.collection = %(coll)s AND c.kind <> 'contents' AND c.tsv @@ q.q
              AND {_VISIBLE}
            ORDER BY score DESC, ts_rank_cd(c.tsv, q.q, 1) DESC, c.document, c.idx
            LIMIT %(n)s
        """
        with self._conn() as conn:
            params = {"q": query, "coll": collection, "n": limit} | _who(access)
            rows = conn.execute(sql, params).fetchall()
        return [Hit(**r) for r in rows]

    def counts(self, collection: str) -> tuple[int, int]:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT (SELECT count(*) FROM documents WHERE collection = %(c)s) AS docs,"
                " (SELECT count(*) FROM chunks WHERE collection = %(c)s) AS chunks",
                {"c": collection},
            ).fetchone()
        return (row["docs"], row["chunks"]) if row else (0, 0)


def index_collection(
    store: PgStore,
    embedder: Embedder,
    collection: str,
    documents: Sequence[dict[str, Any]],
    chunks: dict[str, list[Chunk]],
) -> dict[str, int]:
    """Embed and store every document whose content, settings or model changed."""
    with store.index_lock(collection):
        store.migrate()
        return _index_changed(store, embedder, collection, documents, chunks)


def _index_changed(
    store: PgStore,
    embedder: Embedder,
    collection: str,
    documents: Sequence[dict[str, Any]],
    chunks: dict[str, list[Chunk]],
) -> dict[str, int]:
    known = store.index_keys(collection)
    done = {"indexed": 0, "unchanged": 0, "chunks": 0, "removed": 0, "updated": 0}
    for doc in documents:
        cs = chunks[doc["id"]]
        key = index_key(doc, cs, embedder.model)
        access = sorted(doc.get("access") or ())
        if doc["id"] in known and known[doc["id"]][0] == key:
            done["unchanged"] += 1
            if known[doc["id"]][1:] != (access, doc["source"]):  # same text: no new embedding
                store.set_details(collection, doc["id"], access, doc["source"])
                done["updated"] += 1
            continue
        vectors = embedder.embed([embedding_text(doc["title"], c) for c in cs])
        store.replace_document(collection, doc, key, cs, vectors, embedder.model)
        done["indexed"] += 1
        done["chunks"] += len(cs)
    done["removed"] = store.remove_others(collection, [d["id"] for d in documents])
    return done

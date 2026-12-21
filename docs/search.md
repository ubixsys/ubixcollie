# Indexing, search and the MCP server

> **Status: experimental.** Search works end to end, and the PostgreSQL code is tested in
> CI against a real pgvector database. It has not run as a long-lived service yet, has
> no authentication of its own, and has been measured on one small collection only.

## What you need

| Need | Why | Notes |
|---|---|---|
| Python 3.12 or later | uBixCollie itself | `make setup` creates `.venv` |
| PostgreSQL with pgvector | Stores chunks, vectors and the full-text index | Its own database and login, or its own schema in a shared database (below). An administrator runs `CREATE EXTENSION vector` once if the login may not |
| An embedding endpoint | Turns text into vectors for search by meaning | Any OpenAI-compatible `/v1/embeddings`: a local model server (Ollama, llama.cpp, vLLM) or a hosted API. Without one, a word-overlap stand-in is used, which is only good for trying things out |

## Settings

All settings are environment variables.

| Variable | Meaning |
|---|---|
| `UBIXCOLLIE_DSN` | PostgreSQL connection string, for example `host=db.example dbname=collie user=collie`. Put the password in `PGPASSWORD` or `~/.pgpass`, not here |
| `UBIXCOLLIE_EMBED_URL` | Base URL of the embedding endpoint, for example `http://localhost:11434/v1` |
| `UBIXCOLLIE_EMBED_MODEL` | Embedding model name, for example `nomic-embed-text` |
| `UBIXCOLLIE_EMBED_API_KEY` | Bearer token, if the endpoint needs one |
| `UBIXCOLLIE_EMBED_QUERY_PREFIX`, `UBIXCOLLIE_EMBED_DOCUMENT_PREFIX` | Text some models expect before questions and passages. nomic-embed-text wants `search_query: ` and `search_document: ` |
| `UBIXCOLLIE_COLLECTIONS` | Folder of collection files (default `collections/`) |
| `UBIXCOLLIE_DATA` | Folder for fetched files and outputs (default `data/`) |
| `UBIXCOLLIE_EVALS` | Folder of eval files (default `evals/`) |

## Index a collection

```
ubixcollie all policy-docs        # fetch, extract, chunk, report, index
```

`index` embeds each document's chunks and stores them. A document is embedded again only
when its content, the chunk settings or the embedding model changed; a document removed
from the collection is removed from the index. Changing the model means every document is
embedded again, because vectors from two models cannot be compared.

**Where the tables live.** uBixCollie creates two tables, `documents` and `chunks`, and
adds columns to them on upgrade (the schema may change before 1.0). To share a database
with other applications, give it a schema of its own and name it in the connection string:
`host=db.example dbname=shared user=collie options='-csearch_path=collie,public'`, with the
`collie` schema created and pgvector installed in `public`.

**Vectors** may have any number of dimensions, set by the embedding model: the column has
no fixed size and search compares the query with every stored vector (exact, no
approximate index). That is quick for tens of thousands of passages; larger collections are
untested.

**Indexing while serving** is safe: each document's chunks are replaced in one
transaction, so a search sees a document's old chunks or its new ones, never a mix.

**One index run per collection at a time.** A second `index` of the same collection, from
any machine, stops with an error and exit code 2 while the first is running: run it again
afterwards, since it may have had newer documents. Different collections can be indexed at
the same time. The lock is a PostgreSQL advisory lock held by a connection that stays open
for the whole run, and the database frees it when that connection ends, even after a crash.
Connect directly or through a pooler in session mode: a pooler in transaction mode does not
keep the lock. The files under `data/` have no lock, but each is replaced whole, so a step
never reads half a file that another run is writing.

## Search

```
ubixcollie search policy-docs "What is the minimum allocation to fixed income?"
ubixcollie search policy-docs "BBB-" --mode keyword
```

Every search runs two ways and merges the results:

- **By meaning:** the question's vector against every chunk's vector (cosine distance,
  exact, no approximate index).
- **By exact terms:** PostgreSQL full-text search over the document title, section path
  and text. Any of the question's words may match. Each word a chunk contains scores by how
  rare it is across the collection (the idf of BM25), so a ticker, a rating or a statute
  number found in one chunk outweighs a word like "fees" found in many. Ties go to the chunk
  where the words sit closest together.
- **Merged** by reciprocal rank fusion: a chunk scores the sum of 1 / (60 + its rank) in
  each list, so a chunk both methods like rises to the top.

Tables of contents are never returned. Each result carries its citation: document,
title, section path, pages and source URL.

**Which way to search.** Hybrid is the default because, on the policy-docs eval, it finds
the most passages overall: exact terms gain a lot and plain-language questions lose little.
That is not true of every collection. On a small collection of short sections, keyword
search matching any one word of a plain-language question can push search by meaning's best
passage down. Measure on your own questions (`ubixcollie eval`, which scores each mode) and
choose: `search --mode`, `serve --mode`, or `"mode"` in a `POST /search`.

**There is no relevance cut-off.** A search returns up to `limit` passages, the best it has
even when none answers the question. Each result says how it was found (`matched`:
`vector`, `keyword` or both) and, when search by meaning found it, its `similarity` to the
question (cosine, roughly 0 to 1; what counts as close depends on the embedding model). A
threshold on similarity, set from your own eval, can drop weak passages; whatever writes the
answer should be allowed, and tested, to say the documents do not cover the question.

Words that mean the same thing but share no letters ("referral partner" and "affiliate")
are bridged only by search by meaning, and not always. There is no synonym list yet: put
the words your readers use into the documents, or expand the question before searching.

## The MCP server

```
ubixcollie serve policy-docs help-center          # stdio
ubixcollie serve policy-docs --http --port 8000   # Streamable HTTP on 127.0.0.1:8000/mcp
ubixcollie serve policy-docs --http --host 0.0.0.0 --port 8000   # every interface (containers)
```

The server has one read-only tool per collection, named `search_<collection>` with
dashes as underscores (`search_policy_docs`). It takes `query` and `limit` (1 to 20). It
returns the passages with their citations and tells the model to answer only from them.
If nothing matches, the result says so. If the database or the embedding endpoint cannot
be reached, the tool returns an error naming only the kind of failure; details go to the
server's log. Each result has `text`, `citation`, `score`, `matched` and `similarity` (see
[Search](#search)). The score only orders the results of one search; it is not comparable
across searches. The tools search in the server's `--mode` (default hybrid).

A client that launches servers over stdio can be configured like this:

```json
{
  "mcpServers": {
    "ubixcollie": {
      "command": "/path/to/ubixcollie/.venv/bin/ubixcollie",
      "args": ["serve", "policy-docs"],
      "env": {
        "UBIXCOLLIE_DSN": "host=localhost dbname=collie user=collie",
        "UBIXCOLLIE_EMBED_URL": "http://localhost:11434/v1",
        "UBIXCOLLIE_EMBED_MODEL": "nomic-embed-text",
        "UBIXCOLLIE_EMBED_QUERY_PREFIX": "search_query: ",
        "UBIXCOLLIE_EMBED_DOCUMENT_PREFIX": "search_document: "
      }
    }
  }
}
```

The server does **not authenticate users** itself. Over HTTP it listens on 127.0.0.1 by
default. Put it behind something that authenticates callers and decides who may use which
tool (an MCP gateway such as uBixGate) before anyone else can reach it.

To let the gateway tell it which [access keys](#access-keys) a caller holds, give the
server a secret it shares with the gateway:

```
UBIXCOLLIE_GATEWAY_TOKEN=<long random secret> ubixcollie serve handbook --http
```

uBixGate can send each caller's groups as that header itself: see its `forward_groups`
option, with the upstream's credential set to the same secret. The gateway then sends,
on every request, `Authorization: Bearer <the secret>` and
`X-Ubixcollie-Access: hr,payroll` with the authenticated caller's keys. With the secret
set, a request without it (or with a wrong one) is refused, so a caller who reaches the
server directly cannot claim keys. Without the secret the header is ignored and every
caller sees only documents without keys. Over stdio, where one user starts the server,
give their keys at launch: `ubixcollie serve handbook --access hr,payroll`. The keys never
come from the tool's arguments, so the model cannot change them.

### Plain JSON over HTTP

For a backend that is not an MCP client, the HTTP server also answers plain JSON:

```
POST /search
Authorization: Bearer <UBIXCOLLIE_GATEWAY_TOKEN>
X-Ubixcollie-Access: hr,payroll
Content-Type: application/json

{"collection": "handbook", "query": "how many leave days", "limit": 5, "mode": "vector"}
```

`mode` is optional and defaults to the server's `--mode`. The answer is the same object the
tool returns (`query`, `results` with `text`, `citation`, `score`, `matched` and
`similarity`, and `note`). The same rules apply: the keys come only from the header, and
only with the secret. Errors: 400 for a malformed request, 401 without the secret when it
is set, 404 for a collection this server does not serve, 503 when the database or the
embedding endpoint cannot be reached. `GET /health` answers `{"status": "ok",
"collections": [...]}` without touching the database, for a liveness probe. `GET /ready`
asks the database too, and answers 503 `{"status": "unavailable"}` when it cannot, for a
readiness probe.

## Your own documents

Documents can come from URLs (PDF, HTML or Markdown) or from local files and folders:

```toml
name = "help-center"
description = "customer help articles: accounts, billing, refunds, troubleshooting"

[[document]]
id = "refund-policy"
title = "Refund policy"
path = "exports/refund-policy.md"
url = "https://help.example.com/refunds"   # optional: shown in citations

[[folder]]
path = "exports/articles"                  # every .md, .html, .htm, .txt and .pdf below
```

Paths are relative to the collection file. Markdown keeps its headings and pipe tables.
HTML keeps `h1` to `h6`, lists and tables, and leaves out the `<head>` (its `<title>`
too: the collection file gives the title), navigation, headers, footers, forms and scripts. Markdown and HTML have no pages, so their citations name the section
and give page 1.

### Bring your own sync

uBixCollie does not fetch from document systems. A sync of your own (a script, a scheduled
job) exports each document to a file, Markdown or HTML being easiest, and writes a manifest
listing them, one JSON object per line:

```json
{"id": "leave-policy", "title": "Leave policy", "path": "docs/leave-policy.md", "url": "https://wiki.example.com/leave", "access": ["hr"]}
{"id": "faq", "title": "Support FAQ", "path": "docs/faq.html"}
```

| Field | |
|---|---|
| `id` | Letters, digits, `_` and `-` (a Google Doc id works as it is); stable across syncs. Two ids may not differ only in case |
| `title` | Shown in citations |
| `path` | The exported file, relative to the manifest and inside its folder |
| `url` | Optional: the page to cite instead of the file name (https) |
| `access` | Optional: access keys, as in [Access keys](#access-keys) |

The collection file points at the manifest:

```toml
name = "handbook"

[[manifest]]
path = "exports/documents.jsonl"
```

Then `ubixcollie all handbook` (or `fetch`, `extract`, `chunk` and `index` one at a time)
after each sync. A document whose chunks did not change is not embedded again, one whose
only change is its access keys or URL is updated in place, and one no longer in the manifest is
removed from the index. A bad line stops the run with its line number, before anything is
indexed.

**Keep collection files for private documents outside this repository.** Anything
committed here is public, and a collection file names its documents and where they live.
Point `UBIXCOLLIE_COLLECTIONS`, `UBIXCOLLIE_DATA` and `UBIXCOLLIE_EVALS` at folders of
your own.

## Access keys

> **Status: experimental.** Tested with fixtures and an end-to-end check over HTTP; not yet
> run behind a real gateway.

A document or a folder can carry access keys. A search returns a document with keys only to
a caller holding at least one of them. A document without keys is open to every caller of
the collection.

```toml
name = "handbook"
access = "required"               # optional: refuse to index any document without keys

[[document]]
id = "pay-policy"
title = "Pay policy"
path = "exports/pay-policy.md"
access = ["hr", "payroll"]

[[folder]]
path = "exports/support"
access = ["support"]              # every file in the folder
```

Keys are lowercase: letters, digits, `.`, `_`, `:` and `-` (`team:finance`). The filter
runs inside the database query, before ranking, so a passage the caller may not see is
never scored, returned or counted against the limit. Keyword ranking also counts how rare
a word is over the passages the caller may see only, so hidden text cannot move a score.
`index` reads the keys from the collection file as it is when it runs, so adding keys
takes effect without fetching again. Changing only a document's keys, or its URL,
updates them in place without embedding it again.

Who holds which keys is decided outside uBixCollie, by whatever authenticates the caller:

| Caller | Keys |
|---|---|
| Python, `search(..., access=["hr"])` | As given. The default is no keys; `access="all"` sees every document and is for trusted tools only |
| `ubixcollie search` and `eval` | Every document, since the operator holds the database; `search --access hr,legal` searches as a caller with those keys |
| The MCP server over HTTP | From the gateway, see [The MCP server](#the-mcp-server) |
| The MCP server over stdio | `serve --access hr,legal`, given by whoever starts it |

## Measure retrieval

An eval file, `evals/<collection>.jsonl`, holds questions with the passage each needs:

```json
{"id": "refund-window", "question": "How long do customers have to ask for a refund?",
 "document": "refund-policy", "section": "Eligibility", "value": "30 days"}
```

```
ubixcollie eval policy-docs                     # scores vector, keyword and hybrid
ubixcollie eval policy-docs --min-recall 0.8    # exits 1 if hybrid hit@5 is below 0.8
```

| Score | Meaning |
|---|---|
| hit@1 | The first result is the expected passage (document, and a section path containing `section`) |
| hit@5 | The expected passage is in the first five: the retrieval rate |
| MRR | Mean of 1 / rank of the first expected passage |
| value@5 | For questions with a `value`, an expected passage in the first five contains it |

Each run is saved to `data/<collection>/evals/` with the model and chunk settings, so two
runs can be compared.

**The floor in CI.** `tests/test_eval_floor.py` indexes a small made-up collection
(`tests/fixtures/eval`, 36 questions over nine documents) and fails when a score drops below
its floor. It uses the offline word-overlap vectors, so it guards chunking, keyword ranking
and the merge, not an embedding model. Run `ubixcollie eval policy-docs` with a real model
before and after changing anything search depends on.

### Results

`evals/policy-docs.jsonl` has 60 questions over six documents, each with the passage and an
exact value to find. 30 are written in plain language; 21 (ids starting `x-`) hinge on an
exact term: a fund ticker, a rating, an index code, a statute number; 9 (ids starting `t-`)
are answered by one row of a table several pages long. With nomic-embed-text served
locally, PostgreSQL 18 and pgvector 0.8:

| Questions | Mode | hit@1 | hit@5 | MRR | value@5 |
|---|---|---|---|---|---|
| 30 plain language | vector | 0.73 | 0.93 | 0.81 | 0.86 |
| | keyword | 0.47 | 0.90 | 0.63 | 0.86 |
| | hybrid | 0.70 | 0.97 | 0.81 | 0.96 |
| 21 exact term | vector | 0.33 | 0.57 | 0.42 | 0.52 |
| | keyword | 0.95 | 1.00 | 0.97 | 1.00 |
| | hybrid | 0.48 | 0.86 | 0.63 | 0.86 |
| 9 long table | vector | 0.33 | 0.67 | 0.42 | 0.56 |
| | keyword | 0.78 | 1.00 | 0.83 | 1.00 |
| | hybrid | 0.67 | 0.78 | 0.70 | 0.78 |
| all 60 | vector | 0.53 | 0.77 | 0.62 | 0.69 |
| | keyword | 0.68 | 0.95 | 0.78 | 0.93 |
| | hybrid | 0.62 | 0.90 | 0.73 | 0.90 |

What this says, honestly:

- **Hybrid is the default because it is the best on the plain-language questions**, which is
  how most people ask, and it still finds 86% of the exact-term passages where search by
  meaning alone finds 57%.
- **Search by meaning misses exact terms.** On the exact-term questions it finds the right
  passage in the top five only 57% of the time.
- **Keyword ranking used to ignore how rare a word is**, and scored 0.62 hit@5 on the
  exact-term questions, the ones it exists for. Weighting each word by its rarity raised
  that to 1.00, and raised the plain-language questions from 0.57 to 0.90. With the earlier
  ranking the keyword list had to be given half weight in the merge to stop it pulling good
  results down; now both lists count equally.
- **The exact-term questions favour keyword search by construction**: their terms were
  picked because they are rare in these documents, which is what rarity weighting rewards.
  Read keyword's perfect score there as "it now does its job", not as a general result.
- **Long tables are split between rows.** Kept whole, a table of 5,000 to 9,000 characters
  was one blurred embedding: search by meaning found the answering row in the top five for
  3 of the 9 long-table questions, hybrid for 6. Split into parts of at most 2,000
  characters, each repeating the header row, hybrid finds 7 and ranks a part of the right
  table first for 6 (MRR 0.44 to 0.70). The other 51 questions did not change. Keyword search's perfect
  score there is flattered: the questions were written with the tables open, so they share
  words with the rows.
- The word-overlap stand-in (`hash-256`) scores 0.47 hit@5 with vector search on the 30
  plain-language questions, which is what a real embedding model adds.
- 51 questions over six documents is a small set: a difference of one or two questions is
  noise.

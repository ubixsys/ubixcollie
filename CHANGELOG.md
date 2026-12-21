# Changelog

All notable changes to uBixCollie are documented here. The format is based on
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Versions follow
[Semantic Versioning](https://semver.org/); the Python package spells a beta `0.1.0b1`.

## [Unreleased]

### Changed

- The `require-approval` job reads the group's `KELPIE_GITLAB_TOKEN`, the token Kelpie's
  review already uses, so a project needs no token of its own. `APPROVAL_CHECK_TOKEN` still
  works when it is unset.

## [0.1.0-beta.5] - 2026-12-21

### Added

- A floor for retrieval scores in CI: a change to chunking, keyword ranking or the merge
  that loses a question on a small made-up collection fails the tests.

### Changed

- Only one `index` run per collection at a time: a second one stops with an error instead of
  failing partway or embedding the same documents twice. Behind a connection pooler this
  needs session mode.
- The size budget for the code is 3,500 lines, up from 2,500.

### Fixed

- Two first runs against an empty database could fail creating the same tables.
- The files under `data/` are replaced whole, so `index` can no longer read a half-written
  one while another run rewrites it.
- A short last piece of a section joined the piece before it even when that went past
  `--max-chars`, by up to `--min-chars`. Now it joins only within the limit. Documents with
  such a chunk are embedded again on the next `index`.

## [0.1.0-beta.4] - 2026-12-17

### Added

- `GET /ready` on the HTTP server answers 200 only when the database does, for readiness
  probes; `/health` stays a liveness check.
- Each search result says how it was found (`matched`) and, when search by meaning found
  it, its `similarity` to the question, so a caller can drop weak passages.
- `serve --mode` sets how the tools search, and `POST /search` takes an optional `mode`,
  for collections where another mode measures better than hybrid.
- Docs: choosing a search mode from your own eval, why there is no relevance cut-off, and
  that synonyms are not bridged.

### Fixed

- An HTML file's `<head>` is left out: its `<title>` had become a chunk of its own, so
  every section of an exported page was indexed twice.
- A long paragraph split into parts now leaves room in its first part for the headings that
  share its chunk, as table parts do, so that chunk stays within the limit.

## [0.1.0-beta.3] - 2026-12-17

### Added

- Plain JSON search over HTTP, beside MCP: `POST /search` with `collection`, `query` and
  `limit`, taking the same bearer secret and access-keys header as the tools and
  returning the same results. `GET /health` for liveness probes.
- Each search result carries a `score`, which orders the results of one search.
- Docs: `serve --host`, a schema of its own in a shared database (tested), vector sizes,
  and why indexing while serving is safe.

### Changed

- Document ids may contain uppercase letters and underscores, so ids from other systems
  (a Google Doc id) work unchanged. Two ids in a collection may not differ only in case.

## [0.1.0-beta.2] - 2026-12-17

### Changed

- A table longer than the chunk limit is split between rows instead of kept as one
  oversize chunk. Each part repeats the header row, says which part it is and cites the
  pages of its own rows; a row is never split. On 9 new questions answered by rows of long
  tables, hybrid search finds the answering passage in the top 5 for 7 instead of 6, and
  MRR rose from 0.44 to 0.70. The other 51 questions did not change.
- Indexing decides a document is unchanged from its chunks, title and embedding model,
  not from the source file and chunk settings, so a new chunker or extractor re-indexes the
  documents it affects. The first `index` after upgrading re-embeds every document once.
- Keyword search weighs each word by how rare it is in the collection (BM25's idf), so a
  ticker, rating or code outweighs common words, and hybrid search counts the keyword and
  vector lists equally. On the 51 policy-docs questions, keyword hit@5 rose from 0.59 to
  0.94 and hybrid from 0.80 to 0.92. See docs/search.md.

### Fixed

- A document whose URL changed but whose text did not kept its old URL in citations.
  `index` now updates it in place.
- Section paths no longer carry a cover-page title or date, a heading from a contents page
  without dot leaders, or a stray unnumbered heading (such as a table's total row) between
  two numbered siblings. Lettered headings with a number (`H4.`, `H1-7.`) are recognised,
  so the next letter `I.` is not read as a Roman numeral. In the policy-docs collection
  this corrects the section of 121 of 453 chunks, and one contents page that was
  searchable text is now marked as contents.

### Added

- Manifests for documents synced from elsewhere. A `[[manifest]]` entry in a collection file
  names a JSON Lines file, one document per line (`id`, `title`, `path`, and optional `url`
  and `access`), that a sync of your own writes. uBixCollie indexes what it lists and ships
  no connectors of its own. See "Bring your own sync" in docs/search.md.
- Access keys. A document or folder in a collection file can list `access` keys, and search
  returns a document with keys only to a caller holding one of them; documents without
  keys stay open. The filter runs inside the database query, before ranking. A collection
  can set `access = "required"` to refuse documents without keys. `search(access=...)` in
  Python and `ubixcollie search --access` take the caller's keys. `index` reads keys from
  the collection file, and keyword ranking counts word rarity over visible passages only.
  Existing databases gain the column on the next `index`.
- The MCP server learns a caller's access keys from the transport, never from tool
  arguments: over stdio from `serve --access`; over HTTP from an `X-Ubixcollie-Access`
  header, trusted only with `Authorization: Bearer` set to `UBIXCOLLIE_GATEWAY_TOKEN`, the
  secret shared with the gateway in front. With the secret set, calls without it are
  refused.
- 9 eval questions answered by rows of long tables (ids starting `t-`).
- 21 eval questions on exact terms (ids starting `x-`) in `evals/policy-docs.jsonl`.

- The uBixCollie mark, logo and social card in `docs/brand/`: a collie in profile with a
  page in its mouth, on the uBix family tile.

## [0.1.0-beta.1] - 2026-12-16

The first beta: index PDF, HTML and Markdown documents, search them by meaning and by
exact terms, and serve the results with citations as MCP tools. Experimental: interfaces
and the database schema may change before 1.0, there is no authentication, and it has not
run as a long-lived service. Install with
`pip install "git+https://github.com/ubixsys/ubixcollie@v0.1.0-beta.1"`.

### Added

- `ubixcollie fetch`: downloads the documents listed in `collections/<name>.toml` into
  `data/<name>/` and writes `manifest.json` with each document's URL, fetch time, size
  and SHA-256. A failed download is recorded and does not stop the rest.
- `ubixcollie extract`: PDF to page text with pdfplumber. Lines set larger or bolder than
  the body text are marked as heading candidates, tables with ruling lines are kept as
  `[table]` blocks, and running headers, footers and page numbers are removed.
- `ubixcollie chunk`: splits page text into chunks at the document's own headings and
  numbered clauses. A clause or a table is never split; each chunk records document,
  section and pages. See [docs/chunking.md](docs/chunking.md).
- `ubixcollie report`: per-document counts and the chunks most likely to retrieve badly.
- The `policy-docs` collection: seven public investment policy statements, of which six
  download (one host refuses automated clients).
- `make check`: format, lint, strict type check, prose style, size budget and tests,
  run in CI.
- `ubixcollie index`: embeds chunks through an OpenAI-compatible embeddings endpoint and
  stores them in PostgreSQL with pgvector, with a full-text index. A document is embedded
  again only when its content, the chunk settings or the model change.
- `ubixcollie search`: vector and full-text search merged by reciprocal rank fusion; every
  result carries document, section, pages and source.
- `ubixcollie serve`: an MCP server (stdio or Streamable HTTP) with one read-only
  `search_<collection>` tool per collection.
- `ubixcollie eval` and `evals/policy-docs.jsonl` (30 questions): hit@1, hit@k, MRR and
  value@k for vector, keyword and hybrid search, saved per run; `--min-recall` fails a run
  below a floor. See [docs/search.md](docs/search.md).
- Collections can list local files and folders as well as URLs, and take a description
  for their search tool. HTML and Markdown documents are supported as well as PDF.
- The `postgres-check` CI job runs the database tests against a throwaway pgvector
  container.
- Hybrid search indexes document titles, ranks keyword matches relative to chunk length and
  gives keyword results half weight in the fusion. On the policy-docs questions this raised
  hybrid hit@5 from 0.80 to 0.90; search by meaning alone still ranks best (MRR 0.80
  against 0.70).
- Eval questions may leave out `id`; it defaults to the line number.
- Errors print as one line; `UBIXCOLLIE_DEBUG=1` shows the traceback.
- `search`, `eval` and `serve` refuse a collection with nothing indexed and name the
  command to run, instead of answering "No passage matched".
- Releases are published by a GitHub workflow from the version tag: it checks the tag is
  on `dev` and matches the package version, runs `make check`, builds the wheel and source
  archive, and attaches them to the release with this changelog section as its notes.

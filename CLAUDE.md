# CLAUDE.md

Guidance for Claude Code (or any AI session) working in this repository.

## Where things stand

uBixCollie is the retrieval component of the uBix family: it will index documents, find
the passages that answer a question, and return each with a citation (document, section,
page). It is early and experimental. What exists:

- `fetch`, `extract`, `chunk`, `report`: gather PDF, HTML and Markdown documents (from
  URLs or local files), turn them into page text and split them into cited chunks.
- `index`: embed chunks through an OpenAI-compatible endpoint and store them in
  PostgreSQL with pgvector, skipping documents that did not change.
- `search`: vector plus full-text search, merged by reciprocal rank fusion.
- `serve`: an MCP server with one read-only search tool per collection.
- `eval`: retrieval scores (hit@1, hit@k, MRR, value@k) per search mode.

Not built yet: an answer tool, a second answer provider, faithfulness grading, deployment.
Do not start them without the maintainer. The vision,
requirements, design and roadmap are kept by the maintainer outside this repo; a
session's brief carries what it needs from them.

## Code

Python, one package under `src/ubixcollie/`. `make check` is the gate: `ruff format
--check`, `ruff check`, `mypy` (strict), `prose-check`, `size-check` and `pytest`.
`make setup` creates `.venv` with the package and its dev tools.

| Module | Job |
|---|---|
| `sources` | Read and validate `collections/<name>.toml` |
| `fetch` | Download sources to `data/<collection>/`, write `manifest.json` |
| `extract` | pdfplumber: page text, `#`/`##` heading marks from font size and weight, `[table]` blocks, running headers and footers removed |
| `chunk` | Units (heading, clause, paragraph, table, contents), sections, size limits, overlap. Pure: no I/O, no PDF library |
| `report` | Per-document counts and the worst chunks |
| `formats` | Markdown and HTML to the same markup as `extract` |
| `embed` | `Embedder` interface: `HTTPEmbedder` (OpenAI-compatible), `HashEmbedder` (offline stand-in for tests) |
| `store` | `PgStore`: schema, replace a document's chunks, vector and keyword queries, `index_collection` |
| `search` | `Store` interface, `Hit` with its citation, rank fusion. Pure |
| `serve` | The MCP server (`mcp` SDK 2.x, `MCPServer`) |
| `files` | `write_atomic`: replace a file whole, never half-written |
| `evals` | Load questions, score them per mode |
| `cli` | `ubixcollie COMMAND COLLECTION`; settings from `UBIXCOLLIE_*` variables |

Rules for the code:

- **Source documents never go in git.** `data/` is ignored. Fetch them from the URLs in
  `collections/`.
- **Test fixtures are written for the tests**, never copied from the fetched documents.
- **Size budget.** Non-test Python under `src/` stays under 3,500 lines (`make
  size-check`, `make loc`). Prefer deleting code to adding it; raising the budget is the
  maintainer's call.
- **Dependencies.** pdfplumber, the MCP Python SDK (`mcp`, 2.x) and psycopg 3 at run
  time; ruff, mypy and pytest for development. Nothing else without asking. Network
  services in use: PostgreSQL with pgvector, and an embedding endpoint. Adding another
  needs the maintainer. Fetching and the embedding client use the standard library.
- **Tests need no network.** PostgreSQL tests (`tests/test_store_pg.py`, and the
  retrieval floor in `tests/test_eval_floor.py`) run only when `UBIXCOLLIE_TEST_DSN` is
  set; CI's `postgres-check` job sets it against a throwaway pgvector container. Embeddings in tests use `HashEmbedder` or a fake endpoint.
- **The chunker's promise:** a numbered clause or a table row is never split between
  chunks. A table longer than the limit is split only between rows, and each part repeats
  the header row and says which part it is. Every chunk carries document, section and
  pages. Tests check it; keep them.
- **Every search result carries its citation.** The MCP tool never returns a passage
  without document, section, pages and source, and says so when nothing matched.
- **Private collections stay outside the repo.** Collection files, data and eval files for
  private documents live in folders named by `UBIXCOLLIE_COLLECTIONS`, `UBIXCOLLIE_DATA`
  and `UBIXCOLLIE_EVALS`, never here.

## This repo is public

Anything committed here is public. Write every doc, comment and commit message for a
stranger:

- No private product names, internal hostnames, private MR numbers, or anyone's working
  notes.
- Planning material lives in the maintainer's private documents, never here, and is
  never copied in. Public docs are written fresh and describe what has shipped.
- The `public-boundary` CI job fails if the tree matches the `PUBLIC_BOUNDARY_PATTERN` CI
  variable (set in project settings, deliberately not in the repo).
- No secrets in the repo.

## Prose style

Applies to the README, docs, comments, commit messages and MR descriptions.

- **No em dashes or en dashes.** Restructure the sentence or use a colon or comma.
  Hyphens in compound words are fine. `make prose-check` enforces it.
- Plain sentences, tables for comparisons, written for someone who has never seen the
  project.
- Honest status labels: say what is experimental, untested or missing.

## Ground rules

- **The maintainer decides scope, stack and naming.** Bring open questions with the
  trade-offs and a recommendation. Ask before adding a dependency or going beyond the
  current scope.
- Work lands on `dev` by merge request. Work on a branch (`feat/<topic>`, `fix/<topic>`,
  `docs/<topic>`, `chore/<topic>`), with Conventional Commit messages
  (`feat(chunk): ...`). Never push to `dev`.
- **Agents never approve their own work.** The `require-approval` job needs a person.
- Every user-visible change gets a `CHANGELOG.md` entry under `[Unreleased]`.

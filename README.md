# uBixCollie

Search your documents and get back the passages that answer a question, each with its
citation: document, section, page and source. uBixCollie is the retrieval part of a RAG
system, built to be called by an AI agent or chatbot as an MCP tool.

It is named after Chaser, a Border Collie who learned the names of over 1,000 toys and could
fetch any one of them on request.

> **Status: beta (v0.1.0-beta.4), experimental.** Indexing, hybrid search and the MCP search tool work, are
> tested in CI against a real PostgreSQL with pgvector, and are measured with an eval set.
> It has not run as a long-lived service, does not authenticate users itself (a gateway in
> front does), has no answer tool yet, and has been measured on one small public
> collection. Try it; do not rely on
> it yet.

## What it does

```
 documents ──> extract ──> chunk by structure ──> embed ──> PostgreSQL + pgvector
 (PDF, HTML,   (headings,   (a numbered clause or    (any OpenAI-      (vectors and a
  Markdown)     tables)      table row never split)   compatible API)   full-text index)

 question ──> search by meaning ──┐
          └─> search by exact terms ┴─> merged ranking ──> passages with citations
                                                          (an MCP tool per collection)
```

- **Chunks follow the document's own structure.** Headings start chunks; a numbered clause
  or a table is never cut in half, so a rule arrives with its conditions. Every chunk keeps
  its document, section path and pages.
- **Two searches, one ranking.** Search by meaning finds a passage worded differently from
  the question. Search by exact terms finds what meaning blurs: a rating like "BBB-", a
  limit like "15%", an error code. The two ranked lists are merged.
- **Every result is cited.** If nothing matches, the tool says so rather than returning
  something loosely related.
- **Quality is measured, not assumed.** An eval set scores whether the right passage comes
  back, for each search mode, and every run is saved with its settings.
- **Your documents stay yours.** Collections can name local files and folders, and their
  files can live outside this repository. Embeddings go to the endpoint you configure, such
  as a model server on your own machine.

## Measured

60 questions over six public pension investment policies (see
[docs/search.md](docs/search.md#results)), with nomic-embed-text running locally. 30 are
asked in plain language; 21 hinge on an exact term such as a fund ticker, a rating or a
statute number; 9 are answered by a row of a long table. How often the right passage is in
the top 5:

| Mode | Plain language | Exact term | Long table |
|---|---|---|---|
| By meaning | 93% | 57% | 56% |
| By exact terms | 90% | 100% | 100% |
| Both, merged (default) | 97% | 86% | 78% |

Search by meaning misses exact terms, and keyword search alone misses meaning. Merged, it
does best on plain-language questions and still finds most exact terms. The exact-term
questions favour keyword search by how they were chosen; docs/search.md has the details.

## Install

The latest beta, v0.1.0-beta.4, installs from its tag:

```
python3 -m venv collie && collie/bin/pip install \
  "git+https://github.com/ubixsys/ubixcollie@v0.1.0-beta.4"
collie/bin/ubixcollie --help
```

Then follow [Index your own documents](#index-your-own-documents). To work on uBixCollie
itself, or to try the sample collection below, clone the repository instead.

## Try it

Needs Python 3.12 or later, PostgreSQL with the pgvector extension, and for search by
meaning an OpenAI-compatible embedding endpoint. [Ollama](https://ollama.com) with
`ollama pull nomic-embed-text` works on a laptop.

```
make setup                                   # .venv with uBixCollie and its dev tools

export UBIXCOLLIE_DSN="host=localhost dbname=collie user=collie"
export UBIXCOLLIE_EMBED_URL=http://localhost:11434/v1
export UBIXCOLLIE_EMBED_MODEL=nomic-embed-text
export UBIXCOLLIE_EMBED_QUERY_PREFIX="search_query: "
export UBIXCOLLIE_EMBED_DOCUMENT_PREFIX="search_document: "

make index                                   # fetch, extract, chunk, embed, store
.venv/bin/ubixcollie search policy-docs "What is the minimum allocation to fixed income?"
make eval                                    # score retrieval on the 51 questions
```

Fetched documents go into `data/`, which git ignores: they are never committed.

## Use it from an agent

`ubixcollie serve policy-docs` starts an MCP server over stdio with one tool,
`search_policy_docs`. Add `--http` for Streamable HTTP on 127.0.0.1:8000. For a client
that launches MCP servers, such as Claude Code:

```
claude mcp add collie -- /path/to/ubixcollie/.venv/bin/ubixcollie serve policy-docs
```

with the `UBIXCOLLIE_*` variables above set in the client's environment. The server does
not authenticate users: keep it on localhost, or put it behind an MCP gateway such as
[uBixGate](https://github.com/ubixsys/ubixgate), which decides who may call which tool and
audits every call. Documents can carry access keys, and the gateway can pass each
caller's keys so search only sees what they may see; see
[docs/search.md](docs/search.md#access-keys).

## Index your own documents

Write a collection file and point uBixCollie at the folder that holds it:

```toml
# ~/collie/collections/help-center.toml
name = "help-center"
description = "customer help articles: accounts, billing, refunds, troubleshooting"

[[folder]]
path = "../exports/articles"      # every .md, .html, .htm, .txt and .pdf below
```

```
export UBIXCOLLIE_COLLECTIONS=~/collie/collections UBIXCOLLIE_DATA=~/collie/data
.venv/bin/ubixcollie all help-center
.venv/bin/ubixcollie serve help-center
```

Documents kept in another system (a wiki, a drive, a ticket tool) come in through a
manifest: your own sync exports them to files and lists them, one JSON line each, with the
URL to cite and who may see them. uBixCollie does the rest: extract, chunk, embed, index and
search, skipping what did not change. It ships no connectors, on purpose, so nothing in it
needs your accounts. See [Bring your own sync](docs/search.md#bring-your-own-sync).

Write a few questions you know the answers to into an eval file and run `ubixcollie eval`
before trusting it. [docs/search.md](docs/search.md) has the details.

## Not built yet

- An answer tool: today the calling agent writes the answer from the passages.
- Its own user authentication, and hardening as a long-lived service. Documents can carry
  access keys; over HTTP a gateway or backend in front authenticates users and passes
  their keys, through MCP or plain JSON (`POST /search`).
- A model-graded check that answers say only what the passages say, and an eval floor in CI
  for a real embedding model (today's floor uses offline stand-in vectors).
- Tables without ruling lines in PDFs are not recognized as tables, and there is no OCR.

## Docs

- [Indexing, search, the MCP server and evals](docs/search.md)
- [How documents are chunked](docs/chunking.md)
- [CHANGELOG](CHANGELOG.md)
- [Releasing](docs/RELEASING.md)

## The uBix family

uBixCollie is one of a family of small tools: [uBixGate](https://github.com/ubixsys/ubixgate)
is the door agents' MCP calls go through, uBix Vault holds the secrets, uBixShepherd
directs the agents. More at [ubixsys.com](https://www.ubixsys.com).

## License

BSD 3-Clause, see [LICENSE](LICENSE). The uBix names and logos are covered by
[TRADEMARKS.md](TRADEMARKS.md).

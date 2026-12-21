# How documents are chunked

> **Status: experimental.** Tuned on the six PDFs in `collections/policy-docs.toml`; other
> layouts will find other mistakes.

A chunk is the passage search will return, so its edges decide what an answer can quote.
uBixCollie cuts at the document's own structure, not every N characters, so that a rule
and its conditions arrive together.

## Steps

```
make setup                 # .venv with the package and dev tools
make prepare               # fetch, extract, chunk, report for policy-docs (no database)
```

Or one step at a time: `ubixcollie fetch policy-docs`, then `extract`, `chunk`, `report`.
Everything is written under `data/policy-docs/`:

| Path | What |
|---|---|
| `<id>.pdf` | The source document, as downloaded |
| `manifest.json` | URL, fetch time, size and SHA-256 per document, or the error |
| `pages/<id>.json` | Text per page, with the markup below, and extraction counts |
| `chunks/<id>.jsonl` | One chunk per line |
| `report.md` | Counts per document and the worst chunks |

## Extraction markup

Extraction turns each PDF page into lines of text and adds three kinds of markup:

- `# ` before a line set larger than the body text, `## ` before a line set wholly in
  bold. These are heading candidates.
- `[table]` and `[/table]` around a table pdfplumber found from its ruling lines, one row
  per line, cells separated by ` | `.
- Lines repeated at the top or bottom of most pages (running headers and footers), bare
  page numbers and "this page intentionally left blank" notices are removed.

A Markdown file already looks like this, so it can go straight to the chunker.

## Chunking rules

1. The text is read as units: a heading, a numbered or bulleted clause (to the next
   clause, heading, table or paragraph break), a plain paragraph, a table, or a run of
   table-of-contents lines.
2. Each heading starts a new chunk. Headings with no text between them stay together.
3. A section longer than `--max-chars` (2,000) is split between units, never inside a
   clause or a table row. A plain paragraph may be split inside, at a line that ends a
   sentence. Each later piece starts with up to `--overlap` (200) characters of the last
   sentences before it, on top of the limit. A last piece shorter than `--min-chars` (300)
   joins the piece before it when both fit the limit together.
4. A table longer than the limit is split between rows. Each part starts with
   `(table, part 2 of 4)`, repeats the table's header row, and cites the pages of its own
   rows. A line with no cell separator stays with the row above it: pdfplumber turns a
   cell whose text wraps into rows of their own. In a one-column table every line is a row.
   A header row repeated at the top of a continuation page is dropped. A short last part
   stays its own chunk rather than joining the part before it.
5. A clause, or a single table row, longer than the limit is kept whole and flagged
   `oversize`.
6. A table of contents becomes its own chunk with `kind` set to `contents`.

When a document has heading marks from extraction, only marked lines are headings and a
numbered line without a mark is a clause. Without marks (plain text, some PDFs), a line is
a heading when it is short and numbered (`4.2 Credit Quality`, `IV. Asset Mix`,
`SECTION 2 - STRATEGY`) or in capitals.

A heading's depth comes first from its mark (`#` is outer to `##`), then from its style:
section words, then capitals, Roman numerals, letters (`B.`, `B:`, `H4.`, `H1-7.`) and
decimals. Three rules keep stray lines out of the section path:

- **Cover page.** When the first page has six lines or fewer and more pages follow, its
  headings (a title, a date) label that page only and are not parents of the rest.
- **Contents page.** After a contents title, the rest of that page is contents, even
  entries without dot leaders or page numbers.
- **Numbering continues.** A numbered heading right after its predecessor (`C.` after
  `B.`, `2.3` after `2.2`) takes the predecessor's place in the path, even when an
  unnumbered heading came between them, such as a table's total row set in bold.

## A chunk

```json
{
  "document": "texas-prb-ips-template",
  "index": 10,
  "section": "Example Language > VI. Investment Assets > Strategic Asset Allocation",
  "page_start": 5,
  "page_end": 5,
  "text": "Strategic Asset Allocation\nAsset Class | Minimum Range | ...",
  "kind": "text",
  "headings": ["Strategic Asset Allocation"],
  "tables": 1,
  "overlap_chars": 0,
  "oversize": false
}
```

`section` is the heading path where the chunk's text starts. `overlap_chars` is how much of
the start repeats the previous chunk. Pages are numbered from 1 as a PDF viewer shows them,
not as printed on the page.

## Known limits

- Tables without ruling lines are not found; their rows come out as plain lines, and a
  bold header or total row can become a heading.
- A page that lists headings (a list of managers, say) can still put the wrong heading on
  the chunk that holds the list.
- A table's header is taken to be its first row. A table whose header spans two rows
  repeats only the first in each part.
- Footnote markers stay attached to the word before them.
- Text set with wide letter spacing comes out with a space between letters.
- Pages whose font has no character map yield no text; the lines are counted as
  unreadable and dropped. There is no OCR.

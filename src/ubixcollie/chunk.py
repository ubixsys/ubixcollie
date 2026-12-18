"""Split a document into chunks at its own structure.

The input is page text as ``extract`` writes it (or Markdown): lines, with ``#`` marks on
heading lines when font information was available, and ``[table]`` blocks.

Rules:

1. The document is read as a sequence of units: a heading line, a numbered or bulleted
   clause (its first line and every line up to the next clause, heading, table or
   paragraph break), a paragraph of plain text, a table, or a run of table-of-contents
   lines.
2. Each heading starts a new chunk, except that headings with no text between them stay
   together. A chunk's section is the heading path where its text starts.
3. A section longer than ``max_chars`` is split between units, never inside a clause or a
   table row. A plain paragraph may be split inside, at a line that ends a sentence. Each
   piece after the first starts with up to ``overlap_chars`` of the previous piece's last
   sentences.
4. A table longer than ``max_chars`` is split between rows. Each part repeats the header
   row, starts with "(table, part k of n)" and cites the pages of its own rows.
5. A clause or a single table row longer than ``max_chars`` is kept whole and flagged
   ``oversize``.
6. Every chunk records its document, heading path, first and last page.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field

from .model import TABLE_CLOSE, TABLE_OPEN, Chunk, Page


@dataclass(frozen=True)
class ChunkConfig:
    max_chars: int = 2000
    min_chars: int = 300
    overlap_chars: int = 200


# Heading styles, by rank: a lower rank is an outer level when font marks are equal.
_SECTION_WORD = re.compile(
    r"^(section|article|part|chapter|appendix|schedule|exhibit|attachment)\s+"
    r"([0-9]+|[ivxlc]+|[a-z])\b",
    re.IGNORECASE,
)
_ROMAN = re.compile(r"^([IVXLC]+)[.):]\s+(?=\S)")
_LETTER = re.compile(r"^([A-Z])(\d+(?:-\d+)?)?[.):]\s+(?=\S)")  # A.  A:  A1.  H1-7.
_DECIMAL = re.compile(r"^(\d{1,2}(?:\.\d{1,2})*)([.)])?\s+(?=\S)")
_MARK = re.compile(r"^(#{1,6})\s+(.*)$")
_UNMARKED = 7  # font level given to headings found without a mark
_RANK_SECTION, _RANK_CAPS, _RANK_ROMAN, _RANK_LETTER, _RANK_DECIMAL, _RANK_PLAIN = 0, 1, 2, 3, 4, 9

# A clause starts with a number, a letter or a bullet, then a space.
_BULLETS = "\u2022\u25cf\u25e6\u25aa\u25a0\u2023\u2043\u2013\uf0a7\uf0b7\uf076\uf0d8*o-"
_CLAUSE = re.compile(
    r"^(?:\(?\d{1,2}(?:\.\d{1,2})*[.)]"  # 1.  1)  (1)  4.2.
    r"|\d{1,2}(?:\.\d{1,2})+"  # 4.2
    r"|\(?(?:[a-z]{1,2}|[A-Z])[.)]"  # a.  (a)  aa.  A.
    r"|\([ivxlc]+\)|[ivxlc]+[.)]"  # (iv)  iv.
    r"|[" + re.escape(_BULLETS) + r"])\s+\S"
)
_CONTENTS_TITLE = re.compile(r"^(table of )?contents:?$", re.IGNORECASE)
_CONTENTS = re.compile(r"(\.\s?){4,}\s*\d*\s*$|\u2026{2,}|_{4,}\s*\d+\s*$")
_SENTENCE_END = re.compile(r"[.!?;:][\"'\u201d\u2019)]?$")
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+(?=[A-Z\"\u201c(])")


@dataclass
class _Unit:
    kind: str  # heading, clause, para, table, contents
    lines: list[tuple[int, str]] = field(default_factory=list)
    rank: tuple[int, int] = (0, 0)
    path: tuple[str, ...] = ()

    @property
    def pages(self) -> tuple[int, int]:
        return self.lines[0][0], self.lines[-1][0]

    @property
    def text(self) -> str:
        if self.kind in ("table", "contents", "heading"):
            return "\n".join(t for _, t in self.lines)
        out = ""
        for _, t in self.lines:
            if not out:
                out = t
            elif out.endswith("-") and len(out) > 1 and out[-2].isalpha() and t[:1].islower():
                out += t  # word broken across lines: keep the hyphen, drop the space
            else:
                out += " " + t
        return out


def _is_caps(title: str) -> bool:
    letters = [c for c in title if c.isalpha()]
    return len(letters) >= 3 and all(c.isupper() for c in letters)


class _HeadingReader:
    """Decides whether a line is a heading and how deep it sits."""

    def __init__(self, use_marks: bool) -> None:
        self.use_marks = use_marks
        self.last_letter: str | None = None

    def style(self, text: str) -> tuple[int, bool]:
        """(style rank, numbered) for a line taken to be a heading."""
        if _SECTION_WORD.match(text):
            return _RANK_SECTION, True
        m = _LETTER.match(text) or _ROMAN.match(text)
        if m:
            num = m.group(1)
            single = len(num) == 1
            follows = (
                single and self.last_letter is not None and (ord(num) == ord(self.last_letter) + 1)
            )
            suffixed = m.re is _LETTER and m.group(2) is not None
            is_letter = single and (num not in "IVX" or follows or suffixed)
            if is_letter:
                self.last_letter = num
                return _RANK_LETTER, True
            return _RANK_ROMAN, True
        m = _DECIMAL.match(text)
        if m and (m.group(2) or "." in m.group(1)):
            return _RANK_DECIMAL + m.group(1).count("."), True
        if _is_caps(text):
            return _RANK_CAPS, False
        return _RANK_PLAIN, False

    def sequence(self, text: str) -> tuple[tuple[object, ...], tuple[object, ...]] | None:
        """(this heading's place in its numbering, the place of the one before it)."""
        m = _LETTER.match(text)
        if m and self.last_letter == m.group(1) and not m.group(2) and m.group(1) > "A":
            return ("L", m.group(1)), ("L", chr(ord(m.group(1)) - 1))
        m = _DECIMAL.match(text)
        if m and (m.group(2) or "." in m.group(1)):
            n = [int(x) for x in m.group(1).split(".")]
            if n[-1] > 1:
                return ("D", *n), ("D", *n[:-1], n[-1] - 1)
        return None

    def read(self, line: str) -> tuple[str, tuple[int, int]] | None:
        """(heading text, rank) if the line is a heading, else None."""
        m = _MARK.match(line)
        if m:
            text = m.group(2).strip()
            return text, (len(m.group(1)), self.style(text)[0])
        if self.use_marks or len(line) > 100:
            return None
        if _SECTION_WORD.match(line):
            return line, (_UNMARKED, _RANK_SECTION)
        if line.endswith((".", ",", ";")):
            return None
        numbered = _LETTER.match(line) or _ROMAN.match(line) or _DECIMAL.match(line)
        if numbered:
            title = line[numbered.end() :]
            dec = _DECIMAL.match(line)
            if dec and not (dec.group(2) or "." in dec.group(1)):
                return None  # "5 years ..." is not a heading
            if len(title) <= 80 and title[:1].isupper():
                return line, (_UNMARKED, self.style(line)[0])
            return None
        if len(line) <= 80 and _is_caps(line) and not line.endswith(":"):
            return line, (_UNMARKED, _RANK_CAPS)
        return None


def _typical_line(lines: Iterable[str]) -> int:
    lengths = sorted(len(t) for t in lines if not t.startswith("#"))
    if not lengths:
        return 80
    return max(40, lengths[int(0.9 * (len(lengths) - 1))])


def _contents_wrap(lines: list[tuple[int, str]], i: int) -> bool:
    """True when line i is the wrapped part of a table-of-contents entry."""
    page, line = lines[i]
    if len(line) > 80 or _SENTENCE_END.search(line):
        return False
    ahead = [t for _, t in lines[i + 1 : i + 4] if t]
    if any(_CONTENTS.search(t) for t in ahead[:2]):
        return True
    # The last entry's wrap, just before the contents page ends.
    nxt = next(((p, t) for p, t in lines[i + 1 :] if t), None)
    return not _MARK.match(line) and (nxt is None or nxt[0] != page)


def _units(pages: Sequence[Page]) -> list[_Unit]:
    lines = [(p.number, raw.strip()) for p in pages for raw in p.text.split("\n")]
    use_marks = any(_MARK.match(t) for _, t in lines)
    reader = _HeadingReader(use_marks)
    typical = _typical_line(t for _, t in lines if t)

    units: list[_Unit] = []
    cur: _Unit | None = None  # the unit that plain text lines continue, if any
    in_table = False
    pending_break = False
    stack: list[tuple[tuple[int, int], str]] = []
    # Where each numbered heading went: (numbered headings seen before it, stack, rank).
    placed: dict[tuple[object, ...], tuple[int, list[tuple[tuple[int, int], str]], tuple[int, int]]]
    placed, numbered = {}, 0
    # A short first page of several is a cover: its title and date do not parent the rest.
    texts = [p for p in pages if p.text.strip()]
    short = len(texts) > 1 and len(texts[0].text.strip().split("\n")) <= 6
    cover = texts[0].number if short else None
    contents_page: int | None = None

    def add(u: _Unit) -> _Unit:
        u.path = tuple(label for _, label in stack)
        units.append(u)
        return u

    for i, (page, line) in enumerate(lines):
        if cover is not None and page != cover:
            stack.clear()
            cover = None
        if in_table:
            if line == TABLE_CLOSE:
                in_table = False
            elif line and cur is not None:
                cur.lines.append((page, line))
            continue
        if line == TABLE_OPEN:
            in_table = True
            # A table continued on the next page, with nothing between, is one table.
            if not (cur is not None and cur.kind == "table" and cur.pages[1] < page):
                cur = add(_Unit("table"))
            continue
        if not line:
            if cur is not None and cur.kind in ("para", "clause"):
                cur = None
            continue
        in_contents = cur is not None and cur.kind == "contents"
        title = _CONTENTS_TITLE.match(_MARK.sub(r"\2", line))
        if title:
            contents_page = page
        rest_of_contents = page == contents_page and in_contents  # entries without leaders
        if (
            title
            or _CONTENTS.search(line)
            or (in_contents and _contents_wrap(lines, i))
            or (rest_of_contents)
        ):
            if cur is None or cur.kind != "contents":
                cur = add(_Unit("contents"))
            cur.lines.append((page, line))
            continue
        heading = reader.read(line)
        if heading:
            text, rank = heading
            seq = reader.sequence(text)
            # "C." right after "B." goes where B went, even past an unnumbered stray heading
            # (a table's total row, say), as long as B's parents are still open.
            prev = placed.get(seq[1]) if seq else None
            if prev and prev[0] == numbered and stack[: len(prev[1])] == prev[1]:
                del stack[len(prev[1]) :]
                rank = prev[2]
            while stack and stack[-1][0] >= rank:
                stack.pop()
            if rank[1] not in (_RANK_CAPS, _RANK_PLAIN):
                numbered += 1
            if seq:
                placed[seq[0]] = (numbered, list(stack), rank)
            stack.append((rank, text))
            add(_Unit("heading", [(page, text)], rank))
            cur = None
        elif _CLAUSE.match(line):
            cur = add(_Unit("clause", [(page, line)]))
        else:
            starts_new = pending_break and (line[:1].isupper() or line[:1] in '"\u201c(')
            if cur is None or cur.kind not in ("para", "clause") or starts_new:
                cur = add(_Unit("para"))
            cur.lines.append((page, line))
        pending_break = bool(_SENTENCE_END.search(line)) and len(line) < 0.75 * typical
    return [u for u in units if u.lines]


def _groups(units: list[_Unit]) -> list[list[_Unit]]:
    """One group per section: where a chunk boundary must fall."""
    groups: list[list[_Unit]] = []
    for u in units:
        g = groups[-1] if groups else None
        if g is None:
            groups.append([u])
        elif u.kind == "contents":
            if all(x.kind in ("heading", "contents") for x in g):
                g.append(u)
            else:
                groups.append([u])
        elif any(x.kind == "contents" for x in g):
            groups.append([u])
        elif u.kind != "heading":
            g.append(u)
        elif all(x.kind == "heading" for x in g):
            g.append(u)  # headings with no text between them stay together
        else:
            groups.append([u])
    return groups


def _split_para(u: _Unit, limit: int, lead: int = 0) -> list[_Unit]:
    """Split a long paragraph at lines that end a sentence (any line, if none do).

    lead is the size of the headings that will share the first part's chunk.
    """
    parts: list[_Unit] = []
    cur = _Unit("para", path=u.path)
    for i, (page, line) in enumerate(u.lines):
        cur.lines.append((page, line))
        last = i == len(u.lines) - 1
        size = len(cur.text) + (lead if not parts else 0)
        next_len = 0 if last else len(u.lines[i + 1][1]) + 1
        ends = bool(_SENTENCE_END.search(line))
        if not last and (size + next_len > limit or (ends and size > limit * 0.6)):
            parts.append(cur)
            cur = _Unit("para", path=u.path)
    if cur.lines:
        parts.append(cur)
    return parts


def _split_table(u: _Unit, limit: int, lead: int = 0) -> list[_Unit]:
    """A long table in parts between rows; each repeats the header row and says which part.

    lead is the size of the headings that will share the first part's chunk.
    """
    header, body = u.lines[0][1], u.lines[1:]
    columns = any(" | " in t for _, t in u.lines)  # in a one-column table every line is a row
    rows: list[list[tuple[int, str]]] = []
    for page, line in body:
        if line == header:
            continue  # the header again at the top of a continuation page
        if " | " in line or not rows or not columns:
            rows.append([(page, line)])
        else:
            # A line with one cell: pdfplumber splits a wrapped cell into rows of their own.
            rows[-1].append((page, line))
    label = len("(table, part 99 of 99)") + len(header) + 2
    parts: list[list[tuple[int, str]]] = [[]]
    size = label + lead
    for row in rows:
        n = sum(len(t) + 1 for _, t in row)
        if parts[-1] and size + n > limit:
            parts.append([])
            size = label
        parts[-1].extend(row)
        size += n
    if len(parts) == 1:
        return [u]
    return [
        _Unit(
            "table",
            [(p[0][0], f"(table, part {k} of {len(parts)})"), (p[0][0], header), *p],
            path=u.path,
        )
        for k, p in enumerate(parts, start=1)
    ]


def _is_part(u: _Unit) -> bool:
    return u.kind == "table" and u.lines[0][1].startswith("(table, part ")


def _pieces(group: list[_Unit], cfg: ChunkConfig) -> list[list[_Unit]]:
    units: list[_Unit] = []
    for u in group:
        lead = 0  # headings just before a split unit go into its first part's chunk
        for x in reversed(units):
            if x.kind != "heading":
                break
            lead += len(x.text) + 1
        if u.kind == "para" and len(u.text) > cfg.max_chars:
            units.extend(_split_para(u, cfg.max_chars, lead))
        elif u.kind == "table" and len(u.text) > cfg.max_chars and len(u.lines) > 2:
            units.extend(_split_table(u, cfg.max_chars, lead))
        else:
            units.append(u)
    pieces: list[list[_Unit]] = []
    cur: list[_Unit] = []
    size = 0
    for u in units:
        n = len(u.text) + 1
        if cur and size + n > cfg.max_chars and any(x.kind != "heading" for x in cur):
            carry: list[_Unit] = []
            while cur and cur[-1].kind == "heading":  # a heading goes with what follows it
                carry.insert(0, cur.pop())
            pieces.append(cur)
            cur, size = carry, sum(len(x.text) + 1 for x in carry)
        cur.append(u)
        size += n
    if cur:
        last = sum(len(x.text) + 1 for x in cur)
        prev = sum(len(x.text) + 1 for x in pieces[-1]) if pieces else 0
        merge = last < cfg.min_chars and prev + last - 1 <= cfg.max_chars  # the final newline
        if pieces and merge and not _is_part(cur[0]):  # a table part stays its own chunk
            pieces[-1].extend(cur)
        else:
            pieces.append(cur)
    return pieces


def _overlap(prev: list[_Unit], limit: int) -> str:
    last = prev[-1]
    if last.kind not in ("para", "clause") or limit <= 0:
        return ""
    tail = ""
    for sentence in reversed(_SENTENCE_SPLIT.split(last.text)):
        candidate = f"{sentence} {tail}".strip()
        if len(candidate) > limit:
            break
        tail = candidate
    return tail


def _section(piece: list[_Unit]) -> tuple[str, ...]:
    """The heading path where the piece's text starts: under its last leading heading."""
    for u in piece:
        if u.kind != "heading":
            return u.path
    return piece[-1].path


def chunk_document(
    document: str, pages: Sequence[Page], cfg: ChunkConfig | None = None
) -> list[Chunk]:
    cfg = cfg or ChunkConfig()
    chunks: list[Chunk] = []
    for group in _groups(_units(pages)):
        is_contents = any(u.kind == "contents" for u in group)
        pieces = [group] if is_contents else _pieces(group, cfg)
        for i, piece in enumerate(pieces):
            body = "\n".join(u.text for u in piece)
            overlap = _overlap(pieces[i - 1], cfg.overlap_chars) if i > 0 else ""
            text = f"{overlap}\n{body}" if overlap else body
            chunks.append(
                Chunk(
                    document=document,
                    index=len(chunks),
                    section=" > ".join(_section(piece)),
                    page_start=min(u.pages[0] for u in piece),
                    page_end=max(u.pages[1] for u in piece),
                    text=text,
                    kind="contents" if is_contents else "text",
                    headings=[u.text for u in piece if u.kind == "heading"],
                    tables=sum(1 for u in piece if u.kind == "table"),
                    overlap_chars=len(overlap) + 1 if overlap else 0,
                    oversize=any(
                        u.kind in ("clause", "table") and len(u.text) > cfg.max_chars for u in piece
                    ),
                )
            )
    return chunks

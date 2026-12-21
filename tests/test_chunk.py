from __future__ import annotations

import itertools

import pytest

from ubixcollie.chunk import ChunkConfig, chunk_document
from ubixcollie.model import Chunk, Page

from .conftest import pages_from

SMALL = ChunkConfig(max_chars=400, min_chars=80, overlap_chars=120)


def find(chunks: list[Chunk], needle: str) -> list[Chunk]:
    return [c for c in chunks if needle in c.text[c.overlap_chars :]]


def flat(text: str) -> str:
    return " ".join(text.split())


# Sections and citations


def test_each_numbered_section_is_its_own_chunk(numbered_policy: list[Page]) -> None:
    chunks = chunk_document("example", numbered_policy)
    sections = [c.section for c in chunks]
    assert "EXAMPLE TOWN RETIREMENT PLAN > 1. Purpose" in sections
    assert "EXAMPLE TOWN RETIREMENT PLAN > 2. Objectives" in sections
    assert all(c.document == "example" for c in chunks)


def test_subsections_nest_under_their_section(numbered_policy: list[Page]) -> None:
    chunks = chunk_document("example", numbered_policy)
    (c,) = find(chunks, "4.2 Credit Quality")
    assert c.section.endswith("4. Fixed Income > 4.2 Credit Quality")


def test_heading_with_no_text_stays_with_the_next(numbered_policy: list[Page]) -> None:
    # "3. Asset Allocation" has no text of its own, so it stays with 3.1, and the chunk is
    # cited under 3.1, where its text is.
    chunks = chunk_document("example", numbered_policy)
    (c,) = find(chunks, "3. Asset Allocation")
    assert c.headings[:2] == ["3. Asset Allocation", "3.1 Targets"]
    assert c.section.endswith("3. Asset Allocation > 3.1 Targets")


def test_page_numbers_follow_the_text(numbered_policy: list[Page]) -> None:
    chunks = chunk_document("example", numbered_policy)
    (duration,) = find(chunks, "4.1 Duration")
    assert duration.page_start == 1
    (credit,) = find(chunks, "4.2 Credit Quality")
    assert (credit.page_start, credit.page_end) == (2, 2)
    assert chunks[0].page_start == 1


def test_numbered_clause_stays_in_one_chunk_when_the_section_is_split(
    numbered_policy: list[Page],
) -> None:
    chunks = chunk_document("example", numbered_policy, ChunkConfig(max_chars=150, min_chars=40))
    for clause in ("(a) At least 80%", "(b) No more than 10%", "(c) Bonds that fall below"):
        holders = find(chunks, clause)
        assert len(holders) == 1, clause
    (b,) = find(chunks, "(b) No more than 10%")
    assert "national government." in b.text
    assert b.section.endswith("4.2 Credit Quality")


def test_section_that_fits_is_one_chunk(numbered_policy: list[Page]) -> None:
    # The requirement's own check: all of 4.2 is in one chunk.
    chunks = chunk_document("example", numbered_policy)
    (c,) = find(chunks, "4.2 Credit Quality")
    for part in ("Bond managers must", "(a) At least", "(b) No more", "six months"):
        assert part in c.text


# Tables


def test_table_is_kept_whole_without_its_markers(numbered_policy: list[Page]) -> None:
    chunks = chunk_document("example", numbered_policy, ChunkConfig(max_chars=120, min_chars=20))
    holders = find(chunks, "Asset Class | Minimum | Target | Maximum")
    assert len(holders) == 1
    assert "Cash | 0% | 5% | 10%" in holders[0].text
    assert holders[0].tables == 1
    assert "[table]" not in holders[0].text


def test_table_continued_on_next_page_is_one_table() -> None:
    text = (
        "## Limits\n[table]\nIssuer | Limit\nA | 5%\n[/table]\f"
        "[table]\nB | 7%\nC | 9%\n[/table]\nAfter the table.\n"
    )
    chunks = chunk_document("t", pages_from(text))
    (c,) = find(chunks, "A | 5%")
    assert "C | 9%" in c.text
    assert (c.page_start, c.page_end) == (1, 2)
    assert c.tables == 1


def _rows(chunks: list[Chunk]) -> list[str]:
    return [line for c in chunks for line in c.text.split("\n") if line[5:6].isdigit()]


def test_table_longer_than_the_limit_is_split_between_rows_with_its_header() -> None:
    rows = "\n".join(f"Fund {i} | {i}% | Reviewed every year by the board" for i in range(40))
    text = f"## Limits\n[table]\nFund | Limit | Review\n{rows}\n[/table]\n"
    chunks = chunk_document("t", pages_from(text), SMALL)
    assert len(chunks) > 2
    for k, c in enumerate(chunks, start=1):
        lines = c.text.split("\n")
        label = next(i for i, line in enumerate(lines) if line.startswith("(table, part"))
        assert lines[label] == f"(table, part {k} of {len(chunks)})"
        assert lines[label + 1] == "Fund | Limit | Review"
        assert len(c.text) <= SMALL.max_chars and not c.oversize
        assert c.section == "Limits" and c.tables == 1
    # Every row exactly once, whole and in order.
    assert _rows(chunks) == rows.split("\n")


def test_table_pieces_cite_their_own_pages_and_keep_wrapped_rows_whole() -> None:
    page1 = "\n".join(f"Fund {i} | {i}% | Reviewed every year" for i in range(12))
    page2 = "\n".join(f"Fund {i} | {i}% | Reviewed every year" for i in range(12, 24))
    text = (
        f"## Limits\n[table]\nFund | Limit | Review\n{page1}\n"
        "Fund 99 | 1% | Reviewed when the board asks for it\nand after any breach\n[/table]\f"
        f"[table]\nFund | Limit | Review\n{page2}\n[/table]\n"
    )
    chunks = chunk_document("t", pages_from(text), SMALL)
    assert (chunks[0].page_start, chunks[-1].page_end) == (1, 2)
    assert chunks[-1].page_start == 2  # the last rows are all on page 2
    (wrapped,) = find(chunks, "Fund 99 |")
    assert "Reviewed when the board asks for it\nand after any breach" in wrapped.text
    # The header repeated at the top of page 2 is not a row.
    assert sum(c.text.count("Fund | Limit | Review") for c in chunks) == len(chunks)


def test_a_short_last_part_stays_its_own_chunk() -> None:
    # Three 117-character rows fill a part (two beside the heading); the last is one short row.
    rows = [f"Fund {i:02d} | {i:02d}% | " + "x" * 101 for i in range(1, 12)] + ["Fund 12 | 1%"]
    text = "## Limits\n[table]\nFund | Limit | Review\n" + "\n".join(rows) + "\n[/table]\n"
    chunks = chunk_document("t", pages_from(text), SMALL)
    assert len(chunks) == 5 and len(chunks[-1].text) < SMALL.min_chars
    for k, c in enumerate(chunks, start=1):
        assert c.text.count("(table, part") == 1 and f"part {k} of {len(chunks)}" in c.text
        assert len(c.text) <= SMALL.max_chars and c.tables == 1  # the heading counted too
    assert _rows(chunks) == rows


def test_a_one_column_table_is_split_between_lines() -> None:
    rows = [f"Fund {i} is reviewed every year by the board" for i in range(40)]
    text = "## Funds\n[table]\nFund\n" + "\n".join(rows) + "\n[/table]\n"
    chunks = chunk_document("t", pages_from(text), SMALL)
    assert len(chunks) > 2 and not any(c.oversize for c in chunks)
    assert _rows(chunks) == rows


def test_a_one_cell_first_line_does_not_make_a_table_one_column() -> None:
    # A title row as the first line; the wrapped row falls where a part ends.
    before = "\n".join(f"Fund {i} | {i}% | Reviewed every year" for i in range(9))
    after = "\n".join(f"Fund {i} | {i}% | Reviewed every year" for i in range(20, 30))
    wrapped = "Fund 99 | 1% | Reviewed when the board asks for it\nand after any breach"
    text = f"## Limits\n[table]\nFund limits\n{before}\n{wrapped}\n{after}\n[/table]\n"
    chunks = chunk_document("t", pages_from(text), SMALL)
    assert len(chunks) > 1 and any(wrapped in c.text for c in chunks)
    assert sum(c.text.count("and after any breach") for c in chunks) == 1


def test_a_table_row_longer_than_the_limit_is_kept_whole_and_flagged() -> None:
    long_row = "Fund 1 | 5% | " + "The board reviews this limit every year. " * 20
    text = (
        f"## Limits\n[table]\nFund | Limit | Review\n{long_row}\nFund 2 | 6% | Yearly\n[/table]\n"
    )
    chunks = chunk_document("t", pages_from(text), SMALL)
    (c,) = find(chunks, "Fund 1 |")
    assert long_row.strip() in c.text and c.oversize


def test_a_table_within_the_limit_is_not_split_or_labelled() -> None:
    text = "## Limits\n[table]\nFund | Limit\nFund 1 | 5%\nFund 2 | 6%\n[/table]\n"
    (c,) = chunk_document("t", pages_from(text), SMALL)
    assert "(table, part" not in c.text and "Fund 2 | 6%" in c.text


# Long sections and overlap


def _long_prose(n: int) -> str:
    return "\n".join(
        f"Sentence {i} explains one more point about how the plan is run." for i in range(n)
    )


def test_long_prose_splits_with_overlap_from_the_previous_piece() -> None:
    chunks = chunk_document("t", pages_from(f"## Governance\n{_long_prose(40)}\n"), SMALL)
    assert len(chunks) > 2
    for prev, cur in itertools.pairwise(chunks):
        assert cur.section == "Governance"
        assert 0 < cur.overlap_chars <= SMALL.overlap_chars + 1
        overlap = cur.text[: cur.overlap_chars].strip()
        assert flat(prev.text).endswith(flat(overlap))
        assert len(cur.text) - cur.overlap_chars <= SMALL.max_chars


def test_split_falls_at_a_sentence_end() -> None:
    chunks = chunk_document("t", pages_from(f"## Governance\n{_long_prose(40)}\n"), SMALL)
    for c in chunks:
        assert c.text.rstrip().endswith(".")


def test_heading_is_never_left_alone_at_the_end_of_a_piece() -> None:
    body = "\n".join(f"{i}. Clause {i} says what managers may do with cash." for i in range(1, 15))
    text = f"## Cash\n{body}\n## Cash Reporting\nManagers report cash weekly.\n"
    chunks = chunk_document("t", pages_from(text), SMALL)
    for c in chunks:
        assert c.text.strip() not in ("Cash", "Cash Reporting")


def test_clause_longer_than_the_limit_is_flagged_and_kept_whole() -> None:
    clause = "1. " + " ".join(["The manager shall hold only listed securities."] * 20)
    chunks = chunk_document("t", pages_from(f"## Rules\n{clause}\n"), SMALL)
    (c,) = find(chunks, "1. The manager")
    assert c.oversize
    assert flat(clause) in flat(c.text)


# Heading styles


def test_font_marks_set_the_levels_and_unmarked_numbers_are_clauses() -> None:
    text = (
        "# Investment Policy\n"
        "## Roles\nThe board sets policy and hires the managers it needs.\n"
        "1. The board meets four times a year\n"
        "## Risk\nRisk is measured against the benchmark each quarter.\n"
    )
    chunks = chunk_document("t", pages_from(text), ChunkConfig(min_chars=10))
    assert [c.section for c in chunks] == ["Investment Policy > Roles", "Investment Policy > Risk"]
    assert "1. The board meets" in chunks[0].text


def test_section_words_roman_and_letters_nest() -> None:
    text = (
        "SECTION 1 - PROCESS\n"
        "A. Fiduciary Standards\nAssets are managed for the members alone.\n"
        "B. Board Duties\nThe board sets policy.\n"
        "SECTION 2 - STRATEGY\n"
        "IV. Asset Mix\nThe mix is reviewed every three years.\n"
    )
    chunks = chunk_document("t", pages_from(text), ChunkConfig(min_chars=10))
    sections = [c.section for c in chunks]
    assert "SECTION 1 - PROCESS > A. Fiduciary Standards" in sections
    assert "SECTION 1 - PROCESS > B. Board Duties" in sections
    assert "SECTION 2 - STRATEGY > IV. Asset Mix" in sections


@pytest.mark.parametrize(
    "line",
    [
        "5 years of history are used to set the benchmark.",
        "10% of the fund may be held in cash.",
        "Mr. Smith chairs the committee.",
    ],
)
def test_ordinary_lines_are_not_headings(line: str) -> None:
    chunks = chunk_document("t", pages_from(f"1. Purpose\nIntro text here.\n{line}\n"))
    assert len(chunks) == 1
    assert chunks[0].headings == ["1. Purpose"]


def test_wrapped_lines_join_and_keep_a_broken_hyphen() -> None:
    text = "## Terms\n(a) The long-\nterm target is set by the board and\nreviewed yearly.\n"
    (c,) = chunk_document("t", pages_from(text))
    assert "(a) The long-term target is set by the board and reviewed yearly." in c.text


def test_blank_line_ends_a_paragraph() -> None:
    para = "This paragraph is long enough to matter and ends with a full stop."
    text = f"## Notes\n{para}\n\n{para}\n"
    (c,) = chunk_document("t", pages_from(text))
    assert c.text.count(para) == 2
    assert c.text.count("\n") == 2


# Table of contents and documents without structure


def test_table_of_contents_is_its_own_chunk() -> None:
    text = (
        "Contents\n"
        "1. Purpose ........................ 2\n"
        "2. Objectives and the long title that\n"
        "wraps .............................. 3\n"
        "\f1. Purpose\nThe purpose is stated here.\n"
    )
    chunks = chunk_document("t", pages_from(text))
    assert chunks[0].kind == "contents"
    assert "wraps" in chunks[0].text
    assert chunks[1].kind == "text"
    assert chunks[1].section == "1. Purpose"


def test_document_with_no_headings_still_chunks() -> None:
    chunks = chunk_document("t", pages_from(_long_prose(60)), SMALL)
    assert len(chunks) > 1
    assert all(c.section == "" for c in chunks)
    assert [c.index for c in chunks] == list(range(len(chunks)))


def test_empty_document() -> None:
    assert chunk_document("t", [Page(1, "")]) == []


# Headings that must not become parents


def _sections(text: str) -> list[str]:
    chunks = chunk_document("t", pages_from(text), ChunkConfig(min_chars=10))
    return [c.section for c in chunks if c.kind != "contents"]


def test_a_short_cover_page_does_not_parent_the_document() -> None:
    text = "# March 3, 2031\n\f## Purpose\nThe plan pays pensions to its members.\n"
    assert _sections(text) == ["Purpose"]


def test_the_rest_of_a_contents_page_is_contents() -> None:
    text = (
        "# Investment Policy\nAdopted by the board.\n\f"
        "# CONTENTS\n# I. Purpose\n# II. Duties\n# APPENDIX:\n# A: TERMS\n\f"
        "# I. Purpose\nThe plan pays pensions to its members.\n"
        "# II. Duties\nThe board hires the managers.\n"
    )
    assert _sections(text) == ["Investment Policy", "I. Purpose", "II. Duties"]


def test_a_letter_with_a_number_is_a_lettered_heading() -> None:
    text = (
        "# SECTION 4 - MANAGERS\n"
        "## H4. Growth Fund\nA fund of private equity funds.\n"
        "## I. Property Fund\nAn open-ended core real estate fund.\n"
        "## J1. Timber Fund\nA timberland fund in the southern states.\n"
    )
    assert _sections(text) == [
        "SECTION 4 - MANAGERS > H4. Growth Fund",
        "SECTION 4 - MANAGERS > I. Property Fund",
        "SECTION 4 - MANAGERS > J1. Timber Fund",
    ]


def test_a_numbered_heading_continues_its_sequence_past_a_stray_heading() -> None:
    text = (
        "# SECTION 2 - STRATEGY\n"
        "## B. Asset Allocation\nThe targets are set every three years.\n"
        "## TOTAL 100%\n"
        "## C. Performance Measurement\nReturns are measured each quarter.\n"
    )
    assert _sections(text)[-1] == "SECTION 2 - STRATEGY > C. Performance Measurement"


def test_a_heading_counts_in_a_long_paragraphs_first_chunk() -> None:
    # No line ends a sentence, so the first part fills up; it must leave room for the heading.
    para = "\n".join(f"Line {i:02d} of a paragraph" for i in range(20))
    text = f"## A heading long enough to matter here\n{para}\n"
    cfg = ChunkConfig(max_chars=400, min_chars=80, overlap_chars=0)
    first, *rest = chunk_document("t", pages_from(text), cfg)
    assert rest and first.text.startswith("A heading") and len(first.text) <= 400


def test_a_short_last_piece_joins_the_one_before_only_within_the_limit() -> None:
    cfg = ChunkConfig(max_chars=400, min_chars=80, overlap_chars=0)
    for size, pieces in ((350, 1), (351, 2)):  # 350 + a space or newline + 49 is the limit
        first, last = "A" * (size - 1) + ".", "B" * 48 + "."
        chunks = chunk_document("t", pages_from(f"{first}\n\n{last}\n"), cfg)
        assert len(chunks) == pieces
        assert all(len(c.text) <= 400 for c in chunks)

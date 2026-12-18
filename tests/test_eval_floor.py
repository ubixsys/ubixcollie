"""Retrieval must not get worse: score a small made-up collection and compare with a floor.

The real commands run on tests/fixtures/eval: documents in, chunks, PostgreSQL, scores out.
Vectors come from the offline HashEmbedder, so the floor guards chunking, keyword ranking and
the merge of both lists, and says nothing about a real embedding model. For that, run
``ubixcollie eval policy-docs`` by hand.

Scores are exact and repeatable: one question lost fails. A change that trades one question
for another may move a floor, in the same commit and with the reason in its message; raise
the floor when a change improves the score.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from ubixcollie.cli import main

DSN = os.environ.get("UBIXCOLLIE_TEST_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="UBIXCOLLIE_TEST_DSN is not set")

FIXTURE = Path(__file__).parent / "fixtures" / "eval"
FLOORS = {
    "vector": {"hit@5": 0.58, "mrr": 0.45, "value@5": 0.58},
    "keyword": {"hit@5": 0.97, "mrr": 0.91, "value@5": 0.97},
    "hybrid": {"hit@5": 0.91, "mrr": 0.68, "value@5": 0.88},
}


def test_retrieval_scores_stay_above_their_floor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import psycopg

    for name in [n for n in os.environ if n.startswith("UBIXCOLLIE_")]:
        monkeypatch.delenv(name)
    monkeypatch.setenv("UBIXCOLLIE_DSN", DSN)
    with psycopg.connect(DSN, autocommit=True) as conn:
        conn.execute("DROP TABLE IF EXISTS chunks, documents")
    run = ["--collections", str(FIXTURE), "--evals", str(FIXTURE), "--data", str(tmp_path)]
    assert main([*run, "all", "handbook"]) == 0
    assert main([*run, "eval", "handbook"]) == 0
    (saved,) = (tmp_path / "handbook" / "evals").glob("*.json")
    results = json.loads(saved.read_text())["results"]
    below = {
        f"{mode} {name}": (round(results[mode][name], 3), floor)
        for mode, floors in FLOORS.items()
        for name, floor in floors.items()
        if results[mode][name] < floor
    }
    missed = {m: [q for q, r in results[m]["ranks"].items() if r == 0] for m in FLOORS}
    assert not below, f"(score, floor) below the floor: {below}; not found in five: {missed}"

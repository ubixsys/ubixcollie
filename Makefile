# Build and check uBixCollie. CI runs the same targets.
#
# Tools come from the virtual environment `make setup` creates in .venv. Set VENV to use
# another one, or VENV= to use whatever is on PATH (CI does this inside its image).
VENV ?= .venv
BIN := $(if $(VENV),$(VENV)/bin/,)
PYTHON ?= python3
COLLECTION ?= policy-docs

# The whole codebase should be readable in an afternoon: non-test Python under src/
# stays under this many lines. Raising it is a decision, not a fix.
SIZE_BUDGET := 3500

.PHONY: setup check fmt fmt-check lint typecheck test prose-check size-check loc \
	fetch extract chunk report prepare index eval clean

setup:
	$(PYTHON) -m venv $(VENV)
	$(VENV)/bin/pip install -q --upgrade pip
	$(VENV)/bin/pip install -q -e '.[dev]'

# The gate: formatting, lint, types, prose style, size budget, tests.
check: fmt-check lint typecheck prose-check size-check test

fmt:
	$(BIN)ruff format src tests
	$(BIN)ruff check --fix src tests

fmt-check:
	$(BIN)ruff format --check src tests

lint:
	$(BIN)ruff check src tests

typecheck:
	$(BIN)mypy

test:
	$(BIN)pytest

# House style: no em dashes or en dashes anywhere in tracked text (docs, comments,
# commit-facing files). The characters are written as octal so this file passes too.
prose-check:
	@hits=$$(git ls-files -z | xargs -0 grep -nI -e "$$(printf '\342\200\224')" -e "$$(printf '\342\200\223')" 2>/dev/null | cut -d: -f1,2); \
	if [ -n "$$hits" ]; then echo "Em or en dash found (file:line); restructure the sentence:"; echo "$$hits"; exit 1; fi

size-check:
	@n=$$(find src -name '*.py' -exec cat {} + | wc -l | tr -d ' '); \
	echo "non-test Python: $$n lines (budget $(SIZE_BUDGET))"; \
	test $$n -le $(SIZE_BUDGET) || { echo "over the size budget"; exit 1; }

loc:
	@find src -name '*.py' | xargs wc -l | sort -n

# The indexing pipeline for one collection (COLLECTION=policy-docs by default). Output
# goes to data/, which git ignores. `prepare` needs no database; `index` and `eval` need
# UBIXCOLLIE_DSN and, for search by meaning, UBIXCOLLIE_EMBED_URL and _MODEL.
fetch:
	$(BIN)ubixcollie fetch $(COLLECTION)

extract:
	$(BIN)ubixcollie extract $(COLLECTION)

chunk:
	$(BIN)ubixcollie chunk $(COLLECTION)

report:
	$(BIN)ubixcollie report $(COLLECTION)

prepare: fetch extract chunk report

index: prepare
	$(BIN)ubixcollie index $(COLLECTION)

eval:
	$(BIN)ubixcollie eval $(COLLECTION)

# Build and tool caches only. Never data/: those are fetched documents.
clean:
	rm -rf build src/ubixcollie.egg-info .mypy_cache .ruff_cache .pytest_cache

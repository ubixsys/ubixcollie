"""Write files so that a reader never sees half of one."""

from __future__ import annotations

import tempfile
from pathlib import Path


def write_atomic(path: Path, data: str | bytes) -> None:
    """Write beside path, then rename over it: readers get the old file or the new one."""
    body = data.encode() if isinstance(data, str) else data
    with tempfile.TemporaryDirectory(prefix=".write-", dir=path.parent) as tmp:
        new = Path(tmp) / path.name
        new.write_bytes(body)
        new.replace(path)

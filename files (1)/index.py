"""The staging area.

The index is deliberately boring: a JSON dictionary mapping a repo-relative
path to the blob id and file mode that will go into the next commit.

    {"src/app.py": {"oid": "9f2c...", "mode": "100644"}}

`add` writes into it, `commit` reads it and turns it into trees, and
`checkout` overwrites it so that "staged" always means "identical to HEAD"
right after a checkout.
"""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

from .repository import Repository

REGULAR_MODE = "100644"
EXECUTABLE_MODE = "100755"


def file_mode(path: Path) -> str:
    """Executable bit is the only permission we bother to track."""
    if os.name == "nt":
        return REGULAR_MODE
    return EXECUTABLE_MODE if path.stat().st_mode & stat.S_IXUSR else REGULAR_MODE


def read_index(repo: Repository) -> dict[str, dict]:
    if not repo.index_file.exists():
        return {}
    text = repo.index_file.read_text(encoding="utf-8").strip()
    if not text:
        return {}
    return dict(sorted(json.loads(text).items()))


def write_index(repo: Repository, index: dict[str, dict]) -> None:
    ordered = dict(sorted(index.items()))
    repo.index_file.write_text(json.dumps(ordered, indent=2) + "\n", encoding="utf-8")

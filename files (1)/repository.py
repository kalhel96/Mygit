"""Repository layout: where things live on disk, plus refs and HEAD.

Nothing in this module knows what a commit *means*. It only knows how to
find the repository, read/write small text files inside it, and decide
which working-tree paths are ignored.
"""

from __future__ import annotations

import fnmatch
from pathlib import Path

REPO_DIR = ".mygit"
DEFAULT_BRANCH = "main"
IGNORE_FILE = ".mygitignore"

# Paths that are never tracked, no matter what.
ALWAYS_IGNORED = {REPO_DIR, ".git"}


class MygitError(Exception):
    """Any error we want to report to the user as a clean message."""


class Repository:
    """Points at one working tree and its `.mygit` metadata directory."""

    def __init__(self, worktree: Path):
        self.worktree = Path(worktree).resolve()
        self.gitdir = self.worktree / REPO_DIR

    # ------------------------------------------------------------------
    # Paths
    # ------------------------------------------------------------------
    @property
    def objects_dir(self) -> Path:
        return self.gitdir / "objects"

    @property
    def heads_dir(self) -> Path:
        return self.gitdir / "refs" / "heads"

    @property
    def head_file(self) -> Path:
        return self.gitdir / "HEAD"

    @property
    def index_file(self) -> Path:
        return self.gitdir / "index.json"

    # ------------------------------------------------------------------
    # Creating / locating a repository
    # ------------------------------------------------------------------
    @classmethod
    def init(cls, path: Path | str = ".") -> "Repository":
        """Create `.mygit/` with an empty object store and an unborn branch."""
        repo = cls(Path(path))
        if repo.gitdir.exists():
            raise MygitError(f"repository already exists: {repo.gitdir}")

        repo.worktree.mkdir(parents=True, exist_ok=True)
        repo.objects_dir.mkdir(parents=True)
        repo.heads_dir.mkdir(parents=True)

        # HEAD starts as a symbolic ref to a branch that has no commits yet.
        repo.head_file.write_text(f"ref: refs/heads/{DEFAULT_BRANCH}\n", encoding="utf-8")
        repo.index_file.write_text("{}\n", encoding="utf-8")
        (repo.gitdir / "description").write_text(
            "Unnamed repository managed by mygit.\n", encoding="utf-8"
        )
        return repo

    @classmethod
    def find(cls, start: Path | str | None = None) -> "Repository":
        """Walk upwards from `start` until a `.mygit` directory shows up."""
        current = Path(start or Path.cwd()).resolve()
        for candidate in [current, *current.parents]:
            if (candidate / REPO_DIR).is_dir():
                return cls(candidate)
        raise MygitError("not a mygit repository (or any parent directory): run 'mygit init'")

    # ------------------------------------------------------------------
    # HEAD and refs
    # ------------------------------------------------------------------
    def read_head(self) -> str:
        return self.head_file.read_text(encoding="utf-8").strip()

    def head_branch(self) -> str | None:
        """Branch name if HEAD is attached, else None (detached HEAD)."""
        head = self.read_head()
        if head.startswith("ref: refs/heads/"):
            return head[len("ref: refs/heads/") :]
        return None

    def head_commit(self) -> str | None:
        """Commit id HEAD points at, or None on a branch with no commits."""
        branch = self.head_branch()
        if branch is None:
            return self.read_head() or None
        return self.read_ref(branch)

    def set_head_to_branch(self, branch: str) -> None:
        self.head_file.write_text(f"ref: refs/heads/{branch}\n", encoding="utf-8")

    def set_head_detached(self, commit_id: str) -> None:
        self.head_file.write_text(commit_id + "\n", encoding="utf-8")

    def read_ref(self, branch: str) -> str | None:
        ref_path = self.heads_dir / branch
        if not ref_path.exists():
            return None
        return ref_path.read_text(encoding="utf-8").strip() or None

    def write_ref(self, branch: str, commit_id: str) -> None:
        ref_path = self.heads_dir / branch
        ref_path.parent.mkdir(parents=True, exist_ok=True)
        ref_path.write_text(commit_id + "\n", encoding="utf-8")

    def branches(self) -> dict[str, str]:
        result: dict[str, str] = {}
        for ref_path in sorted(self.heads_dir.rglob("*")):
            if ref_path.is_file():
                name = ref_path.relative_to(self.heads_dir).as_posix()
                result[name] = ref_path.read_text(encoding="utf-8").strip()
        return result

    def update_current_branch(self, commit_id: str) -> None:
        """Move whatever HEAD points at forward to `commit_id`."""
        branch = self.head_branch()
        if branch is None:
            self.set_head_detached(commit_id)
        else:
            self.write_ref(branch, commit_id)

    # ------------------------------------------------------------------
    # Ignore rules
    # ------------------------------------------------------------------
    def ignore_patterns(self) -> list[str]:
        ignore_path = self.worktree / IGNORE_FILE
        if not ignore_path.exists():
            return []
        patterns = []
        for line in ignore_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                patterns.append(line.rstrip("/"))
        return patterns

    def is_ignored(self, rel_path: str, patterns: list[str] | None = None) -> bool:
        parts = Path(rel_path).parts
        if any(part in ALWAYS_IGNORED for part in parts):
            return True
        if patterns is None:
            patterns = self.ignore_patterns()
        for pattern in patterns:
            if fnmatch.fnmatch(rel_path, pattern):
                return True
            if any(fnmatch.fnmatch(part, pattern) for part in parts):
                return True
        return False

    # ------------------------------------------------------------------
    # Working-tree helpers
    # ------------------------------------------------------------------
    def relative(self, path: Path | str) -> str:
        """Turn an absolute/relative path into a repo-relative POSIX string."""
        resolved = Path(path).resolve()
        try:
            return resolved.relative_to(self.worktree).as_posix()
        except ValueError as exc:
            raise MygitError(f"path is outside the repository: {path}") from exc

    def walk_worktree(self) -> list[str]:
        """Every non-ignored file in the working tree, repo-relative, sorted."""
        patterns = self.ignore_patterns()
        found: list[str] = []
        for path in self.worktree.rglob("*"):
            if not path.is_file() or path.is_symlink():
                continue
            rel = path.relative_to(self.worktree).as_posix()
            if not self.is_ignored(rel, patterns):
                found.append(rel)
        return sorted(found)

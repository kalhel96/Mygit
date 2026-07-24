"""One function per user-facing command.

Each command takes already-parsed arguments, does the work, prints a human
readable result, and returns an exit code (0 = success). Nothing here parses
`sys.argv`; that is `cli.py`'s job.
"""

from __future__ import annotations

import datetime as dt
import os
import time
from pathlib import Path

from . import index as index_mod
from . import objects
from .repository import DEFAULT_BRANCH, MygitError, Repository


# ----------------------------------------------------------------------
# Helpers
# ----------------------------------------------------------------------
def _author() -> str:
    """Author string, overridable for scripts and tests."""
    env = os.environ.get("MYGIT_AUTHOR")
    if env:
        return env
    user = os.environ.get("USER") or os.environ.get("USERNAME") or "unknown"
    return f"{user} <{user}@localhost>"


def _local_tz_offset() -> str:
    offset = dt.datetime.now().astimezone().utcoffset() or dt.timedelta(0)
    total_minutes = int(offset.total_seconds() // 60)
    sign = "+" if total_minutes >= 0 else "-"
    total_minutes = abs(total_minutes)
    return f"{sign}{total_minutes // 60:02d}{total_minutes % 60:02d}"


def _format_time(timestamp: int, tz_offset: str) -> str:
    sign = 1 if tz_offset.startswith("+") else -1
    hours, minutes = int(tz_offset[1:3]), int(tz_offset[3:5])
    delta = dt.timedelta(hours=hours, minutes=minutes) * sign
    moment = dt.datetime.fromtimestamp(timestamp, dt.timezone.utc) + delta
    return moment.strftime("%a %b %d %H:%M:%S %Y ") + tz_offset


def _head_tree_files(repo: Repository) -> dict[str, dict]:
    """Flat {path: {oid, mode}} for whatever HEAD currently points at."""
    head = repo.head_commit()
    if head is None:
        return {}
    commit = objects.read_commit(repo, head)
    return objects.flatten_tree(repo, commit["tree"])


# ----------------------------------------------------------------------
# init
# ----------------------------------------------------------------------
def cmd_init(args) -> int:
    repo = Repository.init(args.path)
    print(f"Initialized empty mygit repository in {repo.gitdir}")
    print(f"Current branch: {DEFAULT_BRANCH} (no commits yet)")
    return 0


# ----------------------------------------------------------------------
# add
# ----------------------------------------------------------------------
def _expand_paths(repo: Repository, raw_paths: list[str]) -> list[str]:
    """Turn user arguments (files, dirs, '.') into repo-relative file paths."""
    patterns = repo.ignore_patterns()
    collected: set[str] = set()

    for raw in raw_paths:
        path = Path(raw)
        absolute = path if path.is_absolute() else Path.cwd() / path

        if absolute.is_dir():
            for child in sorted(absolute.rglob("*")):
                if child.is_file() and not child.is_symlink():
                    rel = repo.relative(child)
                    if not repo.is_ignored(rel, patterns):
                        collected.add(rel)
        else:
            rel = repo.relative(absolute)
            if absolute.is_file():
                if repo.is_ignored(rel, patterns):
                    raise MygitError(f"path is ignored: {rel}")
                collected.add(rel)
            else:
                # Not on disk: only valid if it is currently tracked (a deletion).
                collected.add(rel)

    return sorted(collected)


def cmd_add(args) -> int:
    repo = Repository.find()
    index = index_mod.read_index(repo)
    paths = _expand_paths(repo, args.paths)

    if not paths:
        print("Nothing to add (no matching files).")
        return 0

    added, removed = 0, 0
    for rel in paths:
        absolute = repo.worktree / rel
        if absolute.is_file():
            oid = objects.write_blob(repo, absolute)
            index[rel] = {"oid": oid, "mode": index_mod.file_mode(absolute)}
            added += 1
        elif rel in index:
            del index[rel]  # staged deletion
            removed += 1
        else:
            raise MygitError(f"path does not exist: {rel}")

    index_mod.write_index(repo, index)
    parts = []
    if added:
        parts.append(f"staged {added} file(s)")
    if removed:
        parts.append(f"staged {removed} deletion(s)")
    print(", ".join(parts) if parts else "nothing staged")
    return 0


# ----------------------------------------------------------------------
# status
# ----------------------------------------------------------------------
def cmd_status(args) -> int:
    repo = Repository.find()
    index = index_mod.read_index(repo)
    head_files = _head_tree_files(repo)
    worktree = repo.walk_worktree()

    staged_new, staged_mod, staged_del = [], [], []
    for path, meta in index.items():
        if path not in head_files:
            staged_new.append(path)
        elif head_files[path]["oid"] != meta["oid"]:
            staged_mod.append(path)
    for path in head_files:
        if path not in index:
            staged_del.append(path)

    unstaged, untracked = [], []
    for path in worktree:
        absolute = repo.worktree / path
        if path in index:
            current = objects.hash_object(repo, "blob", absolute.read_bytes(), write=False)
            if current != index[path]["oid"]:
                unstaged.append(path)
        else:
            untracked.append(path)
    missing = [p for p in index if not (repo.worktree / p).is_file()]

    branch = repo.head_branch()
    if branch is None:
        print(f"HEAD detached at {(repo.head_commit() or '')[:8]}")
    else:
        state = "" if repo.read_ref(branch) else " (no commits yet)"
        print(f"On branch {branch}{state}")

    def section(title: str, items: list[str], label: str = "") -> None:
        if items:
            print(f"\n{title}:")
            for item in items:
                print(f"  {label}{item}" if label else f"  {item}")

    section("Changes to be committed", staged_new, "new file:   ")
    section("", staged_mod, "modified:   ")
    section("", staged_del, "deleted:    ")
    section("Changes not staged for commit", unstaged, "modified:   ")
    section("", missing, "deleted:    ")
    section("Untracked files", untracked)

    if not any([staged_new, staged_mod, staged_del, unstaged, missing, untracked]):
        print("\nnothing to commit, working tree clean")
    return 0


# ----------------------------------------------------------------------
# commit
# ----------------------------------------------------------------------
def cmd_commit(args) -> int:
    repo = Repository.find()
    index = index_mod.read_index(repo)
    message = args.message.strip()

    if not message:
        raise MygitError("commit message must not be empty")

    head = repo.head_commit()
    if not index and head is None:
        raise MygitError("nothing to commit: stage files first with 'mygit add'")

    tree_id = objects.build_tree_from_index(repo, index)

    parents = [head] if head else []
    if head and not args.allow_empty:
        parent_tree = objects.read_commit(repo, head)["tree"]
        if parent_tree == tree_id:
            raise MygitError("nothing to commit: index matches HEAD (use --allow-empty to force)")

    commit_id = objects.write_commit(
        repo,
        tree_id=tree_id,
        parents=parents,
        message=message,
        author=_author(),
        timestamp=int(time.time()),
        tz_offset=_local_tz_offset(),
    )

    branch = repo.head_branch()
    repo.update_current_branch(commit_id)

    label = branch or "HEAD detached"
    first_line = message.splitlines()[0]
    print(f"[{label} {commit_id[:8]}] {first_line}")
    print(f"  {len(index)} file(s) tracked in this snapshot")
    return 0


# ----------------------------------------------------------------------
# log
# ----------------------------------------------------------------------
def cmd_log(args) -> int:
    repo = Repository.find()
    start = objects.resolve_oid(repo, args.revision) if args.revision else repo.head_commit()
    history = objects.commit_history(repo, start)

    if not history:
        print("No commits yet.")
        return 0

    if args.max_count:
        history = history[: args.max_count]

    if args.oneline:
        for commit in history:
            print(f"{commit['id'][:8]} {commit['message'].splitlines()[0]}")
        return 0

    for position, commit in enumerate(history):
        if position:
            print()
        print(f"commit {commit['id']}")
        if commit["parents"]:
            print(f"parents {' '.join(p[:8] for p in commit['parents'])}")
        print(f"Author: {commit['author']}")
        print(f"Date:   {_format_time(commit['timestamp'], commit['tz_offset'])}")
        print()
        for line in commit["message"].splitlines():
            print(f"    {line}")
    return 0


# ----------------------------------------------------------------------
# show
# ----------------------------------------------------------------------
def cmd_show(args) -> int:
    repo = Repository.find()
    commit_id = objects.resolve_oid(repo, args.revision)
    commit = objects.read_commit(repo, commit_id)
    files = objects.flatten_tree(repo, commit["tree"])

    print(f"commit {commit_id}")
    print(f"Author: {commit['author']}")
    print(f"Date:   {_format_time(commit['timestamp'], commit['tz_offset'])}")
    print()
    for line in commit["message"].splitlines():
        print(f"    {line}")
    print("\nFiles in this snapshot:")
    for path, meta in files.items():
        print(f"  {meta['oid'][:8]}  {path}")
    return 0


# ----------------------------------------------------------------------
# cat-file (a small window into the object store)
# ----------------------------------------------------------------------
def cmd_cat_file(args) -> int:
    repo = Repository.find()
    oid = objects.resolve_oid(repo, args.object)
    obj_type, payload = objects.read_object(repo, oid)
    if args.type_only:
        print(obj_type)
        return 0
    try:
        print(payload.decode("utf-8"), end="" if payload.endswith(b"\n") else "\n")
    except UnicodeDecodeError:
        print(f"<binary {obj_type}, {len(payload)} bytes>")
    return 0


# ----------------------------------------------------------------------
# checkout
# ----------------------------------------------------------------------
def cmd_checkout(args) -> int:
    repo = Repository.find()
    target_id = objects.resolve_oid(repo, args.revision)
    commit = objects.read_commit(repo, target_id)
    target_files = objects.flatten_tree(repo, commit["tree"])
    current_files = _head_tree_files(repo)
    index = index_mod.read_index(repo)

    # Safety: refuse to throw away uncommitted work unless --force is given.
    if not args.force:
        dirty = []
        for path, meta in index.items():
            absolute = repo.worktree / path
            if not absolute.is_file():
                dirty.append(path)
            else:
                live = objects.hash_object(repo, "blob", absolute.read_bytes(), write=False)
                if live != meta["oid"]:
                    dirty.append(path)
        staged = {p for p, m in index.items() if current_files.get(p, {}).get("oid") != m["oid"]}
        staged |= {p for p in current_files if p not in index}
        blocking = sorted(set(dirty) | staged)
        if blocking:
            raise MygitError(
                "you have uncommitted changes:\n  "
                + "\n  ".join(blocking)
                + "\ncommit them or re-run with --force to discard them"
            )

    # Remove files that were tracked before but are absent in the target.
    for path in current_files:
        if path not in target_files:
            absolute = repo.worktree / path
            if absolute.is_file():
                absolute.unlink()

    # Write every file from the target snapshot.
    for path, meta in target_files.items():
        absolute = repo.worktree / path
        absolute.parent.mkdir(parents=True, exist_ok=True)
        obj_type, payload = objects.read_object(repo, meta["oid"])
        if obj_type != "blob":
            raise MygitError(f"expected a blob for {path}, got {obj_type}")
        absolute.write_bytes(payload)
        if meta["mode"] == index_mod.EXECUTABLE_MODE and os.name != "nt":
            absolute.chmod(absolute.stat().st_mode | 0o111)

    _prune_empty_dirs(repo)

    # The index now matches the snapshot, so status reads "clean".
    index_mod.write_index(repo, dict(target_files))

    if repo.read_ref(args.revision):  # the user named a branch
        repo.set_head_to_branch(args.revision)
        print(f"Switched to branch '{args.revision}' ({target_id[:8]})")
    else:
        repo.set_head_detached(target_id)
        print(f"HEAD is now at {target_id[:8]} {commit['message'].splitlines()[0]}")
        print("You are in 'detached HEAD' state. New commits will not move a branch.")
    print(f"Restored {len(target_files)} file(s).")
    return 0


def _prune_empty_dirs(repo: Repository) -> None:
    for path in sorted(repo.worktree.rglob("*"), key=lambda p: len(p.parts), reverse=True):
        if path.is_dir() and repo.gitdir not in path.parents and path != repo.gitdir:
            if not any(path.iterdir()):
                path.rmdir()


# ----------------------------------------------------------------------
# branch (small convenience, keeps checkout useful)
# ----------------------------------------------------------------------
def cmd_branch(args) -> int:
    repo = Repository.find()
    if args.name:
        head = repo.head_commit()
        if head is None:
            raise MygitError("cannot create a branch before the first commit")
        if repo.read_ref(args.name):
            raise MygitError(f"branch already exists: {args.name}")
        repo.write_ref(args.name, head)
        print(f"Created branch '{args.name}' at {head[:8]}")
        return 0

    current = repo.head_branch()
    branches = repo.branches()
    if not branches:
        print(f"No branches yet (unborn branch '{current or DEFAULT_BRANCH}').")
        return 0
    for name, commit_id in branches.items():
        marker = "*" if name == current else " "
        print(f"{marker} {name:<20} {commit_id[:8]}")
    return 0

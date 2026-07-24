"""The object database: content-addressed, immutable, append-only.

Every object is stored as:

    <type> <payload-length>\\x00<payload>

That whole byte string is hashed with SHA-1 to produce the object id, then
zlib-compressed and written to `.mygit/objects/ab/cdef...`. Because the id
is derived from the bytes, identical content is stored exactly once and any
edit produces a different id -- that is the whole trick behind Git.

Three object types:

    blob   -> the raw bytes of one file
    tree   -> one directory: a list of (name, type, id, mode) entries
    commit -> a snapshot: root tree id, parent ids, message, author, time
"""

from __future__ import annotations

import hashlib
import json
import zlib
from pathlib import Path

from .repository import MygitError, Repository

OBJECT_TYPES = ("blob", "tree", "commit")


# ----------------------------------------------------------------------
# Low-level read / write
# ----------------------------------------------------------------------
def _framed(obj_type: str, payload: bytes) -> bytes:
    return f"{obj_type} {len(payload)}".encode("utf-8") + b"\x00" + payload


def object_path(repo: Repository, oid: str) -> Path:
    return repo.objects_dir / oid[:2] / oid[2:]


def hash_object(repo: Repository, obj_type: str, payload: bytes, write: bool = True) -> str:
    """Return the object id for `payload`, optionally storing it."""
    if obj_type not in OBJECT_TYPES:
        raise MygitError(f"unknown object type: {obj_type}")
    raw = _framed(obj_type, payload)
    oid = hashlib.sha1(raw).hexdigest()
    if write:
        dest = object_path(repo, oid)
        if not dest.exists():  # immutable: never rewrite an existing object
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(zlib.compress(raw))
    return oid


def read_object(repo: Repository, oid: str) -> tuple[str, bytes]:
    """Return (type, payload) for a full 40-character object id."""
    path = object_path(repo, oid)
    if not path.exists():
        raise MygitError(f"object not found: {oid}")
    raw = zlib.decompress(path.read_bytes())
    header, _, payload = raw.partition(b"\x00")
    obj_type, _, size = header.decode("utf-8").partition(" ")
    if int(size) != len(payload):
        raise MygitError(f"corrupt object (bad length): {oid}")
    return obj_type, payload


def resolve_oid(repo: Repository, name: str) -> str:
    """Accept a full id, a unique short prefix, a branch name, or HEAD."""
    name = name.strip()
    if not name:
        raise MygitError("empty object id")

    if name == "HEAD":
        commit_id = repo.head_commit()
        if commit_id is None:
            raise MygitError("HEAD does not point at any commit yet")
        return commit_id

    branch_target = repo.read_ref(name)
    if branch_target:
        return branch_target

    if len(name) < 4:
        raise MygitError("object id prefix must be at least 4 characters")

    prefix_dir = repo.objects_dir / name[:2]
    matches = []
    if prefix_dir.is_dir():
        rest = name[2:]
        matches = [name[:2] + p.name for p in prefix_dir.iterdir() if p.name.startswith(rest)]

    if not matches:
        raise MygitError(f"unknown revision: {name}")
    if len(matches) > 1:
        raise MygitError(f"ambiguous id '{name}' matches {len(matches)} objects")
    return matches[0]


# ----------------------------------------------------------------------
# Blobs
# ----------------------------------------------------------------------
def write_blob(repo: Repository, path: Path) -> str:
    return hash_object(repo, "blob", Path(path).read_bytes())


# ----------------------------------------------------------------------
# Trees
# ----------------------------------------------------------------------
def write_tree(repo: Repository, entries: list[dict]) -> str:
    """`entries` is a list of {name, type, id, mode}, stored sorted by name."""
    payload = json.dumps(sorted(entries, key=lambda e: e["name"]), indent=2).encode("utf-8")
    return hash_object(repo, "tree", payload)


def read_tree(repo: Repository, oid: str) -> list[dict]:
    obj_type, payload = read_object(repo, oid)
    if obj_type != "tree":
        raise MygitError(f"expected a tree object, got {obj_type}: {oid}")
    return json.loads(payload.decode("utf-8"))


def build_tree_from_index(repo: Repository, index: dict[str, dict]) -> str:
    """Turn the flat index {path: {oid, mode}} into nested tree objects.

    We group entries by their first path segment, recurse into each
    sub-directory, and write the child tree before the parent -- so a parent
    tree id already covers everything underneath it.
    """

    def build(prefix: str, items: dict[str, dict]) -> str:
        groups: dict[str, dict[str, dict]] = {}
        entries: list[dict] = []

        for rel_path, meta in items.items():
            head, sep, tail = rel_path.partition("/")
            if sep:
                groups.setdefault(head, {})[tail] = meta
            else:
                entries.append(
                    {"name": head, "type": "blob", "id": meta["oid"], "mode": meta["mode"]}
                )

        for dir_name, sub_items in groups.items():
            sub_id = build(f"{prefix}{dir_name}/", sub_items)
            entries.append({"name": dir_name, "type": "tree", "id": sub_id, "mode": "40000"})

        return write_tree(repo, entries)

    return build("", index)


def flatten_tree(repo: Repository, tree_id: str, prefix: str = "") -> dict[str, dict]:
    """Walk a tree recursively into {path: {oid, mode}} -- the inverse map."""
    flat: dict[str, dict] = {}
    for entry in read_tree(repo, tree_id):
        path = f"{prefix}{entry['name']}"
        if entry["type"] == "tree":
            flat.update(flatten_tree(repo, entry["id"], prefix=path + "/"))
        else:
            flat[path] = {"oid": entry["id"], "mode": entry["mode"]}
    return dict(sorted(flat.items()))


# ----------------------------------------------------------------------
# Commits
# ----------------------------------------------------------------------
def write_commit(
    repo: Repository,
    tree_id: str,
    parents: list[str],
    message: str,
    author: str,
    timestamp: int,
    tz_offset: str,
) -> str:
    payload = json.dumps(
        {
            "tree": tree_id,
            "parents": parents,
            "author": author,
            "timestamp": timestamp,
            "tz_offset": tz_offset,
            "message": message,
        },
        indent=2,
    ).encode("utf-8")
    return hash_object(repo, "commit", payload)


def read_commit(repo: Repository, oid: str) -> dict:
    obj_type, payload = read_object(repo, oid)
    if obj_type != "commit":
        raise MygitError(f"expected a commit object, got {obj_type}: {oid}")
    commit = json.loads(payload.decode("utf-8"))
    commit["id"] = oid
    return commit


def commit_history(repo: Repository, start: str | None) -> list[dict]:
    """First-parent-first traversal of the commit graph, newest first.

    The history is a DAG, so we walk it with an explicit stack and a `seen`
    set instead of assuming a straight line.
    """
    if start is None:
        return []
    history: list[dict] = []
    seen: set[str] = set()
    stack = [start]
    while stack:
        oid = stack.pop(0)
        if oid in seen:
            continue
        seen.add(oid)
        commit = read_commit(repo, oid)
        history.append(commit)
        stack = list(commit.get("parents", [])) + stack
    return history

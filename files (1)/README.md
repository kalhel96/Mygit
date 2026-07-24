# mygit

A minimal but practical version control system written in Python, built by
re-implementing the core ideas from Git's plumbing layer: content-addressed
storage, immutable snapshots, and a commit graph.

It is small enough to read in one sitting (about 900 lines including tests)
but real enough to actually use on a small project.

```
mygit init
mygit add .
mygit commit -m "first commit"
mygit log
mygit checkout <commit-id>
```

---

## 1. Install and run

Requires Python 3.9 or newer. No third-party dependencies (pytest is only
needed for the test suite).

**Option A - run it straight from the folder:**

```bash
cd mygit-project
python mygit.py init
python mygit.py --help
```

**Option B - install it so `mygit` is a real command:**

```bash
pip install -e .
mygit --help
```

**Option C - run the package as a module:**

```bash
python -m mygit init
```

Run the tests:

```bash
pip install pytest
pytest -q          # 32 tests
```

---

## 2. Quick tour

```bash
$ mygit init
Initialized empty mygit repository in /home/nat/demo/.mygit
Current branch: main (no commits yet)

$ echo "hello" > a.txt
$ mkdir src && echo "print(1)" > src/main.py

$ mygit add .
staged 2 file(s)

$ mygit status
On branch main (no commits yet)

Changes to be committed:
  new file:   a.txt
  new file:   src/main.py

$ mygit commit -m "initial import"
[main 178126f7] initial import
  2 file(s) tracked in this snapshot

$ echo "print(2)" > src/main.py
$ mygit add . && mygit commit -m "update main"
[main 72a4a32f] update main
  2 file(s) tracked in this snapshot

$ mygit log --oneline
72a4a32f update main
178126f7 initial import

$ mygit checkout 178126f7
HEAD is now at 178126f7 initial import
You are in 'detached HEAD' state. New commits will not move a branch.
Restored 2 file(s).

$ cat src/main.py
print(1)

$ mygit checkout main
Switched to branch 'main' (72a4a32f)
Restored 2 file(s).
```

---

## 3. Command reference

| Command | What it does |
| --- | --- |
| `mygit init [path]` | Create `.mygit/` with an empty object store and the unborn branch `main`. |
| `mygit add <file\|dir>...` | Hash the files, store them as blobs, record them in the index. Naming a deleted-but-tracked path stages the deletion. |
| `mygit status` | Show staged, unstaged, and untracked changes. |
| `mygit commit -m "msg"` | Turn the index into trees, write an immutable commit object, move the current branch. `--allow-empty` forces a commit with no changes. |
| `mygit log [rev]` | Print history newest-first. `--oneline` for compact output, `-n N` to limit. |
| `mygit show [rev]` | One commit's metadata plus the files in that snapshot. |
| `mygit checkout <rev>` | Restore the working tree to a commit or branch. `--force` discards uncommitted work. |
| `mygit branch [name]` | List branches, or create one at HEAD. |
| `mygit cat-file <rev>` | Print the raw stored object. `-t` prints just its type. |

**Revisions** can be a full 40-character id, any unique prefix of at least
4 characters, a branch name, or the literal `HEAD`.

**Ignoring files:** put glob patterns in `.mygitignore`, one per line
(`#` starts a comment). `.mygit/` and `.git/` are always ignored.

```
*.log
__pycache__
build
```

---

## 4. Architecture notes

### 4.1 Layers

The project is split so that each layer only knows about the one below it.
Nothing calls upward.

```
  cli.py          argparse only: parse argv, dispatch, map errors to exit codes
      |
  commands.py     one function per command; all user-facing printing lives here
      |
  index.py        the staging area (a JSON dict)
      |
  objects.py      the object database: blobs, trees, commits, id resolution
      |
  repository.py   on-disk layout, HEAD, refs, ignore rules
```

The practical payoff: the tests call `main([...])` exactly the way a user
would, and the command functions never touch `sys.argv`, so they stay easy
to reuse or wrap.

### 4.2 On-disk layout

```
.mygit/
  HEAD                  "ref: refs/heads/main"  (or a bare commit id when detached)
  index.json            staging area: {path: {oid, mode}}
  refs/heads/main       the commit id at the tip of the branch
  objects/
    17/8126f709f2...    zlib-compressed object, named by its own hash
    95/b85ada83e4...
```

### 4.3 The object model

Every object is serialized as

```
<type> <payload-length>\0<payload>
```

That whole byte string is hashed with SHA-1, and the resulting 40-character
hex digest *is* the object's name. Then it is zlib-compressed and written to
`objects/<first-2-chars>/<remaining-38>`.

Three consequences fall out of this design for free:

1. **Deduplication.** Two identical files anywhere in the repo produce the
   same id, so they are stored exactly once.
2. **Immutability.** Changing one byte changes the hash, which changes the
   filename. An existing object is never rewritten, only new ones appear.
3. **Integrity.** The name is a checksum of the contents, so corruption is
   detectable.

The three object types:

| Type | Payload | Represents |
| --- | --- | --- |
| `blob` | raw file bytes | the contents of one file |
| `tree` | JSON list of `{name, type, id, mode}` | one directory |
| `commit` | JSON `{tree, parents, author, timestamp, tz_offset, message}` | one snapshot |

Trees nest: a tree entry of type `tree` points at another tree object, so a
single root-tree id covers the entire project state. `build_tree_from_index`
groups the flat index by first path segment and recurses depth-first,
writing children before parents. `flatten_tree` does the reverse walk.

The real format uses binary trees and a `parent`/`author` text header; JSON
is used here because it is readable with `mygit cat-file` while you are
learning, which was worth more than byte-level fidelity with Git.

### 4.4 The commit graph

Commits store a list of parent ids, so the history is a **directed acyclic
graph**, not a list. `commit_history` walks it with an explicit queue and a
`seen` set rather than recursion, so a commit reachable by two paths is
visited once and deep histories cannot blow the Python stack.

```
  178126f7  <-- 72a4a32f  <-- 9c1d0e44        refs/heads/main
  (parents: [])   (parents: [178126f7])         ^
                                                HEAD -> refs/heads/main
```

`HEAD` is one level of indirection: normally it names a branch, and a commit
moves that branch forward. After `checkout <commit-id>` it holds a raw commit
id instead ("detached HEAD"), so new commits do not move any branch.

### 4.5 Complexity

Let `n` = files in the snapshot, `b` = total bytes, `d` = directories,
`c` = commits in history.

| Operation | Time | Notes |
| --- | --- | --- |
| `add` | `O(b)` | every staged byte is hashed once |
| `commit` | `O(n + d)` | index walk plus one tree write per directory |
| `log` | `O(c)` | one object read per commit; `seen` set keeps it linear |
| `checkout` | `O(b)` | decompress and write each file in the target tree |
| object lookup by full id | `O(1)` | direct path from the hash |
| object lookup by prefix | `O(k)` | `k` = objects sharing the 2-char directory |

The two-character directory fan-out is a space/time trade-off: it costs a
little extra directory overhead but keeps any single directory from holding
tens of thousands of entries, which is where filesystems slow down.

### 4.6 Safety rules (the explicit predicates)

The commands enforce a few invariants rather than trusting the caller:

- `commit` fails when the message is empty.
- `commit` fails when the index is identical to HEAD's tree, unless
  `--allow-empty`.
- `checkout` fails when the working tree or index has changes that a restore
  would silently destroy, unless `--force`.
- `checkout` deletes files that were tracked in the old snapshot but absent
  from the new one, and never touches untracked files.
- After `checkout`, the index is overwritten with the target tree, so
  `status` correctly reports a clean tree.

---

## 5. Testing

`tests/test_mygit.py` drives the real CLI through `main([...])` and asserts
on both the on-disk result and the printed output.

Coverage by flow:

- **init** - metadata created, HEAD points at `main`, re-init refused,
  commands outside a repo refused
- **add** - single file, recursive directory, `.mygitignore` respected,
  missing file rejected, identical content deduplicated to one object
- **commit** - object written with correct tree/parents/author/timestamp,
  branch pointer moves, parent chain links, empty index rejected, no-op
  commit rejected, old objects never mutated
- **log** - reverse chronological order, `--oneline`, `-n` limit, empty repo
- **checkout** - restores old content, accepts short ids, deletes files added
  later, re-creates nested directories, refuses to clobber uncommitted work,
  leaves a clean status, reattaches HEAD on a branch name, rejects unknown
  revisions
- **round trip** - two commits, checkout back, checkout forward
- **object store** - hashing is content-addressed, ambiguous prefixes
  rejected, executable bit survives a checkout

```bash
$ pytest -q
................................                                   [100%]
32 passed in 0.43s
```

---

## 6. Deliberate limits

Out of scope for a minimal implementation, and each one is a natural next
step:

- No diffs (`mygit diff`) or merging - the object model supports both, since
  commits already accept a list of parents
- No remotes, push, or fetch
- No packfiles or delta compression; every version of every file is stored
  whole (zlib-compressed)
- No symlink or submodule support
- SHA-1 is used to mirror Git's classic behavior; SHA-256 would be a
  one-line change in `objects.hash_object`

---

## 7. References

- Git Internals - Plumbing and Porcelain: https://git-scm.com/book/en/v2/Git-Internals-Plumbing-and-Porcelain
- Pro Git Book: https://git-scm.com/book/en/v2
- Python `argparse`: https://docs.python.org/3/library/argparse.html
- Python `hashlib`: https://docs.python.org/3/library/hashlib.html
- Python `pathlib`: https://docs.python.org/3/library/pathlib.html

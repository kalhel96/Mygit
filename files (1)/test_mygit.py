"""Tests for the core mygit flows: init, add, commit, log, checkout.

Each test runs inside a fresh tmp_path so real repositories are never
touched. `run()` calls the CLI exactly the way a user would, then returns
the exit code plus captured stdout.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from mygit import objects
from mygit.cli import main
from mygit.index import read_index
from mygit.repository import MygitError, Repository


# ----------------------------------------------------------------------
# Fixtures and helpers
# ----------------------------------------------------------------------
@pytest.fixture(autouse=True)
def _fixed_author(monkeypatch):
    monkeypatch.setenv("MYGIT_AUTHOR", "Test User <test@example.com>")


@pytest.fixture
def workdir(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    return tmp_path


def run(capsys, *argv):
    """Run the CLI, return (exit_code, stdout, stderr)."""
    code = main(list(argv))
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def head_id(workdir: Path) -> str:
    return Repository.find(workdir).head_commit()


# ----------------------------------------------------------------------
# init
# ----------------------------------------------------------------------
def test_init_creates_metadata(workdir, capsys):
    code, out, _ = run(capsys, "init")
    assert code == 0
    assert "Initialized empty mygit repository" in out

    repo_dir = workdir / ".mygit"
    assert (repo_dir / "objects").is_dir()
    assert (repo_dir / "refs" / "heads").is_dir()
    assert (repo_dir / "HEAD").read_text().strip() == "ref: refs/heads/main"
    assert read_index(Repository(workdir)) == {}


def test_init_twice_fails(workdir, capsys):
    run(capsys, "init")
    code, _, err = run(capsys, "init")
    assert code == 1
    assert "already exists" in err


def test_init_in_subdirectory(workdir, capsys):
    code, _, _ = run(capsys, "init", "project")
    assert code == 0
    assert (workdir / "project" / ".mygit").is_dir()


def test_commands_outside_repo_fail(workdir, capsys):
    code, _, err = run(capsys, "status")
    assert code == 1
    assert "not a mygit repository" in err


# ----------------------------------------------------------------------
# add
# ----------------------------------------------------------------------
def test_add_single_file_stages_blob(workdir, capsys):
    run(capsys, "init")
    write(workdir / "a.txt", "hello\n")

    code, out, _ = run(capsys, "add", "a.txt")
    assert code == 0
    assert "staged 1 file" in out

    index = read_index(Repository(workdir))
    assert list(index) == ["a.txt"]

    repo = Repository(workdir)
    obj_type, payload = objects.read_object(repo, index["a.txt"]["oid"])
    assert obj_type == "blob"
    assert payload == b"hello\n"


def test_add_directory_recurses(workdir, capsys):
    run(capsys, "init")
    write(workdir / "src" / "app.py", "print('hi')\n")
    write(workdir / "src" / "util" / "helpers.py", "X = 1\n")
    write(workdir / "top.md", "# title\n")

    run(capsys, "add", ".")
    index = read_index(Repository(workdir))
    assert sorted(index) == ["src/app.py", "src/util/helpers.py", "top.md"]


def test_add_respects_mygitignore(workdir, capsys):
    run(capsys, "init")
    write(workdir / ".mygitignore", "*.log\nbuild\n")
    write(workdir / "keep.txt", "keep\n")
    write(workdir / "debug.log", "noise\n")
    write(workdir / "build" / "out.bin", "junk\n")

    run(capsys, "add", ".")
    index = read_index(Repository(workdir))
    assert "keep.txt" in index
    assert "debug.log" not in index
    assert "build/out.bin" not in index


def test_add_missing_file_errors(workdir, capsys):
    run(capsys, "init")
    code, _, err = run(capsys, "add", "ghost.txt")
    assert code == 1
    assert "does not exist" in err


def test_add_identical_content_reuses_one_object(workdir, capsys):
    run(capsys, "init")
    write(workdir / "one.txt", "same\n")
    write(workdir / "two.txt", "same\n")
    run(capsys, "add", ".")

    index = read_index(Repository(workdir))
    assert index["one.txt"]["oid"] == index["two.txt"]["oid"]


# ----------------------------------------------------------------------
# commit
# ----------------------------------------------------------------------
def test_commit_creates_object_and_moves_branch(workdir, capsys):
    run(capsys, "init")
    write(workdir / "a.txt", "v1\n")
    run(capsys, "add", "a.txt")

    code, out, _ = run(capsys, "commit", "-m", "first commit")
    assert code == 0
    assert "[main" in out

    repo = Repository(workdir)
    commit_id = repo.head_commit()
    assert commit_id and len(commit_id) == 40

    commit = objects.read_commit(repo, commit_id)
    assert commit["message"] == "first commit"
    assert commit["parents"] == []
    assert commit["author"] == "Test User <test@example.com>"
    assert isinstance(commit["timestamp"], int)

    files = objects.flatten_tree(repo, commit["tree"])
    assert list(files) == ["a.txt"]


def test_second_commit_links_to_parent(workdir, capsys):
    run(capsys, "init")
    write(workdir / "a.txt", "v1\n")
    run(capsys, "add", "a.txt")
    run(capsys, "commit", "-m", "one")
    first = head_id(workdir)

    write(workdir / "a.txt", "v2\n")
    run(capsys, "add", "a.txt")
    run(capsys, "commit", "-m", "two")
    second = head_id(workdir)

    repo = Repository(workdir)
    assert objects.read_commit(repo, second)["parents"] == [first]
    assert first != second


def test_commit_without_changes_is_rejected(workdir, capsys):
    run(capsys, "init")
    write(workdir / "a.txt", "v1\n")
    run(capsys, "add", "a.txt")
    run(capsys, "commit", "-m", "one")

    code, _, err = run(capsys, "commit", "-m", "again")
    assert code == 1
    assert "nothing to commit" in err

    code, _, _ = run(capsys, "commit", "-m", "again", "--allow-empty")
    assert code == 0


def test_commit_on_empty_repo_is_rejected(workdir, capsys):
    run(capsys, "init")
    code, _, err = run(capsys, "commit", "-m", "empty")
    assert code == 1
    assert "nothing to commit" in err


def test_commit_objects_are_immutable(workdir, capsys):
    run(capsys, "init")
    write(workdir / "a.txt", "v1\n")
    run(capsys, "add", "a.txt")
    run(capsys, "commit", "-m", "one")

    repo = Repository(workdir)
    commit_id = repo.head_commit()
    stored = objects.object_path(repo, commit_id).read_bytes()

    write(workdir / "a.txt", "v2\n")
    run(capsys, "add", "a.txt")
    run(capsys, "commit", "-m", "two")

    assert objects.object_path(repo, commit_id).read_bytes() == stored


def test_nested_directories_round_trip(workdir, capsys):
    run(capsys, "init")
    write(workdir / "src" / "deep" / "mod.py", "VALUE = 42\n")
    run(capsys, "add", ".")
    run(capsys, "commit", "-m", "nested")

    repo = Repository(workdir)
    commit = objects.read_commit(repo, repo.head_commit())
    files = objects.flatten_tree(repo, commit["tree"])
    assert list(files) == ["src/deep/mod.py"]


# ----------------------------------------------------------------------
# log
# ----------------------------------------------------------------------
def test_log_is_reverse_chronological(workdir, capsys):
    run(capsys, "init")
    for number in (1, 2, 3):
        write(workdir / "a.txt", f"v{number}\n")
        run(capsys, "add", "a.txt")
        run(capsys, "commit", "-m", f"commit {number}")

    code, out, _ = run(capsys, "log")
    assert code == 0
    # Message lines are indented, so this cannot collide with a commit id.
    messages = [line.strip() for line in out.splitlines() if line.startswith("    ")]
    assert messages == ["commit 3", "commit 2", "commit 1"]


def test_log_oneline_and_limit(workdir, capsys):
    run(capsys, "init")
    for number in (1, 2, 3):
        write(workdir / "a.txt", f"v{number}\n")
        run(capsys, "add", "a.txt")
        run(capsys, "commit", "-m", f"commit {number}")

    code, out, _ = run(capsys, "log", "--oneline", "-n", "2")
    lines = [line for line in out.splitlines() if line.strip()]
    assert code == 0
    assert len(lines) == 2
    assert lines[0].endswith("commit 3")


def test_log_on_empty_repo(workdir, capsys):
    run(capsys, "init")
    code, out, _ = run(capsys, "log")
    assert code == 0
    assert "No commits yet" in out


# ----------------------------------------------------------------------
# checkout
# ----------------------------------------------------------------------
def test_checkout_restores_previous_content(workdir, capsys):
    run(capsys, "init")
    write(workdir / "a.txt", "version one\n")
    run(capsys, "add", "a.txt")
    run(capsys, "commit", "-m", "one")
    first = head_id(workdir)

    write(workdir / "a.txt", "version two\n")
    run(capsys, "add", "a.txt")
    run(capsys, "commit", "-m", "two")

    assert (workdir / "a.txt").read_text() == "version two\n"

    code, out, _ = run(capsys, "checkout", first)
    assert code == 0
    assert "detached HEAD" in out
    assert (workdir / "a.txt").read_text() == "version one\n"


def test_checkout_accepts_short_id(workdir, capsys):
    run(capsys, "init")
    write(workdir / "a.txt", "one\n")
    run(capsys, "add", "a.txt")
    run(capsys, "commit", "-m", "one")
    first = head_id(workdir)

    write(workdir / "a.txt", "two\n")
    run(capsys, "add", "a.txt")
    run(capsys, "commit", "-m", "two")

    code, _, _ = run(capsys, "checkout", first[:7])
    assert code == 0
    assert (workdir / "a.txt").read_text() == "one\n"


def test_checkout_removes_files_added_later(workdir, capsys):
    run(capsys, "init")
    write(workdir / "a.txt", "a\n")
    run(capsys, "add", ".")
    run(capsys, "commit", "-m", "only a")
    first = head_id(workdir)

    write(workdir / "b.txt", "b\n")
    run(capsys, "add", ".")
    run(capsys, "commit", "-m", "add b")
    assert (workdir / "b.txt").exists()

    run(capsys, "checkout", first)
    assert (workdir / "a.txt").exists()
    assert not (workdir / "b.txt").exists()


def test_checkout_restores_nested_directories(workdir, capsys):
    run(capsys, "init")
    write(workdir / "src" / "deep" / "mod.py", "VALUE = 1\n")
    run(capsys, "add", ".")
    run(capsys, "commit", "-m", "nested")
    first = head_id(workdir)

    # Delete the file and stage the deletion by naming the path explicitly.
    (workdir / "src" / "deep" / "mod.py").unlink()
    (workdir / "src" / "deep").rmdir()
    code, out, _ = run(capsys, "add", "src/deep/mod.py")
    assert code == 0
    assert "deletion" in out
    run(capsys, "commit", "-m", "remove nested")
    assert not (workdir / "src").exists() or not any((workdir / "src").rglob("*"))

    # Going back re-creates both the directories and the file.
    code, _, err = run(capsys, "checkout", first)
    assert code == 0, err
    assert (workdir / "src" / "deep" / "mod.py").read_text() == "VALUE = 1\n"


def test_checkout_refuses_to_discard_uncommitted_work(workdir, capsys):
    run(capsys, "init")
    write(workdir / "a.txt", "one\n")
    run(capsys, "add", "a.txt")
    run(capsys, "commit", "-m", "one")
    first = head_id(workdir)

    write(workdir / "a.txt", "uncommitted edit\n")
    code, _, err = run(capsys, "checkout", first)
    assert code == 1
    assert "uncommitted changes" in err
    assert (workdir / "a.txt").read_text() == "uncommitted edit\n"

    code, _, _ = run(capsys, "checkout", first, "--force")
    assert code == 0
    assert (workdir / "a.txt").read_text() == "one\n"


def test_checkout_leaves_working_tree_clean(workdir, capsys):
    run(capsys, "init")
    write(workdir / "a.txt", "one\n")
    run(capsys, "add", "a.txt")
    run(capsys, "commit", "-m", "one")
    first = head_id(workdir)

    write(workdir / "a.txt", "two\n")
    run(capsys, "add", "a.txt")
    run(capsys, "commit", "-m", "two")

    run(capsys, "checkout", first)
    _, out, _ = run(capsys, "status")
    assert "working tree clean" in out


def test_checkout_branch_reattaches_head(workdir, capsys):
    run(capsys, "init")
    write(workdir / "a.txt", "one\n")
    run(capsys, "add", "a.txt")
    run(capsys, "commit", "-m", "one")
    first = head_id(workdir)

    write(workdir / "a.txt", "two\n")
    run(capsys, "add", "a.txt")
    run(capsys, "commit", "-m", "two")

    run(capsys, "checkout", first)
    assert Repository(workdir).head_branch() is None

    code, out, _ = run(capsys, "checkout", "main")
    assert code == 0
    assert "Switched to branch 'main'" in out
    assert Repository(workdir).head_branch() == "main"
    assert (workdir / "a.txt").read_text() == "two\n"


def test_checkout_unknown_revision_errors(workdir, capsys):
    run(capsys, "init")
    write(workdir / "a.txt", "one\n")
    run(capsys, "add", "a.txt")
    run(capsys, "commit", "-m", "one")

    code, _, err = run(capsys, "checkout", "deadbeef")
    assert code == 1
    assert "unknown revision" in err


# ----------------------------------------------------------------------
# status and full round trip
# ----------------------------------------------------------------------
def test_status_reports_each_category(workdir, capsys):
    run(capsys, "init")
    write(workdir / "tracked.txt", "one\n")
    run(capsys, "add", "tracked.txt")
    run(capsys, "commit", "-m", "one")

    write(workdir / "tracked.txt", "changed\n")
    write(workdir / "staged.txt", "new\n")
    run(capsys, "add", "staged.txt")
    write(workdir / "loose.txt", "untracked\n")

    _, out, _ = run(capsys, "status")
    assert "On branch main" in out
    assert "staged.txt" in out
    assert "tracked.txt" in out
    assert "loose.txt" in out


def test_full_workflow_round_trip(workdir, capsys):
    run(capsys, "init")

    write(workdir / "README.md", "# project\n")
    write(workdir / "src" / "main.py", "print(1)\n")
    run(capsys, "add", ".")
    run(capsys, "commit", "-m", "initial import")
    snapshot = head_id(workdir)

    write(workdir / "src" / "main.py", "print(2)\n")
    write(workdir / "src" / "extra.py", "EXTRA = True\n")
    run(capsys, "add", ".")
    run(capsys, "commit", "-m", "second pass")

    _, out, _ = run(capsys, "log", "--oneline")
    assert len(out.strip().splitlines()) == 2

    run(capsys, "checkout", snapshot)
    assert (workdir / "src" / "main.py").read_text() == "print(1)\n"
    assert not (workdir / "src" / "extra.py").exists()

    run(capsys, "checkout", "main")
    assert (workdir / "src" / "main.py").read_text() == "print(2)\n"
    assert (workdir / "src" / "extra.py").exists()


# ----------------------------------------------------------------------
# Object store details
# ----------------------------------------------------------------------
def test_hash_is_content_addressed(workdir, capsys):
    run(capsys, "init")
    repo = Repository(workdir)
    first = objects.hash_object(repo, "blob", b"abc", write=False)
    second = objects.hash_object(repo, "blob", b"abc", write=False)
    third = objects.hash_object(repo, "blob", b"abd", write=False)
    assert first == second != third
    assert len(first) == 40


def test_short_prefix_must_be_unambiguous(workdir, capsys):
    run(capsys, "init")
    repo = Repository(workdir)
    with pytest.raises(MygitError):
        objects.resolve_oid(repo, "ab")


def test_cat_file_shows_object_type(workdir, capsys):
    run(capsys, "init")
    write(workdir / "a.txt", "one\n")
    run(capsys, "add", "a.txt")
    run(capsys, "commit", "-m", "one")

    code, out, _ = run(capsys, "cat-file", "-t", "HEAD")
    assert code == 0
    assert out.strip() == "commit"


@pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits only")
def test_executable_bit_survives_checkout(workdir, capsys):
    run(capsys, "init")
    script = write(workdir / "run.sh", "#!/bin/sh\necho hi\n")
    script.chmod(0o755)
    run(capsys, "add", "run.sh")
    run(capsys, "commit", "-m", "script")
    first = head_id(workdir)

    script.chmod(0o644)
    script.write_text("#!/bin/sh\necho bye\n", encoding="utf-8")
    run(capsys, "checkout", first, "--force")
    assert os.access(script, os.X_OK)

"""Command-line front end: parse arguments, dispatch, report errors.

This is the only module that touches `sys.argv` or exit codes, which keeps
the command functions easy to call directly from tests.
"""

from __future__ import annotations

import argparse
import sys

from . import __version__, commands
from .repository import MygitError

EPILOG = """\
usage examples:
  mygit init                        create a repository in the current directory
  mygit init myproject              create a repository in ./myproject
  mygit add notes.txt src/          stage a file and a whole directory
  mygit add .                       stage everything that is not ignored
  mygit status                      see what is staged, changed, or untracked
  mygit commit -m "first commit"    snapshot the staged files
  mygit log                         full history, newest first
  mygit log --oneline -n 5          the last five commits, one line each
  mygit show HEAD                   details and file list for one commit
  mygit checkout 3f9a1c2            restore the working tree to that commit
  mygit checkout main               go back to the tip of branch main
  mygit cat-file HEAD               print the raw stored commit object

Object ids may be abbreviated to any unique prefix of at least 4 characters.
Add a .mygitignore file (one glob pattern per line) to skip paths.
"""


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mygit",
        description="A minimal but practical version control system.",
        epilog=EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--version", action="version", version=f"mygit {__version__}")
    subparsers = parser.add_subparsers(dest="command", metavar="<command>")

    p_init = subparsers.add_parser("init", help="create an empty repository")
    p_init.add_argument("path", nargs="?", default=".", help="where to create it (default: .)")
    p_init.set_defaults(func=commands.cmd_init)

    p_add = subparsers.add_parser("add", help="stage files or directories")
    p_add.add_argument("paths", nargs="+", help="files, directories, or '.'")
    p_add.set_defaults(func=commands.cmd_add)

    p_status = subparsers.add_parser("status", help="show staged and unstaged changes")
    p_status.set_defaults(func=commands.cmd_status)

    p_commit = subparsers.add_parser("commit", help="record the staged snapshot")
    p_commit.add_argument("-m", "--message", required=True, help="commit message")
    p_commit.add_argument(
        "--allow-empty", action="store_true", help="commit even if nothing changed"
    )
    p_commit.set_defaults(func=commands.cmd_commit)

    p_log = subparsers.add_parser("log", help="show commit history, newest first")
    p_log.add_argument("revision", nargs="?", help="start from this commit or branch")
    p_log.add_argument("-n", "--max-count", type=int, help="limit the number of commits")
    p_log.add_argument("--oneline", action="store_true", help="compact one-line format")
    p_log.set_defaults(func=commands.cmd_log)

    p_show = subparsers.add_parser("show", help="show one commit and its files")
    p_show.add_argument("revision", nargs="?", default="HEAD", help="commit id, branch, or HEAD")
    p_show.set_defaults(func=commands.cmd_show)

    p_cat = subparsers.add_parser("cat-file", help="print a raw stored object")
    p_cat.add_argument("object", help="object id, branch, or HEAD")
    p_cat.add_argument("-t", "--type-only", action="store_true", help="print the type only")
    p_cat.set_defaults(func=commands.cmd_cat_file)

    p_checkout = subparsers.add_parser("checkout", help="restore files from a commit")
    p_checkout.add_argument("revision", help="commit id, branch, or HEAD")
    p_checkout.add_argument(
        "-f", "--force", action="store_true", help="discard uncommitted changes"
    )
    p_checkout.set_defaults(func=commands.cmd_checkout)

    p_branch = subparsers.add_parser("branch", help="list branches or create one")
    p_branch.add_argument("name", nargs="?", help="new branch name")
    p_branch.set_defaults(func=commands.cmd_branch)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if not getattr(args, "func", None):
        parser.print_help()
        return 1

    try:
        return args.func(args)
    except MygitError as error:
        print(f"mygit: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("mygit: interrupted", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())

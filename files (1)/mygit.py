#!/usr/bin/env python3
"""Standalone entry point: run `python mygit.py <command>` without installing."""

from mygit.cli import main

if __name__ == "__main__":
    raise SystemExit(main())

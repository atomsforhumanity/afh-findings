"""Helpers every command group uses: settings, issue lists and confirmation prompts."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from afh_publishing import config
from afh_publishing.issues import Issue

SubParsers = argparse._SubParsersAction  # what add_subparsers() returns


def load_config(args: argparse.Namespace) -> config.Config:
    """Settings, with the command line's --config, --store and --publisher applied."""
    cfg = config.load(Path(args.config)) if args.config else config.load()
    if args.store:
        cfg.store = args.store
    if getattr(args, "publisher", None):
        cfg.publisher = args.publisher
    return cfg


def print_issues(issues: list[Issue]) -> None:
    """Errors first, then warnings, each on its own line."""
    for issue in sorted(issues, key=lambda i: (i.level != "error", i.code)):
        print(f"  {issue}")


def confirm(question: str, yes: bool) -> bool:
    """Ask before an irreversible step. --yes answers for the user; without a terminal to
    ask on, the answer is no."""
    print(question)
    if yes:
        return True
    if not sys.stdin.isatty():
        print("Not a terminal: pass --yes to go ahead without a prompt.", file=sys.stderr)
        return False
    return input("[y/N] ").strip().lower() in ("y", "yes")


def require_publisher(cfg: config.Config) -> bool:
    """Published records name who published them; say how to set it if it isn't set."""
    if cfg.publisher:
        return True
    print(
        'Set publisher = "Your Name" in ~/.config/afh-publishing/config.toml (or --publisher).',
        file=sys.stderr,
    )
    return False

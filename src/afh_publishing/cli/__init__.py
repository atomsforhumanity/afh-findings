"""afh-publish: publish Atoms for Humanity research.

  afh-publish finding <command>   findings at findings.afh.org (new, check, preview, publish, ...)
  afh-publish si <command>        supporting information at publications.afh.org

`afh-findings` (the old name) still works, with the findings commands at the top level."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from afh_publishing import __version__
from afh_publishing.cli import findings, si


def parser() -> argparse.ArgumentParser:
    name = Path(sys.argv[0]).name
    p = argparse.ArgumentParser(
        prog=name if name in ("afh-publish", "afh-findings") else "afh-publish",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("--version", action="version", version=f"afh-publishing {__version__}")
    p.add_argument("--config", help="settings file (default ~/.config/afh-publishing/config.toml)")
    p.add_argument("--store", help="'r2' (default) or 'file:/path' to publish into a local folder")
    sub = p.add_subparsers(dest="command", metavar="{finding,si}", required=True)
    group = sub.add_parser("finding", aliases=["findings"], help="findings at findings.afh.org")
    findings.register(group.add_subparsers(dest="finding_command", required=True))
    si.register(sub)
    findings.register(sub, hidden=True)  # the old spelling: `afh-findings publish ...`
    return p


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        return int(args.func(args))
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

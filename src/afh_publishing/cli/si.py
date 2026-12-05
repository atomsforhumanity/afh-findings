"""`afh-publish si ...`: supporting information at publications.afh.org."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from afh_publishing import si
from afh_publishing.cli.common import confirm, load_config, print_issues
from afh_publishing.errors import PublishingError
from afh_publishing.files import format_bytes


def cmd_si_push(args: argparse.Namespace) -> int:
    cfg = load_config(args)
    target = si.site(cfg, args.staging)
    store = si.open_site(cfg, target)
    try:
        p = si.plan(
            Path(args.dir),
            args.slug,
            args.version,
            cfg,
            store,
            target,
            replace=args.replace,
            allow=args.allow,
            feature=args.feature,
            also_for=args.also_for,
        )
    except PublishingError as exc:
        print_issues(exc.issues)
        print(f"Not pushed: {exc}", file=sys.stderr)
        return 1
    print_issues(p.warnings + si.warn_unused(p))
    for rel in p.skipped:
        print(f"  skipped (hidden or system file): {rel}")
    print(f"{p.slug} v{p.version}:\n{p.describe()}")
    if args.dry_run:
        shown = p.files if len(p.files) <= 200 or args.verbose else p.files[:50]
        for f in shown:
            print(f"  {f.size:>12,}  {f.content_type:<40} {f.path}")
        if len(shown) < len(p.files):
            print(f"  ... and {len(p.files) - len(shown):,} more (-v lists them all)")
        print("Dry run: nothing uploaded.")
        return 0
    if target.live and not confirm(
        "A released version can't be changed or taken back. Release it?", args.yes
    ):
        print("Nothing uploaded.")
        return 1
    try:
        si.push(
            p,
            store,
            publisher=cfg.publisher,
            progress=print if args.verbose or len(p.files) > 1000 else lambda _m: None,
            workers=args.workers,
        )
    except PublishingError as exc:
        print(f"Not released: {exc}", file=sys.stderr)
        return 1
    where = p.url if cfg.store == "r2" else f"{store.describe()} (not on the site)"
    print(f"Released {p.slug} v{p.version}: {where}")
    if not target.live:
        print("  Staging: files may be replaced, and are deleted after 30 days.")
    return 0


def cmd_si_list(args: argparse.Namespace) -> int:
    cfg = load_config(args)
    target = si.site(cfg, args.staging)
    rels = si.releases(si.open_site(cfg, target), args.slug)
    if args.json:
        print(json.dumps(rels, indent=1, ensure_ascii=False))
        return 0
    for r in rels:
        files = r.get("files") or []
        count = int(r.get("file_count") or len(files))
        size = int(r.get("total_bytes") or sum(int(f["size"]) for f in files))
        also = [c["slug"] for c in r.get("covers") or []]
        print(
            f"{target.url}/{r['slug']}/v{r['version']}/  {str(r['released'])[:10]}  "
            f"{count:,} files, {format_bytes(size)}  ({r.get('publisher') or 'unknown'})"
            + (f"\n    also the SI of: {', '.join(also)}" if also else "")
        )
    if not rels:
        print(
            f"Nothing released on the {target.name} site"
            + (f" for {args.slug}" if args.slug else "")
        )
    return 0


def cmd_si_verify(args: argparse.Namespace) -> int:
    cfg = load_config(args)
    store = si.open_site(cfg, si.site(cfg, args.staging))
    problems = si.verify(store, args.slug, args.version, full=args.full)
    for p in problems:
        print(f"  {p}")
    if problems:
        print(f"{len(problems)} problem(s)")
        return 1
    got = store.get(f"{args.slug}/v{args.version}/{si.RELEASE}")
    count = int(json.loads(got[0]).get("file_count") or 0) if got else 0
    if args.full or count <= si.INLINE_FILES_MAX:
        print("OK: every file matches its checksum")
    else:
        print(
            f"OK: all {count:,} files are there with their recorded sizes "
            "(--full also checks every checksum)"
        )
    return 0


def cmd_si_promote(args: argparse.Namespace) -> int:
    cfg = load_config(args)
    live = si.site(cfg, False)
    print(
        f"Copy {args.slug} v{args.version} from staging to {live.url}/{args.slug}/v{args.version}/ "
        "exactly as it is there. A released version can't be changed or taken back."
    )
    if not confirm("Release it?", args.yes):
        print("Nothing copied.")
        return 1
    try:
        doc = si.promote(
            cfg,
            args.slug,
            args.version,
            publisher=cfg.publisher,
            progress=print,
            workers=args.workers,
        )
    except PublishingError as exc:
        print(f"Not released: {exc}", file=sys.stderr)
        return 1
    where = (
        f"{live.url}/{args.slug}/v{args.version}/"
        if cfg.store == "r2"
        else "a local folder (not on the site)"
    )
    print(f"Released {args.slug} v{args.version} ({doc['file_count']:,} files): {where}")
    return 0


def register(sub: argparse._SubParsersAction) -> None:  # type: ignore[type-arg]
    """Add the `si` command group to `sub`."""
    s = sub.add_parser(
        "si", help="supporting information for publications on The Stacks (publications.afh.org)"
    )
    si_sub = s.add_subparsers(dest="si_command", required=True)
    t = si_sub.add_parser(
        "push",
        help="release a folder of static files as <slug>/v<N>/ (live: once and for good)",
        description="Release a folder as https://publications.afh.org/<slug>/v<N>/. The slug is "
        "the publication's slug on The Stacks and N the Stacks version it goes with. A live "
        "version can't be changed; try it on staging first with --staging.",
    )
    t.add_argument("dir")
    t.add_argument("--slug", required=True, help="the publication's slug on The Stacks")
    t.add_argument(
        "--version", type=int, required=True, help="the Stacks version these files go with"
    )
    t.add_argument(
        "--staging",
        action="store_true",
        help="push to publications-staging.afh.org (replaceable, deleted after 30 days)",
    )
    t.add_argument("--replace", action="store_true", help="staging only: overwrite the version")
    t.add_argument("--dry-run", action="store_true", help="check and list files; upload nothing")
    t.add_argument("--yes", action="store_true", help="release to the live site without a prompt")
    t.add_argument(
        "--allow",
        action="append",
        default=[],
        metavar="TEXT",
        help="a string the privacy scan flagged that is fine to publish (repeatable)",
    )
    t.add_argument(
        "--feature",
        metavar="PAGE",
        help="an HTML page (e.g. figure-tour.html) to show live on the publication's page",
    )
    t.add_argument(
        "--also-for",
        action="append",
        default=[],
        metavar="SLUG[=PAGE]",
        help="another publication this SI serves, and a page it cites (e.g. "
        "result-claisen-chair-boat=s/claisen.html); repeatable",
    )
    t.add_argument("--workers", type=int, default=si.WORKERS, help="parallel uploads")
    t.add_argument("--publisher", help="your name (default: publisher in the config)")
    t.add_argument("-v", "--verbose", action="store_true", help="print each file as it uploads")
    t.set_defaults(func=cmd_si_push)

    t = si_sub.add_parser(
        "promote",
        help="release a checked staging version to the live site (server-side copy)",
    )
    t.add_argument("slug")
    t.add_argument("version", type=int)
    t.add_argument("--yes", action="store_true", help="don't ask for confirmation")
    t.add_argument("--workers", type=int, default=si.WORKERS, help="parallel copies")
    t.add_argument("--publisher", help="your name (default: publisher in the config)")
    t.set_defaults(func=cmd_si_promote)

    t = si_sub.add_parser("list", help="list released versions")
    t.add_argument("slug", nargs="?")
    t.add_argument("--staging", action="store_true")
    t.add_argument("--json", action="store_true")
    t.set_defaults(func=cmd_si_list)

    t = si_sub.add_parser("verify", help="check a released version against its file list")
    t.add_argument("slug")
    t.add_argument("version", type=int)
    t.add_argument("--staging", action="store_true")
    t.add_argument(
        "--full", action="store_true", help="hash every file, however many and however big"
    )
    t.set_defaults(func=cmd_si_verify)

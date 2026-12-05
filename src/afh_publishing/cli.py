"""afh-publish: publish Atoms for Humanity research.

  afh-publish finding <command>   findings at findings.afh.org (new, check, preview, publish, ...)
  afh-publish si <command>        supporting information at publications.afh.org

The `finding` word is optional, and `afh-findings` (the old name) still works."""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
from importlib import resources
from pathlib import Path

from afh_publishing import __version__, config, si
from afh_publishing.files import format_bytes
from afh_publishing.findings import bundle, checks, preview, publish, registry
from afh_publishing.issues import Issue
from afh_publishing.store import open_store


def _print_issues(issues: list[Issue]) -> None:
    for issue in sorted(issues, key=lambda i: (i.level != "error", i.code)):
        print(f"  {issue}")


def _cfg(args: argparse.Namespace) -> config.Config:
    cfg = config.load(Path(args.config)) if args.config else config.load()
    if args.store:
        cfg.store = args.store
    if getattr(args, "publisher", None):
        cfg.publisher = args.publisher
    return cfg


def cmd_new(args: argparse.Namespace) -> int:
    target = Path(args.dir)
    if target.exists() and any(target.iterdir()):
        print(f"{target} exists and is not empty", file=sys.stderr)
        return 1
    template = resources.files("afh_publishing.findings").joinpath("templates/basic")
    target.mkdir(parents=True, exist_ok=True)
    for item in template.iterdir():
        if item.is_file():
            text = item.read_text(encoding="utf-8")
            if args.project:
                text = text.replace("project: my-project", f"project: {args.project}")
            (target / item.name).write_text(text, encoding="utf-8")
    (target / "data").mkdir(exist_ok=True)
    print(f"Started a finding in {target}. Edit finding.yaml and index.html, then:")
    print(f"  afh-publish finding check {target}\n  afh-publish finding preview {target}")
    return 0


def cmd_check(args: argparse.Namespace) -> int:
    cfg = _cfg(args)
    checked = checks.check_bundle(
        Path(args.dir),
        cfg,
        extra_profiles=args.profile,
        profile_files=[Path(p) for p in args.profile_file],
        network=not args.offline,
    )
    _print_issues(checked.issues)
    counts = checks.summarize(checked.issues)
    profiles = ", ".join(checked.profiles) or "core only"
    if checked.ok:
        print(f"OK ({profiles}): {counts['warnings']} warning(s), {len(checked.files)} files")
        if checked.source and checked.source.core.get("check") and args.run_check:
            # Exactly as at publish: from a fresh copy of the files that would be published
            # (no finding.yaml, generated files added).
            with tempfile.TemporaryDirectory(prefix="afh-findings-check-") as tmp:
                built = bundle.build(
                    checked.source,
                    checked.files,
                    Path(tmp) / "version",
                    finding_id="F0000",
                    version=1,
                    published=registry.now(),
                    publisher=cfg.publisher,
                    change=None,
                    profiles={},
                    private_code=checked.private_code,
                    affiliation=cfg.affiliation,
                    site_url=cfg.site_url,
                    tool_version=f"afh-publishing {__version__}",
                )
                ok, out = checks.run_check_command(built.root, checked.source.core["check"])
            print(out)
            return 0 if ok else 1
        return 0
    print(f"Not ready ({profiles}): {counts['errors']} error(s), {counts['warnings']} warning(s)")
    return 1


def cmd_preview(args: argparse.Namespace) -> int:
    preview.serve(
        Path(args.dir), _cfg(args), port=args.port, finding_id=args.id, version=args.version
    )
    return 0


def _confirm(yes: bool):
    def ask(text: str) -> bool:
        print("About to publish:\n" + text)
        if yes:
            return True
        if not sys.stdin.isatty():
            print("Not a terminal: pass --yes to publish without a prompt.", file=sys.stderr)
            return False
        return input("Publish? [y/N] ").strip().lower() in ("y", "yes")

    return ask


def cmd_publish(args: argparse.Namespace) -> int:
    cfg = _cfg(args)
    if not cfg.publisher:
        print(
            'Set publisher = "Your Name" in ~/.config/afh-publishing/config.toml (or --publisher).',
            file=sys.stderr,
        )
        return 1
    change = {"type": args.change, "summary": args.summary} if args.change else None
    if bool(args.change) != bool(args.summary):
        print("--change and --summary go together", file=sys.stderr)
        return 2
    store = open_store(cfg)
    try:
        result = publish.publish(
            Path(args.dir),
            cfg,
            store,
            revise=args.revise,
            change=change,
            published_at=args.published_at,
            confirm=_confirm(args.yes),
            extra_profiles=args.profile,
            profile_files=[Path(p) for p in args.profile_file],
            network=not args.offline,
            skip_profiles=args.skip_profiles,
        )
    except publish.PublishError as exc:
        _print_issues(exc.issues)
        print(f"Not published: {exc}", file=sys.stderr)
        return 1
    _print_issues(result.warnings)
    how = "resumed and finished" if result.resumed else "published"
    if cfg.store == "r2" and cfg.bucket == "afh-findings":
        print(f"{result.finding_id} v{result.version} {how}: {result.url}")
    else:  # a rehearsal: say where it went, not the public address it would have had
        print(
            f"{result.finding_id} v{result.version} {how} to {store.describe()} (not on the public site)"
        )
    print(f"  {result.uploaded} files uploaded, {result.skipped} already there")
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    cfg = _cfg(args)
    store = open_store(cfg)
    if args.action in ("retract", "withdraw") and not args.yes:
        if not sys.stdin.isatty() or input(
            f"{args.action} {args.id}? [y/N] "
        ).strip().lower() not in ("y", "yes"):
            print("Nothing changed.")
            return 1
    try:
        publish.set_status(
            store,
            args.id,
            args.action,
            reason=args.reason,
            superseded_by=args.by,
            doi=args.doi,
            stacks_url=args.stacks_url,
            by=cfg.publisher,
            at=args.at,
        )
    except publish.PublishError as exc:
        print(f"Nothing changed: {exc}", file=sys.stderr)
        return 1
    print(f"{args.id}: {args.action} recorded")
    if args.action == "withdraw":
        print(
            "  The site now answers 410 for it. Its files stay in the bucket until an admin deletes them."
        )
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    index, _ = registry.load(open_store(_cfg(args)))
    if args.json:
        print(json.dumps(index, indent=1))
        return 0
    width = shutil.get_terminal_size((100, 20)).columns
    for fid, f in sorted(index["findings"].items()):
        flags = "" if f["state"] == "active" else f" [{f['state']}]"
        flags += f" [superseded by {f['superseded_by']}]" if f.get("superseded_by") else ""
        line = f"{fid} v{f['latest']} {f['status'][:4]} {f['project']:<10} {f['title']}{flags}"
        print(line[: width - 1])
    return 0


def cmd_show(args: argparse.Namespace) -> int:
    index, _ = registry.load(open_store(_cfg(args)))
    f = index["findings"].get(args.id)
    if f is None:
        print(f"{args.id} is not published", file=sys.stderr)
        return 1
    print(json.dumps(f, indent=1, ensure_ascii=False))
    return 0


def cmd_reindex(args: argparse.Namespace) -> int:
    store = open_store(_cfg(args))
    index, incomplete = registry.rebuild(store)
    for key in incomplete:
        print(f"  skipped (files missing, an interrupted publish?): {key}")
    print(f"{len(index['findings'])} findings rebuilt from {store.describe()}")
    if args.dry_run:
        return 0
    registry.write(store, index)
    print("registry written")
    return 0


def cmd_pull(args: argparse.Namespace) -> int:
    fid, _, v = args.ref.partition("/v")
    try:
        cfg = _cfg(args)
        info = publish.pull(
            open_store(cfg), fid, int(v) if v else None, Path(args.dir), cfg.site_url
        )
    except publish.PublishError as exc:
        print(f"Not pulled: {exc}", file=sys.stderr)
        return 1
    print(
        f"{info['finding_id']} v{info['version']} is in {info['dest']} with a finding.yaml to edit."
    )
    print(
        f'  Then: afh-publish finding publish {args.dir} --revise {info["finding_id"]} --change <type> --summary "..."'
    )
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    store = open_store(_cfg(args))
    fid, _, v = args.ref.partition("/v")
    problems = publish.verify(store, fid, int(v) if v else None)
    for p in problems:
        print(f"  {p}")
    print("OK: every file matches its checksum" if not problems else f"{len(problems)} problem(s)")
    return 0 if not problems else 1


def cmd_si_push(args: argparse.Namespace) -> int:
    cfg = _cfg(args)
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
    except si.SIError as exc:
        _print_issues(exc.issues)
        print(f"Not pushed: {exc}", file=sys.stderr)
        return 1
    _print_issues(p.warnings + si.warn_unused(p))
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
    if target.live and not args.yes:
        print("A released version can't be changed or taken back.")
        if not sys.stdin.isatty():
            print("Not a terminal: pass --yes to release without a prompt.", file=sys.stderr)
            return 1
        if input("Release it? [y/N] ").strip().lower() not in ("y", "yes"):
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
    except si.SIError as exc:
        print(f"Not released: {exc}", file=sys.stderr)
        return 1
    where = p.url if cfg.store == "r2" else f"{store.describe()} (not on the site)"
    print(f"Released {p.slug} v{p.version}: {where}")
    if not target.live:
        print("  Staging: files may be replaced, and are deleted after 30 days.")
    return 0


def cmd_si_list(args: argparse.Namespace) -> int:
    cfg = _cfg(args)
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
    cfg = _cfg(args)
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
    cfg = _cfg(args)
    live = si.site(cfg, False)
    print(
        f"Copy {args.slug} v{args.version} from staging to {live.url}/{args.slug}/v{args.version}/ "
        "exactly as it is there. A released version can't be changed or taken back."
    )
    if not args.yes:
        if not sys.stdin.isatty():
            print("Not a terminal: pass --yes to release without a prompt.", file=sys.stderr)
            return 1
        if input("Release it? [y/N] ").strip().lower() not in ("y", "yes"):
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
    except si.SIError as exc:
        print(f"Not released: {exc}", file=sys.stderr)
        return 1
    where = (
        f"{live.url}/{args.slug}/v{args.version}/"
        if cfg.store == "r2"
        else "a local folder (not on the site)"
    )
    print(f"Released {args.slug} v{args.version} ({doc['file_count']:,} files): {where}")
    return 0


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
    sub = p.add_subparsers(dest="command", required=True)

    s = sub.add_parser("new", help="start a finding from the template")
    s.add_argument("dir")
    s.add_argument("--project")
    s.set_defaults(func=cmd_new)

    def profile_args(s: argparse.ArgumentParser) -> None:
        s.add_argument("--profile", action="append", default=[], help="also apply this profile")
        s.add_argument(
            "--profile-file", action="append", default=[], help="try a profile from a .py file"
        )
        s.add_argument("--offline", action="store_true", help="skip checks that need the network")

    s = sub.add_parser("check", help="check a bundle against the standard and its profiles")
    s.add_argument("dir")
    s.add_argument(
        "--run-check", action="store_true", help="also run the finding's `check` command"
    )
    profile_args(s)
    s.set_defaults(func=cmd_check)

    s = sub.add_parser("preview", help="serve a bundle locally as the site will")
    s.add_argument("dir")
    s.add_argument("--port", type=int, default=8000)
    s.add_argument("--id", default="F0000", help="number to show (default F0000)")
    s.add_argument("--version", type=int, default=1)
    s.set_defaults(func=cmd_preview)

    s = sub.add_parser("publish", help="publish a new finding, or a new version with --revise")
    s.add_argument("dir")
    s.add_argument("--revise", metavar="FNNNN", help="publish as the next version of this finding")
    s.add_argument(
        "--change", choices=publish.CHANGE_TYPES, help="what kind of change (with --revise)"
    )
    s.add_argument("--summary", help="one line on what changed and why (with --revise)")
    s.add_argument("--yes", action="store_true", help="don't ask for confirmation")
    s.add_argument("--publisher", help="your name (default: publisher in the config)")
    s.add_argument("--published-at", help=argparse.SUPPRESS)  # migration: keep original dates
    s.add_argument(
        "--skip-profiles", action="store_true", help=argparse.SUPPRESS
    )  # admin, recorded
    profile_args(s)
    s.set_defaults(func=cmd_publish)

    s = sub.add_parser(
        "status", help="retract, withdraw, restore, supersede, or link a DOI / Stacks page"
    )
    s.add_argument("id")
    s.add_argument("action", choices=registry.EVENT_TYPES)
    s.add_argument("--reason", help="shown to readers (retract, withdraw)")
    s.add_argument("--by", help="the finding that supersedes this one")
    s.add_argument("--doi")
    s.add_argument("--stacks-url")
    s.add_argument("--yes", action="store_true")
    s.add_argument("--at", help=argparse.SUPPRESS)
    s.add_argument("--publisher", help="your name (default: publisher in the config)")
    s.set_defaults(func=cmd_status)

    s = sub.add_parser("list", help="list published findings")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_list)

    s = sub.add_parser("show", help="show one finding's registry entry")
    s.add_argument("id")
    s.set_defaults(func=cmd_show)

    s = sub.add_parser(
        "pull", help="download a published version, with a finding.yaml, to revise it"
    )
    s.add_argument("ref", metavar="FNNNN[/vN]")
    s.add_argument("dir")
    s.set_defaults(func=cmd_pull)

    s = sub.add_parser("verify", help="download a published version and check its checksums")
    s.add_argument("ref", metavar="FNNNN[/vN]")
    s.set_defaults(func=cmd_verify)

    s = sub.add_parser(
        "reindex", help="rebuild the registry from the published versions and events"
    )
    s.add_argument("--dry-run", action="store_true")
    s.set_defaults(func=cmd_reindex)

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
    return p


def _drop_finding_word(argv: list[str]) -> list[str]:
    """`afh-publish finding publish X` is `afh-findings publish X`: drop the group word that
    comes after the global options."""
    i = 0
    while i < len(argv):
        a = argv[i]
        if a in ("--config", "--store"):
            i += 2
        elif a.startswith("-"):
            i += 1
        else:
            return argv[:i] + argv[i + 1 :] if a in ("finding", "findings") else argv
    return argv


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(_drop_finding_word(list(sys.argv[1:] if argv is None else argv)))
    try:
        return int(args.func(args))
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())

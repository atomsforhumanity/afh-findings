"""`afh-publish finding ...`: findings at findings.afh.org."""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
from importlib import resources
from pathlib import Path

from afh_publishing import TOOL
from afh_publishing.cli.common import confirm, load_config, print_issues
from afh_publishing.clock import now
from afh_publishing.errors import PublishingError
from afh_publishing.findings import bundle, checks, preview, publish, registry
from afh_publishing.store import open_store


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
    cfg = load_config(args)
    checked = checks.check_bundle(
        Path(args.dir),
        cfg,
        extra_profiles=args.profile,
        profile_files=[Path(p) for p in args.profile_file],
        network=not args.offline,
    )
    print_issues(checked.issues)
    counts = checks.summarize(checked.issues)
    profiles = ", ".join(checked.profiles) or "core only"
    if checked.ok:
        print(f"OK ({profiles}): {counts['warnings']} warning(s), {len(checked.files)} files")
        if checked.source and checked.source.core.get("check") and args.run_check:
            # Exactly as at publish: from a fresh copy of the files that would be published
            # (no finding.yaml, generated files added).
            with tempfile.TemporaryDirectory(prefix="afh-publishing-check-") as tmp:
                built = bundle.build(
                    checked.source,
                    checked.files,
                    Path(tmp) / "version",
                    finding_id="F0000",
                    version=1,
                    published=now(),
                    publisher=cfg.publisher,
                    change=None,
                    profiles={},
                    private_code=checked.private_code,
                    affiliation=cfg.affiliation,
                    site_url=cfg.site_url,
                    tool_version=TOOL,
                )
                ok, out = checks.run_check_command(built.root, checked.source.core["check"])
            print(out)
            return 0 if ok else 1
        return 0
    print(f"Not ready ({profiles}): {counts['errors']} error(s), {counts['warnings']} warning(s)")
    return 1


def cmd_preview(args: argparse.Namespace) -> int:
    preview.serve(
        Path(args.dir), load_config(args), port=args.port, finding_id=args.id, version=args.version
    )
    return 0


def cmd_publish(args: argparse.Namespace) -> int:
    cfg = load_config(args)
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
            confirm=lambda summary: confirm(f"About to publish:\n{summary}\nPublish?", args.yes),
            extra_profiles=args.profile,
            profile_files=[Path(p) for p in args.profile_file],
            network=not args.offline,
            skip_profiles=args.skip_profiles,
        )
    except PublishingError as exc:
        print_issues(exc.issues)
        print(f"Not published: {exc}", file=sys.stderr)
        return 1
    print_issues(result.warnings)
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
    cfg = load_config(args)
    store = open_store(cfg)
    if args.action in ("retract", "withdraw") and not confirm(
        f"{args.action} {args.id}?", args.yes
    ):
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
    except PublishingError as exc:
        print(f"Nothing changed: {exc}", file=sys.stderr)
        return 1
    print(f"{args.id}: {args.action} recorded")
    if args.action == "withdraw":
        print(
            "  The site now answers 410 for it. Its files stay in the bucket until an admin deletes them."
        )
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    index, _ = registry.load(open_store(load_config(args)))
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
    index, _ = registry.load(open_store(load_config(args)))
    f = index["findings"].get(args.id)
    if f is None:
        print(f"{args.id} is not published", file=sys.stderr)
        return 1
    print(json.dumps(f, indent=1, ensure_ascii=False))
    return 0


def cmd_reindex(args: argparse.Namespace) -> int:
    store = open_store(load_config(args))
    rebuilt = registry.rebuild(store)
    for key in rebuilt.incomplete:
        print(f"  skipped (files missing, an interrupted publish?): {key}")
    print(f"{len(rebuilt.index['findings'])} findings rebuilt from {store.describe()}")
    if args.dry_run:
        return 0
    registry.write(store, rebuilt)
    print("registry written")
    return 0


def cmd_pull(args: argparse.Namespace) -> int:
    fid, _, v = args.ref.partition("/v")
    try:
        cfg = load_config(args)
        info = publish.pull(
            open_store(cfg), fid, int(v) if v else None, Path(args.dir), cfg.site_url
        )
    except PublishingError as exc:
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
    store = open_store(load_config(args))
    fid, _, v = args.ref.partition("/v")
    problems = publish.verify(store, fid, int(v) if v else None)
    for p in problems:
        print(f"  {p}")
    print("OK: every file matches its checksum" if not problems else f"{len(problems)} problem(s)")
    return 0 if not problems else 1


def register(sub: argparse._SubParsersAction, *, hidden: bool = False) -> None:  # type: ignore[type-arg]
    """Add the findings commands to `sub`. With hidden=True they are the old top-level
    spelling (`afh-findings publish ...`): they work but stay out of --help."""

    def cmd(name: str, **kwargs: object) -> argparse.ArgumentParser:
        if hidden:
            kwargs.pop("help", None)
        return sub.add_parser(name, **kwargs)  # type: ignore[arg-type]

    s = cmd("new", help="start a finding from the template")
    s.add_argument("dir")
    s.add_argument("--project")
    s.set_defaults(func=cmd_new)

    def profile_args(s: argparse.ArgumentParser) -> None:
        s.add_argument("--profile", action="append", default=[], help="also apply this profile")
        s.add_argument(
            "--profile-file", action="append", default=[], help="try a profile from a .py file"
        )
        s.add_argument("--offline", action="store_true", help="skip checks that need the network")

    s = cmd("check", help="check a bundle against the standard and its profiles")
    s.add_argument("dir")
    s.add_argument(
        "--run-check", action="store_true", help="also run the finding's `check` command"
    )
    profile_args(s)
    s.set_defaults(func=cmd_check)

    s = cmd("preview", help="serve a bundle locally as the site will")
    s.add_argument("dir")
    s.add_argument("--port", type=int, default=8000)
    s.add_argument("--id", default="F0000", help="number to show (default F0000)")
    s.add_argument("--version", type=int, default=1)
    s.set_defaults(func=cmd_preview)

    s = cmd("publish", help="publish a new finding, or a new version with --revise")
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

    s = cmd("status", help="retract, withdraw, restore, supersede, or link a DOI / Stacks page")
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

    s = cmd("list", help="list published findings")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_list)

    s = cmd("show", help="show one finding's registry entry")
    s.add_argument("id")
    s.set_defaults(func=cmd_show)

    s = cmd("pull", help="download a published version, with a finding.yaml, to revise it")
    s.add_argument("ref", metavar="FNNNN[/vN]")
    s.add_argument("dir")
    s.set_defaults(func=cmd_pull)

    s = cmd("verify", help="download a published version and check its checksums")
    s.add_argument("ref", metavar="FNNNN[/vN]")
    s.set_defaults(func=cmd_verify)

    s = cmd("reindex", help="rebuild the registry from the published versions and events")
    s.add_argument("--dry-run", action="store_true")
    s.set_defaults(func=cmd_reindex)

"""Supporting information (SI) for publications.afh.org: one folder of static files per
version of a publication on The Stacks, written once and never changed.

Bucket layout (live: afh-publications; staging: afh-publications-staging):

    <slug>/v<N>/<path>           the version's files; <slug> is the publication's slug on
                                 The Stacks, and N the Stacks version it goes with
    <slug>/v<N>/_release.json    written last, with If-None-Match: *. The site serves a version
                                 only once this exists, and only the files it lists, so an
                                 interrupted push is never visible and can be pushed again.

On the live site a released version can't be replaced. On staging, --replace deletes the
version and uploads it again, and the bucket deletes everything after 30 days.
"""

from __future__ import annotations

import hashlib
import json
import mimetypes
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from afh_findings import __version__, privacy
from afh_findings.config import Config
from afh_findings.issues import Issue, error, warning
from afh_findings.registry import now
from afh_findings.store import PreconditionFailed, Store, open_bucket

RELEASE = "_release.json"
SCHEMA = "afh-publications-release/1"
SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
SKIPPED_NAMES = {"__pycache__", "Thumbs.db", "desktop.ini"}

TEXT = "; charset=utf-8"
TYPES: dict[str, str] = {
    ".html": "text/html" + TEXT,
    ".htm": "text/html" + TEXT,
    ".css": "text/css" + TEXT,
    ".js": "text/javascript" + TEXT,
    ".mjs": "text/javascript" + TEXT,
    ".json": "application/json" + TEXT,
    ".geojson": "application/geo+json" + TEXT,
    ".ipynb": "application/x-ipynb+json" + TEXT,
    ".csv": "text/csv" + TEXT,
    ".tsv": "text/tab-separated-values" + TEXT,
    ".txt": "text/plain" + TEXT,
    ".md": "text/markdown" + TEXT,
    ".bib": "text/x-bibtex" + TEXT,
    ".ris": "application/x-research-info-systems" + TEXT,
    ".svg": "image/svg+xml" + TEXT,
    ".xml": "application/xml" + TEXT,
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".avif": "image/avif",
    ".pdf": "application/pdf",
    ".zip": "application/zip",
    ".gz": "application/gzip",
    ".xz": "application/x-xz",
    ".tar": "application/x-tar",
    ".woff2": "font/woff2",
    ".woff": "font/woff",
    ".mp4": "video/mp4",
    ".webm": "video/webm",
    ".wasm": "application/wasm",
    ".parquet": "application/vnd.apache.parquet",
    ".sqlite": "application/vnd.sqlite3",
}
# Chemistry and plain-text formats: shown in the browser as text rather than downloaded.
for _ext in (
    ".xyz",
    ".pdb",
    ".mol",
    ".mol2",
    ".sdf",
    ".cif",
    ".inp",
    ".out",
    ".log",
    ".py",
    ".toml",
    ".yaml",
    ".yml",
    ".smi",
    ".dat",
):
    TYPES[_ext] = "text/plain" + TEXT


def content_type(rel: str) -> str:
    ext = Path(rel).suffix.lower()
    if ext in TYPES:
        return TYPES[ext]
    guessed, _ = mimetypes.guess_type(rel)
    if guessed and guessed.startswith("text/"):
        return guessed + TEXT
    return guessed or "application/octet-stream"


class SIError(Exception):
    def __init__(self, message: str, issues: list[Issue] | None = None) -> None:
        super().__init__(message)
        self.issues = issues or []


@dataclass(frozen=True)
class Site:
    name: str  # "live" or "staging"
    bucket: str
    url: str

    @property
    def live(self) -> bool:
        return self.name == "live"


def site(cfg: Config, staging: bool) -> Site:
    if staging:
        return Site("staging", cfg.publications_staging_bucket, cfg.publications_staging_url)
    return Site("live", cfg.publications_bucket, cfg.publications_url)


def open_site(cfg: Config, s: Site) -> Store:
    return open_bucket(
        cfg,
        s.bucket,
        cfg.publications_access_key_id or cfg.access_key_id,
        cfg.publications_secret_access_key or cfg.secret_access_key,
    )


@dataclass
class FileEntry:
    path: str
    size: int
    sha256: str
    type: str
    title: str | None = None  # an HTML page's <title>, for the publication page's list

    def as_json(self) -> dict[str, object]:
        out: dict[str, object] = {
            "path": self.path,
            "size": self.size,
            "sha256": self.sha256,
            "type": self.type,
        }
        if self.title:
            out["title"] = self.title
        return out


TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.I | re.S)


def html_title(path: Path) -> str | None:
    """The page's <title>, read from its first 64 KB, with entities and spaces tidied."""
    import html

    with path.open("rb") as fh:
        head = fh.read(65536).decode("utf-8", errors="replace")
    m = TITLE_RE.search(head)
    if not m:
        return None
    title = " ".join(html.unescape(m.group(1)).split())
    return title[:200] or None


@dataclass
class Plan:
    folder: Path
    slug: str
    version: int
    site: Site
    files: list[FileEntry]
    skipped: list[str]
    warnings: list[Issue]
    feature: str | None = None  # an HTML page shown live on the publication's page
    replace_existing: bool = False  # staging --replace of a released version
    stale: list[str] = field(default_factory=list)  # keys under the prefix to delete first

    @property
    def prefix(self) -> str:
        return f"{self.slug}/v{self.version}/"

    @property
    def url(self) -> str:
        return f"{self.site.url}/{self.prefix}"

    @property
    def total_bytes(self) -> int:
        return sum(f.size for f in self.files)

    def describe(self) -> str:
        lines = [
            f"  {len(self.files)} files, {_fmt_bytes(self.total_bytes)}, to the {self.site.name} site",
            f"  as {self.url}",
        ]
        if any(f.path == "index.html" for f in self.files):
            lines.append("  index.html is the version's front page")
        if self.feature:
            lines.append(f"  {self.feature} is shown live on the publication's page")
        if self.replace_existing:
            lines.append("  replacing the version already on staging")
        elif self.stale:
            lines.append(f"  finishing an interrupted push ({len(self.stale)} files already there)")
        return "\n".join(lines)


def _fmt_bytes(n: int) -> str:
    size = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{n} B"


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def collect(folder: Path) -> tuple[list[str], list[str], list[Issue]]:
    """The files to publish (sorted, relative POSIX paths), the ones skipped, and problems."""
    if not folder.is_dir():
        raise SIError(f"{folder} is not a folder")
    files: list[str] = []
    skipped: list[str] = []
    issues: list[Issue] = []
    for p in sorted(folder.rglob("*")):
        rel = p.relative_to(folder).as_posix()
        parts = rel.split("/")
        if any(part.startswith(".") or part in SKIPPED_NAMES for part in parts):
            if p.is_file() or p.is_symlink():
                skipped.append(rel)
            continue
        if p.is_symlink():
            issues.append(
                error("files", "symbolic links can't be published; copy the file in", rel)
            )
            continue
        if not p.is_file():
            continue
        if parts[-1] == RELEASE or parts[-1].startswith("_release"):
            issues.append(
                error("files", f"{RELEASE} is written by the tool; rename this file", rel)
            )
            continue
        if any(c in rel for c in '\\?#%"<>') or rel != rel.strip():
            issues.append(error("files", 'rename it: ? # % \\ " < > break links', rel))
            continue
        files.append(rel)
    if not files and not issues:
        issues.append(error("files", "no files to publish", str(folder)))
    return files, skipped, issues


def check_slug_version(slug: str, version: int) -> None:
    if not SLUG_RE.match(slug):
        raise SIError(
            f"{slug!r} is not a Stacks slug: use the publication's slug from its address, "
            "lowercase letters, digits and single hyphens (e.g. result-claisen-chair-boat)"
        )
    if version < 1:
        raise SIError("versions start at 1, matching the publication's version on The Stacks")


def plan(
    folder: Path,
    slug: str,
    version: int,
    cfg: Config,
    store: Store,
    s: Site,
    *,
    replace: bool = False,
    allow: list[str] | None = None,
    feature: str | None = None,
) -> Plan:
    check_slug_version(slug, version)
    files, skipped, issues = collect(folder)
    issues += privacy.scan(folder, files, cfg.internal_hosts, allow or [], strict=True)
    if any(i.level == "error" for i in issues):
        raise SIError("fix these first", issues)

    entries = [
        FileEntry(
            rel,
            (folder / rel).stat().st_size,
            _sha256(folder / rel),
            content_type(rel),
            html_title(folder / rel) if rel.lower().endswith((".html", ".htm")) else None,
        )
        for rel in files
    ]
    if feature is not None and feature not in files:
        raise SIError(f"--feature {feature}: no such file in {folder}")
    if feature is not None and not feature.lower().endswith((".html", ".htm")):
        raise SIError(f"--feature {feature}: the featured file must be an HTML page")
    result = Plan(
        folder, slug, version, s, entries, skipped, [i for i in issues if i.level != "error"]
    )
    result.feature = feature
    prefix = result.prefix
    existing = list(store.list(prefix))
    released = f"{prefix}{RELEASE}" in existing
    if released:
        if s.live:
            raise SIError(
                f"{slug} v{version} is released and can't change. Push the corrected files as "
                f"v{version + 1} with the publication's next Stacks version."
            )
        if not replace:
            raise SIError(
                f"{slug} v{version} is already on staging: pass --replace to overwrite it"
            )
        result.replace_existing = True
    result.stale = existing
    return result


def push(
    p: Plan,
    store: Store,
    *,
    publisher: str | None,
    progress: Callable[[str], None] = lambda _msg: None,
) -> dict[str, object]:
    """Upload the plan's files, then seal the version with its _release.json."""
    release_key = f"{p.prefix}{RELEASE}"
    if p.site.live and store.head(release_key) is not None:
        raise SIError(
            f"{p.slug} v{p.version} was released while you were reviewing; nothing uploaded"
        )
    if p.replace_existing:
        store.delete(release_key)  # unpublish first, so the site never mixes old and new files
    wanted = {f"{p.prefix}{f.path}" for f in p.files}
    for key in p.stale:
        if key not in wanted and key != release_key:
            store.delete(key)
    for i, f in enumerate(p.files, 1):
        progress(f"  [{i}/{len(p.files)}] {f.path}")
        store.put_file(f"{p.prefix}{f.path}", p.folder / f.path, f.type, {"sha256": f.sha256})
    release: dict[str, object] = {
        "schema": SCHEMA,
        "slug": p.slug,
        "version": p.version,
        "site": p.site.name,
        "released": now(),
        "publisher": publisher,
        "tool": f"afh-findings {__version__}",
        "entry": "index.html" if any(f.path == "index.html" for f in p.files) else None,
        "feature": p.feature,
        "files": [f.as_json() for f in p.files],
    }
    data = (json.dumps(release, indent=1, ensure_ascii=False) + "\n").encode()
    try:
        store.put_bytes(release_key, data, "application/json; charset=utf-8", if_none_match=True)
    except PreconditionFailed as exc:
        raise SIError(
            f"someone else released {p.slug} v{p.version} while this push ran; nothing of "
            "theirs was changed, but check the version before linking it"
        ) from exc
    return release


def releases(store: Store, slug: str | None = None) -> list[dict[str, Any]]:
    """Every released version (optionally of one slug), oldest first."""
    out: list[dict[str, Any]] = []
    for key in store.list(f"{slug}/" if slug else ""):
        if key.endswith(f"/{RELEASE}") and key.count("/") == 2:
            got = store.get(key)
            if got:
                out.append(json.loads(got[0]))
    return sorted(out, key=lambda r: (str(r["slug"]), int(str(r["version"]))))


def verify(store: Store, slug: str, version: int) -> list[str]:
    """Download a released version and compare every file with its recorded checksum."""
    got = store.get(f"{slug}/v{version}/{RELEASE}")
    if not got:
        return [f"{slug} v{version} is not released"]
    problems = []
    for f in json.loads(got[0])["files"]:
        obj = store.get(f"{slug}/v{version}/{f['path']}")
        if obj is None:
            problems.append(f"missing: {f['path']}")
        elif hashlib.sha256(obj[0]).hexdigest() != f["sha256"]:
            problems.append(f"checksum differs: {f['path']}")
    return problems


def warn_unused(p: Plan) -> list[Issue]:
    """Gentle hints that don't block a push."""
    hints: list[Issue] = []
    if not any(f.path == "index.html" for f in p.files):
        hints.append(warning("files", "no index.html: the version's address will show a file list"))
    for f in p.files:
        if f.path.lower().endswith(".csv.gz"):
            hints.append(
                warning("files", "ship tables as .csv or .csv.zip; macOS misreads .csv.gz", f.path)
            )
    return hints

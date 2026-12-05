"""Supporting information (SI) for publications.afh.org: one folder of static files per
version of a publication on The Stacks, written once and never changed.

Bucket layout (live: afh-publications; staging: afh-publications-staging):

    <slug>/v<N>/<path>           the version's files; <slug> is the publication's slug on
                                 The Stacks, and N the Stacks version it goes with
    <slug>/v<N>/_files.jsonl.gz  the file list with checksums, for versions of more than
                                 2,000 files (smaller versions list their files inline)
    <slug>/v<N>/_release.json    written last, with If-None-Match: *. The site serves a version
                                 only once this exists, so an interrupted push is never visible
                                 and can be pushed again.

One SI can serve several publications (a series of posts from one manuscript): it is
released under one slug, and `covers` names the other publications and the pages each one
cites, so their pages on the site link to it.

On the live site a released version can't be replaced. On staging, --replace overwrites the
version, and the bucket deletes everything after 30 days. `promote` copies a checked staging
version to the live site, server-side, so what goes live is exactly what was checked.
"""

from __future__ import annotations

import collections
import gzip
import hashlib
import json
import mimetypes
import os
import re
from collections.abc import Callable, Iterable
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from afh_publishing import __version__, privacy
from afh_publishing.config import Config
from afh_publishing.findings.registry import now
from afh_publishing.issues import Issue, error, warning
from afh_publishing.store import PreconditionFailed, Store, open_bucket

RELEASE = "_release.json"
FILES_LIST = "_files.jsonl.gz"
INLINE_FILES_MAX = 2000  # more files than this go in FILES_LIST instead of _release.json
PAGES_MAX = 300
WORKERS = 32
HASH_LIMIT = 512 * 1024**2  # `verify` hashes files up to this size; bigger ones by size only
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
    covers: list[dict[str, Any]] = field(default_factory=list)  # other publications it serves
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
            f"  {len(self.files):,} files, {_fmt_bytes(self.total_bytes)}, to the {self.site.name} site",
            f"  as {self.url}",
        ]
        if any(f.path == "index.html" for f in self.files):
            lines.append("  index.html is the version's front page")
        if self.feature:
            lines.append(f"  {self.feature} is shown live on the publication's page")
        for c in self.covers:
            pages = ", ".join(c["pages"]) or "the front page"
            lines.append(f"  also the SI of {c['slug']} ({pages})")
        if self.replace_existing:
            lines.append("  replacing the version already on staging")
        elif self.stale:
            lines.append(
                f"  finishing an interrupted push ({len(self.stale):,} files already there)"
            )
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
        if len(parts) == 1 and (parts[0].startswith("_release") or parts[0] == FILES_LIST):
            issues.append(
                error("files", f"{parts[0]} is a name the tool writes; rename this file", rel)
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


def _scan_batch(args: tuple[Path, list[str], list[str], list[str]]) -> list[Issue]:
    folder, files, hosts, allow = args
    return privacy.scan(folder, files, hosts, allow, strict=True)


def _scan(folder: Path, files: list[str], hosts: list[str], allow: list[str]) -> list[Issue]:
    """The strict privacy scan, in parallel processes for big folders."""
    if len(files) <= INLINE_FILES_MAX:
        return privacy.scan(folder, files, hosts, allow, strict=True)
    batches = [(folder, files[i : i + 1000], hosts, allow) for i in range(0, len(files), 1000)]
    issues: list[Issue] = []
    with ProcessPoolExecutor(max_workers=min(32, os.cpu_count() or 4)) as pool:
        for got in pool.map(_scan_batch, batches):
            issues += got
    return issues


def _entry(folder: Path, rel: str) -> FileEntry:
    path = folder / rel
    title = html_title(path) if rel.lower().endswith((".html", ".htm")) else None
    return FileEntry(rel, path.stat().st_size, _sha256(path), content_type(rel), title)


def entry_pages(files: Iterable[FileEntry]) -> list[dict[str, Any]]:
    """The HTML pages a reader starts from, for the publication's page: those at the top
    level, each folder's index.html, and the pages of small folders (like s/). Not the
    thousands of generated pages under a folder like reactions/."""
    html = [f for f in files if f.path.lower().endswith((".html", ".htm"))]
    per_dir = collections.Counter(f.path.rsplit("/", 1)[0] for f in html if "/" in f.path)

    def keep(f: FileEntry) -> bool:
        parts = f.path.split("/")
        if len(parts) == 1:
            return True
        return len(parts) == 2 and (parts[1] == "index.html" or per_dir[parts[0]] <= 50)

    pages = [f for f in html if keep(f)]
    pages.sort(key=lambda f: (f.path != "index.html", f.path.count("/"), f.path))
    return [{"path": f.path, "title": f.title} for f in pages[:PAGES_MAX]]


def parse_covers(values: list[str], slug: str, files: list[str]) -> list[dict[str, Any]]:
    """`--also-for SLUG[=PAGE]` values, grouped by slug in the order given."""
    out: dict[str, list[str]] = {}
    for value in values:
        other, _, page = value.partition("=")
        if not SLUG_RE.match(other):
            raise SIError(f"--also-for {value}: {other!r} is not a Stacks slug")
        if other == slug:
            raise SIError(f"--also-for {value}: that's the slug being released")
        if page and page.split("#", 1)[0] not in files:
            raise SIError(f"--also-for {value}: no page {page.split('#', 1)[0]} in the folder")
        pages = out.setdefault(other, [])
        if page and page not in pages:
            pages.append(page)
    return [{"slug": k, "pages": v} for k, v in out.items()]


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
    also_for: list[str] | None = None,
) -> Plan:
    check_slug_version(slug, version)
    files, skipped, issues = collect(folder)
    issues += _scan(folder, files, cfg.internal_hosts, allow or [])
    if any(i.level == "error" for i in issues):
        raise SIError("fix these first", issues)
    if feature is not None and feature not in files:
        raise SIError(f"--feature {feature}: no such file in {folder}")
    if feature is not None and not feature.lower().endswith((".html", ".htm")):
        raise SIError(f"--feature {feature}: the featured file must be an HTML page")
    covers = parse_covers(also_for or [], slug, files)

    with ThreadPoolExecutor(max_workers=16) as pool:
        entries = list(pool.map(lambda rel: _entry(folder, rel), files))
    result = Plan(
        folder, slug, version, s, entries, skipped, [i for i in issues if i.level != "error"]
    )
    result.feature = feature
    result.covers = covers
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


def _release_doc(
    slug: str,
    version: int,
    site_name: str,
    files: list[dict[str, Any]],
    *,
    publisher: str | None,
    feature: str | None,
    covers: list[dict[str, Any]],
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    entries = [
        FileEntry(f["path"], f["size"], f["sha256"], f["type"], f.get("title")) for f in files
    ]
    doc: dict[str, Any] = {
        "schema": SCHEMA,
        "slug": slug,
        "version": version,
        "site": site_name,
        "released": now(),
        "publisher": publisher,
        "tool": f"afh-publishing {__version__}",
        "entry": "index.html" if any(f["path"] == "index.html" for f in files) else None,
        "feature": feature,
        "file_count": len(files),
        "total_bytes": sum(int(f["size"]) for f in files),
        "pages": entry_pages(entries),
    }
    if covers:
        doc["covers"] = covers
    if extra:
        doc.update(extra)
    if len(files) <= INLINE_FILES_MAX:
        doc["files"] = files
    else:
        doc["files_list"] = FILES_LIST
    return doc


def _seal(store: Store, prefix: str, doc: dict[str, Any], files: list[dict[str, Any]]) -> None:
    """Write the file list (for big versions), then _release.json, which makes it visible."""
    if "files_list" in doc:
        lines = "".join(json.dumps(f, ensure_ascii=False) + "\n" for f in files)
        store.put_bytes(
            f"{prefix}{FILES_LIST}", gzip.compress(lines.encode(), 6), "application/gzip"
        )
    data = (json.dumps(doc, indent=1, ensure_ascii=False) + "\n").encode()
    try:
        store.put_bytes(
            f"{prefix}{RELEASE}", data, "application/json; charset=utf-8", if_none_match=True
        )
    except PreconditionFailed as exc:
        raise SIError(
            f"someone else released {doc['slug']} v{doc['version']} while this ran; nothing of "
            "theirs was changed, but check the version before linking it"
        ) from exc


def _run(
    jobs: list[Any],
    fn: Callable[[Any], None],
    workers: int,
    progress: Callable[[str], None],
    verb: str,
) -> None:
    done = 0
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        for _ in pool.map(fn, jobs):
            done += 1
            if done % 1000 == 0 or done == len(jobs):
                progress(f"  {verb} {done:,}/{len(jobs):,}")


def push(
    p: Plan,
    store: Store,
    *,
    publisher: str | None,
    progress: Callable[[str], None] = lambda _msg: None,
    workers: int = WORKERS,
) -> dict[str, Any]:
    """Upload the plan's files in parallel, then seal the version with its _release.json."""
    release_key = f"{p.prefix}{RELEASE}"
    if p.site.live and store.head(release_key) is not None:
        raise SIError(
            f"{p.slug} v{p.version} was released while you were reviewing; nothing uploaded"
        )
    if p.replace_existing:
        store.delete(release_key)  # unpublish first, so the site never mixes old and new files
    wanted = {f"{p.prefix}{f.path}" for f in p.files}
    stale = [k for k in p.stale if k not in wanted and k != release_key]
    _run(stale, store.delete, workers, progress, "deleted")
    _run(
        p.files,
        lambda f: store.put_file(
            f"{p.prefix}{f.path}", p.folder / f.path, f.type, {"sha256": f.sha256}
        ),
        workers,
        progress,
        "uploaded",
    )
    files = [f.as_json() for f in p.files]
    doc = _release_doc(
        p.slug,
        p.version,
        p.site.name,
        files,
        publisher=publisher,
        feature=p.feature,
        covers=p.covers,
    )
    _seal(store, p.prefix, doc, files)
    return doc


def release_files(store: Store, prefix: str, doc: dict[str, Any]) -> list[dict[str, Any]]:
    if "files" in doc:
        return list(doc["files"])
    got = store.get(f"{prefix}{doc.get('files_list', FILES_LIST)}")
    if got is None:
        raise SIError(f"{prefix}: the file list {doc.get('files_list')} is missing")
    return [json.loads(line) for line in gzip.decompress(got[0]).decode().splitlines() if line]


def promote(
    cfg: Config,
    slug: str,
    version: int,
    *,
    publisher: str | None,
    progress: Callable[[str], None] = lambda _msg: None,
    workers: int = WORKERS,
) -> dict[str, Any]:
    """Copy a released staging version to the live site, server-side, and seal it there."""
    check_slug_version(slug, version)
    staging = open_site(cfg, site(cfg, True))
    live_site = site(cfg, False)
    live = open_site(cfg, live_site)
    prefix = f"{slug}/v{version}/"
    if live.head(f"{prefix}{RELEASE}") is not None:
        raise SIError(f"{slug} v{version} is already released on the live site")
    got = staging.get(f"{prefix}{RELEASE}")
    if got is None:
        raise SIError(f"{slug} v{version} isn't released on staging: push it there first")
    src = json.loads(got[0])
    files = release_files(staging, prefix, src)
    wanted = {f"{prefix}{f['path']}" for f in files}
    stale = [k for k in live.list(prefix) if k not in wanted]
    _run(stale, live.delete, workers, progress, "deleted")
    _run(
        files,
        lambda f: live.copy_in(
            staging, f"{prefix}{f['path']}", f["type"], {"sha256": f["sha256"]}, int(f["size"])
        ),
        workers,
        progress,
        "copied",
    )
    doc = _release_doc(
        slug,
        version,
        live_site.name,
        files,
        publisher=publisher,
        feature=src.get("feature"),
        covers=src.get("covers") or [],
        extra={
            "promoted_from": {
                "site": "staging",
                "released": src.get("released"),
                "publisher": src.get("publisher"),
            }
        },
    )
    _seal(live, prefix, doc, files)
    return doc


def releases(store: Store, slug: str | None = None) -> list[dict[str, Any]]:
    """Every released version (optionally of one slug), oldest first. Lists folder names
    only, so it stays quick however many files a version has."""
    out: list[dict[str, Any]] = []
    for sl in [slug] if slug else store.subfolders(""):
        for name in store.subfolders(f"{sl}/"):
            if re.fullmatch(r"v\d+", name):
                got = store.get(f"{sl}/{name}/{RELEASE}")
                if got is not None:
                    out.append(json.loads(got[0]))
    return sorted(out, key=lambda r: (str(r["slug"]), int(str(r["version"]))))


def verify(store: Store, slug: str, version: int, full: bool = False) -> list[str]:
    """Check a released version against its file list: every file present with its size,
    and the SHA-256 of every file (up to 512 MB; all of them with full=True) for versions of
    up to 2,000 files, or with full=True for bigger ones."""
    prefix = f"{slug}/v{version}/"
    got = store.get(f"{prefix}{RELEASE}")
    if not got:
        return [f"{slug} v{version} is not released"]
    doc = json.loads(got[0])
    files = release_files(store, prefix, doc)
    sizes = store.sizes(prefix)
    problems = []
    hash_all = full or len(files) <= INLINE_FILES_MAX
    for f in files:
        key = f"{prefix}{f['path']}"
        if key not in sizes:
            problems.append(f"missing: {f['path']}")
        elif sizes[key] != int(f["size"]):
            problems.append(f"size differs: {f['path']}")
        elif hash_all and (full or int(f["size"]) <= HASH_LIMIT):
            obj = store.get(key)
            if obj is None or hashlib.sha256(obj[0]).hexdigest() != f["sha256"]:
                problems.append(f"checksum differs: {f['path']}")
    return problems


def warn_unused(p: Plan) -> list[Issue]:
    """Gentle hints that don't block a push."""
    hints: list[Issue] = []
    if not any(f.path == "index.html" for f in p.files):
        hints.append(warning("files", "no index.html: the version's address will show a file list"))
    gz = [f.path for f in p.files if f.path.lower().endswith(".csv.gz")]
    for path in gz[:3]:
        hints.append(
            warning("files", "ship tables as .csv or .csv.zip; macOS misreads .csv.gz", path)
        )
    return hints

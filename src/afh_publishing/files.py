"""What the tool knows about a published file: its content type, checksum and size, and an
HTML page's title. Shared by findings and SI releases, so both sites serve a file the same
way."""

from __future__ import annotations

import hashlib
import html
import mimetypes
import re
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

_UTF8 = "; charset=utf-8"

# Types the sites serve. Text types carry a charset, so pages and tables never render as
# mojibake whatever the browser guesses.
_TYPES: dict[str, str] = {
    ".html": "text/html" + _UTF8,
    ".htm": "text/html" + _UTF8,
    ".css": "text/css" + _UTF8,
    ".js": "text/javascript" + _UTF8,
    ".mjs": "text/javascript" + _UTF8,
    ".json": "application/json" + _UTF8,
    ".geojson": "application/geo+json" + _UTF8,
    ".ipynb": "application/x-ipynb+json" + _UTF8,
    ".csv": "text/csv" + _UTF8,
    ".tsv": "text/tab-separated-values" + _UTF8,
    ".md": "text/markdown" + _UTF8,
    ".bib": "text/x-bibtex" + _UTF8,
    ".ris": "application/x-research-info-systems" + _UTF8,
    ".svg": "image/svg+xml" + _UTF8,
    ".xml": "application/xml" + _UTF8,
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
# Source code, inputs, logs and chemistry formats: shown in the browser as text rather than
# downloaded.
_PLAIN_TEXT = [
    ".txt",
    ".py",
    ".sh",
    ".toml",
    ".yaml",
    ".yml",
    ".in",
    ".cfg",
    ".ini",
    ".r",
    ".jl",
    ".f90",
    ".c",
    ".h",
    ".cpp",
    ".rs",
    ".ts",
    ".xyz",
    ".pdb",
    ".mol",
    ".mol2",
    ".sdf",
    ".cif",
    ".smi",
    ".gjf",
    ".com",
    ".inp",
    ".out",
    ".log",
    ".dat",
]
_PLAIN_TEXT_NAMES = {"SHA256SUMS", "README", "LICENSE"}

_TITLE = re.compile(r"<title[^>]*>(.*?)</title>", re.I | re.S)


def content_type(path: str) -> str:
    """The Content-Type a file is stored and served with."""
    p = PurePosixPath(path)
    ext = p.suffix.lower()
    if ext in _TYPES:
        return _TYPES[ext]
    if ext in _PLAIN_TEXT or p.name in _PLAIN_TEXT_NAMES:
        return "text/plain" + _UTF8
    guessed, _ = mimetypes.guess_type(path)
    if guessed and guessed.startswith("text/"):
        return guessed + _UTF8
    return guessed or "application/octet-stream"


def is_html(path: str) -> bool:
    return path.lower().endswith((".html", ".htm"))


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def html_title(path: Path) -> str | None:
    """A page's <title>, read from its first 64 KB, with entities and spaces tidied."""
    with path.open("rb") as fh:
        head = fh.read(65536).decode("utf-8", errors="replace")
    m = _TITLE.search(head)
    if not m:
        return None
    title = " ".join(html.unescape(m.group(1)).split())
    return title[:200] or None


def format_bytes(n: int) -> str:
    """A size for people: 512 B, 1.4 KB, 44.3 GB."""
    size = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{n} B" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    raise AssertionError("unreachable")


@dataclass(frozen=True)
class FileEntry:
    """One published file. `title` is set for HTML pages when the caller asks for it."""

    path: str
    size: int
    sha256: str
    content_type: str
    title: str | None = None

    @classmethod
    def of(cls, root: Path, rel: str, *, with_title: bool = False) -> FileEntry:
        p = root / rel
        title = html_title(p) if with_title and is_html(rel) else None
        return cls(rel, p.stat().st_size, sha256_file(p), content_type(rel), title)

    @classmethod
    def from_release(cls, d: dict[str, Any]) -> FileEntry:
        return cls(d["path"], int(d["size"]), d["sha256"], d["type"], d.get("title"))

    def manifest_entry(self) -> dict[str, Any]:
        """As listed in a finding's finding.json."""
        return {"path": self.path, "sha256": self.sha256, "size": self.size}

    def release_entry(self) -> dict[str, Any]:
        """As listed in an SI release's file list."""
        out: dict[str, Any] = {
            "path": self.path,
            "size": self.size,
            "sha256": self.sha256,
            "type": self.content_type,
        }
        if self.title:
            out["title"] = self.title
        return out

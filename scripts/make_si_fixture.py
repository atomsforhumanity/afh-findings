"""Release sample SI with the real `si push` and dump the bucket for the Worker tests.

    uv run python scripts/make_si_fixture.py worker/test/fixtures/si-bucket.json

Two releases, so the Worker's tests cover both shapes of _release.json the CLI writes:
- result-fixture-small v1: files listed inline, a featured page, and `covers` naming
  another publication;
- result-fixture-large v1: more files than fit inline, so the list is in _files.jsonl.gz.
"""

from __future__ import annotations

import base64
import json
import sys
import tempfile
from pathlib import Path

from afh_publishing import si
from afh_publishing.config import Config
from afh_publishing.store import FileStore


def folder(root: Path, pages: int) -> Path:
    root.mkdir(parents=True)
    (root / "index.html").write_text(
        "<!doctype html><title>Contents · Fixture SI</title><h1>SI</h1>"
    )
    (root / "figure.html").write_text(
        "<!doctype html><title>Figure · Fixture SI</title><canvas></canvas>"
    )
    (root / "data").mkdir()
    (root / "data" / "table.csv").write_text("a,b\n1,2\n")
    for i in range(pages):
        (root / "pages").mkdir(exist_ok=True)
        (root / "pages" / f"p{i}.html").write_text(f"<!doctype html><title>Page {i}</title>")
    return root


def main(out: Path) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        t = Path(tmp)
        cfg = Config(store=f"file:{t / 'buckets'}", publisher="Ada Example")
        live = si.target(cfg, staging=False)
        small = si.plan(
            folder(t / "small", pages=2),
            "result-fixture-small",
            1,
            live,
            internal_hosts=[],
            options=si.PushOptions(
                feature="figure.html", also_for=("observation-fixture-other=data/table.csv",)
            ),
        )
        si.push(small, publisher="Ada Example")
        si.INLINE_FILES_MAX = 3  # so a small sample takes the large-version path
        large = si.plan(
            folder(t / "large", pages=5), "result-fixture-large", 1, live, internal_hosts=[]
        )
        si.push(large, publisher="Ada Example")

        store = live.store
        assert isinstance(store, FileStore)
        dump = {}
        for key in store.list(""):
            info = store.head(key)
            dump[key] = {
                "content_type": (info and info.content_type) or "application/octet-stream",
                "data": base64.b64encode((store.root / key).read_bytes()).decode(),
            }
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(dump, indent=0, sort_keys=True))
    print(f"wrote {len(dump)} objects to {out}")


if __name__ == "__main__":
    main(Path(sys.argv[1]))

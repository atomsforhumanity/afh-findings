from __future__ import annotations

import json

from afh_publishing import config
from afh_publishing.findings import page


def test_inject_after_title_and_without_head():
    m = {
        "id": "F0001",
        "version": 1,
        "title": 'A <b>"claim"</b>',
        "authors": [{"name": "Ada"}],
        "first_published": "2026-11-04T00:00:00Z",
        "published": "2026-11-04T00:00:00Z",
    }
    head = page.head_html(m, "https://findings.afh.org", "/F0001/")
    out = page.inject("<html><meta charset=utf-8><title>x</title><body>hi</body>", head)
    assert out.index("citation_title") > out.index("</title>")
    assert "&lt;b&gt;" in out  # meta content escaped
    data = out.split('id="afh-finding">', 1)[1].split("</script>", 1)[0]
    assert "<b>" not in data and json.loads(data)["title"] == m["title"]
    assert page.inject("plain", "X") == "plainX"


def test_config_layers(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text('publisher = "Ada"\nbucket = "test-bucket"\ninternal_hosts = ["lab-box"]\n')
    cfg = config.load(
        path, env={"AFH_FINDINGS_ACCOUNT_ID": "abc", "AFH_FINDINGS_SITE_URL": "https://x.org/"}
    )
    assert cfg.publisher == "Ada" and cfg.bucket == "test-bucket"
    assert cfg.r2_endpoint == "https://abc.r2.cloudflarestorage.com"
    assert cfg.site_url == "https://x.org"
    assert "lab-box" in cfg.internal_hosts and "melodi" in cfg.internal_hosts


def test_new_env_prefix_wins_and_old_still_works(tmp_path):
    from afh_publishing.config import load

    path = tmp_path / "none.toml"
    cfg = load(path, env={"AFH_FINDINGS_ACCOUNT_ID": "old", "AFH_PUBLISHING_PUBLISHER": "Ada"})
    assert cfg.account_id == "old" and cfg.publisher == "Ada"
    cfg = load(path, env={"AFH_FINDINGS_ACCOUNT_ID": "old", "AFH_PUBLISHING_ACCOUNT_ID": "new"})
    assert cfg.account_id == "new"


def test_command_groups_and_the_old_spelling():
    from afh_publishing.cli import findings, parser, si

    p = parser()
    assert p.parse_args(["finding", "publish", "x"]).func is findings.cmd_publish
    assert p.parse_args(["findings", "check", "x"]).func is findings.cmd_check
    assert p.parse_args(["--store", "file:/d", "finding", "list"]).func is findings.cmd_list
    assert p.parse_args(["si", "list"]).func is si.cmd_si_list
    # Global options after the group word, as before the CLI was split.
    assert p.parse_args(["finding", "--store", "file:/d", "list"]).store == "file:/d"
    assert p.parse_args(["si", "--store", "file:/d", "list"]).store == "file:/d"
    # `afh-findings publish x`, as before the rename; kept out of --help.
    assert p.parse_args(["publish", "x"]).func is findings.cmd_publish
    assert "reindex" not in p.format_help()

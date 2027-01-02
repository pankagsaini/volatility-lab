"""Run the archive publication workflow against a local bare Git repository with no credentials."""

import json
from pathlib import Path
import subprocess

import pytest

from scripts import publish_checked_data as writer

DAY = "2026-12-17"
CLOSE = {"exchangeClosed": True, "missing": [], "files": 0}
BASE = "a" * 40
ROOT = Path(__file__).parents[2]


def sample(mode):
    if mode == "archive":
        return {g+"-imports.json": json.dumps({"2026-12-13": CLOSE}) for g in writer.GROUPS}
    raise ValueError("Unknown data publisher")


@pytest.mark.parametrize("mode,other", [("archive", "expiry")])
def test_handoff_fails_closed(mode, other):
    data = sample(mode)
    signature, parts = writer.encode(mode, DAY, BASE, data)
    assert writer.decode(mode, signature, parts) == (DAY, BASE, data)
    for kind, sig, chunks in [(other, signature, parts), (mode, "1"*64, parts),
                              (mode, signature, [""]*4), (mode, signature, parts[:-1])]:
        with pytest.raises(ValueError):
            writer.decode(kind, sig, chunks)
    name = next(iter(data))
    with pytest.raises(ValueError):
        writer.encode(mode, DAY, BASE, {**data, "../file": "{}"})
    with pytest.raises(ValueError):
        writer.encode(mode, DAY, BASE, {**data, name: '{"day":"a","day":"b"}'})
    with pytest.raises(ValueError):
        writer.encode(mode, DAY, BASE, {**data, name: '{"private":"unexpected"}'})


@pytest.mark.parametrize("mode", ["archive"])
def test_local_push_only_designated_paths(mode, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "empty"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_COUNT", "0")
    monkeypatch.setenv("GIT_ALLOW_PROTOCOL", "file")
    monkeypatch.setenv("GIT_AUTHOR_NAME", "test")
    monkeypatch.setenv("GIT_AUTHOR_EMAIL", "test@example.invalid")
    monkeypatch.setenv("GIT_COMMITTER_NAME", "test")
    monkeypatch.setenv("GIT_COMMITTER_EMAIL", "test@example.invalid")
    monkeypatch.setenv("GITHUB_REPOSITORY", "pankagsaini/volatility-lab")
    monkeypatch.setenv("GITHUB_REF", "refs/heads/master")
    git = writer.git
    git("init", "-q", "-b", "master")
    git("init", "-q", "--bare", "upstream.git")
    git("remote", "add", "origin", str(tmp_path / "upstream.git"))
    Path("untouched").write_text("original")
    files = sample(mode)
    if mode == "archive":
        for name in files:
            Path(name).write_text("{}")
    git("add", "--", "untouched", *list(files))
    git("commit", "-qm", "seed")
    ref = "refs/heads/" + writer.BRANCH[mode]
    git("push", "-q", "origin", "HEAD:" + ref, "HEAD:refs/heads/master")
    base = git("rev-parse", "HEAD")
    arguments = writer.encode(mode, DAY, base, files)
    with pytest.raises(ValueError):
        writer.publish(mode, *arguments)  # Reject an unrelated remote.
    def offline(*args, **kwargs):
        if args[:2] == ("remote", "get-url"):
            return "https://github.com/pankagsaini/volatility-lab.git"
        return git(*args, **kwargs)
    monkeypatch.setattr(writer, "git", offline)
    monkeypatch.setenv("GITHUB_REF", "refs/heads/untrusted")
    with pytest.raises(ValueError):
        writer.publish(mode, *arguments)
    monkeypatch.setenv("GITHUB_REF", "refs/heads/master")
    git("sparse-checkout", "init", "--no-cone")
    git("sparse-checkout", "set", "--no-cone", "scripts/publish_checked_data.py")
    writer.publish(mode, *arguments)
    new = writer.head(mode)
    assert new != base
    assert git("--git-dir=upstream.git", "rev-parse", "master") == base
    assert git("--git-dir=upstream.git", "show", new + ":untouched") == "original"
    for name, content in files.items():
        assert git("--git-dir=upstream.git", "show", new + ":" + name) == content
    with pytest.raises(ValueError):
        writer.publish(mode, *arguments)  # Stale handoff.
    writer.publish(mode, *writer.encode(mode, DAY, new, files))
    assert writer.head(mode) == new
    assert subprocess.check_output(["git", "--git-dir=upstream.git", "rev-list", "--count", ref]).strip() == b"2"


def test_writer_separation():
    for f in ("session-archive",):
        generate, publish = (ROOT / ".github/workflows" / (f + ".yml")).read_text().split("\n  publish:\n")
        assert "contents: read" in generate and "contents: write" not in generate
        assert "contents: write" in publish and "secrets." not in publish
        assert "github.ref == 'refs/heads/master'" in publish
        assert "persist-credentials: false" in publish and "pip install" not in publish


def test_only_current_dashboard_files_and_publishers():
    from scripts.independent_pages import FILES

    assert {"smile-history.json", "scripts/expiry-chain.js", "eod-chains.json"} <= FILES
    for retired in ("expiry-replay.json", "expiry-volatility-models.json", "scripts/remaining-volatility.js"):
        assert retired not in FILES
        assert not (ROOT / "docs" / retired).exists()
    assert not (ROOT / ".github/workflows/expiry-iv.yml").exists()
    assert writer.BRANCH == {"archive": "backtest-session-data"}
    for script in ("expiry-chain.js", "d1-feed.js"):
        source = (ROOT / "docs/scripts" / script).read_text(encoding="utf8")
        assert "expiry-iv-data" not in source and "expiry-replay.json" not in source

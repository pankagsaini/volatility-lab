import io
import tarfile
from pathlib import Path

import pytest

from scripts import independent_pages as mirror

ROOT = Path(__file__).resolve().parents[2]


def package(tmp_path, extra=None):
    raw = {k: b"{}" for k in mirror.FILES | mirror.RELEASE_ONLY}
    raw["index.html"] = (ROOT / "docs/index.html").read_bytes()
    raw["robots.txt"] = b"User-agent: *"
    manifest = "".join(f"{mirror.digest(v)}  {k}\n" for k, v in raw.items() if k != "robots.txt").encode()
    raw["release.sha256"] = manifest
    if extra:
        raw.update(extra)
    archive = tmp_path / "artifact.tar"
    with tarfile.open(archive, "w") as tar:
        for name, body in raw.items():
            item = tarfile.TarInfo("./" + name)
            item.size = len(body)
            tar.addfile(item, io.BytesIO(body))
    return archive, mirror.digest(manifest)


def test_public_mirror_only_rewrites_metadata(tmp_path):
    path = tmp_path / "site"
    mirror.prepare(*package(tmp_path), path)
    index = (path / "index.html").read_bytes()
    source = (ROOT / "docs/index.html").read_bytes()
    assert index.split(b"</head>", 1)[1] == source.split(b"</head>", 1)[1]
    assert mirror.BASE.encode() in index and b'href="./favicon-192.png"' in index
    assert not (path / "CNAME").exists() and not (path / "drive-downloader").exists()
    assert not (path / "backup-writer").exists()
    for line in (path / "release.sha256").read_text().splitlines():
        digest, filename = line.split("  ")
        assert mirror.digest((path / filename).read_bytes()) == digest


@pytest.mark.parametrize("extra", [{"latest-snapshot.json": b'{"changed":1}'},
                                   {"../hidden": b"bad"}, {"unknown.json": b"bad"},
                                   {"release.sha256": b"bad"}])
def test_no_partial_or_unsealed_copy(tmp_path, extra):
    path = tmp_path / "site"
    with pytest.raises(ValueError):
        mirror.prepare(*package(tmp_path, extra), path)
    assert not path.exists()


def test_writer_information_is_sealed_only_on_main_site():
    docs = ROOT / "docs"
    names = {"backup-writer/" + name for name in ("index.html", "privacy.html", "terms.html")}
    assert names <= mirror.RELEASE_ONLY and names.isdisjoint(mirror.FILES)
    assert {p.relative_to(docs).as_posix() for p in (docs / "backup-writer").iterdir()} == names
    assert "backup-writer/*.html" in (ROOT / ".github/workflows/pages.yml").read_text()
    for name in names:
        page = (docs / name).read_text(encoding="utf-8")
        assert "Volatility Lab Backup Writer" in page
        assert 'href="privacy.html"' in page and 'href="terms.html"' in page
        assert all(x not in page.lower() for x in ("<form", "<script", "drive.google.com", "@gmail.com"))


def test_domain_free_inputs_and_release_boundary():
    for source in ("scripts/public_artifact.py", "scripts/check_capture_health.py",
                   "scripts/refresh_exchange_calendar.py", "scripts/retain_smiles.cjs",
                   "scripts/daily_candle_history.py", "operations/d1-continuity/publication.mjs",
                   "volatility_lab/cloud/apps_script/Code.gs", "volatility_lab/cloud/index_pilot/Code.gs"):
        text = (ROOT / source).read_text(encoding="utf8")
        assert "https://volatilitylab.in/" not in text
        assert "https://raw.githubusercontent.com/pankagsaini/volatility-lab/public-site/" in text
    job = (ROOT / ".github/workflows/pages.yml").read_text().split("\n  independent:\n")[1]
    assert "needs: build" in job and "github.ref_protected" in job
    assert "secrets." not in job and "force-with-lease=" in job
    assert "refs/heads/public-site" in job and "refs/heads/master" in job


def test_no_stale_build_and_same_reference_across_writers():
    pages = (ROOT / ".github/workflows/pages.yml").read_text(encoding="utf8")
    deploy, copy = pages.split("\n  deploy:\n")[1].split("\n  independent:\n")
    for job, publication in [(deploy, "uses: actions/deploy-pages@"), (copy, "git push --force-with-lease")]:
        assert job.index('refs/heads/master | cut -f1)') < job.index(publication)
        assert job.index('test "${BASH_REMATCH[1]}" -le "$GITHUB_RUN_ID"') < job.index(publication)
    assert copy.index("git push --force-with-lease") < copy.index("VL_RELEASE $GITHUB_RUN_ID $GITHUB_SHA")
    assert pages.index("scripts.contract_reference --checkpoint") < pages.index("node scripts/retain_smiles")
    skew = (ROOT / ".github/workflows/skew-minute.yml").read_text(encoding="utf8")
    assert "restore-keys: eod-chains-v1-" in pages and "restore-keys: eod-chains-v1-" in skew
    assert "VL_CONTRACT_REFERENCE: ${{ runner.temp }}/eod-checkpoint/contract-reference.json" in skew

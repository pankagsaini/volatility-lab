"""Derive the domain-free site only from a sealed, public Pages artifact."""
import argparse
from hashlib import sha256
from pathlib import Path
import re
import tarfile

BASE = "https://pankagsaini.github.io/lab/"
CUSTOM = "https://volatilitylab.in/"
# Changes to the public surface require review. In particular never publish
# the custom DNS record, verification pages or unrelated Drive helper pages.
FILES = frozenset("""
index.html daily-candle-history.json eod-chains.json eod-iv-history.json
exchange-calendar.json expiry-volatility-models.json expiry-replay.json index-pilot-history.json
index-research.json latest-snapshot.json live_state.json pricing-inputs.json
secondary-latest-snapshot.json smile-history.json apple-touch-icon.png
favicon-192.png favicon-48.png favicon-96.png icon-512.png og-image.png
favicon.ico favicon.svg scripts/d1-feed.js scripts/desk-surface.js
scripts/eod-desk.js scripts/expiry-chain.js scripts/index-pilot.js
scripts/options-charts.js scripts/remaining-volatility.js scripts/snapshot-metrics.js
scripts/trading-sessions.js scripts/desk-presentation.css vendor/chart.umd.js
vendor/dashboard.css vendor/jetbrains-mono.woff2 vendor/licenses.txt
vendor/plus-jakarta-sans.woff2
""".split())
RELEASE_ONLY = {"CNAME", "sitemap.xml", "google0258b4594fe21199.html",
                "drive-downloader/index.html", "drive-downloader/privacy.html",
                "drive-downloader/terms.html", "drive-downloader/app.css",
                "backup-writer/index.html", "backup-writer/privacy.html", "backup-writer/terms.html"}


def digest(data):
    return sha256(data).hexdigest()


def required(ok):
    if not ok:
        raise ValueError("Unverified public website release")


def transform(index):
    head, sep, body = index.partition(b"</head>")
    required(sep and b'<link rel="canonical" href="https://volatilitylab.in/"' in head)
    head = head.replace(CUSTOM.encode(), BASE.encode()).replace(b'href="/', b'href="./')
    head = head.replace(b'content="index,follow,max-image-preview:large"', b'content="noindex,follow"')
    required(b'content="noindex,follow"' in head and b"volatilitylab.in" not in head)
    return head + sep + body


def prepare(archive, expected, output):
    data = {}
    allowed = FILES | RELEASE_ONLY | {"release.sha256", "robots.txt"}
    size = 0
    with tarfile.open(archive, "r:") as package:
        for member in package:
            name = member.name.removeprefix("./")
            if member.isdir():
                required(name in {".", "vendor", "drive-downloader", "backup-writer", "scripts"})
                continue
            size += member.size
            required(member.isfile() and name in allowed and name not in data
                     and 0 < member.size <= 32_000_000 and size < 128_000_000)
            data[name] = package.extractfile(member).read()
    required(set(data) == allowed and digest(data["release.sha256"]) == expected)
    covered = set()
    for line in data["release.sha256"].decode("ascii").splitlines():
        match = re.fullmatch(r"([0-9a-f]{64})  (.+)", line)
        required(match and match[2] in data and match[2] not in covered
                 and digest(data[match[2]]) == match[1])
        covered.add(match[2])
    required(covered == FILES | RELEASE_ONLY)
    data["index.html"] = transform(data["index.html"])
    output.mkdir(parents=True, exist_ok=False)
    for name in sorted(FILES):
        file = output / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(data[name])
    manifest = "".join(f"{digest(data[name])}  {name}\n" for name in sorted(FILES))
    (output / "release.sha256").write_bytes(manifest.encode())
    (output / "robots.txt").write_bytes(b"User-agent: *\nDisallow: /lab/\n")
    print(f"Verified {len(covered)} original files, prepared {len(FILES)} public assets")


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("archive", type=Path)
    cli.add_argument("expected")
    cli.add_argument("output", type=Path)
    args = cli.parse_args()
    prepare(args.archive, args.expected, args.output)

"""Verify the actual limited file lists without running a live check or dispatch."""
from pathlib import Path
import re
import shutil
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[2]


def test_sparse_health_jobs_import_in_isolation(tmp_path):
    workflow = (ROOT / ".github/workflows/capture-health.yml").read_text(encoding="utf-8")
    for job, modules in {
        "archive-catchup": ["archive_watchdog"],
        "inspect": ["archive_watchdog", "continuity", "check_capture_health", "capture_health_issue", "weekly_health"],
    }.items():
        block = workflow.split(f"\n  {job}:\n", 1)[1].split("sparse-checkout: |\n", 1)[1]
        files = re.match(r"(?: +/[^\n]+\n)+", block)
        assert files, job
        root = tmp_path / job
        for line in files.group().splitlines():
            path = Path(line.strip().removeprefix("/"))
            assert not path.is_absolute() and ".." not in path.parts
            (root / path.parent).mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / path, root / path)
        # Prevent an installed copy from supplying missing modules to the sparse tree.
        for package in ("scripts", "volatility_lab"):
            (root / package / "__init__.py").touch()
        subprocess.run([sys.executable, "-I", "-B", "-c", """
from datetime import date
from importlib import import_module
import sys
sys.path.insert(0, ".")
for module in sys.argv[1:]:
    import_module("scripts." + module)
from volatility_lab.core.market_calendar import is_trading_day
assert not is_trading_day(date(2027, 1, 26))
assert is_trading_day(date(2027, 1, 25))
""", *modules], cwd=root, check=True)

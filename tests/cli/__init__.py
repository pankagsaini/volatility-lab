"""Expose standalone tools to fixtures the same way direct script execution does."""
from pathlib import Path
import sys

scripts = Path(__file__).resolve().parents[2] / "scripts"
sys.path[:0] = [str(scripts), str(scripts / "broker_history")]

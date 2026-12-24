from pathlib import Path
from unittest.mock import patch

from volatility_lab.storage.collector_support import read_json


def test_sharing_violation_is_bounded_and_a_preliminary_stat_is_not_required():
    error = OSError("sharing violation")
    error.winerror = 32
    with patch.object(Path, "exists", side_effect=error), patch("time.sleep") as pause:
        with patch.object(Path, "read_text", side_effect=[error, PermissionError(), '{"iv":11}']) as read:
            assert read_json("fixture") == {"iv": 11}
            assert pause.call_count == 2 and read.call_count == 3
        with patch.object(Path, "read_text", side_effect=error) as read:
            assert read_json("fixture", "unavailable") == "unavailable"
            assert read.call_count == 4
        with patch.object(Path, "read_text", side_effect=FileNotFoundError()) as read:
            assert read_json("fixture") == {} and read.call_count == 1

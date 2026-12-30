"""Run the offline editing checks without rendering videos."""
from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]
UNITS = (
    "test_sequence_evidence", "test_temporal", "test_vision_director",
    "test_narrative", "test_aesthetics", "test_continuity", "test_montage_review",
    "test_recut.RecutTests.test_groups", "test_recut.RecutTests.test_timeline",
)


def main():
    for args in (["unittest", *("tests." + name for name in UNITS)],
                 ["tests.test_montage"], ["tests.test_director"]):
        result = subprocess.run([sys.executable, "-m", *args], cwd=ROOT)
        if result.returncode:
            return result.returncode
    return 0


if __name__ == "__main__":
    sys.exit(main())

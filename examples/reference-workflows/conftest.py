"""Make ``rt_b`` importable when pytest is run on this directory."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

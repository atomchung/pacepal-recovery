"""Puts this folder on sys.path, so `python3 -m unittest tests.test_x` finds `support` as discovery does."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

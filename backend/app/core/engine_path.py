"""Puts the 1st_trial engine (domain/, engine/, providers/) on sys.path so the backend
shares one pricing table and one Digital Twin implementation with it."""
import sys
from pathlib import Path

TRIAL_PATH = Path(__file__).resolve().parents[3] / "1st_trial"

if str(TRIAL_PATH) not in sys.path:
    sys.path.insert(0, str(TRIAL_PATH))

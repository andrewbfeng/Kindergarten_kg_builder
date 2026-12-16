import copy
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import kg  # noqa: E402

SAMPLE_PATH = ROOT / "data" / "sample_graph.json"


@pytest.fixture
def sample():
    """A fresh copy of the sample graph for each test."""
    return copy.deepcopy(json.loads(SAMPLE_PATH.read_text(encoding="utf-8")))

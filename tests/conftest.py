from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


@pytest.fixture()
def fast_kdf() -> dict:
    """Cheap Argon2id parameters so tests stay fast."""
    return {"time_cost": 1, "memory_cost": 8 * 1024, "parallelism": 1}

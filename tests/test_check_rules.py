"""Positive and negative examples for the executable code rules (ADR-0023)."""

from pathlib import Path

import pytest

from tools.check_rules import violations

PATH = Path("services/example.py")


@pytest.mark.parametrize(
    "source",
    [
        "import aiogram",
        "from aiogram import Bot",
        "from aiogram.types import Message",
        "import datetime\nx = datetime.datetime.now()",
        "import datetime as dt\nx = dt.date.today()",
        "from datetime import datetime\nx = datetime.now()",
        "from datetime import datetime as d\nx = d.utcnow()",
    ],
)
def test_forbidden(source: str) -> None:
    assert violations(PATH, source)


@pytest.mark.parametrize(
    "source",
    [
        "import aiohttp",
        "from . import facts",
        "from pigeon.clock import Clock",
        "x = clock.now()",
        "import datetime\nx = datetime.timedelta(days=1)",
        "from datetime import datetime\nx = datetime(2026, 1, 1)",
        "import datetime\nx = datetime.datetime(2026, 1, 1).isoformat()",
    ],
)
def test_allowed(source: str) -> None:
    assert violations(PATH, source) == []

"""Every keyboard's callback_data fits Telegram's 64-byte limit at the largest values
(CLAUDE.md, ADR-0023)."""

import json
from datetime import UTC, datetime
from zoneinfo import available_timezones

from pigeon.repo.store import Event, RiddleRecord
from pigeon.telegram.messages import (
    arrival_keyboard,
    gift_keyboard,
    riddle_keyboard,
    timezone_keyboard,
)

MAX_ID = 2**63 - 1


def _event(pigeon_type: str = "normal", type_state: str = "{}") -> Event:
    moment = datetime(2026, 1, 1, tzinfo=UTC)
    return Event(
        id=MAX_ID,
        chat_id=-1001234567890,
        status="open",
        source="manual",
        pigeon_name="Голубь",
        intro=None,
        opened_at=moment,
        closes_at=moment,
        message_id=1,
        pigeon_type=pigeon_type,
        type_state=type_state,
    )


def _callback_data(markup) -> list[str]:
    return [b.callback_data for row in markup.inline_keyboard for b in row]


def test_arrival_keyboards_fit_64_bytes() -> None:
    adult_state = json.dumps({"target": "cap", "gift_user_id": MAX_ID, "gift_status": "ready"})
    for pigeon_type, state in (("normal", "{}"), ("adult", adult_state)):
        markup = arrival_keyboard(_event(pigeon_type, state), adult_enabled=True)
        data = _callback_data(markup)
        assert data
        assert all(len(d.encode("utf-8")) <= 64 for d in data), data


def test_gift_keyboard_fits_64_bytes() -> None:
    state = json.dumps({"target": "cap", "gift_user_id": MAX_ID, "gift_status": "ready"})
    markup = gift_keyboard(_event("adult", state), adult_enabled=True)
    assert markup is not None
    assert all(len(d.encode("utf-8")) <= 64 for d in _callback_data(markup))


def test_riddle_keyboard_fits_64_bytes() -> None:
    moment = datetime(2026, 1, 1, tzinfo=UTC)
    record = RiddleRecord(
        id=MAX_ID,
        chat_id=-1001234567890,
        riddle_id="r1",
        pigeon_name="Гена",
        text="Вопрос",
        options=("а", "б", "в"),
        correct=1,
        message_id=1,
        opened_at=moment,
        closes_at=moment,
        status="open",
    )
    data = _callback_data(riddle_keyboard(record))
    assert len(data) == 3
    assert all(len(d.encode("utf-8")) <= 64 for d in data), data


def test_timezone_keyboard_fits_64_bytes_for_every_known_zone() -> None:
    zones = {name: name for name in available_timezones()}
    data = _callback_data(timezone_keyboard(zones))
    assert len(data) == len(zones)
    assert all(len(d.encode("utf-8")) <= 64 for d in data)

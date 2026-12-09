import random
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import SendMessage

from pigeon.clock import FixedClock
from pigeon.content import Riddle
from pigeon.repo.store import RiddleDeck, Store
from pigeon.scheduler import riddles as scheduler
from pigeon.services import riddles
from rigged import CONTENT

CHAT, OTHER = -19, -20
MONDAY = datetime(2026, 11, 2, 6, tzinfo=UTC)  # Moscow 09:00
POOL = (
    Riddle("r1", "Загадка один", ("а", "б", "в"), 1),
    Riddle("r2", "Загадка два", ("г", "д", "е"), 2),
    Riddle("r3", "Загадка три", ("ж", "з", "и"), 3),
)
RIDDLES = replace(CONTENT, riddles=POOL)


class One(random.Random):
    """Quota 1, every day flies, time at the window start."""

    def random(self):
        return 0.0

    def randrange(self, *args):
        return 0

    def choice(self, seq):
        return seq[0]


class Two(One):
    def choice(self, seq):
        return seq[-1]


class Sender:
    def __init__(self):
        self.sent = []
        self.edits = []
        self.fail_for = set()
        self.ambiguous_for = set()
        self.next_id = 100

    async def send_riddle(self, chat_id, record):
        if chat_id in self.fail_for:
            raise TelegramBadRequest(
                method=SendMessage(chat_id=chat_id, text="x"), message="Bad Request: chat not found"
            )
        if chat_id in self.ambiguous_for:
            raise RuntimeError("response lost")
        self.sent.append((chat_id, record))
        self.next_id += 1
        return self.next_id

    async def mark_riddle_closed(self, chat_id, message_id, text):
        self.edits.append((chat_id, message_id, text))


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "db")
    s.enable_chat(CHAT, MONDAY, "Europe/Moscow")
    yield s
    s.close()


async def tick(store, at, sender, rng=None, content=RIDDLES):
    await scheduler.tick(store, FixedClock(at), rng or One(2), sender, content)


def open_record(store, at=MONDAY, rng=None):
    return riddles.open_riddle(store, FixedClock(at), CHAT, rng or random.Random(1), POOL, "Гена")


async def test_week_quota_chosen_once_and_survives_restart(tmp_path):
    path = tmp_path / "db"
    s = Store(path)
    s.enable_chat(CHAT, MONDAY, "Europe/Moscow")
    sender = Sender()
    await tick(s, MONDAY, sender, Two(1))
    assert s.get_riddle_week(CHAT, "2026-11-02") == 2
    s.close()
    s = Store(path)
    await tick(s, MONDAY, sender, One(1))
    assert s.get_riddle_week(CHAT, "2026-11-02") == 2
    s.close()


async def test_full_weeks_random_days_quota_and_restart(tmp_path):
    for seed in range(10):
        path = tmp_path / f"db-{seed}"
        s = Store(path)
        s.enable_chat(CHAT, MONDAY, "Europe/Moscow")
        sender, rng = Sender(), random.Random(seed)
        days_used = []
        for day in range(14):
            at = MONDAY + timedelta(days=day)
            await tick(s, at, sender, rng)
            plan = s.riddle_plan(CHAT, at.date().isoformat())
            s.close()
            s = Store(path)
            if plan.planned_at:
                await tick(s, plan.planned_at, sender, rng)
                await tick(s, plan.planned_at, sender, rng)
                days_used.append(
                    plan.planned_at.astimezone(ZoneInfo("Europe/Moscow")).date().isoformat()
                )
        assert len(sender.sent) == len(days_used)
        assert len(set(days_used)) == len(days_used)  # at most one riddle per local day
        week1 = s.get_riddle_week(CHAT, "2026-11-02")
        week2 = s.get_riddle_week(CHAT, "2026-11-09")
        assert week1 in (1, 2) and week2 in (1, 2)
        assert len(sender.sent) == week1 + week2
        assert s.riddle_count(CHAT, MONDAY, MONDAY + timedelta(days=7)) == week1
        s.close()


async def test_quota_two_fires_two_days_but_not_same_day(store):
    sender = Sender()
    await tick(store, MONDAY, sender, Two(1))
    await tick(store, MONDAY + timedelta(hours=1), sender, Two(1))
    assert len(sender.sent) == 1
    await tick(store, MONDAY + timedelta(days=1), sender, Two(1))
    assert len(sender.sent) == 2
    await tick(store, MONDAY + timedelta(days=2), sender, Two(1))
    assert len(sender.sent) == 2  # quota exhausted
    assert store.riddle_plan(CHAT, (MONDAY + timedelta(days=2)).date().isoformat()).status == (
        "skipped"
    )


async def test_last_day_clamped_probability_and_no_debt(store):
    sender = Sender()
    store.set_paused_until(CHAT, MONDAY + timedelta(days=6))
    for day in range(6):
        await tick(store, MONDAY + timedelta(days=day), sender, Two(1))
    assert not sender.sent
    sunday = MONDAY + timedelta(days=6)
    await tick(store, sunday, sender, Two(1))
    assert len(sender.sent) == 1  # remaining 2 / days 1 clamps to certainty, but one per day
    await tick(store, MONDAY + timedelta(days=7), sender, Two(1))
    assert len(sender.sent) == 2  # new week, new quota; the lost one is not owed
    assert store.get_riddle_week(CHAT, "2026-11-09") == 2


async def test_pause_and_quiet_skip_without_debt(store):
    sender = Sender()
    store.set_paused_until(CHAT, MONDAY + timedelta(hours=2))
    await tick(store, MONDAY, sender)
    await tick(store, MONDAY + timedelta(hours=3), sender)
    assert not sender.sent  # the day's plan is already skipped
    for day in range(1, 7):
        await tick(store, MONDAY + timedelta(days=day), sender)
    assert len(sender.sent) == 1


async def test_quiet_window_delays_plan_until_allowed(store):
    sender = Sender()
    store.set_quiet_hours(CHAT, 23, 15)
    await tick(store, MONDAY, sender)  # 09:00 local, window opens at 15:00
    assert not sender.sent
    plan = store.riddle_plan(CHAT, "2026-11-02")
    assert plan.status == "pending" and plan.planned_at == MONDAY + timedelta(hours=6)
    await tick(store, MONDAY + timedelta(hours=6), sender)
    assert len(sender.sent) == 1


async def test_no_window_skips_day(store):
    sender = Sender()
    store.set_quiet_hours(CHAT, 10, 9)  # window 09:00-10:00 only
    await tick(store, MONDAY + timedelta(hours=1, minutes=30), sender)  # 10:30 local
    assert not sender.sent
    assert store.riddle_plan(CHAT, "2026-11-02").status == "skipped"


async def test_answer_is_silent_and_single(store):
    record = open_record(store)
    clock = FixedClock(MONDAY + timedelta(minutes=1))
    correct = record.correct
    assert riddles.answer(store, clock, CHAT, record.id, 1, "Anna", correct) is (
        riddles.AnswerOutcome.ACCEPTED
    )
    assert store.balance(CHAT, 1) == 0  # nothing awarded before close
    assert (
        store._conn.execute("SELECT COUNT(*) FROM points_ledger WHERE reason='riddle'").fetchone()[
            0
        ]
        == 0
    )
    assert riddles.answer(store, clock, CHAT, record.id, 1, "Anna", correct) is (
        riddles.AnswerOutcome.ALREADY
    )
    wrong = 1 if correct != 1 else 2
    assert riddles.answer(store, clock, CHAT, record.id, 2, "Boris", wrong) is (
        riddles.AnswerOutcome.ACCEPTED
    )
    assert riddles.answer(store, clock, CHAT, record.id, 3, "Cara", 4) is (
        riddles.AnswerOutcome.BAD_OPTION
    )
    assert riddles.answer(store, clock, OTHER, record.id, 4, "Dan", correct) is (
        riddles.AnswerOutcome.NO_RIDDLE
    )
    assert riddles.answer(store, clock, CHAT, 999, 5, "Eve", correct) is (
        riddles.AnswerOutcome.NO_RIDDLE
    )


async def test_close_awards_only_correct_and_edits_once(store):
    sender = Sender()
    await tick(store, MONDAY, sender)
    record = store.current_open_riddle(CHAT)
    clock = FixedClock(MONDAY + timedelta(minutes=1))
    correct = record.correct
    wrong = 1 if correct != 1 else 2
    riddles.answer(store, clock, CHAT, record.id, 1, "Anna", correct)
    riddles.answer(store, clock, CHAT, record.id, 2, "Boris", wrong)
    riddles.answer(store, clock, CHAT, record.id, 3, "Cara", correct)
    await tick(store, MONDAY + timedelta(minutes=16), sender)
    assert store.balance(CHAT, 1) == 2
    assert store.balance(CHAT, 2) == 0
    assert store.balance(CHAT, 3) == 2
    rows = store._conn.execute(
        "SELECT user_id, delta, ref_id FROM points_ledger WHERE reason='riddle'"
    ).fetchall()
    assert {(r["user_id"], r["delta"], r["ref_id"]) for r in rows} == {
        (1, 2, record.id),
        (3, 2, record.id),
    }
    assert store.get_riddle(record.id).status == "closed"
    assert len(sender.edits) == 1
    text = sender.edits[0][2]
    assert record.options[correct - 1] in text
    assert "Anna" in text and "Cara" in text
    assert "Boris" not in text
    await tick(store, MONDAY + timedelta(minutes=17), sender)
    assert len(sender.edits) == 1
    assert store.balance(CHAT, 1) == 2


async def test_close_with_no_answers_and_all_wrong(store):
    sender = Sender()
    await tick(store, MONDAY, sender, Two(1))
    record = store.current_open_riddle(CHAT)
    await tick(store, MONDAY + timedelta(minutes=16), sender, Two(1))
    assert "Никто не ответил" in sender.edits[0][2]
    clock = FixedClock(MONDAY + timedelta(days=1, minutes=1))
    await tick(store, MONDAY + timedelta(days=1), sender, Two(1))
    record2 = store.current_open_riddle(CHAT)
    wrong = 1 if record2.correct != 1 else 2
    riddles.answer(store, clock, CHAT, record2.id, 1, "Anna", wrong)
    await tick(store, MONDAY + timedelta(days=1, minutes=16), sender, Two(1))
    assert "Никто не угадал" in sender.edits[-1][2]
    assert (
        store._conn.execute("SELECT COUNT(*) FROM points_ledger WHERE reason='riddle'").fetchone()[
            0
        ]
        == 0
    )
    assert record.id != record2.id


async def test_restart_after_window_rejects_stale_taps(store):
    record = open_record(store)
    clock = FixedClock(MONDAY + timedelta(minutes=1))
    riddles.answer(store, clock, CHAT, record.id, 1, "Anna", record.correct)
    late = FixedClock(MONDAY + timedelta(minutes=20))
    assert riddles.answer(store, late, CHAT, record.id, 2, "Boris", record.correct) is (
        riddles.AnswerOutcome.CLOSED
    )
    assert len(store.riddle_answers_of(CHAT, record.id)) == 1
    assert store.balance(CHAT, 1) == 2  # the early answer was awarded at close
    assert store.balance(CHAT, 2) == 0
    assert store.current_open_riddle(CHAT) is None


async def test_explicit_send_failure_rolls_back_and_retries_same_content(store):
    sender = Sender()
    sender.fail_for.add(CHAT)
    await tick(store, MONDAY, sender)
    assert store.current_open_riddle(CHAT) is None
    assert store.riddle_count(CHAT, MONDAY, MONDAY + timedelta(days=7)) == 0
    assert store.riddle_plan(CHAT, "2026-11-02").status == "pending"
    deck = store.get_riddle_deck(CHAT)
    sender.fail_for.clear()
    await tick(store, MONDAY + timedelta(minutes=1), sender)
    assert len(sender.sent) == 1
    assert sender.sent[0][1].riddle_id == deck.remaining[0]
    assert store.riddle_reservation(CHAT) is None
    assert store.riddle_plan(CHAT, "2026-11-02").status == "fired"


async def test_ambiguous_send_answer_confirms_delivery(store):
    sender = Sender()
    sender.ambiguous_for.add(CHAT)
    await tick(store, MONDAY, sender)
    record = store.current_open_riddle(CHAT)
    assert record is not None and record.message_id is None
    assert store.riddle_reservation(CHAT) is not None
    sender.ambiguous_for.clear()
    clock = FixedClock(MONDAY + timedelta(minutes=1))
    assert riddles.answer(store, clock, CHAT, record.id, 1, "Anna", record.correct) is (
        riddles.AnswerOutcome.ACCEPTED
    )
    assert store.riddle_reservation(CHAT) is None
    assert store.riddle_plan(CHAT, "2026-11-02").status == "fired"
    await tick(store, MONDAY + timedelta(minutes=2), sender)
    assert not sender.sent  # no second publication
    await tick(store, MONDAY + timedelta(minutes=16), sender)
    assert store.balance(CHAT, 1) == 2


async def test_ambiguous_send_without_answers_rolls_back_and_retries(store):
    sender = Sender()
    sender.ambiguous_for.add(CHAT)
    await tick(store, MONDAY, sender)
    first = store.current_open_riddle(CHAT)
    await tick(store, MONDAY + timedelta(seconds=130), sender)  # retry is ambiguous again
    assert len(sender.sent) == 0
    second = store.current_open_riddle(CHAT)
    assert second.id == first.id  # the retry reopens the same row, as arrivals do
    assert second.riddle_id == first.riddle_id
    assert second.text == first.text
    assert second.options == first.options
    assert store.riddle_reservation(CHAT)["uncertain_prior"] == 1
    # An explicit refusal after an uncertain attempt must not delete the possibly-delivered row.
    sender.ambiguous_for.clear()
    sender.fail_for.add(CHAT)
    await tick(store, MONDAY + timedelta(seconds=260), sender)
    assert store.get_riddle(first.id) is not None
    assert store.riddle_reservation(CHAT) is not None
    # Once the channel works, the same content finally goes out.
    sender.fail_for.clear()
    await tick(store, MONDAY + timedelta(seconds=390), sender)
    assert len(sender.sent) == 1
    assert sender.sent[0][1].riddle_id == first.riddle_id
    assert store.riddle_reservation(CHAT) is None


async def test_deck_no_repeats_cycle_boundary_and_content_changes(store, tmp_path):
    rng = random.Random(7)
    deck = None
    seen = []
    for _ in range(3):
        chosen, deck = riddles.draw(rng, deck, POOL)
        seen.append(chosen.id)
    assert sorted(seen) == ["r1", "r2", "r3"]
    chosen, deck = riddles.draw(rng, deck, POOL)
    assert chosen.id != seen[-1]
    store.save_riddle_deck(CHAT, deck)
    reopened = Store(tmp_path / "db")
    assert reopened.get_riddle_deck(CHAT) == deck
    reopened.close()
    smaller = (POOL[0], POOL[1])
    deck = RiddleDeck(["r3", "gone"], "r2")
    chosen, deck = riddles.draw(rng, deck, smaller)
    assert chosen.id in ("r1", "r2")  # removed ids skipped, exhausted remainder starts a new cycle
    assert "gone" not in deck.remaining and "r3" not in deck.remaining
    restored = riddles.restore(deck, "r2", "r1")
    assert restored.remaining[0] == "r2" and restored.last_riddle_id == "r1"


async def test_open_waits_for_open_riddle_and_reservation(store):
    sunday = MONDAY - timedelta(days=1)
    record = open_record(store, at=sunday)
    assert (
        riddles.open_riddle(
            store, FixedClock(sunday + timedelta(minutes=1)), CHAT, random.Random(2), POOL, "Гена"
        )
        is None
    )
    sender = Sender()
    sender.ambiguous_for.add(CHAT)
    await tick(store, MONDAY, sender, Two(1))
    # Yesterday's expired riddle closed; today's opened with an unresolved reservation.
    assert store.get_riddle(record.id).status == "closed"
    assert store.riddle_reservation(CHAT) is not None
    assert (
        riddles.open_riddle(
            store, FixedClock(MONDAY + timedelta(minutes=1)), CHAT, random.Random(3), POOL, "Гена"
        )
        is None
    )


async def test_migration_moves_riddle_state_and_upgrade_is_idempotent(tmp_path):
    path = tmp_path / "db"
    s = Store(path)
    s.enable_chat(CHAT, MONDAY, "Europe/Moscow")
    sender = Sender()
    await tick(s, MONDAY, sender)
    record = s.current_open_riddle(CHAT)
    riddles.answer(s, FixedClock(MONDAY), CHAT, record.id, 1, "Anna", record.correct)
    assert s.migrate_chat(CHAT, OTHER)
    assert s.get_riddle_week(OTHER, "2026-11-02") == 1
    assert s.get_riddle_week(CHAT, "2026-11-02") is None
    assert s.riddle_plan(OTHER, "2026-11-02").status == "fired"
    assert s.current_open_riddle(OTHER).id == record.id
    assert s.riddle_answers_of(OTHER, record.id)[0].name == "Anna"
    assert s.get_riddle_deck(OTHER) is not None
    s.close()
    again = Store(path)
    again.close()


async def test_app_wires_riddles_and_isolates_failure(store, monkeypatch):
    from pigeon import app

    calls = []

    async def quiet(*args):
        pass

    async def failing(*args):
        calls.append("riddles")
        raise RuntimeError("riddles down")

    monkeypatch.setattr(app.arrivals, "tick", quiet)
    monkeypatch.setattr(app.courier, "tick", quiet)
    monkeypatch.setattr(app.fortunes, "tick", quiet)
    monkeypatch.setattr(app.riddles, "tick", failing)
    await app._scheduler_pass(store, FixedClock(MONDAY), random.Random(1), Sender(), CONTENT)
    assert calls == ["riddles"]

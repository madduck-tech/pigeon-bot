import random
from datetime import UTC, datetime, timedelta

import pytest

from pigeon.clock import FixedClock
from pigeon.repo.store import PigeonDeck, Store
from pigeon.services import game


@pytest.mark.parametrize("source", ["manual", "auto"])
@pytest.mark.parametrize("restart", [False, True])
@pytest.mark.parametrize("next_special", ["adult", "capped"])
def test_reservation_prevents_late_rollback_and_recovers(tmp_path, source, restart, next_special):
    path = tmp_path / "bot.sqlite"
    now = datetime(2026, 12, 4, 12, tzinfo=UTC)
    clock = FixedClock(now)
    store = Store(path)
    store.enable_chat(-1, now, "UTC")
    store.set_adult_enabled(-1, True)
    store.save_pigeon_deck(-1, PigeonDeck(["adult", "normal", next_special], "normal"))
    first = game.arrive(store, clock, -1, source=source, rng=random.Random(1), reserve_send=True)
    attempt = store.arrival_reservation(-1)["attempt_id"]
    assert first.pigeon_type == "adult"
    clock.set(now + timedelta(seconds=119))
    assert game.arrive(store, clock, -1, rng=random.Random(1), reserve_send=True) is None
    if restart:
        store.close()
        store = Store(path)
    clock.set(now + timedelta(seconds=120))
    second = game.arrive(store, clock, -1, rng=random.Random(1), reserve_send=True)
    assert second.pigeon_type == "adult"
    assert second.id == first.id
    assert (second.pigeon_name, second.intro, second.type_state) == (
        first.pigeon_name,
        first.intro,
        first.type_state,
    )
    assert not game.confirm_arrival(store, -1, first.id, 123, attempt)
    assert store.get_pigeon_deck(-1) == PigeonDeck(["normal", next_special], "adult")
    store.close()


def test_reservation_recovers_action_as_delivery(tmp_path):
    now = datetime(2026, 12, 4, 12, tzinfo=UTC)
    clock = FixedClock(now)
    store = Store(tmp_path / "bot.sqlite")
    store.enable_chat(-1, now, "UTC")
    event = game.arrive(store, clock, -1, rng=random.Random(1), reserve_send=True)
    assert game.hit(store, clock, -1, event.id, 10, "B") == game.HitOutcome.HIT
    clock.set(now + timedelta(seconds=120))
    assert game.recover_reservation(store, -1, clock)
    assert store.get_event(event.id) is not None
    assert store.arrival_reservation(-1) is None
    store.close()


def test_adult_disabled_before_retry_converts_returned_adult(tmp_path):
    now = datetime(2026, 12, 4, 12, tzinfo=UTC)
    clock = FixedClock(now)
    store = Store(tmp_path / "bot.sqlite")
    store.enable_chat(-1, now, "UTC")
    store.set_adult_enabled(-1, True)
    store.save_pigeon_deck(-1, PigeonDeck(["adult", "normal"], "normal"))
    game.arrive(store, clock, -1, rng=random.Random(1), reserve_send=True)
    store.set_adult_enabled(-1, False)
    clock.set(now + timedelta(seconds=120))
    event = game.arrive(store, clock, -1, rng=random.Random(1), reserve_send=True)
    assert event.pigeon_type == "normal"
    assert store.get_pigeon_deck(-1) == PigeonDeck(["normal"], "normal")
    store.close()


def test_retry_preserves_identity_at_deck_boundary(tmp_path):
    now = datetime(2026, 12, 4, 12, tzinfo=UTC)
    clock = FixedClock(now)
    store = Store(tmp_path / "bot.sqlite")
    store.enable_chat(-1, now, "UTC")
    store.set_adult_enabled(-1, True)
    store.save_pigeon_deck(-1, PigeonDeck(["adult"], "normal"))
    old = game.arrive(store, clock, -1, rng=random.Random(1), reserve_send=True)
    old_attempt = store.arrival_reservation(-1)["attempt_id"]
    clock.set(now + timedelta(seconds=120))
    retry = game.arrive(store, clock, -1, rng=random.Random(3), reserve_send=True)
    attempt = store.arrival_reservation(-1)["attempt_id"]
    assert retry.id == old.id
    assert retry.type_state == old.type_state
    assert not game.delete_unsent_event(store, -1, old.id, old_attempt)
    assert game.confirm_arrival(store, -1, retry.id, 100, attempt)
    clock.set(now + timedelta(minutes=18))
    next_event = game.arrive(store, clock, -1, rng=random.Random(7), reserve_send=True)
    assert next_event.pigeon_type != "adult"
    store.close()


def test_confirmation_and_plan_update_roll_back_together(tmp_path, monkeypatch):
    now = datetime(2026, 12, 4, 12, tzinfo=UTC)
    clock = FixedClock(now)
    store = Store(tmp_path / "bot.sqlite")
    store.enable_chat(-1, now, "UTC")
    store.save_plan(-1, "2026-12-04", now, "pending")
    event = game.arrive(store, clock, -1, source="auto", rng=random.Random(1), reserve_send=True)
    attempt = store.arrival_reservation(-1)["attempt_id"]

    def fail(*args):
        raise RuntimeError("plan write failed")

    monkeypatch.setattr(store, "finish_pending_plan", fail)
    with pytest.raises(RuntimeError, match="plan write failed"):
        game.confirm_arrival(store, -1, event.id, 100, attempt)
    assert store.get_event(event.id).message_id is None
    assert store.arrival_reservation(-1)["attempt_id"] == attempt
    assert store.get_plan(-1, "2026-12-04").status == "pending"
    store.close()


@pytest.mark.parametrize("source", ["manual", "auto"])
@pytest.mark.parametrize("restart", [False, True])
def test_definite_rejection_of_retry_keeps_uncertain_first_message_live(tmp_path, source, restart):
    now = datetime(2026, 12, 4, 12, tzinfo=UTC)
    clock = FixedClock(now)
    path = tmp_path / "bot.sqlite"
    store = Store(path)
    store.enable_chat(-1, now, "UTC")
    first = game.arrive(store, clock, -1, source=source, rng=random.Random(1), reserve_send=True)
    clock.set(now + timedelta(seconds=120))
    retry = game.arrive(store, clock, -1, source=source, rng=random.Random(2), reserve_send=True)
    assert retry.id == first.id
    attempt = store.arrival_reservation(-1)["attempt_id"]
    assert not game.delete_unsent_event(store, -1, retry.id, attempt)
    if restart:
        store.close()
        store = Store(path)
    assert store.get_event(first.id) is not None
    assert game.hit(store, clock, -1, first.id, 10, "B") == game.HitOutcome.HIT
    clock.set(now + timedelta(seconds=240))
    assert game.recover_reservation(store, -1, clock)
    assert store.get_event(first.id) is not None
    assert store.arrival_reservation(-1) is None
    store.close()


def test_expired_unknown_arrival_stays_live_until_retry_is_opened(tmp_path):
    now = datetime(2026, 12, 4, 12, tzinfo=UTC)
    clock = FixedClock(now)
    store = Store(tmp_path / "bot.sqlite")
    store.enable_chat(-1, now, "UTC")
    first = game.arrive(store, clock, -1, rng=random.Random(1), reserve_send=True)
    clock.set(now + timedelta(seconds=120))
    assert game.recover_reservation(store, -1, clock)
    assert store.get_event(first.id) is not None
    assert (
        game.arrive(
            store, clock, -1, rng=random.Random(1), reserve_send=True, can_open=lambda: False
        )
        is None
    )
    assert game.hit(store, clock, -1, first.id, 10, "B") == game.HitOutcome.HIT
    store.close()

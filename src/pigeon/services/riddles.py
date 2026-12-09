"""Pigeon mail: riddle open, answer, close and send reservation (ADR-0024). No aiogram here."""

from __future__ import annotations

import json
import random
import uuid
from collections.abc import Callable
from datetime import datetime, timedelta
from enum import Enum
from zoneinfo import ZoneInfo

from pigeon.clock import Clock
from pigeon.content import Riddle
from pigeon.render import texts
from pigeon.repo.store import RiddleDeck, RiddleRecord, Store

RIDDLE_WINDOW = timedelta(minutes=15)
RIDDLE_SEND_TIMEOUT = 90
RIDDLE_RESERVATION = timedelta(seconds=120)
RIDDLE_POINTS = 2


class AnswerOutcome(Enum):
    ACCEPTED = "accepted"
    ALREADY = "already"
    CLOSED = "closed"
    NO_RIDDLE = "no_riddle"
    BAD_OPTION = "bad_option"


class RiddleState(Enum):
    OPEN = "open"
    CLOSED = "closed"
    NO_RIDDLE = "no_riddle"


def draw(
    rng: random.Random, deck: RiddleDeck | None, riddles: tuple[Riddle, ...]
) -> tuple[Riddle, RiddleDeck]:
    """Next riddle of the chat's deck: no repeats until exhausted, new cycle skips the last id."""
    by_id = {r.id: r for r in riddles}
    remaining = [x for x in (deck.remaining if deck else []) if x in by_id]
    last = deck.last_riddle_id if deck else None
    if not remaining:
        remaining = sorted(by_id)
        rng.shuffle(remaining)
        if len(remaining) > 1 and remaining[0] == last:
            remaining[0], remaining[1] = remaining[1], remaining[0]
    chosen = remaining.pop(0)
    return by_id[chosen], RiddleDeck(remaining, chosen)


def restore(deck: RiddleDeck, riddle_id: str, previous: str | None) -> RiddleDeck:
    return RiddleDeck([riddle_id, *deck.remaining], previous)


def result_text(store: Store, record: RiddleRecord) -> str:
    return texts.riddle_result(
        record.pigeon_name,
        record.text,
        record.options,
        record.correct,
        store.riddle_answers_of(record.chat_id, record.id),
    )


def live_riddle(
    store: Store, clock: Clock, chat_id: int, row_id: int
) -> tuple[RiddleState, RiddleRecord | None]:
    """Whether the riddle is open for this chat. Closes it (and awards) once its window passed."""
    record = store.get_riddle(row_id)
    if record is None or record.chat_id != chat_id:
        return RiddleState.NO_RIDDLE, None
    now = clock.now()
    if record.status == "open" and now >= record.closes_at:
        store.close_riddle(record.id, now, RIDDLE_POINTS)
        return RiddleState.CLOSED, None
    if record.status != "open":
        return RiddleState.CLOSED, None
    return RiddleState.OPEN, record


def open_riddle(
    store: Store,
    clock: Clock,
    chat_id: int,
    rng: random.Random,
    riddles: tuple[Riddle, ...],
    name: str,
    reserve_send: bool = False,
    can_open: Callable[[], bool] | None = None,
) -> RiddleRecord | None:
    """Open the next riddle. None while another one is open or a send reservation is pending."""
    now = clock.now()
    with store.transaction():
        if can_open is not None and not can_open():
            return None
        if not _recover_reservation(store, chat_id, now):
            return None
        current = store.current_open_riddle(chat_id)
        if current is not None:
            if now < current.closes_at:
                return None
            store.close_riddle(current.id, now, RIDDLE_POINTS)
        old_deck = store.get_riddle_deck(chat_id)
        previous = old_deck.last_riddle_id if old_deck else None
        chosen, deck = draw(rng, old_deck, riddles)
        store.save_riddle_deck(chat_id, deck)
        retry = store.take_riddle_retry(chat_id)
        if retry is not None and retry["riddle_id"] != chosen.id:
            retry = None
        if retry is not None:
            riddle_id = retry["riddle_id"]
            pigeon_name = retry["pigeon_name"]
            text = retry["text"]
            options = json.loads(retry["options_json"])
            correct = retry["correct"]
        else:
            riddle_id, pigeon_name, text = chosen.id, name, chosen.text
            options, correct = list(chosen.options), chosen.answer
        row_id = store.open_riddle(
            chat_id,
            riddle_id,
            pigeon_name,
            text,
            options,
            correct,
            now,
            now + RIDDLE_WINDOW,
            retry["riddle_row_id"] if retry is not None else None,
        )
        if reserve_send:
            store.reserve_riddle(
                chat_id,
                row_id,
                now + RIDDLE_RESERVATION,
                previous,
                uuid.uuid4().hex,
                retry is not None,
            )
    record = store.get_riddle(row_id)
    assert record is not None
    return record


def answer(
    store: Store,
    clock: Clock,
    chat_id: int,
    row_id: int,
    user_id: int,
    name: str,
    option: int,
) -> AnswerOutcome:
    """One silent answer per user per riddle; correctness stays hidden until close."""
    state, record = live_riddle(store, clock, chat_id, row_id)
    if state is RiddleState.NO_RIDDLE:
        return AnswerOutcome.NO_RIDDLE
    if state is RiddleState.CLOSED or record is None:
        return AnswerOutcome.CLOSED
    if option not in (1, 2, 3):
        return AnswerOutcome.BAD_OPTION
    store.upsert_member(chat_id, user_id, name)
    with store.transaction():
        current = store.get_riddle(record.id)
        assert current is not None
        now = clock.now()
        # A restart can deliver stale taps before the scheduler pass: re-check the window here.
        if current.status != "open" or now >= current.closes_at:
            store.close_riddle(current.id, now, RIDDLE_POINTS)
            return AnswerOutcome.CLOSED
        if not store.add_riddle_answer(chat_id, current.id, user_id, option, now):
            return AnswerOutcome.ALREADY
        _confirm_action(store, current)
    return AnswerOutcome.ACCEPTED


def _recover_reservation(store: Store, chat_id: int, now: datetime) -> bool:
    reservation = store.riddle_reservation(chat_id)
    if reservation is None:
        return True
    if now < datetime.fromisoformat(reservation["expires_at"]):
        return False
    record = store.get_riddle(reservation["riddle_row_id"])
    if record is not None and store.riddle_has_answers(chat_id, record.id):
        _confirm_action(store, record)
        return True
    if record is not None and store.delete_unsent_riddle(chat_id, record.id):
        store.save_riddle_retry(record)
        deck = store.get_riddle_deck(chat_id)
        if deck is not None:
            store.save_riddle_deck(
                chat_id, restore(deck, record.riddle_id, reservation["previous_riddle_id"])
            )
    store.clear_riddle_reservation(chat_id, reservation["riddle_row_id"])
    return True


def _confirm_action(store: Store, record: RiddleRecord) -> None:
    chat = store.get_chat(record.chat_id)
    if chat is not None:
        local_date = record.opened_at.astimezone(ZoneInfo(chat.timezone)).date().isoformat()
        store.finish_pending_riddle_plan(record.chat_id, local_date, "fired")
    store.clear_riddle_reservation(record.chat_id, record.id)


def recover_reservation(store: Store, chat_id: int, clock: Clock) -> bool:
    with store.transaction():
        reservation = store.riddle_reservation(chat_id)
        if reservation is None:
            return True
        if clock.now() < datetime.fromisoformat(reservation["expires_at"]):
            return False
        record = store.get_riddle(reservation["riddle_row_id"])
        if record is not None and store.riddle_has_answers(chat_id, record.id):
            _confirm_action(store, record)
        return True


def confirm_riddle_action(store: Store, chat_id: int, row_id: int, attempt: str) -> bool:
    with store.transaction():
        reservation = store.riddle_reservation(chat_id)
        record = store.get_riddle(row_id)
        if (
            reservation is None
            or reservation["riddle_row_id"] != row_id
            or reservation["attempt_id"] != attempt
            or record is None
            or not store.riddle_has_answers(chat_id, row_id)
        ):
            return False
        _confirm_action(store, record)
        return True


def confirm_riddle(store: Store, chat_id: int, row_id: int, message_id: int, attempt: str) -> bool:
    with store.transaction():
        if not store.clear_riddle_reservation(chat_id, row_id, attempt):
            return False
        store.set_riddle_message(row_id, message_id)
        record = store.get_riddle(row_id)
        if record is not None:
            _confirm_action(store, record)
        return True


def delete_unsent_riddle(
    store: Store, chat_id: int, row_id: int, attempt: str | None = None
) -> bool:
    """Delete an unseen riddle and restore its deck draw in the same transaction."""
    with store.transaction():
        record = store.get_riddle(row_id)
        if record is None or record.chat_id != chat_id:
            return False
        reservation = store.riddle_reservation(chat_id)
        if attempt is not None and (reservation is None or reservation["attempt_id"] != attempt):
            return False
        if reservation is not None and reservation["uncertain_prior"]:
            return False
        if store.has_newer_riddle(chat_id, row_id):
            return False
        previous = (
            reservation["previous_riddle_id"]
            if reservation is not None and reservation["riddle_row_id"] == row_id
            else store.previous_riddle_id(chat_id, row_id)
        )
        if not store.delete_unsent_riddle(chat_id, row_id):
            return False
        deck = store.get_riddle_deck(chat_id)
        if deck is not None:
            store.save_riddle_deck(chat_id, restore(deck, record.riddle_id, previous))
        store.clear_riddle_reservation(chat_id, row_id)
        return True

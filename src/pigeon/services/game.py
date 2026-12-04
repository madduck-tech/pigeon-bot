"""Core mechanics: arrival, hit, trophy, closing. No aiogram imports here."""

from __future__ import annotations

import random
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum
from zoneinfo import ZoneInfo

from pigeon.clock import Clock
from pigeon.content import Content
from pigeon.render import texts
from pigeon.repo.store import Event, Store
from pigeon.services import adult, hit_outcomes, pigeon_types, weekly

ARRIVAL_WINDOW = timedelta(minutes=15)
ARRIVAL_SEND_TIMEOUT = 90
ARRIVAL_RESERVATION = timedelta(seconds=120)
HIT_POINTS = 1


class NotEnabled(Exception):
    """The chat has not run /setup yet."""


class HitOutcome(Enum):
    HIT = "hit"
    ALREADY = "already"
    CLOSED = "closed"
    NO_EVENT = "no_event"
    BAD_AREA = "bad_area"


class EventState(Enum):
    OPEN = "open"
    CLOSED = "closed"
    NO_EVENT = "no_event"


@dataclass(frozen=True)
class Visitor:
    """The pigeon the dovecote releases: a name and the phrase it arrives with."""

    name: str = texts.PIGEON_NAME
    intro: str = texts.ARRIVAL_INTRO


DEFAULT_VISITOR = Visitor()


def pick_visitor(rng: random.Random, content: Content) -> Visitor:
    return Visitor(rng.choice(content.names), rng.choice(content.arrivals))


def arrival_text(store: Store, event: Event, now=None, quests=()) -> str:
    body = texts.arrival(
        event.pigeon_name or texts.PIGEON_NAME,
        event.intro or texts.ARRIVAL_INTRO,
        store.shoos_of(event.chat_id, event.id),
        store.hit_count(event.id),
        event.pigeon_type,
        store.actions_of(event.chat_id, event.id),
        adult.target(event) if event.pigeon_type == "adult" else None,
    )
    quest = weekly.label(weekly.current(store, event.chat_id, now or event.opened_at, quests))
    return body + ("\n\n" + quest if quest else "")


def flown_text(store: Store, event: Event, now=None, quests=()) -> str:
    body = texts.flown(
        event.pigeon_name or texts.PIGEON_NAME,
        store.shoos_of(event.chat_id, event.id),
        store.hit_count(event.id),
        event.pigeon_type,
    )
    quest = weekly.label(weekly.current(store, event.chat_id, now or event.opened_at, quests))
    return body + ("\n\n" + quest if quest else "")


def live_event(
    store: Store, clock: Clock, chat_id: int, event_id: int
) -> tuple[EventState, Event | None]:
    """Whether an arrival is still open for this chat. Closes it if its window has passed."""
    event = store.get_event(event_id)
    if event is None or event.chat_id != chat_id:
        return EventState.NO_EVENT, None
    if event.status == "open" and clock.now() >= event.closes_at:
        store.close_event(event.id)
        return EventState.CLOSED, None
    if event.status != "open":
        return EventState.CLOSED, None
    return EventState.OPEN, event


def arrive(
    store: Store,
    clock: Clock,
    chat_id: int,
    visitor: Visitor = DEFAULT_VISITOR,
    source: str = "manual",
    rng: random.Random | None = None,
    dove_names: tuple[str, ...] = (),
    reserve_send: bool = False,
    can_open: Callable[[], bool] | None = None,
) -> Event | None:
    """Open a new arrival. Returns None if a pigeon is already sitting in this chat.

    source is 'manual' (an admin ran /arrive) or 'auto' (the scheduler planned it).
    Only 'auto' arrivals consume the weekly budget; a manual game suppresses today's auto.
    """
    if not store.is_enabled(chat_id):
        raise NotEnabled(chat_id)
    now = clock.now()
    with store.transaction():
        if can_open is not None and not can_open():
            return None
        if not _recover_reservation(store, chat_id, now):
            return None
        current = store.current_open_event(chat_id)
        if current is not None:
            if now < current.closes_at:
                return None
            store.close_event(current.id)
        pigeon_type = "normal"
        previous = None
        if rng is not None:
            chat = store.get_chat(chat_id)
            assert chat is not None
            old_deck = store.get_pigeon_deck(chat_id)
            previous = old_deck.last_type if old_deck else None
            pigeon_type, deck = pigeon_types.draw(rng, old_deck, chat.adult_enabled)
            store.save_pigeon_deck(chat_id, deck)
        retry = store.take_arrival_retry(chat_id)
        if retry is not None and retry["pigeon_type"] != pigeon_type:
            retry = None
        if retry is not None:
            visitor = Visitor(retry["pigeon_name"], retry["intro"])
        elif pigeon_type == "adult" and dove_names and rng is not None:
            # A dove is female: her name comes from content/doves.yaml, not the pigeon list.
            visitor = Visitor(rng.choice(dove_names), visitor.intro)
        window = timedelta(minutes=5) if pigeon_type == "golden" else ARRIVAL_WINDOW
        type_state = (
            retry["type_state"]
            if retry is not None
            else adult.initial_state(rng)
            if pigeon_type == "adult" and rng
            else "{}"
        )
        event_id = store.open_event(
            chat_id,
            now,
            now + window,
            source,
            visitor.name,
            visitor.intro,
            pigeon_type,
            type_state,
            retry["event_id"] if retry is not None else None,
        )
        if reserve_send:
            store.reserve_arrival(
                chat_id,
                event_id,
                now + ARRIVAL_RESERVATION,
                previous,
                uuid.uuid4().hex,
                retry is not None,
            )
    event = store.get_event(event_id)
    assert event is not None
    return event


def _recover_reservation(store: Store, chat_id: int, now: datetime) -> bool:
    reservation = store.arrival_reservation(chat_id)
    if reservation is None:
        return True
    if now < datetime.fromisoformat(reservation["expires_at"]):
        return False
    event = store.get_event(reservation["event_id"])
    if event is not None and store.event_has_actions(chat_id, event.id):
        _confirm_action(store, event)
        return True
    if event is not None and store.delete_unsent_event(chat_id, event.id):
        store.save_arrival_retry(event)
        deck = store.get_pigeon_deck(chat_id)
        if deck is not None:
            store.save_pigeon_deck(
                chat_id, pigeon_types.restore(deck, event.pigeon_type, reservation["previous_type"])
            )
    store.clear_arrival_reservation(chat_id, reservation["event_id"])
    return True


def _confirm_action(store: Store, event: Event) -> None:
    if event.source == "auto":
        chat = store.get_chat(event.chat_id)
        if chat is not None:
            local_date = event.opened_at.astimezone(ZoneInfo(chat.timezone)).date().isoformat()
            store.finish_pending_plan(event.chat_id, local_date, "fired")
    store.clear_arrival_reservation(event.chat_id, event.id)


def confirm_arrival_action(store: Store, chat_id: int, event_id: int, attempt: str) -> bool:
    with store.transaction():
        reservation = store.arrival_reservation(chat_id)
        event = store.get_event(event_id)
        if (
            reservation is None
            or reservation["event_id"] != event_id
            or reservation["attempt_id"] != attempt
            or event is None
            or not store.event_has_actions(chat_id, event_id)
        ):
            return False
        _confirm_action(store, event)
        return True


def recover_reservation(store: Store, chat_id: int, clock: Clock) -> bool:
    with store.transaction():
        reservation = store.arrival_reservation(chat_id)
        if reservation is None:
            return True
        if clock.now() < datetime.fromisoformat(reservation["expires_at"]):
            return False
        event = store.get_event(reservation["event_id"])
        if event is not None and store.event_has_actions(chat_id, event.id):
            _confirm_action(store, event)
        return True


def confirm_arrival(
    store: Store, chat_id: int, event_id: int, message_id: int, attempt: str
) -> bool:
    with store.transaction():
        if not store.clear_arrival_reservation(chat_id, event_id, attempt):
            return False
        store.set_event_message(event_id, message_id)
        event = store.get_event(event_id)
        if event is not None:
            _confirm_action(store, event)
        return True


def delete_unsent_event(
    store: Store, chat_id: int, event_id: int, attempt: str | None = None
) -> bool:
    """Delete an unseen arrival and restore its draw in the same transaction."""
    with store.transaction():
        event = store.get_event(event_id)
        if event is None or event.chat_id != chat_id:
            return False
        reservation = store.arrival_reservation(chat_id)
        if attempt is not None and (reservation is None or reservation["attempt_id"] != attempt):
            return False
        if reservation is not None and reservation["uncertain_prior"]:
            return False
        # A legacy, unreserved event cannot safely be rewound past a later draw.
        if store.has_newer_event(chat_id, event_id):
            return False
        deck = store.get_pigeon_deck(chat_id)
        previous = (
            reservation["previous_type"]
            if reservation is not None and reservation["event_id"] == event_id
            else store.previous_pigeon_type(chat_id, event_id)
        )
        if not store.delete_unsent_event(chat_id, event_id):
            return False
        if deck is not None:
            store.save_pigeon_deck(chat_id, pigeon_types.restore(deck, event.pigeon_type, previous))
        store.clear_arrival_reservation(chat_id, event_id)
        return True


def hit(
    store: Store,
    clock: Clock,
    chat_id: int,
    event_id: int,
    user_id: int,
    name: str,
    rng: random.Random | None = None,
    lines: dict[str, tuple[str, ...]] | None = None,
    quests=(),
    area: str | None = None,
) -> HitOutcome:
    """Register a hit by a user on an arrival. One hit per user per arrival.

    The first hit on an arrival also takes the trophy (Золотой плевок) for that user.
    """
    state, event = live_event(store, clock, chat_id, event_id)
    if state is EventState.NO_EVENT:
        return HitOutcome.NO_EVENT
    if state is EventState.CLOSED or event is None:
        return HitOutcome.CLOSED
    is_adult = event.pigeon_type == "adult"
    if is_adult != (area is not None) or (area is not None and area not in adult.AREAS):
        return HitOutcome.BAD_AREA
    now = clock.now()
    store.upsert_member(chat_id, user_id, name)
    # Serialize reading the shared type state with saving the attempt.
    with store.transaction():
        current = store.get_event(event.id)
        assert current is not None
        if is_adult:
            success = area == adult.target(current)
            outcome = hit_outcomes.Outcome.NORMAL if success else hit_outcomes.Outcome.MISS
            points = int(success)
            if rng is not None and lines is not None:
                reaction = rng.choice(lines[outcome])
            else:
                reaction = texts.HIT_FALLBACK if success else texts.MISS_FALLBACK
            result = hit_outcomes.Result(outcome, points, reaction)
        elif rng is not None and lines is not None:
            result = hit_outcomes.roll(rng, lines, current.pigeon_type, current.type_state != "{}")
        else:
            result = hit_outcomes.Result(hit_outcomes.Outcome.NORMAL, 1, texts.HIT_FALLBACK)
        if not store.add_hit(
            chat_id, event.id, user_id, now, result.points, result.outcome, result.reaction
        ):
            return HitOutcome.ALREADY
        if is_adult and result.points > 0:
            adult.assign_gift(store, chat_id, event.id, user_id)
    weekly.check(store, chat_id, event_id, now, quests)
    points = result.points
    if points > 0 and store.hit_count(event.id) == 1:
        store.set_trophy(chat_id, user_id, name, now)
    return HitOutcome.HIT

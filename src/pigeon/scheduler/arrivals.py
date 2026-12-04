"""Automatic arrivals: at most one per chat per local day, on random days of the week.

Restart-safe: the plan lives in the database. Each tick re-reads it, so a restart never
double-fires and never loses a day's plan.
"""

from __future__ import annotations

import asyncio
import logging
import random
from datetime import datetime, timedelta
from typing import Protocol
from zoneinfo import ZoneInfo

from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramMigrateToChat

from pigeon.budget import limits
from pigeon.clock import Clock
from pigeon.content import Content
from pigeon.repo.store import ArrivalPlan, ChatSettings, Event, Store
from pigeon.scheduler.rights import InsufficientRights, check_rights
from pigeon.services import achievements, game, weekly

log = logging.getLogger("pigeon.scheduler")


class ArrivalSender(Protocol):
    async def send_arrival(self, chat_id: int, event: Event) -> int:
        """Post an arrival message and return its message_id."""
        ...

    async def mark_flown(self, chat_id: int, message_id: int, text: str) -> None:
        """Replace the arrival message with this text and remove its buttons."""
        ...


def _plan_today(
    store: Store, rng: random.Random, chat: ChatSettings, local_now: datetime
) -> ArrivalPlan:
    local_date = local_now.date().isoformat()
    tz = local_now.tzinfo
    if not limits.flies_today(store, rng, chat.chat_id, local_now):
        store.save_plan(chat.chat_id, local_date, None, "skipped")
        return ArrivalPlan(chat.chat_id, local_date, None, "skipped")

    start, end = limits.plan_window(local_now, chat.quiet_start, chat.quiet_end)
    minutes_left = int((end - start).total_seconds() // 60)
    if minutes_left <= 0:
        store.save_plan(chat.chat_id, local_date, None, "skipped")
        return ArrivalPlan(chat.chat_id, local_date, None, "skipped")

    offset = rng.randrange(minutes_left)
    planned_at = (start + timedelta(minutes=offset)).astimezone(tz)
    store.save_plan(chat.chat_id, local_date, planned_at, "pending")
    return ArrivalPlan(chat.chat_id, local_date, planned_at, "pending")


async def _tick_chat(
    store: Store,
    clock: Clock,
    rng: random.Random,
    sender: ArrivalSender,
    content: Content,
    chat: ChatSettings,
) -> None:
    chat_id = chat.chat_id
    now = clock.now()
    local_now = now.astimezone(ZoneInfo(chat.timezone))

    reserved = not game.recover_reservation(store, chat_id, clock)

    # 1. Close an arrival whose window has passed, and mark its message as flown.
    event = store.current_open_event(chat_id)
    if not store.arrival_reservation(chat_id) and event is not None and now >= event.closes_at:
        store.close_event(event.id)
        if event.message_id is not None:
            await check_rights(
                sender.mark_flown(
                    chat_id, event.message_id, game.flown_text(store, event, now, content.quests)
                )
            )
        event = None

    # mark_flown yields to concurrent handlers: refresh time, settings and event.
    now = clock.now()
    chat = store.get_chat(chat_id)
    if chat is None or not store.is_enabled(chat_id):
        return
    local_now = now.astimezone(ZoneInfo(chat.timezone))
    event = store.current_open_event(chat_id)

    # 2. Make today's plan once. The trophy is held with no events at all, so it is checked here.
    local_date = local_now.date().isoformat()
    plan = store.get_plan(chat_id, local_date)
    if plan is None:
        achievements.check_trophy_holders(store, chat_id, now)
        with store.transaction():
            plan = store.get_plan(chat_id, local_date)
            if plan is None:
                plan = _plan_today(store, rng, chat, local_now)

    if reserved or not game.recover_reservation(store, chat_id, clock):
        return
    plan = store.get_plan(chat_id, local_date)
    event = store.current_open_event(chat_id)
    if store.arrival_reservation(chat_id) is not None:
        event = None

    # 3. Fire the plan when its time has come.
    if plan.status != "pending" or plan.planned_at is None or now < plan.planned_at:
        return
    if (
        event is not None
        and event.source == "auto"
        and (
            event.message_id is not None
            or store.hit_count(event.id)
            or store.shoos_of(chat_id, event.id)
        )
    ):
        store.finish_pending_plan(chat_id, local_date, "fired")
        return
    # A plan that comes due in quiet hours (after a restart) or during a pause is dropped.
    if not limits.can_publish(chat, now):
        store.finish_pending_plan(chat_id, local_date, "skipped")
        return
    # A completed manual game also replaces a plan made before that game started.
    if store.has_manual_event_since(chat_id, limits.local_day_start_utc(local_now)):
        store.finish_pending_plan(chat_id, local_date, "skipped")
        return
    # A send still awaiting Telegram may fail and delete the event. Keep the plan retryable.
    if event is not None and event.source == "manual" and event.message_id is None:
        return
    # A delivered arrival in progress blocks the planned one for the day.
    if event is not None:
        store.finish_pending_plan(chat_id, local_date, "skipped")
        return

    def still_due() -> bool:
        latest = store.get_chat(chat_id)
        if latest is None or not store.is_enabled(chat_id):
            return False
        current_time = clock.now()
        local_time = current_time.astimezone(ZoneInfo(latest.timezone))
        if local_time.date().isoformat() != local_date:
            return False
        current_plan = store.get_plan(chat_id, local_date)
        return bool(
            current_plan is not None
            and current_plan.status == "pending"
            and current_plan.planned_at is not None
            and current_time >= current_plan.planned_at
            and limits.can_publish(latest, current_time)
            and not store.has_manual_event_since(chat_id, limits.local_day_start_utc(local_time))
        )

    arrival = game.arrive(
        store,
        clock,
        chat_id,
        game.pick_visitor(rng, content),
        source="auto",
        rng=rng,
        dove_names=content.dove_names,
        reserve_send=True,
        can_open=still_due,
    )
    if arrival is None:
        return
    attempt = store.arrival_reservation(chat_id)["attempt_id"]
    try:
        message_id = await asyncio.wait_for(
            check_rights(sender.send_arrival(chat_id, arrival)), timeout=game.ARRIVAL_SEND_TIMEOUT
        )
    except (TelegramBadRequest, TelegramForbiddenError, TelegramMigrateToChat, InsufficientRights):
        game.delete_unsent_event(store, chat_id, arrival.id, attempt)
        raise
    except Exception:
        if game.confirm_arrival_action(store, chat_id, arrival.id, attempt):
            return
        raise
    else:
        if not game.confirm_arrival(store, chat_id, arrival.id, message_id, attempt):
            return
    log.info("chat %s: automatic arrival %s", chat_id, arrival.id)


async def tick(
    store: Store,
    clock: Clock,
    rng: random.Random,
    sender: ArrivalSender,
    content: Content,
) -> None:
    """Run one pass over every enabled chat. A failure in one chat does not stop the others."""
    for chat in store.enabled_chats():
        try:
            weekly.ensure(store, chat.chat_id, clock.now(), content.quests, rng)
            await _tick_chat(store, clock, rng, sender, content, chat)
        except (TelegramForbiddenError, InsufficientRights):
            store.disable_chat(chat.chat_id)
            log.warning(
                "chat %s: Telegram access forbidden or insufficient rights; chat disabled",
                chat.chat_id,
            )
        except TelegramMigrateToChat as exc:
            # Safety net for a migration whose service message the bot never received.
            log.warning("chat %s moved to %s", chat.chat_id, exc.migrate_to_chat_id)
            store.migrate_chat(chat.chat_id, exc.migrate_to_chat_id)
        except Exception:
            log.exception("chat %s: scheduler tick failed", chat.chat_id)

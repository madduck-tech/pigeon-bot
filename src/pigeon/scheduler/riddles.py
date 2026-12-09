"""Pigeon mail: one or two riddles per local week on random days, own quota (ADR-0024).

Restart-safe: the week's quota and each day's plan live in the database.
"""

from __future__ import annotations

import asyncio
import logging
import random
from datetime import datetime, timedelta
from typing import Protocol

from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramMigrateToChat

from pigeon.budget import limits
from pigeon.clock import Clock
from pigeon.content import Content
from pigeon.repo.store import ArrivalPlan, ChatSettings, RiddleRecord, Store
from pigeon.scheduler.rights import InsufficientRights, check_rights
from pigeon.services import riddles as riddle_service
from pigeon.services import weekly

log = logging.getLogger("pigeon.riddles")


class RiddleSender(Protocol):
    async def send_riddle(self, chat_id: int, record: RiddleRecord) -> int:
        """Post the riddle message and return its message_id."""
        ...

    async def mark_riddle_closed(self, chat_id: int, message_id: int, text: str) -> None:
        """Replace the riddle message with its result and remove the buttons."""
        ...


def _plan_today(
    store: Store, rng: random.Random, chat: ChatSettings, local_now: datetime, quota: int
) -> ArrivalPlan:
    local_date = local_now.date().isoformat()
    _, week_start, week_end = weekly.bounds(local_now, chat.timezone)
    remaining = quota - store.riddle_count(chat.chat_id, week_start, week_end)
    day_start = limits.local_day_start_utc(local_now)
    planned = None
    if remaining > 0 and not store.riddle_opened_since(chat.chat_id, day_start):
        start, end = limits.plan_window(local_now, chat.quiet_start, chat.quiet_end)
        days_left = 7 - local_now.weekday()
        if start < end and rng.random() < min(1.0, remaining / days_left):
            # Leave a full minute for the 30-second scheduler; in the last partial minute fire now.
            minutes = int((end - start).total_seconds() // 60)
            planned = start + timedelta(minutes=rng.randrange(minutes) if minutes else 0)
    status = "pending" if planned else "skipped"
    store.save_riddle_plan(chat.chat_id, local_date, planned, status)
    return ArrivalPlan(chat.chat_id, local_date, planned, status)


async def _tick_chat(
    store: Store,
    clock: Clock,
    rng: random.Random,
    sender: RiddleSender,
    content: Content,
    chat: ChatSettings,
) -> None:
    chat_id = chat.chat_id
    now = clock.now()
    local_now = limits.chat_local(chat, now)

    reserved = not riddle_service.recover_reservation(store, chat_id, clock)

    # 1. Close a riddle whose window passed: award points, then edit the message (best-effort).
    record = store.current_open_riddle(chat_id)
    if not store.riddle_reservation(chat_id) and record is not None and now >= record.closes_at:
        store.close_riddle(record.id, now, riddle_service.RIDDLE_POINTS)
        if record.message_id is not None:
            await check_rights(
                sender.mark_riddle_closed(
                    chat_id, record.message_id, riddle_service.result_text(store, record)
                )
            )
        record = None

    # mark_riddle_closed yields to concurrent handlers: refresh time and settings.
    now = clock.now()
    chat = store.get_chat(chat_id)
    if chat is None or not store.is_enabled(chat_id):
        return
    local_now = limits.chat_local(chat, now)

    # 2. Choose the week's quota once, then make today's plan once.
    week_key, _, _ = weekly.bounds(now, chat.timezone)
    quota = store.get_riddle_week(chat_id, week_key)
    if quota is None:
        with store.transaction():
            quota = store.get_riddle_week(chat_id, week_key)
            if quota is None:
                quota = rng.choice((1, 2))
                store.save_riddle_week(chat_id, week_key, quota)
    local_date = local_now.date().isoformat()
    plan = store.riddle_plan(chat_id, local_date)
    if plan is None:
        with store.transaction():
            plan = store.riddle_plan(chat_id, local_date)
            if plan is None:
                plan = _plan_today(store, rng, chat, local_now, quota)

    if reserved or not riddle_service.recover_reservation(store, chat_id, clock):
        return
    plan = store.riddle_plan(chat_id, local_date)
    record = store.current_open_riddle(chat_id)
    if store.riddle_reservation(chat_id) is not None:
        record = None

    # 3. Fire the plan when its time has come.
    if plan.status != "pending" or plan.planned_at is None or now < plan.planned_at:
        return
    if record is not None:
        if record.message_id is not None or store.riddle_has_answers(chat_id, record.id):
            store.finish_pending_riddle_plan(chat_id, local_date, "fired")
        return
    # A plan that comes due in quiet hours (after a restart) or during a pause is dropped.
    if not limits.can_publish(chat, now):
        store.finish_pending_riddle_plan(chat_id, local_date, "skipped")
        return

    def still_due() -> bool:
        latest = store.get_chat(chat_id)
        if latest is None or not store.is_enabled(chat_id):
            return False
        current_time = clock.now()
        local_time = limits.chat_local(latest, current_time)
        if local_time.date().isoformat() != local_date:
            return False
        current_plan = store.riddle_plan(chat_id, local_date)
        # No quota re-check here: an unconfirmed reserved row still counts, and the rollback
        # that frees it happens inside open_riddle, after this guard (as in arrivals).
        return bool(
            current_plan is not None
            and current_plan.status == "pending"
            and current_plan.planned_at is not None
            and current_time >= current_plan.planned_at
            and limits.can_publish(latest, current_time)
        )

    record = riddle_service.open_riddle(
        store,
        clock,
        chat_id,
        rng,
        content.riddles,
        rng.choice(content.names),
        reserve_send=True,
        can_open=still_due,
    )
    if record is None:
        return
    attempt = store.riddle_reservation(chat_id)["attempt_id"]
    try:
        message_id = await asyncio.wait_for(
            check_rights(sender.send_riddle(chat_id, record)),
            timeout=riddle_service.RIDDLE_SEND_TIMEOUT,
        )
    except (TelegramBadRequest, TelegramForbiddenError, TelegramMigrateToChat, InsufficientRights):
        riddle_service.delete_unsent_riddle(store, chat_id, record.id, attempt)
        raise
    except Exception:
        if riddle_service.confirm_riddle_action(store, chat_id, record.id, attempt):
            return
        raise
    else:
        if not riddle_service.confirm_riddle(store, chat_id, record.id, message_id, attempt):
            return
    log.info("chat %s: riddle %s", chat_id, record.id)


async def tick(
    store: Store,
    clock: Clock,
    rng: random.Random,
    sender: RiddleSender,
    content: Content,
) -> None:
    """One pass over every enabled chat. A failure in one chat does not stop the others."""
    if not content.riddles:
        return
    for chat in store.enabled_chats():
        try:
            await _tick_chat(store, clock, rng, sender, content, chat)
        except (TelegramForbiddenError, InsufficientRights):
            store.disable_chat(chat.chat_id)
            log.warning(
                "chat %s: Telegram access forbidden or insufficient rights; chat disabled",
                chat.chat_id,
            )
        except TelegramMigrateToChat as exc:
            store.migrate_chat(chat.chat_id, exc.migrate_to_chat_id)
        except Exception:
            log.exception("chat %s: riddle tick failed", chat.chat_id)

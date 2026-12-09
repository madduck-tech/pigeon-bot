"""Pigeon mail: production scheduler send, real button taps, silent accept, close edit."""

from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta

from pigeon.clock import FixedClock
from pigeon.content import load_content
from pigeon.render import texts
from pigeon.repo.store import Store
from pigeon.scheduler import riddles as riddle_scheduler
from pigeon.services import riddles
from pigeon.telegram.messages import TelegramArrivalSender
from tools.stand.harness import REPO, Stand

DESCRIPTION = (
    "weekly-quota scheduler send with three riddle buttons, silent single answer through real "
    "callback routing, bad option, close edit naming winners, restart, pause and /help disclosure"
)


class One(random.Random):
    """Quota 1, every day flies, time at the window start."""

    def random(self):
        return 0.0

    def randrange(self, *args):
        return 0

    def choice(self, seq):
        return seq[0]


async def run(stand: Stand) -> None:
    content = load_content(REPO / "content")
    store, chat = stand.store, stand.config.chat_id
    base = datetime(2026, 11, 2, 6, tzinfo=UTC)  # Monday, Moscow 09:00
    clock = FixedClock(base)
    store.enable_chat(chat, base, "Europe/Moscow")
    sender = TelegramArrivalSender(stand.bot, store, clock, content.quests)

    step = await stand.run(
        "riddles: production scheduler publishes the week's riddle",
        lambda: riddle_scheduler.tick(store, clock, One(1), sender, content),
    )
    calls = step.sent()
    step.check("exactly one accepted sendMessage", len(calls) == 1, len(calls))
    record = store.current_open_riddle(chat)
    step.check("riddle persisted open", record is not None and record.status == "open")
    if calls and record is not None:
        call = calls[0]
        shown = (call.get("result") or {}).get("text", "")
        markup = call["params"].get("reply_markup") or {}
        buttons = [b for row in markup.get("inline_keyboard", []) for b in row]
        step.check("three answer buttons", len(buttons) == 3, len(buttons))
        step.check(
            "callback data fits 64 bytes",
            all(len(b["callback_data"].encode("utf-8")) <= 64 for b in buttons),
        )
        step.check(
            "buttons address this riddle in order",
            all(
                b["callback_data"] == f"pg:riddle:{record.id}:{i}" for i, b in enumerate(buttons, 1)
            ),
        )
        step.check("HTML mode", call["params"].get("parse_mode") == "HTML")
        step.check("riddle text shown", record.text.splitlines()[0] in shown)
        step.check("window hint shown", "15 минут" in shown)
        entities = {e.get("type") for e in (call.get("result") or {}).get("entities", [])}
        step.check("no mentions or links", entities <= {"bold", "italic"}, sorted(entities))

    step = await stand.run(
        "riddles: repeated scheduler tick",
        lambda: riddle_scheduler.tick(store, clock, One(1), sender, content),
    )
    step.expect_no_call("sendMessage")

    reopened = Store(stand.run_dir / "reopen.db")
    store._conn.backup(reopened._conn)
    try:
        rclock = FixedClock(base + timedelta(minutes=1))
        rsender = TelegramArrivalSender(stand.bot, reopened, rclock, content.quests)
        step = await stand.run(
            "riddles: restart same day",
            lambda: riddle_scheduler.tick(reopened, rclock, One(1), rsender, content),
        )
        step.expect_no_call("sendMessage")
        step.check("open riddle survives reopen", reopened.current_open_riddle(chat) is not None)
    finally:
        reopened.close()

    # Taps go through the dispatcher's real clock: open a riddle near the actual now.
    now = datetime.now(UTC).replace(second=0, microsecond=0)
    live = riddles.open_riddle(
        store, FixedClock(now), chat, random.Random(5), content.riddles, "Гена"
    )

    async def deliver():
        message_id = await sender.send_riddle(chat, live)
        store.set_riddle_message(live.id, message_id)

    step = await stand.run("riddles: deliver a tappable riddle", deliver)
    sent = step.sent()
    step.check("one accepted send", len(sent) == 1, len(sent))
    if not sent:
        return
    message = sent[0]["result"]

    step = await stand.tap(
        "riddles: correct answer accepted silently",
        stand.admin,
        message,
        f"pg:riddle:{live.id}:{live.correct}",
    )
    answers = step.calls_of("answerCallbackQuery")
    step.check("exactly one toast", len(answers) == 1, len(answers))
    step.check(
        "silent accept toast",
        bool(answers) and answers[0]["params"].get("text") == texts.RIDDLE_ACCEPTED,
    )
    step.check("no points before close", store.balance(chat, stand.config.admin_id) == 0)
    step.expect_no_call("editMessageText")

    step = await stand.tap(
        "riddles: repeat answer refused",
        stand.admin,
        message,
        f"pg:riddle:{live.id}:{live.correct}",
    )
    answers = step.calls_of("answerCallbackQuery")
    step.check(
        "already-answered toast",
        bool(answers) and answers[0]["params"].get("text") == texts.RIDDLE_ALREADY,
    )

    wrong = 1 if live.correct != 1 else 2
    step = await stand.tap(
        "riddles: wrong answer accepted silently too",
        stand.member,
        message,
        f"pg:riddle:{live.id}:{wrong}",
    )
    answers = step.calls_of("answerCallbackQuery")
    step.check(
        "silent accept for the wrong option",
        bool(answers) and answers[0]["params"].get("text") == texts.RIDDLE_ACCEPTED,
    )

    step = await stand.tap(
        "riddles: unknown option refused without spending the attempt",
        stand.member,
        message,
        f"pg:riddle:{live.id}:9",
    )
    answers = step.calls_of("answerCallbackQuery")
    step.check(
        "bad-option toast",
        bool(answers) and answers[0]["params"].get("text") == texts.RIDDLE_BAD_OPTION,
    )
    step.check(
        "attempt not spent by the bad option",
        len(store.riddle_answers_of(chat, live.id)) == 2,
    )

    close_clock = FixedClock(now + timedelta(minutes=16))
    csender = TelegramArrivalSender(stand.bot, store, close_clock, content.quests)
    step = await stand.run(
        "riddles: production close edits the result",
        lambda: riddle_scheduler.tick(store, close_clock, One(1), csender, content),
    )
    step.expect_edit(message["message_id"])
    edits = [c for c in step.calls_of("editMessageText") if c.get("ok")]
    text = edits[0]["params"].get("text", "") if edits else ""
    step.check("correct option in the result", live.options[live.correct - 1] in text)
    step.check("winner named without a ping", "Админ" in text)
    step.check("wrong answerer not named as a winner", "Гость" not in text)
    step.check(
        "no keyboard after close", bool(edits) and edits[0]["params"].get("reply_markup") is None
    )
    step.check("points awarded at close", store.balance(chat, stand.config.admin_id) == 2)
    step.check("wrong answer earns nothing", store.balance(chat, stand.config.member_id) == 0)

    step = await stand.tap(
        "riddles: tap after close refused",
        stand.admin,
        message,
        f"pg:riddle:{live.id}:{live.correct}",
    )
    answers = step.calls_of("answerCallbackQuery")
    step.check(
        "closed toast",
        bool(answers) and answers[0]["params"].get("text") == texts.RIDDLE_CLOSED,
    )
    # The handler re-edits the already-final result; production ignores the identical edit (§2).
    for call in step.calls_of("editMessageText"):
        if not call.get("ok") and "message is not modified" in str(call.get("error", "")):
            call["expected_error"] = "identical re-edit after close, ignored by design §2"

    store.set_paused_until(chat, base + timedelta(days=8))
    step = await stand.run(
        "riddles adverse: paused next week skips the day",
        lambda: riddle_scheduler.tick(
            store, FixedClock(base + timedelta(days=7)), One(1), sender, content
        ),
    )
    step.expect_no_call("sendMessage")
    plan = store.riddle_plan(chat, (base + timedelta(days=7)).date().isoformat())
    step.check("day skipped in persisted state", plan is not None and plan.status == "skipped")
    store.set_paused_until(chat, None)

    step = await stand.command("riddles: help discloses the rubric", stand.admin, "/help")
    step.expect_sent(texts.help_text())
    step.check(
        "help mentions riddles and stored answers",
        "загадку" in texts.help_text() and "варианты ответов на загадки" in texts.help_text(),
    )

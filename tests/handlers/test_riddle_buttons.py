"""Real aiogram routing for the riddle buttons: API calls stop at a fake session."""

import random
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from aiogram import Bot, Dispatcher
from aiogram.client.session.base import BaseSession
from aiogram.methods import AnswerCallbackQuery, EditMessageText, SendMessage
from aiogram.types import CallbackQuery, Chat, Message, Update, User

from pigeon.clock import FixedClock
from pigeon.content import load_content
from pigeon.handlers.pigeon import build_router
from pigeon.render import texts
from pigeon.repo.store import Store
from pigeon.services import riddles
from pigeon.services.usage import Usage
from pigeon.telegram.usage import ButtonUsage

CHAT, OTHER = -1001, -100777
USER, OTHER_USER = 2, 3
NOON = datetime(2026, 11, 2, 9, 0, tzinfo=UTC)
CONTENT = load_content(Path(__file__).resolve().parents[2] / "content")


class FakeSession(BaseSession):
    def __init__(self) -> None:
        super().__init__()
        self.calls = []

    async def close(self) -> None:
        pass

    async def make_request(self, bot, method, timeout=None):
        self.calls.append(method)
        chat = Chat(id=CHAT, type="supergroup")
        if isinstance(method, SendMessage):
            return Message(message_id=901, date=NOON, chat=chat, text=method.text)
        return True

    async def stream_content(self, *args, **kwargs):
        yield b""


class Harness:
    def __init__(self, store: Store, clock: FixedClock) -> None:
        self.store = store
        self.clock = clock
        self.session = FakeSession()
        self.bot = Bot("42:TEST", session=self.session)
        self.dp = Dispatcher()
        self.dp.include_router(build_router(store, clock, CONTENT, random.Random(1)))
        self.update_id = 0

    async def _feed(self, **kwargs) -> None:
        self.update_id += 1
        raw = Update(update_id=self.update_id, **kwargs)
        payload = raw.model_dump(mode="json", exclude_none=True, by_alias=True)
        update = Update.model_validate(payload, context={"bot": self.bot})
        await self.dp.feed_update(self.bot, update)

    async def tap(
        self, data: str, user_id: int = USER, first_name: str = "Boris", chat_id: int = CHAT
    ) -> None:
        query = CallbackQuery(
            id=str(self.update_id + 1),
            from_user=User(id=user_id, is_bot=False, first_name=first_name),
            chat_instance="c",
            data=data,
            message=Message(
                message_id=500, date=NOON, chat=Chat(id=chat_id, type="supergroup"), text="x"
            ),
        )
        await self._feed(callback_query=query)

    async def command(self, text: str, user_id: int = USER) -> None:
        message = Message(
            message_id=self.update_id + 1,
            date=NOON,
            chat=Chat(id=CHAT, type="supergroup"),
            from_user=User(id=user_id, is_bot=False, first_name="Boris"),
            text=text,
            entities=[{"type": "bot_command", "offset": 0, "length": len(text)}],
        )
        await self._feed(message=message)

    def toasts(self) -> list[str]:
        return [c.text for c in self.session.calls if isinstance(c, AnswerCallbackQuery)]

    def edits(self) -> list[EditMessageText]:
        return [c for c in self.session.calls if isinstance(c, EditMessageText)]

    def said(self) -> list[str]:
        return [c.text for c in self.session.calls if isinstance(c, SendMessage)]


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "pigeon.db")
    s.enable_chat(CHAT, NOON, "Europe/Moscow")
    yield s
    s.close()


@pytest.fixture
def clock():
    return FixedClock(NOON)


def open_riddle(store, clock):
    return riddles.open_riddle(store, clock, CHAT, random.Random(1), CONTENT.riddles, "Гена")


async def test_answer_popup_is_silent_and_single(store, clock):
    record = open_riddle(store, clock)
    h = Harness(store, clock)
    await h.tap(f"pg:riddle:{record.id}:{record.correct}")
    assert h.toasts() == [texts.RIDDLE_ACCEPTED]
    assert store.balance(CHAT, USER) == 0
    assert not h.edits()
    await h.tap(f"pg:riddle:{record.id}:{record.correct}")
    assert h.toasts()[-1] == texts.RIDDLE_ALREADY
    assert len(store.riddle_answers_of(CHAT, record.id)) == 1


async def test_bad_option_and_malformed_callbacks(store, clock):
    record = open_riddle(store, clock)
    h = Harness(store, clock)
    for data, expected in [
        (f"pg:riddle:{record.id}:4", texts.RIDDLE_BAD_OPTION),
        (f"pg:riddle:{record.id}:0", texts.RIDDLE_BAD_OPTION),
        (f"pg:riddle:{record.id}:abc", texts.RIDDLE_BAD_OPTION),
        ("pg:riddle:abc:1", texts.HIT_NO_EVENT),
        (f"pg:riddle:{record.id}", texts.HIT_NO_EVENT),
        (f"pg:riddle:{record.id}:1:extra", texts.HIT_NO_EVENT),
        ("pg:riddle::1", texts.HIT_NO_EVENT),
    ]:
        await h.tap(data)
        assert h.toasts()[-1] == expected, data
    assert not store.riddle_has_answers(CHAT, record.id)
    assert len(h.toasts()) == 7  # exactly one answer per callback


async def test_other_chat_and_unknown_riddle_rejected(store, clock):
    record = open_riddle(store, clock)
    h = Harness(store, clock)
    await h.tap(f"pg:riddle:{record.id}:1", chat_id=OTHER)
    assert h.toasts()[-1] == texts.HIT_NO_EVENT
    await h.tap("pg:riddle:999999:1")
    assert h.toasts()[-1] == texts.HIT_NO_EVENT
    assert not store.riddle_has_answers(CHAT, record.id)


async def test_closed_tap_shows_result_without_buttons(store, clock):
    record = open_riddle(store, clock)
    h = Harness(store, clock)
    await h.tap(f"pg:riddle:{record.id}:{record.correct}", first_name="Boris")
    clock.set(NOON + timedelta(minutes=16))
    await h.tap(f"pg:riddle:{record.id}:{record.correct}", user_id=OTHER_USER, first_name="Anna")
    assert h.toasts()[-1] == texts.RIDDLE_CLOSED
    assert len(h.edits()) == 1
    edit = h.edits()[0]
    assert edit.reply_markup is None
    assert record.options[record.correct - 1] in edit.text
    assert "Boris" in edit.text
    assert store.balance(CHAT, USER) == 2
    assert store.balance(CHAT, OTHER_USER) == 0


async def test_help_mentions_riddles_and_stored_answers(store, clock):
    h = Harness(store, clock)
    await h.command("/help")
    assert "загадку" in h.said()[0]
    assert "варианты ответов на загадки" in h.said()[0]


def test_usage_recognizes_riddle_buttons(store, clock):
    record = open_riddle(store, clock)
    usage = ButtonUsage(Usage(store.usage, clock), store)
    assert usage.recognized(SimpleNamespace(data=f"pg:riddle:{record.id}:1"), CHAT)
    assert not usage.recognized(SimpleNamespace(data=f"pg:riddle:{record.id}:9"), CHAT)
    assert not usage.recognized(SimpleNamespace(data=f"pg:riddle:{record.id}:1"), OTHER)
    assert not usage.recognized(SimpleNamespace(data="pg:riddle:999999:1"), CHAT)
    assert not usage.recognized(SimpleNamespace(data=f"pg:riddle:{record.id}"), CHAT)

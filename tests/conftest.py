from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.base import BaseSession
from aiogram.enums import ParseMode
from aiogram.methods import TelegramMethod
from aiogram.types import CallbackQuery, Chat, Document, Message, Update, User

from bot.db import Database
from bot.handlers import admin, catalog, common, tools
from bot.main import seed_if_empty

ROOT = Path(__file__).resolve().parents[1]


class FakeSession(BaseSession):
    def __init__(self) -> None:
        super().__init__()
        self.calls: list[TelegramMethod] = []
        self.message_seq = 1000
        self.download_payload: bytes = b""

    async def close(self) -> None:
        return None

    async def stream_content(self, *args: Any, **kwargs: Any):  # pragma: no cover
        yield self.download_payload

    async def make_request(
        self, bot: Bot, method: TelegramMethod, timeout: int | None = None
    ) -> Any:
        self.calls.append(method)
        name = type(method).__name__
        data: Any = True

        if name == "GetMe":
            data = {"id": 777000, "is_bot": True, "first_name": "VPN Market Test", "username": "vpn_market_test_bot"}
        elif name in {"SendMessage", "EditMessageText", "SendDocument"}:
            self.message_seq += 1
            chat = method.chat_id if hasattr(method, "chat_id") else 1
            text = getattr(method, "text", None) or getattr(method, "caption", "") or ""
            data = {
                "message_id": self.message_seq,
                "date": 1700000000,
                "chat": {"id": chat, "type": "private"},
                "text": text,
            }
        elif name == "GetFile":
            fid = getattr(method, "file_id", "file")
            data = {"file_id": fid, "file_unique_id": fid, "file_path": "documents/test.csv"}

        payload = json.dumps({"ok": True, "result": data}, ensure_ascii=False)
        return self.check_response(bot, method, 200, payload).result


def make_user(user_id: int = 101, name: str = "Тестер", username: str | None = "tester") -> User:
    return User(id=user_id, is_bot=False, first_name=name, username=username)


def make_message_update(user: User, text: str, update_id: int = 1) -> Update:
    return Update(
        update_id=update_id,
        message=Message(
            message_id=update_id,
            date=1700000000,
            chat=Chat(id=user.id, type="private"),
            from_user=user,
            text=text,
        ),
    )


def make_callback_update(user: User, data: str, update_id: int = 2, message_id: int = 500) -> Update:
    msg = Message(
        message_id=message_id,
        date=1700000000,
        chat=Chat(id=user.id, type="private"),
        from_user=user,
        text="предыдущее сообщение",
    )
    return Update(
        update_id=update_id,
        callback_query=CallbackQuery(id=f"cb_{update_id}", from_user=user, chat_instance="ci", message=msg, data=data),
    )


def make_doc_update(user: User, file_id: str = "doc1", filename: str = "catalog.csv", update_id: int = 9) -> Update:
    doc = Document(file_id=file_id, file_unique_id=file_id, file_name=filename, file_size=100)
    return Update(
        update_id=update_id,
        message=Message(
            message_id=update_id,
            date=1700000000,
            chat=Chat(id=user.id, type="private"),
            from_user=user,
            document=doc,
        ),
    )


@pytest.fixture
async def db():
    database = Database(":memory:")
    await database.connect()
    yield database
    await database.close()


@pytest.fixture
async def seeded_db(db):
    await seed_if_empty(db, str(ROOT / "data" / "seed_catalog.json"))
    return db


@pytest.fixture
def fake_session() -> FakeSession:
    return FakeSession()


@pytest.fixture
async def bot(fake_session: FakeSession):
    b = Bot(token="1234567890:AABBccDDeeFFggHHiiJJkkLLmmNNooPP", session=fake_session, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    yield b
    await b.session.close()


@pytest.fixture(scope="session")
def shared_dispatcher():
    dispatcher = Dispatcher()
    dispatcher.include_router(admin.router)
    dispatcher.include_router(common.router)
    dispatcher.include_router(catalog.router)
    dispatcher.include_router(tools.router)
    return dispatcher


@pytest.fixture
async def dp(db, fake_session, shared_dispatcher):
    from aiogram.fsm.storage.memory import MemoryStorage

    from bot.config import Settings

    shared_dispatcher["db"] = db
    shared_dispatcher["settings"] = Settings(admin_ids="900001")
    shared_dispatcher["admin_ids"] = {900001}
    shared_dispatcher["bot_username"] = "vpn_market_test_bot"
    shared_dispatcher.fsm.storage = MemoryStorage()
    return shared_dispatcher

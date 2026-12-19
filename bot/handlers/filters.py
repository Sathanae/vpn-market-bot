from __future__ import annotations

from typing import Any

from aiogram.filters import BaseFilter
from aiogram.types import CallbackQuery, Message, TelegramObject


class IsAdmin(BaseFilter):
    async def __call__(self, event: TelegramObject, **kwargs: Any) -> bool:
        admin_ids: set[int] = kwargs.get("admin_ids", set())
        user = kwargs.get("event_from_user") or getattr(event, "from_user", None)
        return user is not None and user.id in admin_ids


def is_callback_admin(cb: CallbackQuery, admin_ids: set[int]) -> bool:
    return cb.from_user.id in admin_ids


def is_message_admin(msg: Message, admin_ids: set[int]) -> bool:
    return msg.from_user is not None and msg.from_user.id in admin_ids

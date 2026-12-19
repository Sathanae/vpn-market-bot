from __future__ import annotations

from typing import Any

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message, InlineKeyboardButton
from aiogram.utils.keyboard import InlineKeyboardBuilder

IB = InlineKeyboardButton

from bot.db import Database
from bot.services.catalog import (
    TARIFF_SELECT,
    SearchFilter,
    format_compare,
    get_fx_rates,
    get_tariff,
    monthly_price,
)
from bot.utils.text import fmt_money, h


async def safe_edit(
    cb: CallbackQuery, text: str, reply_markup: Any = None
) -> None:
    if cb.message is None:
        return
    try:
        await cb.message.edit_text(text, reply_markup=reply_markup, parse_mode="HTML")
    except TelegramBadRequest as exc:
        if "message is not modified" in str(exc).lower():
            return
        try:
            await cb.message.answer(text, reply_markup=reply_markup, parse_mode="HTML")
        except Exception:
            pass
    except Exception:
        pass


async def safe_answer(msg: Message, text: str, reply_markup: Any = None) -> None:
    await msg.answer(text, reply_markup=reply_markup, parse_mode="HTML")


async def clear_state_keep_data(state: FSMContext) -> None:
    data = await state.get_data()
    await state.clear()
    if data:
        await state.update_data(**data)


async def get_filter(state: FSMContext) -> SearchFilter:
    data = await state.get_data()
    return SearchFilter.from_dict(data.get("flt"))


async def save_filter(state: FSMContext, flt: SearchFilter) -> None:
    await state.update_data(flt=flt.to_dict())


async def get_compare_ids(db: Database, user_id: int) -> set[int]:
    rows = await db.fetchall("SELECT tariff_id FROM compare_items WHERE user_id = ?", (user_id,))
    return {int(r["tariff_id"]) for r in rows}


async def get_compare_count(db: Database, user_id: int) -> int:
    row = await db.fetchone("SELECT COUNT(*) AS cnt FROM compare_items WHERE user_id = ?", (user_id,))
    return int(row["cnt"] if row else 0)


async def get_compare_list(db: Database, user_id: int) -> list[dict[str, Any]]:
    rows = await db.fetchall(
        "SELECT tariff_id FROM compare_items WHERE user_id = ? ORDER BY created_at, tariff_id", (user_id,)
    )
    items = []
    for r in rows:
        t = await get_tariff(db, int(r["tariff_id"]))
        if t is not None:
            items.append(t)
    return items


async def toggle_compare_item(db: Database, user_id: int, tariff_id: int) -> tuple[bool, str]:
    existing = await db.fetchone(
        "SELECT 1 AS x FROM compare_items WHERE user_id = ? AND tariff_id = ?", (user_id, tariff_id)
    )
    if existing:
        await db.execute("DELETE FROM compare_items WHERE user_id = ? AND tariff_id = ?", (user_id, tariff_id))
        return False, "Убрано из сравнения"
    cnt = await get_compare_count(db, user_id)
    if cnt >= 5:
        return False, "Максимум 5 тарифов в сравнении"
    t = await db.fetchone("SELECT id FROM tariffs WHERE id = ?", (tariff_id,))
    if not t:
        return False, "Тариф уже удалён"
    from datetime import UTC, datetime

    await db.execute(
        "INSERT OR IGNORE INTO compare_items (user_id, tariff_id, created_at) VALUES (?, ?, ?)",
        (user_id, tariff_id, datetime.now(UTC).isoformat(timespec="seconds")),
    )
    return True, "Добавлено к сравнению 📊"


async def notify_due_alerts(bot: Bot, alerts: list[dict[str, Any]]) -> int:
    sent = 0
    for a in alerts:
        kb = InlineKeyboardBuilder()
        kb.row(IB(text="💸 Открыть предложение", callback_data=f"buy:{a['tariff_id']}"))
        text = (
            f"🔔 <b>Цена снизилась — {h(a['provider_name'])}</b>\n\n"
            f"Тариф «{h(a['tariff_title'])}» теперь стоит <b>{fmt_money(a['new_price'], a['currency'])}</b> "
            f"(твоя цель: ≤ {fmt_money(a['target_price'], a['currency'])})."
        )
        try:
            await bot.send_message(a["user_id"], text, reply_markup=kb.as_markup(), parse_mode="HTML")
            sent += 1
        except (TelegramForbiddenError, TelegramBadRequest):
            continue
        except Exception:
            continue
    return sent


async def render_compare_text(db: Database, user_id: int) -> str:
    rates = await get_fx_rates(db)
    items = await get_compare_list(db, user_id)
    return format_compare(items, rates)


async def provider_stats(db: Database) -> tuple[int, int]:
    p = await db.fetchone("SELECT COUNT(*) AS cnt FROM providers WHERE is_active = 1")
    t = await db.fetchone("SELECT COUNT(*) AS cnt FROM tariffs WHERE is_active = 1 AND is_trial = 0")
    return int(p["cnt"] if p else 0), int(t["cnt"] if t else 0)


async def favorite_tariffs(db: Database, user_id: int) -> list[dict[str, Any]]:
    rows = await db.fetchall(
        f"""{TARIFF_SELECT}
            JOIN favorites f ON f.tariff_id = t.id
            WHERE f.user_id = ? AND t.is_active = 1 ORDER BY f.created_at DESC""",
        (user_id,),
    )
    return rows

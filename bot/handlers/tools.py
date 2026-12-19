from __future__ import annotations

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message, InlineKeyboardButton
from aiogram.utils.keyboard import InlineKeyboardBuilder

IB = InlineKeyboardButton

from bot.db import Database, utcnow
from bot.handlers.catalog import show_catalog_page, show_provider_card
from bot.handlers.helpers import (
    clear_state_keep_data,
    favorite_tariffs,
    get_compare_list,
    render_compare_text,
    safe_answer,
    safe_edit,
    toggle_compare_item,
)
from bot.handlers.states import AlertForm
from bot.keyboards.inline import compare_view_kb, home_row, simple_list_kb, tariff_card_kb
from bot.services.catalog import format_compare, format_price_history, get_fx_rates, get_tariff, monthly_price
from bot.utils.text import fmt_money, h

router = Router(name="tools")
router.message.filter(F.chat.type == "private")


async def _compare_kb_for(db: Database, user_id: int):
    items = await get_compare_list(db, user_id)
    return items, compare_view_kb(items)


@router.callback_query(F.data == "menu:compare")
async def cb_compare_menu(cb: CallbackQuery, db: Database) -> None:
    await cb.answer()
    items, kb = await _compare_kb_for(db, cb.from_user.id)
    rates = await get_fx_rates(db)
    await safe_edit(cb, format_compare(items, rates), kb)


@router.callback_query(F.data.startswith("adm:"))
async def cb_admin_forbidden(cb: CallbackQuery) -> None:
    """До сюда доходят только коллбэки, не прошедшие IsAdmin в admin.router."""
    await cb.answer("🔒 Кнопка доступна только администратору", show_alert=True)


@router.callback_query(F.data.startswith("cmp:toggle:"))
async def cb_compare_toggle(cb: CallbackQuery, state: FSMContext, db: Database) -> None:
    parts = cb.data.split(":")
    if len(parts) < 4 or not parts[2].isdigit():
        await cb.answer()
        return
    tid = int(parts[2])
    origin = parts[3]

    added, toast = await toggle_compare_item(db, cb.from_user.id, tid)
    await cb.answer(toast, show_alert=not added and "Максимум" in toast)

    if origin == "d":
        screen_t = await get_tariff(db, tid)
        if screen_t and cb.message is not None:
            in_compare = await db.fetchone(
                "SELECT 1 AS x FROM compare_items WHERE user_id = ? AND tariff_id = ?", (cb.from_user.id, tid)
            )
            in_fav = await db.fetchone(
                "SELECT 1 AS x FROM favorites WHERE user_id = ? AND tariff_id = ?", (cb.from_user.id, tid)
            )
            try:
                await cb.message.edit_reply_markup(reply_markup=tariff_card_kb(screen_t, bool(in_compare), bool(in_fav)))
            except TelegramBadRequest:
                pass
    elif origin == "l":
        await show_catalog_page(cb, state, db)
    elif origin == "p":
        t = await get_tariff(db, tid)
        if t:
            await show_provider_card(cb, db, int(t["provider_id"]))
    else:
        items = await get_compare_list(db, cb.from_user.id)
        rates = await get_fx_rates(db)
        await safe_edit(cb, format_compare(items, rates), compare_view_kb(items))


@router.callback_query(F.data == "cmp:clear")
async def cb_compare_clear(cb: CallbackQuery, db: Database) -> None:
    await db.execute("DELETE FROM compare_items WHERE user_id = ?", (cb.from_user.id,))
    await cb.answer("Список сравнения очищен")
    await safe_edit(cb, format_compare([], {}), compare_view_kb([]))


@router.callback_query(F.data == "menu:fav")
async def cb_favorites(cb: CallbackQuery, db: Database) -> None:
    await cb.answer()
    await _send_favorites(cb, db)


async def _send_favorites(cb: CallbackQuery, db: Database) -> None:
    rows = await favorite_tariffs(db, cb.from_user.id)
    if not rows:
        text = "⭐️ <b>Избранное пусто</b>\n\nДобавляй интересные тарифы кнопкой «В избранное» в карточке тарифа."
    else:
        lines = ["⭐️ <b>Твои избранные тарифы</b>", ""]
        for r in rows:
            m = monthly_price(r["price"], r["duration_days"])
            lines.append(f"• {h(r['provider_name'])} — {h(r['title'])}: {fmt_money(r['price'], r['currency'])} за {r['duration_days']} дн. ({fmt_money(m, r['currency'])}/мес)")
        text = "\n".join(lines)
    await safe_edit(cb, text, simple_list_kb(rows, "fav"))


@router.callback_query(F.data.startswith("fav:toggle:"))
async def cb_fav_toggle(cb: CallbackQuery, db: Database) -> None:
    parts = cb.data.split(":")
    tid = parts[2] if len(parts) > 2 and parts[2].isdigit() else None
    if tid is None:
        await cb.answer()
        return
    tid_int = int(tid)
    uid = cb.from_user.id
    exists = await db.fetchone("SELECT 1 AS x FROM favorites WHERE user_id = ? AND tariff_id = ?", (uid, tid_int))
    if exists:
        await db.execute("DELETE FROM favorites WHERE user_id = ? AND tariff_id = ?", (uid, tid_int))
        toast = "Убрано из избранного"
    else:
        await db.execute("INSERT OR IGNORE INTO favorites (user_id, tariff_id, created_at) VALUES (?, ?, ?)", (uid, tid_int, utcnow()))
        toast = "Добавлено в избранное ⭐️"
    await cb.answer(toast)

    t = await get_tariff(db, tid_int)
    if t and cb.message is not None:
        in_compare = await db.fetchone("SELECT 1 AS x FROM compare_items WHERE user_id = ? AND tariff_id = ?", (uid, tid_int))
        now_fav = not bool(exists)
        try:
            await cb.message.edit_reply_markup(reply_markup=tariff_card_kb(t, bool(in_compare), now_fav))
        except TelegramBadRequest:
            pass


@router.callback_query(F.data.startswith("alert:set:"))
async def cb_alert_set(cb: CallbackQuery, state: FSMContext, db: Database) -> None:
    tid = cb.data.rsplit(":", 1)[-1]
    if not tid.isdigit():
        await cb.answer()
        return
    t = await get_tariff(db, int(tid))
    if t is None:
        await cb.answer("Тариф не найден", show_alert=True)
        return
    await state.set_state(AlertForm.waiting_price)
    await state.update_data(alert_tariff_id=int(tid), alert_currency=t["currency"])
    await cb.answer()
    b = InlineKeyboardBuilder()
    b.row(IB(text="❌ Отмена", callback_data=f"tariff:{tid}"))
    await safe_edit(
        cb,
        f"<b>🔔 Уведомление о снижении цены</b>\n\n"
        f"{h(t['provider_name'])} — {h(t['title'])}\n"
        f"Сейчас цена: <b>{fmt_money(t['price'], t['currency'])}</b>.\n\n"
        f"Введи пороговую цену в валюте тарифа (<b>{t['currency']}</b>), например <code>{max(1, round(t['price'] * 0.8, 2))}</code>. "
        "Бот пришлёт сообщение, когда обновлённая цена станет не выше порога.",
        b.as_markup(),
    )


@router.message(AlertForm.waiting_price, F.text, ~F.text.startswith("/"))
async def msg_alert_price(message: Message, state: FSMContext, db: Database) -> None:
    data = await state.get_data()
    tid = data.get("alert_tariff_id")
    currency = data.get("alert_currency", "RUB")
    t = await get_tariff(db, int(tid)) if tid else None
    if t is None or message.from_user is None:
        await clear_state_keep_data(state)
        await message.answer("Тариф больше не доступен. Открой /start.")
        return
    raw = (message.text or "").strip().replace(" ", "").replace(",", ".")
    try:
        target = float(raw)
        if target <= 0:
            raise ValueError
    except ValueError:
        await message.answer(f"Введи положительное число (валюта {currency}), например {round(t['price'] * 0.8, 2)}. /cancel — отмена.")
        return

    await clear_state_keep_data(state)
    if float(t["price"]) <= target:
        b = InlineKeyboardBuilder()
        b.row(IB(text=f"💸 Купить сейчас за {fmt_money(t['price'], currency)}", callback_data=f"buy:{t['id']}"))
        b.row(IB(text="🏠 В меню", callback_data="menu:home"))
        await message.answer(
            f"Сейчас цена уже {fmt_money(t['price'], currency)} — она не выше твоей цели! Можно брать 👇",
            reply_markup=b.as_markup(),
            parse_mode="HTML",
        )
        return

    await db.execute(
        """INSERT INTO price_alerts (user_id, tariff_id, target_price, currency, active, created_at)
           VALUES (?, ?, ?, ?, 1, ?)
           ON CONFLICT(user_id, tariff_id) DO UPDATE SET target_price = excluded.target_price, active = 1""",
        (message.from_user.id, t["id"], target, currency, utcnow()),
    )
    b = InlineKeyboardBuilder()
    b.row(IB(text="⬅️ К тарифу", callback_data=f"tariff:{t['id']}"))
    b.row(IB(text="🔔 Все мои уведомления", callback_data="menu:alerts"))
    await message.answer(
        f"✅ Готово! Следим за «{h(t['provider_name'])} — {h(t['title'])}».\nПришлю уведомление, когда цена опустится до {fmt_money(target, currency)} или ниже (цены обновляются при импорте/синхронизации).",
        reply_markup=b.as_markup(),
        parse_mode="HTML",
    )


async def _render_alerts(db: Database, user_id: int):
    rows = await db.fetchall(
        """SELECT pa.id AS alert_id, pa.target_price, pa.currency, t.id AS tariff_id, t.title, t.price,
                  p.name AS provider_name
           FROM price_alerts pa
           JOIN tariffs t ON t.id = pa.tariff_id
           JOIN providers p ON p.id = t.provider_id
           WHERE pa.user_id = ? AND pa.active = 1
           ORDER BY pa.created_at DESC""",
        (user_id,),
    )
    if not rows:
        text = "🔔 <b>Активных уведомлений нет</b>\n\nОткрой карточку тарифа и нажми «Цена снизится», чтобы получить сообщение о скидке."
    else:
        lines = ["🔔 <b>Твои подписки на снижение цены</b>", ""]
        for r in rows:
            lines.append(f"• {h(r['provider_name'])} — {h(r['title'])}\n  сейчас {fmt_money(r['price'], r['currency'])}, ждём ≤ <b>{fmt_money(r['target_price'], r['currency'])}</b>")
        text = "\n".join(lines)
    return text, simple_list_kb(rows, "alert")


@router.callback_query(F.data == "menu:alerts")
async def cb_alerts_list(cb: CallbackQuery, db: Database) -> None:
    await cb.answer()
    text, kb = await _render_alerts(db, cb.from_user.id)
    await safe_edit(cb, text, kb)


@router.callback_query(F.data.startswith("alert:off:"))
async def cb_alert_off(cb: CallbackQuery, db: Database) -> None:
    aid = cb.data.rsplit(":", 1)[-1]
    if aid.isdigit():
        await db.execute("DELETE FROM price_alerts WHERE id = ? AND user_id = ?", (int(aid), cb.from_user.id))
    await cb.answer("Уведомление отключено")
    text, kb = await _render_alerts(db, cb.from_user.id)
    await safe_edit(cb, text, kb)


@router.callback_query(F.data.startswith("hist:"))
async def cb_history(cb: CallbackQuery, db: Database) -> None:
    await cb.answer()
    tid = cb.data.rsplit(":", 1)[-1]
    if not tid.isdigit():
        return
    text = await format_price_history(db, int(tid))
    b = InlineKeyboardBuilder()
    b.row(IB(text="⬅️ К тарифу", callback_data=f"tariff:{int(tid)}"))
    b.row(IB(text="🏠 В меню", callback_data="menu:home"))
    await safe_edit(cb, text, b.as_markup())


@router.message(AlertForm.waiting_price, ~F.text.startswith("/"))
async def msg_alert_not_text(message: Message) -> None:
    await message.answer("Введи цену числом текстом (например 150). /cancel — отмена.")

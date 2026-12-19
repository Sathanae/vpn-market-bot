from __future__ import annotations

import math
from typing import Any

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message, InlineKeyboardButton
from aiogram.utils.keyboard import InlineKeyboardBuilder

IB = InlineKeyboardButton

from bot.db import Database
from bot.handlers.helpers import (
    clear_state_keep_data,
    get_compare_ids,
    get_filter,
    safe_answer,
    safe_edit,
    save_filter,
)
from bot.handlers.states import FilterForm, SearchForm
from bot.keyboards.inline import (
    buy_handoff_kb,
    catalog_page_kb,
    filter_kb,
    home_row,
    provider_card_kb,
    tariff_card_kb,
)
from bot.services.catalog import (
    DURATION_BUCKETS,
    SORTS,
    SearchFilter,
    count_filtered_tariffs,
    format_filter_summary,
    format_tariff_card,
    get_fx_rates,
    get_provider,
    get_tariff,
    list_providers,
    query_tariffs,
)
from bot.services.referral import build_provider_url, has_ref_link, record_click
from bot.utils.text import devices_label, fmt_money, h, short_button, traffic_label

router = Router(name="catalog")
router.message.filter(F.chat.type == "private")

PER_PAGE = 10


def filter_screen_text(flt: SearchFilter, rates: dict[str, float]) -> str:
    return f"<b>🎛 Фильтры и сортировка</b>\n\n{format_filter_summary(flt, rates)}"


def budget_label(value: float | None) -> str:
    return "любой" if value is None else f"≤ {fmt_money(round(value), 'RUB')}/мес"


async def _catalog_screen(
    db: Database, flt: SearchFilter, rates: dict[str, float], user_id: int, page: int | None = None
) -> tuple[str, InlineKeyboardMarkup, SearchFilter]:
    if page is not None:
        flt.page = max(0, page)
    total = await count_filtered_tariffs(db, flt, rates)
    pages = max(1, math.ceil(total / PER_PAGE))
    if flt.page >= pages:
        flt.page = pages - 1
    offset = flt.page * PER_PAGE
    items = await query_tariffs(db, flt, rates, limit=PER_PAGE, offset=offset)
    cmp_ids = await get_compare_ids(db, user_id)
    kb = catalog_page_kb(items, flt.page, total, PER_PAGE, cmp_ids)
    text = f"<b>🔥 Тарифы VPN-ботов</b> — найдено: <b>{total}</b>\n\n{format_filter_summary(flt, rates)}"
    if not items:
        text += "\n\n😕 По текущим фильтрам ничего не найдено. Сбрось часть фильтров или попробуй другой запрос."
    return text, kb, flt


async def show_catalog_page(cb: CallbackQuery, state: FSMContext, db: Database, page: int | None = None) -> None:
    flt = await get_filter(state)
    rates = await get_fx_rates(db)
    text, kb, flt = await _catalog_screen(db, flt, rates, cb.from_user.id, page)
    await save_filter(state, flt)
    await safe_edit(cb, text, kb)


async def _provider_screen(db: Database, provider_id: int, user_id: int) -> tuple[str, InlineKeyboardMarkup]:
    p = await get_provider(db, provider_id)
    if p is None:
        b = InlineKeyboardBuilder()
        b.row(IB(text="🏠 В меню", callback_data="menu:home"))
        return "Сервис не найден.", b.as_markup()
    rates = await get_fx_rates(db)
    flt = SearchFilter(include_trials=True)
    items = await query_tariffs(db, flt, rates, limit=50, provider_id=provider_id)
    items.sort(key=lambda t: (bool(t["is_trial"]), t["duration_days"], t["price"]))
    cmp_ids = await get_compare_ids(db, user_id)

    badge = "✅ Официальный бот сверен с источником" if p["is_verified"] else "⚠️ Источник проверен владельцем бота"
    lines = [
        f"<b>{h(p['name'])}</b>",
        f"🤖 Бот: @{h(p['bot_username'] or '—')} · {badge}",
    ]
    if p.get("description"):
        lines.append(f"\n{h(p['description'])}")
    if p.get("notes"):
        lines.append(f"\nℹ️ {h(p['notes'])}")
    lines.append("\n<b>Доступные тарифы:</b>")
    for t in items:
        trial = "🧪 " if t["is_trial"] else ""
        lines.append(
            f"• {trial}<b>{h(t['title'])}</b> — {fmt_money(t['price'], t['currency'])} "
            f"за {t['duration_days']} дн. ({fmt_money(t['monthly_native'], t['currency'])}/мес), "
            f"{traffic_label(t['traffic_gb'])}, {devices_label(t['devices'])}"
        )
    if not items:
        lines.append("Тарифы ещё не добавлены в каталог. Актуальный прайс смотри в боте сервиса 👇")
    return "\n".join(lines)[:3900], provider_card_kb(p, items, cmp_ids)


async def show_provider_card(cb: CallbackQuery, db: Database, provider_id: int) -> None:
    text, kb = await _provider_screen(db, provider_id, cb.from_user.id)
    await safe_edit(cb, text, kb)


async def _tariff_screen(db: Database, tariff_id: int, user_id: int) -> tuple[str, InlineKeyboardMarkup] | None:
    rates = await get_fx_rates(db)
    t = await get_tariff(db, tariff_id, rates)
    if t is None:
        return None
    in_compare = tariff_id in await get_compare_ids(db, user_id)
    fav = await db.fetchone(
        "SELECT 1 AS x FROM favorites WHERE user_id = ? AND tariff_id = ?", (user_id, tariff_id)
    )
    return format_tariff_card(t, rates), tariff_card_kb(t, in_compare, bool(fav))


async def show_tariff_detail(cb: CallbackQuery, db: Database, tariff_id: int) -> None:
    screen = await _tariff_screen(db, tariff_id, cb.from_user.id)
    if screen is None:
        await cb.answer("Тариф не найден", show_alert=True)
        return
    text, kb = screen
    await safe_edit(cb, text, kb)


@router.callback_query(F.data == "menu:catalog")
async def cb_catalog(cb: CallbackQuery, state: FSMContext, db: Database) -> None:
    await state.set_state(None)
    await cb.answer()
    await show_catalog_page(cb, state, db, page=0)


@router.callback_query(F.data.startswith("cat:page:"))
async def cb_catalog_page(cb: CallbackQuery, state: FSMContext, db: Database) -> None:
    await state.set_state(None)
    await cb.answer()
    raw_page = cb.data.rsplit(":", 1)[-1]
    page = int(raw_page) if raw_page.lstrip("-").isdigit() else 0
    await show_catalog_page(cb, state, db, page=page)


@router.callback_query(F.data == "cat:back")
async def cb_catalog_back(cb: CallbackQuery, state: FSMContext, db: Database) -> None:
    await state.set_state(None)
    await cb.answer()
    flt = await get_filter(state)
    await show_catalog_page(cb, state, db, page=flt.page)


@router.callback_query(F.data == "cat:providers")
async def cb_providers_list(cb: CallbackQuery, state: FSMContext, db: Database) -> None:
    await state.set_state(None)
    await cb.answer()
    providers = await list_providers(db)
    b = InlineKeyboardBuilder()
    for p in providers:
        b.row(
            IB(
                text=short_button(f"{p['name']} · от {p['min_monthly_label']} · тарифов: {p['tariff_count']}", 58),
                callback_data=f"prov:{p['id']}",
            )
        )
    b.row(IB(text="⬅️ Все тарифы", callback_data="menu:catalog"), IB(text="🏠 Меню", callback_data="menu:home"))
    await safe_edit(cb, "<b>🏢 VPN-сервисы в каталоге</b>\n\nВыбери сервис, чтобы увидеть все его тарифы и ссылки:", b.as_markup())


@router.callback_query(F.data.startswith("prov:"))
async def cb_provider(cb: CallbackQuery, state: FSMContext, db: Database) -> None:
    await state.set_state(None)
    await cb.answer()
    pid = cb.data.split(":")[1]
    if pid.isdigit():
        await show_provider_card(cb, db, int(pid))


@router.callback_query(F.data.startswith("tariff:"))
async def cb_tariff(cb: CallbackQuery, state: FSMContext, db: Database) -> None:
    await state.set_state(None)
    tid = cb.data.split(":")[1]
    if not tid.isdigit():
        return
    screen = await _tariff_screen(db, int(tid), cb.from_user.id)
    if screen is None:
        await cb.answer("Тариф не найден", show_alert=True)
        return
    await cb.answer()
    text, kb = screen
    await safe_edit(cb, text, kb)


@router.callback_query(F.data == "menu:filters")
async def cb_filters(cb: CallbackQuery, state: FSMContext, db: Database) -> None:
    await state.set_state(None)
    await cb.answer()
    flt = await get_filter(state)
    rates = await get_fx_rates(db)
    await safe_edit(cb, filter_screen_text(flt, rates), filter_kb(flt, budget_label(flt.max_monthly_rub)))


@router.callback_query(F.data.startswith("flt:"))
async def cb_filter_action(cb: CallbackQuery, state: FSMContext, db: Database) -> None:
    action = cb.data.split(":", 1)[1]
    flt = await get_filter(state)
    rates = await get_fx_rates(db)

    if action.startswith("dur:"):
        bucket = action.split(":", 1)[1]
        if bucket in DURATION_BUCKETS:
            flt.duration_bucket = bucket
            flt.page = 0
            await save_filter(state, flt)
    elif action == "unlim":
        flt.unlimited_only = not flt.unlimited_only
        flt.page = 0
        await save_filter(state, flt)
    elif action == "trials":
        flt.include_trials = not flt.include_trials
        flt.page = 0
        await save_filter(state, flt)
    elif action == "devices":
        flt.min_devices = {None: 3, 3: 5, 5: None}.get(flt.min_devices, None)
        flt.page = 0
        await save_filter(state, flt)
    elif action == "sort":
        order = list(SORTS.keys())
        flt.sort_by = order[(order.index(flt.sort_by) + 1) % len(order)]
        flt.page = 0
        await save_filter(state, flt)
    elif action == "reset":
        flt = SearchFilter()
        await save_filter(state, flt)
    elif action == "apply":
        await save_filter(state, flt)
        await cb.answer("Фильтры применены ✅")
        await show_catalog_page(cb, state, db, page=0)
        return
    elif action == "budget":
        await cb.answer()
        await state.set_state(FilterForm.waiting_budget)
        await safe_edit(
            cb,
            "<b>💰 Максимальная цена за месяц</b>\n\nВведи сумму в рублях (например, <code>200</code>) — покажу варианты не дороже неё.\n"
            "Отправь <code>0</code>, чтобы сбросить ограничение по цене.\n\nКоманда /cancel отменяет ввод.",
            home_row(),
        )
        return

    await cb.answer()
    await safe_edit(cb, filter_screen_text(flt, rates), filter_kb(flt, budget_label(flt.max_monthly_rub)))


@router.callback_query(F.data == "menu:search")
async def cb_search(cb: CallbackQuery, state: FSMContext) -> None:
    await cb.answer()
    await state.set_state(SearchForm.waiting_query)
    await safe_edit(
        cb,
        "<b>🔎 Поиск по каталогу</b>\n\nНапиши название сервиса, бота или тарифа (например, <code>Gonka</code>, <code>Vesna</code> или <code>Stars</code>).\n\n/cancel — отмена.",
        home_row(),
    )


@router.message(SearchForm.waiting_query, F.text, ~F.text.startswith("/"))
async def msg_search_query(message: Message, state: FSMContext, db: Database) -> None:
    query = (message.text or "").strip()[:80]
    flt = await get_filter(state)
    flt.query = "" if query in {"-", "*", "все"} else query
    flt.page = 0
    await save_filter(state, flt)
    await clear_state_keep_data(state)
    rates = await get_fx_rates(db)
    text, kb, _ = await _catalog_screen(db, flt, rates, message.from_user.id if message.from_user else 0, page=0)
    await message.answer(text, reply_markup=kb, parse_mode="HTML", disable_web_page_preview=True)


@router.message(FilterForm.waiting_budget, F.text, ~F.text.startswith("/"))
async def msg_budget(message: Message, state: FSMContext, db: Database) -> None:
    raw = (message.text or "").strip().replace("₽", "").replace(",", ".")
    try:
        value = float(raw)
        if value < 0:
            raise ValueError
    except ValueError:
        await message.answer("Отправь число в рублях, например 200, или 0 для сброса. /cancel — отмена.")
        return
    flt = await get_filter(state)
    flt.max_monthly_rub = None if value == 0 else value
    flt.page = 0
    await save_filter(state, flt)
    await clear_state_keep_data(state)
    rates = await get_fx_rates(db)
    text, kb, _ = await _catalog_screen(db, flt, rates, message.from_user.id if message.from_user else 0, page=0)
    await message.answer(text, reply_markup=kb, parse_mode="HTML", disable_web_page_preview=True)


@router.callback_query(F.data.startswith("buy:"))
async def cb_buy_tariff(cb: CallbackQuery, state: FSMContext, db: Database) -> None:
    await state.set_state(None)
    tid = cb.data.split(":")[1]
    if not tid.isdigit():
        await cb.answer()
        return
    t = await db.fetchone(
        """SELECT t.id AS tariff_id, t.title, t.price, t.currency, t.duration_days,
                  p.id AS id, p.name, p.bot_username, p.ref_start, p.affiliate_url, p.website_url, p.source_url
           FROM tariffs t JOIN providers p ON p.id = t.provider_id
           WHERE t.id = ? AND t.is_active = 1 AND p.is_active = 1""",
        (int(tid),),
    )
    if t is None:
        await cb.answer("Тариф временно недоступен", show_alert=True)
        return
    click_id, url = await record_click(db, cb.from_user.id, t, tariff_id=int(tid))
    if not url:
        await cb.answer("У сервиса не указана ссылка для перехода", show_alert=True)
        return
    ref_enabled = has_ref_link(t)
    mode = (
        "Переход по <b>реферальной ссылке</b> владельца бота — это поддерживает развитие сервиса и обычно не меняет цену для тебя."
        if ref_enabled
        else "Реф-ссылка владельца ещё не настроена, откроется обычная ссылка на бота сервиса."
    )
    text = (
        f"<b>💸 Переход к оплате: {h(t['name'])}</b>\n\n"
        f"Тариф: <b>{h(t['title'])}</b> — {fmt_money(t['price'], t['currency'])} за {t['duration_days']} дн.\n\n"
        f"{mode}\n\n"
        "🛡 <b>Проверь перед оплатой:</b>\n"
        f"1. Открывшийся бот должен называться <b>@{h(t['bot_username'] or 'сайт')}</b>.\n"
        "2. Сверь итоговую цену и условия возврата внутри самого VPN-бота.\n"
        "3. Оплата проходит у провайдера, этот агрегатор данные твоей карты не получает."
    )
    # click_id намеренно не передаём внутрь start-параметра, чтобы не занимать чужой ref-код
    _ = click_id
    await cb.answer()
    await safe_edit(cb, text, buy_handoff_kb(url, t, ref_enabled, is_tariff=True))


@router.callback_query(F.data.startswith("buyprov:"))
async def cb_buy_provider(cb: CallbackQuery, state: FSMContext, db: Database) -> None:
    await state.set_state(None)
    pid = cb.data.split(":")[1]
    if not pid.isdigit():
        await cb.answer()
        return
    p = await get_provider(db, int(pid))
    if p is None or not p["is_active"]:
        await cb.answer("Сервис временно недоступен", show_alert=True)
        return
    _, url = await record_click(db, cb.from_user.id, p, tariff_id=None)
    if not url:
        await cb.answer("У сервиса не указана ссылка для перехода", show_alert=True)
        return
    ref_enabled = has_ref_link(p)
    text = (
        f"<b>💸 Открыть {h(p['name'])}</b>\n\n"
        f"Бот продавца: <b>@{h(p['bot_username'] or '—')}</b>.\n"
        + ("Переход идёт по реферальной ссылке. Оплата производится только внутри бота провайдера." if ref_enabled else "Реф-ссылка не задана — откроется обычная ссылка.")
    )
    await cb.answer()
    await safe_edit(cb, text, buy_handoff_kb(url, p, ref_enabled, is_tariff=False))


@router.message(FilterForm.waiting_budget, ~F.text.startswith("/"))
async def msg_budget_not_text(message: Message) -> None:
    await message.answer("Отправь бюджет числом в сообщении (например 150). /cancel — отмена.")


@router.message(SearchForm.waiting_query, ~F.text.startswith("/"))
async def msg_search_not_text(message: Message) -> None:
    await message.answer("Отправь название для поиска текстом. /cancel — отмена.")

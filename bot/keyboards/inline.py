from __future__ import annotations

import math
from typing import Any

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from bot.services.catalog import DURATION_BUCKETS, SORTS, SearchFilter, tariff_button_text
from bot.services.referral import has_ref_link
from bot.utils.text import fmt_money, short_button

IB = InlineKeyboardButton


def main_menu_kb(compare_count: int = 0) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.row(IB(text="🔥 Все тарифы и сравнение", callback_data="menu:catalog"))
    b.row(
        IB(text="🔎 Поиск", callback_data="menu:search"),
        IB(text="🎛 Фильтры", callback_data="menu:filters"),
    )
    b.row(
        IB(text=f"📊 Сравнение ({compare_count})" if compare_count else "📊 Сравнение", callback_data="menu:compare"),
        IB(text="⭐️ Избранное", callback_data="menu:fav"),
    )
    b.row(
        IB(text="🔔 Мои уведомления", callback_data="menu:alerts"),
        IB(text="🤝 Моя реф-ссылка", callback_data="menu:ref"),
    )
    b.row(IB(text="ℹ️ Как это работает", callback_data="menu:about"))
    return b.as_markup()


def home_row() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[IB(text="🏠 В главное меню", callback_data="menu:home")]])


def catalog_page_kb(
    items: list[dict[str, Any]],
    page: int,
    total: int,
    per_page: int,
    compare_ids: set[int],
) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    for t in items:
        mark = "✅" if t["id"] in compare_ids else "📊"
        b.row(
            IB(text=tariff_button_text(t), callback_data=f"tariff:{t['id']}"),
            IB(text=mark, callback_data=f"cmp:toggle:{t['id']}:l"),
        )
    pages = max(1, math.ceil(total / per_page))
    page = min(max(0, page), pages - 1)
    nav: list[InlineKeyboardButton] = []
    if page > 0:
        nav.append(IB(text="◀️", callback_data=f"cat:page:{page - 1}"))
    nav.append(IB(text=f"{page + 1}/{pages}", callback_data="noop"))
    if page < pages - 1:
        nav.append(IB(text="▶️", callback_data=f"cat:page:{page + 1}"))
    b.row(*nav)
    b.row(
        IB(text="🎛 Фильтры", callback_data="menu:filters"),
        IB(text="🏢 По сервисам", callback_data="cat:providers"),
    )
    b.row(IB(text="🏠 В меню", callback_data="menu:home"))
    return b.as_markup()


def filter_kb(flt: SearchFilter, budget_text: str) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    dur_items = list(DURATION_BUCKETS.items())

    def dur_btn(item: tuple[str, Any]) -> InlineKeyboardButton:
        k, v = item
        return IB(text=("✅ " if flt.duration_bucket == k else "") + v[0].split(" (")[0], callback_data=f"flt:dur:{k}")

    b.row(*(dur_btn(i) for i in dur_items[:3]))
    b.row(*(dur_btn(i) for i in dur_items[3:]))
    b.row(
        IB(text=("✅ " if flt.unlimited_only else "⬜ ") + "Только безлимит", callback_data="flt:unlim"),
        IB(text=("✅ " if flt.include_trials else "⬜ ") + "Пробные", callback_data="flt:trials"),
    )
    dev_label = "любые" if not flt.min_devices else f"от {flt.min_devices}"
    b.row(
        IB(text=f"📱 Устройства: {dev_label}", callback_data="flt:devices"),
        IB(text=f"💰 Бюджет: {budget_text}", callback_data="flt:budget"),
    )
    b.row(IB(text=f"↕️ {SORTS.get(flt.sort_by, SORTS['monthly'])}", callback_data="flt:sort"))
    b.row(
        IB(text="🔄 Сбросить", callback_data="flt:reset"),
        IB(text="✅ Показать", callback_data="flt:apply"),
    )
    b.row(IB(text="🏠 В меню", callback_data="menu:home"))
    return b.as_markup()


def provider_card_kb(
    provider: dict[str, Any],
    tariffs: list[dict[str, Any]],
    compare_ids: set[int],
) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    for t in tariffs:
        mark = "✅" if t["id"] in compare_ids else "📊"
        trial = "🧪 " if t["is_trial"] else ""
        b.row(
            IB(
                text=short_button(f"{trial}{t['title']} — {fmt_money(t['price'], t['currency'])} ({fmt_money(t['monthly_native'], t['currency'])}/мес)", 52),
                callback_data=f"tariff:{t['id']}",
            ),
            IB(text=mark, callback_data=f"cmp:toggle:{t['id']}:p"),
        )
    buy_label = "💸 Открыть VPN-бот (реф-ссылка)" if has_ref_link(provider) else "🌐 Открыть VPN-бот"
    b.row(IB(text=buy_label, callback_data=f"buyprov:{provider['id']}"))
    if provider.get("website_url"):
        b.row(IB(text="🌐 Сайт сервиса", url=provider["website_url"]))
    if provider.get("channel_username"):
        b.row(IB(text="📢 Канал сервиса", url=f"https://t.me/{provider['channel_username']}"))
    b.row(
        IB(text="⬅️ К списку тарифов", callback_data="cat:back"),
        IB(text="🏠 В меню", callback_data="menu:home"),
    )
    return b.as_markup()


def tariff_card_kb(t: dict[str, Any], in_compare: bool, in_fav: bool) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.row(IB(text="💸 Перейти к оплате в VPN-боте", callback_data=f"buy:{t['id']}"))
    b.row(
        IB(text="✅ В сравнении" if in_compare else "📊 К сравнению", callback_data=f"cmp:toggle:{t['id']}:d"),
        IB(text="💔 Убрать из избранного" if in_fav else "⭐️ В избранное", callback_data=f"fav:toggle:{t['id']}:d"),
    )
    b.row(
        IB(text="🔔 Цена снизится", callback_data=f"alert:set:{t['id']}"),
        IB(text="📈 История цен", callback_data=f"hist:{t['id']}"),
    )
    if t.get("source_url"):
        b.row(IB(text="🔗 Источник цены", url=t["source_url"]))
    b.row(
        IB(text="⬅️ Тарифы сервиса", callback_data=f"prov:{t['provider_id']}"),
        IB(text="🏠 Меню", callback_data="menu:home"),
    )
    return b.as_markup()


def buy_handoff_kb(
    url: str, t_or_provider: dict[str, Any], is_ref: bool, is_tariff: bool = True
) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    label = "🚀 Открыть и оплатить (по реф-ссылке)" if is_ref else "🚀 Открыть VPN-бот / сайт"
    b.row(IB(text=label, url=url))
    if is_tariff:
        b.row(
            IB(text="⬅️ К тарифу", callback_data=f"tariff:{t_or_provider['id']}"),
            IB(text="🏠 Меню", callback_data="menu:home"),
        )
    else:
        b.row(
            IB(text="⬅️ К сервису", callback_data=f"prov:{t_or_provider['id']}"),
            IB(text="🏠 Меню", callback_data="menu:home"),
        )
    return b.as_markup()


def compare_view_kb(items: list[dict[str, Any]]) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    for idx, t in enumerate(items, start=1):
        b.row(IB(text=f"💸 Купить #{idx} · {short_button(t['provider_name'], 25)} — {fmt_money(t['price'], t['currency'])}", callback_data=f"buy:{t['id']}"))
    for t in items:
        b.row(IB(text=f"❌ Убрать: {short_button(t['provider_name'], 20)} — {short_button(t['title'], 22)}", callback_data=f"cmp:toggle:{t['id']}:v"))
    b.row(
        IB(text="🗑 Очистить список", callback_data="cmp:clear"),
        IB(text="🔥 Добавить тарифы", callback_data="menu:catalog"),
    )
    b.row(IB(text="🏠 В меню", callback_data="menu:home"))
    return b.as_markup()


def simple_list_kb(items: list[dict[str, Any]], kind: str) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    for it in items:
        if kind == "fav":
            b.row(IB(text=f"⭐️ {short_button(it['provider_name'], 20)} — {short_button(it['title'], 20)} · {fmt_money(it['price'], it['currency'])}", callback_data=f"tariff:{it['id']}"))
        else:
            b.row(
                IB(text=f"🔔 {short_button(it['provider_name'], 18)} ≤ {fmt_money(it['target_price'], it['currency'])}", callback_data=f"tariff:{it['tariff_id']}"),
                IB(text="🔕", callback_data=f"alert:off:{it['alert_id']}"),
            )
    b.row(IB(text="🔥 Перейти к тарифам", callback_data="menu:catalog"))
    b.row(IB(text="🏠 В меню", callback_data="menu:home"))
    return b.as_markup()


def admin_menu_kb() -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.row(IB(text="📊 Статистика, рефы и доход", callback_data="adm:stats"))
    b.row(
        IB(text="➕ Добавить VPN-бота", callback_data="adm:addprov"),
        IB(text="🏷 Добавить/изменить тарифы", callback_data="adm:pick:at"),
    )
    b.row(
        IB(text="🔗 Реф-ссылки", callback_data="adm:pick:ref"),
        IB(text="🌐 Фиды цен", callback_data="adm:pick:feed"),
    )
    b.row(
        IB(text="📥 Импорт CSV/JSON", callback_data="adm:import"),
        IB(text="📤 Экспорт", callback_data="adm:export"),
    )
    b.row(
        IB(text="🔄 Обновить из фидов", callback_data="adm:sync"),
        IB(text="💱 Курсы валют", callback_data="adm:rates"),
    )
    b.row(IB(text="🏢 Все сервисы (вкл/выкл/карточка)", callback_data="adm:pick:card"))
    b.row(IB(text="🏠 Пользовательское меню", callback_data="menu:home"))
    return b.as_markup()


def admin_picker_kb(providers: list[dict[str, Any]], action: str) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    for p in providers:
        status = "" if p["is_active"] else "⏸ "
        b.row(IB(text=short_button(f"{status}{p['name']} (@{p['bot_username'] or '—'})", 52), callback_data=f"adm:{action}:{p['id']}"))
    b.row(IB(text="⬅️ В админку", callback_data="adm:menu"))
    return b.as_markup()


def admin_provider_kb(p: dict[str, Any]) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.row(IB(text="🏷 Добавить/обновить тарифы", callback_data=f"adm:at:{p['id']}"))
    b.row(IB(text="🔗 Настроить реф-ссылку", callback_data=f"adm:ref:{p['id']}"))
    b.row(IB(text="🌐 URL JSON-фида цен", callback_data=f"adm:feed:{p['id']}"))
    b.row(IB(text="▶️ Включить сервис" if not p["is_active"] else "⏸ Временно скрыть сервис", callback_data=f"adm:toggle:{p['id']}"))
    b.row(
        IB(text="👁 Посмотреть как пользователь", callback_data=f"prov:{p['id']}"),
        IB(text="⬅️ В админку", callback_data="adm:menu"),
    )
    return b.as_markup()


def cancel_kb(back_cb: str = "adm:menu") -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[IB(text="❌ Отмена", callback_data=back_cb)]])


def admin_import_kb() -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.row(IB(text="📄 Шаблон CSV", callback_data="adm:template:csv"), IB(text="🧾 Пример JSON", callback_data="adm:template:json"))
    b.row(IB(text="⬅️ Отмена / в админку", callback_data="adm:menu"))
    return b.as_markup()


def admin_export_kb() -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.row(IB(text="📤 Скачать CSV", callback_data="adm:export:csv"), IB(text="📤 Скачать JSON", callback_data="adm:export:json"))
    b.row(IB(text="⬅️ В админку", callback_data="adm:menu"))
    return b.as_markup()

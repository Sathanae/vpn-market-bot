from __future__ import annotations

import csv
import io
import json
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, urlparse

from aiogram import Bot, F, Router
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import BufferedInputFile, CallbackQuery, Message, InlineKeyboardButton
from aiogram.utils.keyboard import InlineKeyboardBuilder

IB = InlineKeyboardButton
from aiohttp import ClientSession

from bot.config import Settings
from bot.db import Database, utcnow
from bot.handlers.filters import IsAdmin
from bot.handlers.helpers import (
    clear_state_keep_data,
    notify_due_alerts,
    safe_answer,
    safe_edit,
)
from bot.handlers.states import (
    AdminAddProvider,
    AdminAddTariff,
    AdminFeedUrl,
    AdminImport,
    AdminRates,
    AdminRefLink,
)
from bot.keyboards.inline import (
    admin_export_kb,
    admin_import_kb,
    admin_menu_kb,
    admin_picker_kb,
    admin_provider_kb,
    cancel_kb,
    home_row,
)
from bot.models import extract_ref_start, parse_quick_provider, parse_quick_tariffs
from bot.services.catalog import get_fx_rates, set_fx_rates
from bot.services.feeds import assert_safe_feed_url, sync_all_feeds, sync_provider_feed, validate_feed_url_static
from bot.services.io_import import (
    CSV_HEADERS,
    ImportReport,
    export_csv_bytes,
    export_json_text,
    import_csv_text,
    import_json_data,
)
from bot.services.storage import collect_due_alerts, get_or_create_provider, upsert_tariff
from bot.utils.text import fmt_money, fmt_num, h, short_button

router = Router(name="admin")
router.message.filter(F.chat.type == "private", IsAdmin())
router.callback_query.filter(IsAdmin())


def _adm_back_kb() -> InlineKeyboardBuilder:
    b = InlineKeyboardBuilder()
    b.row(IB(text="⬅️ В админ-панель", callback_data="adm:menu"))
    return b


async def _is_private_cb(cb: CallbackQuery) -> bool:
    if cb.message is not None and cb.message.chat.type != "private":
        await cb.answer("Админка работает только в личном чате с ботом", show_alert=True)
        return False
    return True


async def _show_admin_menu(cb: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await cb.answer()
    await safe_edit(cb, "<b>🛠 Админ-панель VPN Маркета</b>\n\nВыбери действие:", admin_menu_kb())


async def _admin_provider_text(db: Database, p: dict[str, Any] | None) -> str:
    if p is None:
        return "Сервис не найден."
    t = await db.fetchone(
        "SELECT COUNT(*) AS cnt FROM tariffs WHERE provider_id = ? AND is_active = 1", (p["id"],)
    )
    clicks = await db.fetchone(
        "SELECT COUNT(*) AS cnt FROM referral_clicks WHERE provider_id = ?", (p["id"],)
    )
    comm = await db.fetchall(
        "SELECT currency, SUM(commission) AS total FROM conversions WHERE provider_id = ? AND status = 'approved' GROUP BY currency",
        (p["id"],),
    )
    comm_text = ", ".join(fmt_money(r["total"], r["currency"]) for r in comm) or "—"
    return (
        f"<b>🏢 {h(p['name'])}</b> {'(активен)' if p['is_active'] else '⏸ (скрыт)'}\n\n"
        f"Бот: @{h(p['bot_username'] or '—')}\n"
        f"Тарифов: <b>{t['cnt'] if t else 0}</b> · Переходов на оплату: <b>{clicks['cnt'] if clicks else 0}</b> · Подтверждённый доход: {comm_text}\n"
        f"Реф-код (start): <code>{h(p['ref_start'] or '—')}</code>\n"
        f"Партнёрский URL: <code>{h(short_button(p['affiliate_url'] or '—', 70))}</code>\n"
        f"JSON-фид: <code>{h(short_button(p['price_feed_url'] or '—', 70))}</code>\n\n"
        "Выбери, что настроить:"
    )


async def _show_admin_provider_card(cb: CallbackQuery, db: Database, provider_id: int) -> None:
    p = await db.fetchone("SELECT * FROM providers WHERE id = ?", (provider_id,))
    kb = admin_provider_kb(p) if p else admin_menu_kb()
    await safe_edit(cb, await _admin_provider_text(db, p), kb)


@router.message(Command("admin"))
async def cmd_admin(message: Message, state: FSMContext) -> None:
    await state.clear()
    await safe_answer(message, "<b>🛠 Админ-панель VPN Маркета</b>\n\nВыбери действие:", admin_menu_kb())


@router.message(Command("cancel"))
async def cmd_admin_cancel(message: Message, state: FSMContext) -> None:
    await state.clear()
    await safe_answer(message, "Действие отменено.", admin_menu_kb())


@router.callback_query(F.data == "adm:menu")
async def cb_admin_menu(cb: CallbackQuery, state: FSMContext) -> None:
    if not await _is_private_cb(cb):
        return
    await _show_admin_menu(cb, state)


@router.callback_query(F.data == "adm:stats")
async def cb_admin_stats(cb: CallbackQuery, state: FSMContext, settings: Settings, db: Database) -> None:
    await state.clear()
    await cb.answer()
    users = await db.fetchone("SELECT COUNT(*) AS c FROM users")
    ref_users = await db.fetchone("SELECT COUNT(*) AS c FROM users WHERE referred_by IS NOT NULL")
    provs = await db.fetchone("SELECT COUNT(*) AS c FROM providers")
    tariffs = await db.fetchone("SELECT COUNT(*) AS c FROM tariffs WHERE is_trial = 0")
    clicks = await db.fetchone("SELECT COUNT(*) AS c, COUNT(DISTINCT user_id) AS u FROM referral_clicks")
    cutoff_7 = (datetime.now(UTC) - timedelta(days=7)).isoformat(timespec="seconds")
    clicks_7 = await db.fetchone("SELECT COUNT(*) AS c FROM referral_clicks WHERE created_at >= ?", (cutoff_7,))
    conv = await db.fetchall("SELECT status, COUNT(*) AS c FROM conversions GROUP BY status")
    comm = await db.fetchall(
        "SELECT currency, SUM(commission) AS s FROM conversions WHERE status = 'approved' GROUP BY currency"
    )
    stale_cut = (datetime.now(UTC) - timedelta(days=settings.price_stale_days)).isoformat(timespec="seconds")
    stale = await db.fetchone(
        "SELECT COUNT(*) AS c FROM tariffs WHERE is_active = 1 AND updated_at < ?", (stale_cut,)
    )
    top_clicks = await db.fetchall(
        """SELECT p.name, COUNT(c.id) AS cnt FROM providers p
           JOIN referral_clicks c ON c.provider_id = p.id
           GROUP BY p.id ORDER BY cnt DESC LIMIT 5"""
    )

    conv_map = {r["status"]: int(r["c"]) for r in conv}
    comm_map = {r["currency"]: float(r["s"] or 0) for r in comm}
    total_clicks = int(clicks["c"] if clicks else 0)
    approved_cnt = conv_map.get("approved", 0)
    cr = round(approved_cnt * 100.0 / total_clicks, 2) if total_clicks else 0.0

    lines = [
        "<b>📊 Статистика каталога и рефералов</b>",
        "",
        f"👥 Пользователей: <b>{users['c'] if users else 0}</b> (пришли по нашей рефке: {ref_users['c'] if ref_users else 0})",
        f"🏢 Сервисов: {provs['c'] if provs else 0} · Платных тарифов: {tariffs['c'] if tariffs else 0}",
        f"🕐 Цен не обновлялось дольше {settings.price_stale_days} дн.: <b>{stale['c'] if stale else 0}</b>",
        "",
        f"🖱 Переходов к оплате: <b>{total_clicks}</b> (уникальных людей: {clicks['u'] if clicks else 0}), за 7 дней: {clicks_7['c'] if clicks_7 else 0}",
        f"💼 Конверсии из postback: ожидают {conv_map.get('pending', 0)}, подтверждены {approved_cnt}, отклонены {conv_map.get('rejected', 0)}",
        f"📈 CR (клик → подтверждённая конверсия): <b>{cr}%</b>",
        f"💰 Подтверждённая комиссия: {fmt_money(comm_map.get('RUB', 0), 'RUB')}, {fmt_money(comm_map.get('USD', 0), 'USD')}, {fmt_money(comm_map.get('EUR', 0), 'EUR')}",
    ]
    if top_clicks:
        lines.append("\n<b>Топ сервисов по переходам:</b>")
        for i, r in enumerate(top_clicks, start=1):
            lines.append(f"{i}. {h(r['name'])} — {r['cnt']}")

    if settings.enable_postback:
        base = settings.public_postback_url or f"http://<твой-сервер>:{settings.postback_port}/postback"
        full_url = f"{base}?secret={settings.postback_secret}&click_id={{click_id}}&provider={{provider}}&tx_id={{order_id}}&status={{status}}&order_amount={{sum}}&commission={{payout}}&currency={{currency}}"
        lines.append(
            "\n<b>🔗 Шаблон Postback URL</b> (подставь макросы своей партнёрки; хотя бы click_id или tx_id + provider):\n"
            f"<code>{h(full_url)}</code>"
        )
    else:
        lines.append("\n<i>Postback-сервер выключен (ENABLE_POSTBACK=false). Включи в .env, чтобы принимать подтверждения оплат и комиссию.</i>")

    await safe_edit(cb, "\n".join(lines)[:4000], _adm_back_kb().as_markup())


# -------------------- Добавление сервисов и тарифов --------------------


@router.callback_query(F.data == "adm:addprov")
async def cb_add_provider(cb: CallbackQuery, state: FSMContext) -> None:
    await cb.answer()
    await state.set_state(AdminAddProvider.waiting_text)
    await safe_edit(
        cb,
        "<b>➕ Новый VPN-бот в каталог</b>\n\nОтправь одну строку в формате:\n"
        "<code>Название | @username_bot | реф-ссылка (необяз.) | описание (необяз.)</code>\n\n"
        "Пример:\n<code>Gonka VPN | @gonka_vpn_bot | https://t.me/gonka_vpn_bot?start=mycode | Быстрый VPN, ЮKassa</code>\n\n"
        "Можно вставлять как username (@...), так и полную ссылку t.me. /cancel — отмена.",
        cancel_kb(),
    )


@router.message(AdminAddProvider.waiting_text, F.text, ~F.text.startswith("/"))
async def msg_add_provider(message: Message, state: FSMContext, db: Database) -> None:
    try:
        data = parse_quick_provider(message.text or "")
    except Exception as exc:
        await message.answer(f"⚠️ Ошибка в строке: {h(str(exc))}\n\nПопробуй ещё раз или /cancel.", parse_mode="HTML")
        return
    pid, created = await get_or_create_provider(db, data, preserve_refs=True)
    await clear_state_keep_data(state)
    b = InlineKeyboardBuilder()
    b.row(IB(text="🏷 Добавить тарифы этому сервису", callback_data=f"adm:at:{pid}"))
    b.row(IB(text="🔗 Настроить реф-ссылку", callback_data=f"adm:ref:{pid}"))
    b.row(IB(text="⬅️ В админку", callback_data="adm:menu"))
    await safe_answer(
        message,
        f"{'✅ Сервис добавлен' if created else '♻️ Сервис уже был в базе — данные обновлены'}: <b>{h(data.name)}</b> (@{data.bot_username}).",
        b.as_markup(),
    )


@router.callback_query(F.data.startswith("adm:pick:"))
async def cb_pick_provider(cb: CallbackQuery, state: FSMContext, db: Database) -> None:
    await state.clear()
    await cb.answer()
    action = cb.data.split(":")[2]
    if action not in {"at", "ref", "feed", "card"}:
        action = "card"
    providers = await list_providers_all(db)
    titles = {
        "at": "🏷 Выбери сервис, чтобы добавить или обновить тарифы:",
        "ref": "🔗 Выбери сервис для настройки реф-ссылки:",
        "feed": "🌐 Выбери сервис для настройки JSON-фида цен:",
        "card": "🏢 Выбери сервис для управления:",
    }
    await safe_edit(cb, titles[action], admin_picker_kb(providers, action))


async def list_providers_all(db: Database) -> list[dict]:
    from bot.services.catalog import list_providers

    return await list_providers(db, include_inactive=True)


@router.callback_query(F.data.startswith("adm:card:"))
async def cb_admin_card(cb: CallbackQuery, state: FSMContext, db: Database) -> None:
    await state.clear()
    pid = cb.data.rsplit(":", 1)[-1]
    if pid.isdigit():
        await cb.answer()
        await _show_admin_provider_card(cb, db, int(pid))


@router.callback_query(F.data.startswith("adm:toggle:"))
async def cb_admin_toggle_provider(cb: CallbackQuery, state: FSMContext, db: Database) -> None:
    await state.clear()
    pid = cb.data.rsplit(":", 1)[-1]
    if pid.isdigit():
        await db.execute(
            "UPDATE providers SET is_active = CASE WHEN is_active = 1 THEN 0 ELSE 1 END, updated_at = ? WHERE id = ?",
            (utcnow(), int(pid)),
        )
        await cb.answer("Статус сервиса изменён")
        await _show_admin_provider_card(cb, db, int(pid))


@router.callback_query(F.data.startswith("adm:at:"))
async def cb_add_tariffs(cb: CallbackQuery, state: FSMContext, db: Database) -> None:
    pid = cb.data.rsplit(":", 1)[-1]
    if not pid.isdigit():
        await cb.answer()
        return
    p = await db.fetchone("SELECT * FROM providers WHERE id = ?", (int(pid),))
    if p is None:
        await cb.answer("Сервис не найден", show_alert=True)
        return
    existing = await db.fetchall(
        "SELECT title, duration_days, price, currency FROM tariffs WHERE provider_id = ? ORDER BY is_trial, duration_days, price LIMIT 12",
        (int(pid),),
    )
    lines = [
        f"<b>🏷 Тарифы сервиса {h(p['name'])}</b>",
        "",
        "Отправь одну или сразу <b>несколько строк</b> (каждая строка — тариф):",
        "<code>Название | дней | цена | трафик ГБ или «безлимит» | устройств | валюта | пробный(yes)</code>",
        "",
        "Примеры:\n"
        "<code>Стандарт | 30 | 199 | безлимит | 5</code>\n"
        "<code>Стандарт | 90 | 499 | безлимит | 5</code>\n"
        "<code>Тест | 3 | 1 | 10 | 1 | RUB | yes</code>\n",
        "Если тариф с тем же <b>названием и числом дней</b> уже есть — цена обновится и запишется в историю, а подписчики уведомлений получат алерт при снижении.",
    ]
    if existing:
        lines.append("\n<b>Уже в базе (первые 12):</b>")
        for t in existing:
            lines.append(f"• {h(t['title'])} · {t['duration_days']} дн. — {fmt_money(t['price'], t['currency'])}")
    await state.set_state(AdminAddTariff.waiting_text)
    await state.update_data(admin_pid=int(pid))
    await cb.answer()
    await safe_edit(cb, "\n".join(lines), cancel_kb(f"adm:card:{int(pid)}"))


@router.message(AdminAddTariff.waiting_text, F.text, ~F.text.startswith("/"))
async def msg_add_tariffs(message: Message, state: FSMContext, db: Database, bot: Bot) -> None:
    data = await state.get_data()
    pid = data.get("admin_pid")
    p = await db.fetchone("SELECT * FROM providers WHERE id = ?", (pid,)) if pid else None
    if p is None:
        await clear_state_keep_data(state)
        await safe_answer(message, "Сервис больше не существует.", admin_menu_kb())
        return

    parsed = parse_quick_tariffs(message.text or "")
    created_n, updated_n, changed_ids = 0, 0, []
    errors = list(parsed.errors)
    for t in parsed.tariffs:
        res = await upsert_tariff(db, int(pid), t, default_source_url=p["source_url"])
        if res["is_new"]:
            created_n += 1
        else:
            updated_n += 1
        if res["price_changed"]:
            changed_ids.append(int(res["id"]))
    await db.commit()

    alerts = await collect_due_alerts(db, changed_ids)
    sent_alerts = await notify_due_alerts(bot, alerts)

    b = InlineKeyboardBuilder()
    b.row(IB(text="🏢 Карточка сервиса", callback_data=f"adm:card:{pid}"))
    b.row(IB(text="🔗 Реф-ссылка сервиса", callback_data=f"adm:ref:{pid}"), IB(text="⬅️ В админку", callback_data="adm:menu"))

    lines = [f"<b>Результат по {h(p['name'])}:</b>\nДобавлено новых: {created_n}, обновлено: {updated_n}."]
    if sent_alerts:
        lines.append(f"🔔 Отправлено уведомлений о снижении цены: {sent_alerts}")
    if errors:
        lines.append(f"\n⚠️ Ошибки ({len(errors)}):")
        lines.extend(f"• {h(e)}" for e in errors[:10])
    if not errors and created_n + updated_n > 0:
        lines.append("\nМожешь сразу отправить следующую порцию строк или нажать кнопку ниже.")
    await safe_answer(message, "\n".join(lines), b.as_markup())


# -------------------- Реферальные ссылки --------------------


@router.callback_query(F.data.startswith("adm:ref:"))
async def cb_ref_edit(cb: CallbackQuery, state: FSMContext, db: Database) -> None:
    pid = cb.data.rsplit(":", 1)[-1]
    if not pid.isdigit():
        await cb.answer()
        return
    p = await db.fetchone("SELECT * FROM providers WHERE id = ?", (int(pid),))
    if p is None:
        await cb.answer("Сервис не найден", show_alert=True)
        return
    await state.set_state(AdminRefLink.waiting_text)
    await state.update_data(admin_pid=int(pid))
    await cb.answer()

    b = InlineKeyboardBuilder()
    b.row(IB(text="🗑 Очистить реф-ссылку и URL", callback_data=f"adm:refclear:{int(pid)}"))
    b.row(IB(text="⬅️ К сервису", callback_data=f"adm:card:{int(pid)}"), IB(text="⬅️ В админку", callback_data="adm:menu"))

    text = (
        f"<b>🔗 Реф-ссылка для {h(p['name'])}</b>\n\n"
        f"Сейчас start-код: <code>{h(p['ref_start'] or 'не задан')}</code>\n"
        f"Партнёрский URL: <code>{h(p['affiliate_url'] or 'не задан')}</code>\n\n"
        "Как задать новую — отправь одно сообщение:\n"
        "1️⃣ <b>Реф-ссылку из бота провайдера</b> (например <code>https://t.me/example_bot?start=abc123</code>) или просто сам код <code>abc123</code>. Бот будет открываться по <code>?start=код</code>.\n"
        "2️⃣ <b>Партнёрский URL сети/сервиса</b> (любая https:// ссылка, не t.me). Если вставишь в неё метку <code>{click_id}</code> (или <code>{sub1}</code>), бот подставит туда уникальный ID перехода — так postback точно привяжется к клику.\n\n"
        "⚠️ Партнёрский URL, если задан, имеет приоритет над start-кодом. /cancel — отмена."
    )
    await safe_edit(cb, text, b.as_markup())


@router.message(AdminRefLink.waiting_text, F.text, ~F.text.startswith("/"))
async def msg_ref_edit(message: Message, state: FSMContext, db: Database) -> None:
    data = await state.get_data()
    pid = data.get("admin_pid")
    p = await db.fetchone("SELECT * FROM providers WHERE id = ?", (pid,)) if pid else None
    if p is None:
        await clear_state_keep_data(state)
        await safe_answer(message, "Сервис не найден.", admin_menu_kb())
        return

    raw = (message.text or "").strip()
    try:
        parsed = urlparse(raw if "://" in raw else "https://" + raw if raw.lower().startswith("t.me/") else raw)
        host = (parsed.hostname or "").lower()
        if parsed.scheme in {"http", "https"} and "://" in raw and host not in {"t.me", "www.t.me", "telegram.me"}:
            ref_start_new = p["ref_start"]
            affiliate_new = raw
            msg = "Сохранён партнёрский URL. Он будет использоваться при переходе к оплате."
        else:
            code = extract_ref_start(raw)
            if not code and raw:
                raise ValueError("не удалось извлечь start-параметр из ссылки")
            ref_start_new = code
            affiliate_new = ""
            msg = f"Сохранён реферальный start-параметр: <code>{h(code or '—')}</code>."
    except Exception as exc:
        await message.answer(f"⚠️ {h(str(exc))}\nПопробуй другой вариант или /cancel.", parse_mode="HTML")
        return

    await db.execute(
        "UPDATE providers SET ref_start = ?, affiliate_url = ?, updated_at = ? WHERE id = ?",
        (ref_start_new, affiliate_new, utcnow(), int(pid)),
    )
    await clear_state_keep_data(state)
    b = InlineKeyboardBuilder()
    b.row(IB(text="👁 Карточка сервиса", callback_data=f"adm:card:{int(pid)}"))
    b.row(IB(text="⬅️ В админку", callback_data="adm:menu"))
    await safe_answer(message, f"✅ {msg}", b.as_markup())


@router.callback_query(F.data.startswith("adm:refclear:"))
async def cb_ref_clear(cb: CallbackQuery, state: FSMContext, db: Database) -> None:
    pid = cb.data.rsplit(":", 1)[-1]
    if pid.isdigit():
        await db.execute(
            "UPDATE providers SET ref_start = '', affiliate_url = '', updated_at = ? WHERE id = ?",
            (utcnow(), int(pid)),
        )
        await state.clear()
        await cb.answer("Реф-ссылка очищена")
        await _show_admin_provider_card(cb, db, int(pid))


# -------------------- JSON-фиды --------------------


@router.callback_query(F.data.startswith("adm:feed:"))
async def cb_feed_edit(cb: CallbackQuery, state: FSMContext, db: Database) -> None:
    pid = cb.data.rsplit(":", 1)[-1]
    if not pid.isdigit():
        await cb.answer()
        return
    p = await db.fetchone("SELECT * FROM providers WHERE id = ?", (int(pid),))
    if p is None:
        await cb.answer("Сервис не найден", show_alert=True)
        return
    await state.set_state(AdminFeedUrl.waiting_text)
    await state.update_data(admin_pid=int(pid))
    await cb.answer()
    await safe_edit(
        cb,
        f"<b>🌐 JSON-фид цен для {h(p['name'])}</b>\n\n"
        f"Текущий URL: <code>{h(p['price_feed_url'] or '—')}</code>\n\n"
        "Бот периодически скачивает этот URL и обновляет тарифы сервиса (без удаления реф-ссылок).\n\n"
        "Формат ответа: либо <code>{\"tariffs\": [...]}</code>, либо просто массив <code>[{...}, {...}]</code> с полями тарифа "
        "(<code>title</code>, <code>duration_days</code>, <code>price</code>, <code>currency</code>, <code>traffic_gb</code>, <code>devices</code>). "
        "Такой фид можно раздавать из Google Таблицы (опубликованный JSON), GitHub Gist, своей админки или API партнёрки.\n\n"
        "Отправь <code>-</code>, чтобы отключить фид. Локальные/приватные IP заблокированы из соображений безопасности. /cancel — отмена.",
        cancel_kb(f"adm:card:{int(pid)}"),
    )


@router.message(AdminFeedUrl.waiting_text, F.text, ~F.text.startswith("/"))
async def msg_feed_edit(message: Message, state: FSMContext, db: Database) -> None:
    data = await state.get_data()
    pid = int(data.get("admin_pid") or 0)
    raw = (message.text or "").strip()
    if raw in {"-", "удалить", "отключить"}:
        await db.execute("UPDATE providers SET price_feed_url = '', updated_at = ? WHERE id = ?", (utcnow(), pid))
        await clear_state_keep_data(state)
        b = InlineKeyboardBuilder()
        b.row(IB(text="👁 Карточка сервиса", callback_data=f"adm:card:{pid}"))
        b.row(IB(text="⬅️ В админку", callback_data="adm:menu"))
        await safe_answer(message, "✅ JSON-фид отключён.", b.as_markup())
        return
    try:
        validate_feed_url_static(raw)
        await assert_safe_feed_url(raw)
    except Exception as exc:
        await message.answer(f"⚠️ Некорректный URL фида: {h(str(exc))}. Попробуй ещё раз или /cancel.", parse_mode="HTML")
        return

    await db.execute("UPDATE providers SET price_feed_url = ?, updated_at = ? WHERE id = ?", (raw, utcnow(), pid))
    await clear_state_keep_data(state)
    b = InlineKeyboardBuilder()
    b.row(IB(text="🔄 Проверить и загрузить сейчас", callback_data=f"adm:syncprov:{pid}"))
    b.row(IB(text="⬅️ В админку", callback_data="adm:menu"))
    await safe_answer(message, "✅ URL фида сохранён.", b.as_markup())


@router.callback_query(F.data.startswith("adm:syncprov:"))
async def cb_sync_one(cb: CallbackQuery, db: Database, bot: Bot) -> None:
    await cb.answer("Загружаю фид…")
    pid = cb.data.rsplit(":", 1)[-1]
    p = await db.fetchone("SELECT * FROM providers WHERE id = ?", (int(pid),)) if pid.isdigit() else None
    if p is None:
        return
    async with ClientSession() as session:
        report = await sync_provider_feed(db, session, p)
    alerts = await collect_due_alerts(db, report.changed_tariff_ids)
    await notify_due_alerts(bot, alerts)
    await safe_edit(cb, report.summary_text(), _adm_back_kb().as_markup())


@router.callback_query(F.data == "adm:sync")
async def cb_sync_all(cb: CallbackQuery, db: Database, bot: Bot) -> None:
    await cb.answer("Обновляю все фиды…")
    async with ClientSession() as session:
        report = await sync_all_feeds(db, session)
    alerts = await collect_due_alerts(db, report.changed_tariff_ids)
    await notify_due_alerts(bot, alerts)
    await safe_edit(
        cb,
        f"<b>🔄 Обновление из JSON-фидов</b>\n\n{report.summary_text()}",
        _adm_back_kb().as_markup(),
    )


# -------------------- Импорт / экспорт --------------------


@router.callback_query(F.data == "adm:import")
async def cb_import(cb: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(AdminImport.waiting_file)
    await cb.answer()
    await safe_edit(
        cb,
        "<b>📥 Импорт каталога из CSV или JSON</b>\n\n"
        "Просто отправь файл <b>.csv</b> или <b>.json</b> следующим сообщением (именно как файл/документ).\n\n"
        "• <b>JSON</b>: формат как в кнопке «Пример JSON» — список сервисов с массивом <code>tariffs</code>.\n"
        "• <b>CSV</b>: плоская таблица (1 строка = 1 тариф), кодировка UTF-8 или Windows-1251. Поддерживаются и русские заголовки "
        "(«сервис», «бот», «тариф», «дней», «цена», «валюта», «трафик_гб», «устройств»).\n"
        "• Пустые <code>ref_start</code>/<code>affiliate_url</code> при импорте прайса <b>не сотрут</b> уже настроенные рефки.\n"
        "• Изменения цен записываются в историю и запускают проверку уведомлений подписчикам.\n\n"
        "Можно отправить несколько файлов подряд. /cancel — выход из режима импорта.",
        admin_import_kb(),
    )


@router.callback_query(F.data == "adm:template:csv")
async def cb_template_csv(cb: CallbackQuery) -> None:
    await cb.answer()
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=CSV_HEADERS)
    writer.writeheader()
    writer.writerow(
        {
            "provider_name": "УдалиЭтуСтроку VPN",
            "bot_username": "example_vpn_bot",
            "tariff_title": "Стандарт",
            "duration_days": "30",
            "price": "199",
            "currency": "RUB",
            "traffic_gb": "безлимит",
            "devices": "5",
            "is_trial": "нет",
        }
    )
    file = BufferedInputFile(buf.getvalue().encode("utf-8-sig"), filename="template_catalog.csv")
    if cb.message:
        await cb.message.answer_document(file, caption="Шаблон CSV: удали тестовую строку «УдалиЭтуСтроку VPN» перед загрузкой и заполни своими данными.")


@router.callback_query(F.data == "adm:template:json")
async def cb_template_json(cb: CallbackQuery) -> None:
    await cb.answer()
    payload = {
        "version": 1,
        "providers": [
            {
                "name": "Пример VPN",
                "bot_username": "example_vpn_bot",
                "website_url": "https://example.com",
                "ref_start": "",
                "tariffs": [
                    {"title": "Стандарт", "duration_days": 30, "price": 199, "currency": "RUB", "traffic_gb": None, "devices": 5},
                    {"title": "Стандарт", "duration_days": 90, "price": 499, "currency": "RUB", "traffic_gb": None, "devices": 5},
                ],
            }
        ],
    }
    file = BufferedInputFile(json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8"), filename="example_catalog.json")
    if cb.message:
        await cb.message.answer_document(file, caption="Пример JSON — замени название, бота и тарифы на свои.")


@router.message(AdminImport.waiting_file, F.document)
async def msg_import_document(message: Message, db: Database, bot: Bot) -> None:
    doc = message.document
    if doc is None:
        return
    if doc.file_size and doc.file_size > 3 * 1024 * 1024:
        await message.answer("Файл больше 3 МБ — разбей каталог на части.")
        return
    name = (doc.file_name or "").lower()
    if not (name.endswith(".json") or name.endswith(".csv")):
        await message.answer("Нужен файл с расширением .csv или .json.")
        return

    buf = io.BytesIO()
    try:
        await bot.download(doc, destination=buf)
        raw_bytes = buf.getvalue()
        try:
            text = raw_bytes.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = raw_bytes.decode("cp1251")

        if name.endswith(".json"):
            data = json.loads(text)
            report = await import_json_data(db, data, preserve_refs=True)
        else:
            report = await import_csv_text(db, text)
    except json.JSONDecodeError as exc:
        await message.answer(f"⚠️ Ошибка разбора JSON (строка {exc.lineno}, колонка {exc.colno}): {h(exc.msg)}", parse_mode="HTML")
        return
    except Exception as exc:
        await message.answer(f"⚠️ Не удалось обработать файл: {h(str(exc))}", parse_mode="HTML")
        return

    alerts = await collect_due_alerts(db, report.changed_tariff_ids)
    sent = await notify_due_alerts(bot, alerts)
    extra = f"\n🔔 Отправлено уведомлений о снижении цены: {sent}" if sent else ""
    await safe_answer(message, report.summary_text() + extra + "\n\nМожешь отправить ещё один файл или нажать «Отмена».", admin_import_kb())


@router.message(AdminImport.waiting_file)
async def msg_import_not_document(message: Message) -> None:
    if message.text and message.text.startswith("/"):
        return
    await message.answer("Пришли именно файл (.csv или .json) кнопкой «📎 Скрепка → Файл». Для выхода нажми «Отмена» или /cancel.")


@router.callback_query(F.data == "adm:export")
async def cb_export(cb: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await cb.answer()
    await safe_edit(cb, "<b>📤 Экспорт каталога</b>\n\nФайл включает сервисы, тарифы и настроенные реф-ссылки. Не публикуй JSON/CSV с приватными партнёрскими ссылками в открытом доступе.", admin_export_kb())


@router.callback_query(F.data.startswith("adm:export:"))
async def cb_export_file(cb: CallbackQuery, db: Database) -> None:
    fmt = cb.data.rsplit(":", 1)[-1]
    await cb.answer("Формирую файл…")
    if fmt == "csv":
        data = await export_csv_bytes(db, include_inactive=True)
        fname = f"vpn_catalog_{datetime.now(UTC).strftime('%Y%m%d')}.csv"
    else:
        data = (await export_json_text(db, include_inactive=True)).encode("utf-8")
        fname = f"vpn_catalog_{datetime.now(UTC).strftime('%Y%m%d')}.json"
    if cb.message:
        await cb.message.answer_document(BufferedInputFile(data, filename=fname))


# -------------------- Курсы валют для сравнения --------------------


@router.callback_query(F.data == "adm:rates")
async def cb_rates(cb: CallbackQuery, state: FSMContext, db: Database) -> None:
    await state.clear()
    await cb.answer()
    rates = await get_fx_rates(db)
    text = (
        "<b>💱 Курсы валют для пересчёта в рубли</b>\n\n"
        f"RUB: <b>1</b> (базовая)\n"
        f"USD (доллар): <b>{fmt_num(rates.get('USD', 0))}</b> ₽\n"
        f"EUR (евро): <b>{fmt_num(rates.get('EUR', 0))}</b> ₽\n"
        f"XTR (1 Star): <b>{fmt_num(rates.get('XTR', 0))}</b> ₽\n\n"
        "Курс <b>0</b> означает «не задан»: такие тарифы остаются видны в своей валюте, но в общем рублёвом топе идут после рублёвых "
        "и не участвуют в фильтре по бюджету в ₽. Курсы не обновляются автоматически — задавай их сам для ориентировочного сравнения."
    )
    b = InlineKeyboardBuilder()
    b.row(IB(text="✏️ Изменить курсы", callback_data="adm:rates:edit"))
    b.row(IB(text="⬅️ В админку", callback_data="adm:menu"))
    await safe_edit(cb, text, b.as_markup())


@router.callback_query(F.data == "adm:rates:edit")
async def cb_rates_edit(cb: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(AdminRates.waiting_text)
    await cb.answer()
    await safe_edit(
        cb,
        "<b>✏️ Ввод курсов к рублю</b>\n\nОтправь курс за 1 единицу валюты (можно только те, что хочешь поменять):\n"
        "<code>USD = 85\nEUR = 92\nXTR = 1.3</code>\n\n"
        "Для 1 Star ориентируйся на стоимость покупки Stars с комиссией. /cancel — отмена.",
        cancel_kb("adm:rates"),
    )


@router.message(AdminRates.waiting_text, F.text, ~F.text.startswith("/"))
async def msg_rates_edit(message: Message, state: FSMContext, db: Database) -> None:
    updates: dict[str, float] = {}
    errors: list[str] = []
    for line in (message.text or "").splitlines():
        line = line.strip()
        if not line:
            continue
        line = line.replace("=", " ").replace(":", " ")
        parts = line.split()
        if len(parts) != 2 or parts[0].upper() not in {"USD", "EUR", "XTR"}:
            errors.append(line)
            continue
        try:
            val = float(parts[1].replace(",", "."))
            if val < 0:
                raise ValueError
            updates[parts[0].upper()] = val
        except ValueError:
            errors.append(line)
    if errors or not updates:
        await message.answer("Не разобрал строки: отправь в формате USD = 85, EUR = 92, XTR = 1.3 (0 — отключить курс).")
        return
    await set_fx_rates(db, updates)
    await clear_state_keep_data(state)
    rates = await get_fx_rates(db)
    b = InlineKeyboardBuilder()
    b.row(IB(text="⬅️ К курсам", callback_data="adm:rates"))
    b.row(IB(text="🏠 В админку", callback_data="adm:menu"))
    await safe_answer(
        message,
        f"✅ Курсы обновлены: USD = {fmt_num(rates['USD'])}, EUR = {fmt_num(rates['EUR'])}, XTR = {fmt_num(rates['XTR'])}.",
        b.as_markup(),
    )


@router.message(StateFilter("*"), F.text, ~F.text.startswith("/"))
async def msg_admin_wrong_format(message: Message) -> None:
    await message.answer("Не понимаю этот формат для текущего шага. Посмотри пример в сообщении выше или нажми /cancel.")

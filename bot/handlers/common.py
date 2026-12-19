from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message, InlineKeyboardButton
from aiogram.utils.keyboard import InlineKeyboardBuilder

IB = InlineKeyboardButton

from bot.db import Database
from bot.handlers.helpers import get_compare_count, provider_stats, safe_answer, safe_edit
from bot.keyboards.inline import home_row, main_menu_kb
from bot.services.referral import get_referral_stats, get_top_referrers, register_user_and_referral
from bot.utils.text import h

router = Router(name="common")
router.message.filter(F.chat.type == "private")

ABOUT_TEXT = (
    "<b>ℹ️ Как устроен этот бот</b>\n\n"
    "• Мы собираем тарифы разных Telegram VPN-ботов в одном месте и пересчитываем их к <b>цене за 30 дней</b>, "
    "чтобы было видно, где реально выгоднее.\n"
    "• Пробные тарифы (например, 3 дня за 1 ₽) по умолчанию скрыты из общей выдачи, их можно включить в фильтрах.\n"
    "• Валюты разные: рубли, евро, доллары и Telegram Stars. Для ранжирования и фильтра по бюджету можно задать курсы в админке.\n\n"
    "<b>💸 Как работает оплата через рефку</b>\n"
    "Ты выбираешь тариф и нажимаешь «Перейти к оплате». Бот открывает VPN-бота продавца по <b>реферальной ссылке</b> "
    "(с нашим реф-кодом или партнёрским URL). Деньги и подписка оформляются напрямую у VPN-провайдера — этот агрегатор не принимает платежи. "
    "Если владелец сервиса участвует в партнёрской программе, он получает комиссию от сервиса.\n\n"
    "<b>⚠️ Защита от мошенников</b>\n"
    "Под популярные VPN часто копируют имена ботов. Проверяй username бота на экране оплаты и ссылку на официальный сайт. "
    "Цены могут меняться — итоговую сумму смотри в самом VPN-боте перед оплатой."
)


@router.message(CommandStart())
async def cmd_start(
    message: Message, command: CommandObject, state: FSMContext, db: Database, bot_username: str
) -> None:
    await state.clear()
    credited = False
    if message.from_user is not None:
        credited = await register_user_and_referral(db, message.from_user, command.args)
        if credited and command.args:
            referrer_id = int(command.args.split("_")[1])
            try:
                await message.bot.send_message(
                    referrer_id,
                    f"🎉 По твоей реф-ссылке пришёл новый пользователь: {h(message.from_user.first_name or 'друг')}!",
                    parse_mode="HTML",
                )
            except Exception:
                pass

    p_cnt, t_cnt = await provider_stats(db)
    cmp_cnt = await get_compare_count(db, message.from_user.id) if message.from_user else 0
    text = (
        "👋 <b>VPN Маркет</b> — все популярные VPN-боты Telegram в одном месте.\n\n"
        f"В каталоге сейчас: <b>{p_cnt}</b> сервисов и <b>{t_cnt}</b> тарифов.\n"
        "Сравнивай цену за месяц, трафик и число устройств, следи за снижением цены и переходи на оплату в выбранный сервис.\n\n"
        "<i>Переход на покупку происходит по реферальным ссылкам — это ничего не делает цену выше для тебя.</i>"
    )
    await message.answer(text, reply_markup=main_menu_kb(cmp_cnt), parse_mode="HTML", disable_web_page_preview=True)


@router.message(Command("help"))
async def cmd_help(message: Message, state: FSMContext) -> None:
    await state.clear()
    await safe_answer(message, ABOUT_TEXT, main_menu_kb())


@router.message(Command("cancel"))
async def cmd_cancel(message: Message, state: FSMContext, db: Database) -> None:
    await state.clear()
    cmp_cnt = await get_compare_count(db, message.from_user.id) if message.from_user else 0
    await safe_answer(message, "Действие отменено. Возвращаемся в меню 👇", main_menu_kb(cmp_cnt))


@router.message(Command("admin"))
async def non_admin_admin_cmd(message: Message) -> None:
    await safe_answer(message, "🔒 Эта команда доступна только администратору бота.", home_row())


@router.callback_query(F.data == "menu:home")
async def cb_home(cb: CallbackQuery, db: Database, state: FSMContext) -> None:
    await state.set_state(None)
    cmp_cnt = await get_compare_count(db, cb.from_user.id)
    p_cnt, t_cnt = await provider_stats(db)
    text = (
        "👋 <b>VPN Маркет</b> — сравнение цен Telegram VPN-ботов.\n\n"
        f"Доступно: <b>{p_cnt}</b> сервисов, <b>{t_cnt}</b> платных тарифов."
    )
    await cb.answer()
    await safe_edit(cb, text, main_menu_kb(cmp_cnt))


@router.callback_query(F.data == "menu:about")
async def cb_about(cb: CallbackQuery) -> None:
    await cb.answer()
    await safe_edit(cb, ABOUT_TEXT, home_row())


@router.callback_query(F.data == "noop")
async def cb_noop(cb: CallbackQuery) -> None:
    await cb.answer()


async def _ref_text_and_kb(db: Database, user_id: int, bot_username: str):
    from urllib.parse import quote

    stats = await get_referral_stats(db, user_id)
    link = f"https://t.me/{bot_username}?start=ref_{user_id}"
    text = (
        "<b>🤝 Твоя реферальная ссылка на этот бот</b>\n\n"
        f"<code>{h(link)}</code>\n\n"
        f"Приглашено друзей: <b>{stats['invited']}</b>\n\n"
        "Отправь ссылку друзьям, которым нужен VPN — бот запомнит, кто кого пригласил. "
        "А чтобы зарабатывать на покупках, владелец бота подключает партнёрские программы самих VPN-сервисов в админке."
    )
    tops = await get_top_referrers(db, limit=5)
    if tops:
        lines = ["\n<b>🏆 Топ приглашающих:</b>"]
        for i, t in enumerate(tops, start=1):
            name = f"@{t['username']}" if t["username"] else h(t["first_name"] or "Пользователь")
            lines.append(f"{i}. {name} — {t['invited']}")
        text += "\n".join(lines)

    b = InlineKeyboardBuilder()
    share_url = f"https://t.me/share/url?url={quote(link, safe='')}&text={quote('Сравни цены VPN-ботов в одном месте 👇', safe='')}"
    b.row(IB(text="📨 Поделиться ссылкой", url=share_url))
    b.row(IB(text="🏠 В меню", callback_data="menu:home"))
    return text, b.as_markup()


@router.callback_query(F.data == "menu:ref")
async def cb_my_ref(cb: CallbackQuery, db: Database, bot_username: str) -> None:
    await cb.answer()
    text, kb = await _ref_text_and_kb(db, cb.from_user.id, bot_username)
    await safe_edit(cb, text, kb)


@router.message(Command("ref"))
async def cmd_my_ref(message: Message, db: Database, bot_username: str) -> None:
    if message.from_user is None:
        return
    text, kb = await _ref_text_and_kb(db, message.from_user.id, bot_username)
    await safe_answer(message, text, kb)

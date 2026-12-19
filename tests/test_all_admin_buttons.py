from aiogram.methods import SendDocument

from tests.conftest import make_callback_update, make_message_update, make_user


async def test_every_admin_button_renders_without_errors(seeded_db, dp, bot, fake_session):
    admin = make_user(900001, "Admin")
    await dp.feed_update(bot, make_message_update(admin, "/admin", 100))

    simple_buttons = [
        "adm:stats",
        "adm:addprov",
        "adm:pick:at",
        "adm:pick:ref",
        "adm:pick:feed",
        "adm:pick:card",
        "adm:import",
        "adm:template:csv",
        "adm:template:json",
        "adm:export",
        "adm:export:csv",
        "adm:export:json",
        "adm:sync",
        "adm:rates",
        "adm:rates:edit",
        "adm:menu",
    ]
    for idx, cb_data in enumerate(simple_buttons, start=200):
        await dp.feed_update(bot, make_callback_update(admin, cb_data, update_id=idx))
        if cb_data == "adm:export:csv":
            assert any(isinstance(m, SendDocument) for m in fake_session.calls)

    await dp.feed_update(bot, make_callback_update(admin, "adm:rates:edit", 216))
    await dp.feed_update(bot, make_message_update(admin, "USD = 85\nEUR = 95\nXTR = 1.4", 217))
    # Курсы валют сохраняются
    rates = await __import__("bot.services.catalog", fromlist=["get_fx_rates"]).get_fx_rates(seeded_db)
    assert rates["USD"] > 0

    prov = await seeded_db.fetchone("SELECT * FROM providers LIMIT 1")
    pid = prov["id"]

    # Карточка сервиса, реф-ссылка, фид, переключение активности
    for i, cb in enumerate(
        [f"adm:card:{pid}", f"adm:ref:{pid}", f"adm:feed:{pid}", f"adm:toggle:{pid}", f"adm:toggle:{pid}", f"adm:refclear:{pid}"],
        start=300,
    ):
        await dp.feed_update(bot, make_callback_update(admin, cb, update_id=i))
        await dp.feed_update(bot, make_callback_update(admin, "adm:menu", update_id=i + 50))

    # Установка текстового кода рефки
    await dp.feed_update(bot, make_callback_update(admin, f"adm:ref:{pid}", 400))
    await dp.feed_update(bot, make_message_update(admin, "mySuperRef_1", 401))
    row = await seeded_db.fetchone("SELECT ref_start FROM providers WHERE id = ?", (pid,))
    assert row["ref_start"] == "mySuperRef_1"


async def test_menu_button_exits_alert_fsm_state(seeded_db, dp, bot, fake_session):
    user = make_user(777)
    await dp.feed_update(bot, make_message_update(user, "/start", 500))
    t = await seeded_db.fetchone("SELECT id FROM tariffs WHERE price >= 100 LIMIT 1")

    await dp.feed_update(bot, make_callback_update(user, f"alert:set:{t['id']}", 501))
    # Нажимаем «В главное меню» из экрана ввода порога — состояние ввода должно сброситься
    await dp.feed_update(bot, make_callback_update(user, "menu:home", 502))
    await dp.feed_update(bot, make_message_update(user, "99", 503))

    alerts = await seeded_db.fetchall("SELECT * FROM price_alerts WHERE user_id = 777")
    assert alerts == []


async def test_referral_deep_link_via_start_command(seeded_db, dp, bot, fake_session):
    a = make_user(3001, "Алиса", "alice3001")
    b = make_user(3002, "Борис", "boris3002")

    await dp.feed_update(bot, make_message_update(a, "/start", 600))
    await dp.feed_update(bot, make_message_update(b, "/start ref_3001", 601))

    row_b = await seeded_db.fetchone("SELECT referred_by FROM users WHERE user_id = 3002")
    assert row_b and row_b["referred_by"] == 3001

    # Пользователь открывает «Моя реф-ссылка»
    await dp.feed_update(bot, make_callback_update(b, "menu:ref", 602))
    texts = [m.text or "" for m in fake_session.calls if hasattr(m, "text") and m.text]
    assert any("ref_3002" in t for t in texts)

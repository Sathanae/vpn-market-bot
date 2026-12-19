from aiogram.methods import AnswerCallbackQuery, EditMessageText, SendMessage

from tests.conftest import make_callback_update, make_doc_update, make_message_update, make_user


def last_method_text(fake_session):
    for m in reversed(fake_session.calls):
        if isinstance(m, (SendMessage, EditMessageText)):
            return m.text or ""
    return ""


async def test_user_journey_from_start_to_ref_buy(seeded_db, dp, bot, fake_session):
    user = make_user(101)
    await dp.feed_update(bot, make_message_update(user, "/start ref_999999", 1))
    assert "VPN Маркет" in last_method_text(fake_session)

    await dp.feed_update(bot, make_callback_update(user, "menu:catalog", 2))
    assert "Тарифы VPN-ботов" in last_method_text(fake_session)

    tariff = await seeded_db.fetchone(
        "SELECT t.*, p.ref_start FROM tariffs t JOIN providers p ON p.id = t.provider_id WHERE p.bot_username = 'gonka_vpn_bot' AND t.duration_days = 30 AND t.price = 99"
    )
    await dp.feed_update(bot, make_callback_update(user, f"tariff:{tariff['id']}", 3))
    assert "Перейти к оплате" in last_method_text(fake_session) or "Gonka" in last_method_text(fake_session)

    # Включаем реф-ссылку провайдеру и переходим на экран оплаты
    await seeded_db.execute("UPDATE providers SET ref_start = 'my_ref_777' WHERE bot_username = 'gonka_vpn_bot'")
    await dp.feed_update(bot, make_callback_update(user, f"buy:{tariff['id']}", 4))
    handoff_text = last_method_text(fake_session)
    assert "Переход к оплате" in handoff_text

    clicks = await seeded_db.fetchall("SELECT * FROM referral_clicks WHERE user_id = 101")
    assert len(clicks) == 1

    # Проверяем, что последняя клавиатура содержит реф-URL
    last_edit = [m for m in fake_session.calls if isinstance(m, EditMessageText)][-1]
    urls = [btn.url for row in last_edit.reply_markup.inline_keyboard for btn in row if btn.url]
    assert any("https://t.me/gonka_vpn_bot?start=my_ref_777" in u for u in urls)


async def test_compare_and_filter_fsm_flow(seeded_db, dp, bot, fake_session):
    user = make_user(202)
    await dp.feed_update(bot, make_message_update(user, "/start", 10))
    tariff = await seeded_db.fetchone("SELECT id FROM tariffs WHERE is_trial = 0 LIMIT 1")

    await dp.feed_update(bot, make_callback_update(user, f"cmp:toggle:{tariff['id']}:d", 11))
    saved = await seeded_db.fetchone("SELECT * FROM compare_items WHERE user_id = 202")
    assert saved is not None

    await dp.feed_update(bot, make_callback_update(user, "menu:compare", 12))
    assert "Сравнение" in last_method_text(fake_session)

    # Поиск по тексту через FSM
    await dp.feed_update(bot, make_callback_update(user, "menu:search", 13))
    await dp.feed_update(bot, make_message_update(user, "Vesna", 14))
    assert "найдено: <b>3</b>" in last_method_text(fake_session) or "Vesna" in last_method_text(fake_session)

    # /cancel в состоянии ввода сбрасывает состояние
    await dp.feed_update(bot, make_callback_update(user, "menu:filters", 15))
    await dp.feed_update(bot, make_callback_update(user, "flt:budget", 16))
    await dp.feed_update(bot, make_message_update(user, "120", 17))
    assert "120" in last_method_text(fake_session)


async def test_admin_only_access_and_crud_via_bot(seeded_db, dp, bot, fake_session):
    admin_user = make_user(900001, "Админ", "admin1")
    normal_user = make_user(12345, "Обычный", "user2")

    # Обычный пользователь не открывает админку
    await dp.feed_update(bot, make_message_update(normal_user, "/admin", 30))
    assert "доступна только администратору" in last_method_text(fake_session)

    # Нажатие чужой админ-кнопки не вызывает админ-меню
    await dp.feed_update(bot, make_callback_update(normal_user, "adm:stats", 31))
    answers = [m for m in fake_session.calls if isinstance(m, AnswerCallbackQuery)]
    assert answers and "администратору" in answers[-1].text
    assert not any(isinstance(m, EditMessageText) and "Статистика каталога" in (m.text or "") for m in fake_session.calls[-3:])

    # Админ открывает /admin и добавляет сервис одной строкой
    await dp.feed_update(bot, make_message_update(admin_user, "/admin", 32))
    assert "Админ-панель" in last_method_text(fake_session)

    await dp.feed_update(bot, make_callback_update(admin_user, "adm:addprov", 33))
    await dp.feed_update(
        bot,
        make_message_update(admin_user, "ТестVPN | @testvpn_shop_bot | https://t.me/testvpn_shop_bot?start=bonus99 | Проверка", 34),
    )
    prov = await seeded_db.fetchone("SELECT * FROM providers WHERE bot_username = 'testvpn_shop_bot'")
    assert prov is not None and prov["ref_start"] == "bonus99"

    # Добавляем два тарифа одним сообщением
    await dp.feed_update(bot, make_callback_update(admin_user, f"adm:at:{prov['id']}", 35))
    await dp.feed_update(
        bot,
        make_message_update(admin_user, "Месяц | 30 | 150 | безлимит | 3\nГод | 365 | 1200 | безлимит | 3", 36),
    )
    tariffs = await seeded_db.fetchall("SELECT * FROM tariffs WHERE provider_id = ?", (prov["id"],))
    assert len(tariffs) == 2

    # Настраиваем партнёрский URL с макросом click_id
    await dp.feed_update(bot, make_callback_update(admin_user, f"adm:ref:{prov['id']}", 37))
    await dp.feed_update(
        bot, make_message_update(admin_user, "https://partner.example/offer?sub={click_id}", 38)
    )
    prov = await seeded_db.fetchone("SELECT * FROM providers WHERE id = ?", (prov["id"],))
    assert prov["affiliate_url"] == "https://partner.example/offer?sub={click_id}"

    # Пользователь переходит на тариф этого сервиса -> ссылка открывается с click_id
    await dp.feed_update(bot, make_callback_update(normal_user, f"buy:{tariffs[0]['id']}", 39))
    last_edit = [m for m in fake_session.calls if isinstance(m, EditMessageText)][-1]
    urls = [btn.url for row in last_edit.reply_markup.inline_keyboard for btn in row if btn.url]
    assert urls and "sub=" in urls[0] and "{click_id}" not in urls[0]


async def test_admin_csv_import_via_document(seeded_db, dp, bot, fake_session, monkeypatch):
    async def fake_download(file, destination=None, **kwargs):
        destination.write(
            "\ufeffprovider_name,bot_username,tariff_title,duration_days,price,currency\n"
            "ИмпортТест,imported_test_bot,Базовый,30,175,RUB\n".encode("utf-8-sig")
        )
        return destination

    monkeypatch.setattr(bot, "download", fake_download)
    admin_user = make_user(900001)

    await dp.feed_update(bot, make_callback_update(admin_user, "adm:import", 50))
    await dp.feed_update(bot, make_doc_update(admin_user, "file123", "prices.csv", 51))

    prov = await seeded_db.fetchone("SELECT * FROM providers WHERE bot_username = 'imported_test_bot'")
    assert prov is not None
    assert "Тарифов добавлено: 1" in last_method_text(fake_session)


async def test_start_resets_admin_tariff_fsm(seeded_db, dp, bot, fake_session):
    admin_user = make_user(900001)
    await dp.feed_update(bot, make_message_update(admin_user, "/admin", 80))
    prov = await seeded_db.fetchone("SELECT id FROM providers LIMIT 1")
    await dp.feed_update(bot, make_callback_update(admin_user, f"adm:at:{prov['id']}", 81))
    # Пишет /start вместо строки тарифа — не должно попасть в парсер тарифов, а состояние должно сброситься
    await dp.feed_update(bot, make_message_update(admin_user, "/start", 82))
    assert "VPN Маркет" in last_method_text(fake_session)
    await dp.feed_update(bot, make_message_update(admin_user, "просто текст не тариф", 83))
    # Текст не обработался как попытка добавить тариф
    assert "Ошибки" not in last_method_text(fake_session)

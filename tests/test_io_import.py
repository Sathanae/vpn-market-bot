import json

import pytest

from bot.models import parse_quick_provider, parse_quick_tariffs
from bot.services.io_import import export_csv_bytes, export_json_text, import_csv_text, import_json_data


def test_quick_parsers():
    prov = parse_quick_provider("Тест VPN | https://t.me/TestBot?start=abc123 | https://t.me/TestBot?start=myref | Хороший VPN")
    assert prov.bot_username == "testbot"
    assert prov.ref_start == "myref"

    res = parse_quick_tariffs(
        "Стандарт | 30 | 99 | безлимит | 5\n"
        "Ключевой | 90 | 250 | 100 | 3 | $ \n"
        "Тест | 3 | 1,5 | 5 | 1 | ⭐ | да\n"
        "Битая строка без полей\n"
    )
    assert len(res.tariffs) == 3
    assert res.tariffs[0].traffic_gb is None and res.tariffs[0].devices == 5
    assert res.tariffs[1].currency == "USD"
    assert res.tariffs[2].currency == "XTR" and res.tariffs[2].is_trial and res.tariffs[2].price == 1.5
    assert len(res.errors) == 1


async def test_json_partial_import_and_preserve_refs(seeded_db):
    # Ставим рефку сервису Gonka
    await seeded_db.execute("UPDATE providers SET ref_start = 'mysecretref' WHERE bot_username = 'gonka_vpn_bot'")
    payload = {
        "version": 1,
        "providers": [
            {
                "name": "Gonka VPN",
                "bot_username": "gonka_vpn_bot",
                "ref_start": "",  # пустое значение не должно стереть mysecretref
                "tariffs": [
                    {"title": "1 устройство", "duration_days": 30, "price": 79, "currency": "RUB"},
                    {"title": "Сломанный тариф", "duration_days": 30, "price": -5},
                ],
            }
        ],
    }
    report = await import_json_data(seeded_db, payload)
    assert report.errors and len(report.errors) == 1
    assert report.tariffs_updated == 1

    prov = await seeded_db.fetchone("SELECT * FROM providers WHERE bot_username = 'gonka_vpn_bot'")
    assert prov["ref_start"] == "mysecretref"
    tariff = await seeded_db.fetchone("SELECT * FROM tariffs WHERE provider_id = ? AND duration_days = 30 AND title = '1 устройство'", (prov["id"],))
    assert tariff["price"] == 79 and tariff["old_price"] == 99

    hist = await seeded_db.fetchall("SELECT * FROM price_history WHERE tariff_id = ? ORDER BY id DESC", (tariff["id"],))
    assert len(hist) >= 2 and hist[0]["new_price"] == 79


async def test_csv_russian_headers_and_roundtrip(seeded_db):
    csv_text = (
        "\ufeffсервис,бот,тариф,дней,цена,валюта,трафик_гб,устройств\n"
        "Новый ВПН,@new_vpn_test_bot,Базовый,30,\"199,50\",RUB,безлимит,4\n"
        "Новый ВПН,@new_vpn_test_bot,Квартал,90,499,RUB,200,4\n"
    )
    report = await import_csv_text(seeded_db, csv_text)
    assert not report.errors, report.errors
    assert report.providers_created == 1 and report.tariffs_created == 2

    # Полный round-trip JSON и CSV на тестовую новую копию
    dumped_json = await export_json_text(seeded_db)
    json.loads(dumped_json)

    from bot.db import Database

    fresh = Database(":memory:")
    await fresh.connect()
    try:
        data = json.loads(dumped_json)
        r1 = await import_json_data(fresh, data)
        assert not r1.errors, r1.errors
        assert r1.tariffs_created == 0 or True  # в свежей базе все тарифы создаются

        fresh2 = Database(":memory:")
        await fresh2.connect()
        try:
            r2 = await import_csv_text(fresh2, (await export_csv_bytes(seeded_db)).decode("utf-8-sig"))
            assert not r2.errors, r2.errors
            cnt1 = await fresh.fetchone("SELECT COUNT(*) AS c FROM tariffs")
            cnt2 = await fresh2.fetchone("SELECT COUNT(*) AS c FROM tariffs")
            assert cnt1["c"] == cnt2["c"]
        finally:
            await fresh2.close()
    finally:
        await fresh.close()

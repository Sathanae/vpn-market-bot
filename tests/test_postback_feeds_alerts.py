import aiohttp
import pytest
from aiohttp.test_utils import TestClient, TestServer

from bot.services.feeds import sync_provider_feed, validate_feed_url_static
from bot.services.postback import create_postback_app
from bot.services.referral import record_click
from bot.services.storage import collect_due_alerts, upsert_tariff
from bot.models import TariffIn


def test_feed_url_ssrf_guard():
    for bad in (
        "file:///etc/passwd",
        "ftp://example.com/a",
        "http://localhost/feed.json",
        "http://127.0.0.1/feed.json",
        "http://10.1.2.3/feed.json",
        "http://192.168.0.10/feed.json",
        "http://172.16.5.5/feed.json",
    ):
        with pytest.raises(ValueError):
            validate_feed_url_static(bad)

    validate_feed_url_static("https://example.com/feed.json")


async def test_sync_feed_updates_prices_preserves_refs(seeded_db, monkeypatch):
    prov = await seeded_db.fetchone("SELECT * FROM providers WHERE bot_username = 'gonka_vpn_bot'")
    await seeded_db.execute("UPDATE providers SET ref_start = 'ref_keep_me' WHERE id = ?", (prov["id"],))
    prov = dict(prov, ref_start="ref_keep_me", price_feed_url="https://example.com/feed.json")

    async def fake_fetch(session, url):
        return {
            "tariffs": [
                {"title": "1 устройство", "duration_days": 30, "price": 88, "currency": "RUB", "devices": 1},
                {"title": "Новый тариф", "duration_days": 180, "price": 450, "currency": "RUB"},
            ]
        }

    monkeypatch.setattr("bot.services.feeds.fetch_feed_json", fake_fetch)
    async with aiohttp.ClientSession() as session:
        report = await sync_provider_feed(seeded_db, session, prov)

    assert not report.errors
    assert report.tariffs_created == 1 and report.tariffs_updated == 1
    assert report.changed_tariff_ids

    row = await seeded_db.fetchone("SELECT * FROM providers WHERE id = ?", (prov["id"],))
    assert row["ref_start"] == "ref_keep_me"


async def test_sync_feed_bare_tariff_list_and_collect_all_alerts(seeded_db, monkeypatch):
    prov = await seeded_db.fetchone("SELECT * FROM providers WHERE bot_username = 'gonka_vpn_bot'")
    prov = dict(prov, price_feed_url="https://example.com/feed.json")

    async def fake_fetch(session, url):
        return [{"title": "BareList", "duration_days": 30, "price": 120, "currency": "RUB"}]

    monkeypatch.setattr("bot.services.feeds.fetch_feed_json", fake_fetch)
    async with aiohttp.ClientSession() as session:
        report = await sync_provider_feed(seeded_db, session, prov)
    assert not report.errors and report.tariffs_created == 1

    # collect_due_alerts без явного списка ID не должен падать и должен проверять всю базу
    await seeded_db.execute(
        "INSERT INTO price_alerts (user_id, tariff_id, target_price, currency, active, created_at) "
        "SELECT 42, id, price + 1, currency, 1, '2026-12-20' FROM tariffs WHERE title = 'BareList'"
    )
    due = await collect_due_alerts(seeded_db)
    assert any(a["user_id"] == 42 for a in due)


async def test_price_alerts_trigger_once_and_currency_specific(db, seeded_db):
    prov = await seeded_db.fetchone("SELECT id FROM providers LIMIT 1")
    res = await upsert_tariff(seeded_db, prov["id"], TariffIn(title="Алерт-тест", duration_days=30, price=200, currency="RUB"))
    tid = res["id"]
    await seeded_db.execute(
        "INSERT INTO price_alerts (user_id, tariff_id, target_price, currency, active, created_at) VALUES (1, ?, 150, 'RUB', 1, '2026-12-20')",
        (tid,),
    )
    await seeded_db.execute(
        "INSERT INTO price_alerts (user_id, tariff_id, target_price, currency, active, created_at) VALUES (2, ?, 150, 'USD', 1, '2026-12-20')",
        (tid,),
    )

    # 180 рублей > 150 — никого не будим
    await upsert_tariff(seeded_db, prov["id"], TariffIn(title="Алерт-тест", duration_days=30, price=180, currency="RUB"))
    assert await collect_due_alerts(seeded_db, [tid]) == []

    # Снижаем до 140 — срабатывает только RUB-подписка, второй раз повторно не шлём
    await upsert_tariff(seeded_db, prov["id"], TariffIn(title="Алерт-тест", duration_days=30, price=140, currency="RUB"))
    due = await collect_due_alerts(seeded_db, [tid])
    assert len(due) == 1 and due[0]["user_id"] == 1
    assert await collect_due_alerts(seeded_db, [tid]) == []


async def test_postback_auth_linking_and_idempotency(seeded_db):
    prov = await seeded_db.fetchone("SELECT * FROM providers WHERE bot_username = 'yagavpn_bot'")
    click_id, _ = await record_click(seeded_db, 555, prov)

    secret = "super-secret-token-32-chars-long!"
    app = create_postback_app(seeded_db, secret)
    async with TestClient(TestServer(app)) as client:
        r = await client.get(f"/postback?secret=wrong&click_id={click_id}&tx_id=t1&commission=50")
        assert r.status == 403

        r = await client.get(
            f"/postback?secret={secret}&click_id={click_id}&tx_id=order_42&status=hold&order_amount=249&commission=75&currency=RUB"
        )
        assert r.status == 200 and (await r.json())["ok"] is True

        # Повтор по тому же tx_id со статусом approved должен обновить запись, а не создать дубль
        r2 = await client.post(
            "/postback",
            json={"click_id": click_id, "tx_id": "order_42", "status": "paid", "order_amount": 249, "commission": 80},
            headers={"X-Postback-Secret": secret},
        )
        body = await r2.json()
        assert r2.status == 200 and body["updated"] is True

        rows = await seeded_db.fetchall("SELECT * FROM conversions WHERE tx_id = 'order_42'")
        assert len(rows) == 1
        assert rows[0]["status"] == "approved"
        assert rows[0]["provider_id"] == prov["id"]
        assert rows[0]["commission"] == 80

        # Неизвестный click_id без указания провайдера -> 404
        r3 = await client.get(f"/postback?secret={secret}&click_id=nonexistent&tx_id=xx")
        assert r3.status == 404

        # Healthcheck открыт без секрета
        rh = await client.get("/health")
        assert rh.status == 200

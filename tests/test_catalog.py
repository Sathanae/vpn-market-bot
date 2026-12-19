import pytest

from bot.services.catalog import (
    SearchFilter,
    count_filtered_tariffs,
    format_compare,
    format_tariff_card,
    get_fx_rates,
    query_tariffs,
)


async def test_seed_loaded(seeded_db):
    providers = await seeded_db.fetchall("SELECT * FROM providers")
    tariffs = await seeded_db.fetchall("SELECT * FROM tariffs")
    assert len(providers) == 9
    assert len(tariffs) == 22


async def test_default_excludes_trials(seeded_db):
    rates = await get_fx_rates(seeded_db)
    items = await query_tariffs(seeded_db, SearchFilter(), rates, limit=None)
    assert items and all(not t["is_trial"] for t in items)
    # Самый дешёвый по эквиваленту в месяц — тариф за 249 ₽ / 90 дней (~83 ₽/мес), а не пробный за 1 ₽
    assert items[0]["monthly_native"] == pytest.approx(83.0, abs=0.01)
    assert all(t["price"] > 1 or t["duration_days"] > 3 for t in items)


async def test_monthly_normalization_and_duration_bucket(seeded_db):
    rates = await get_fx_rates(seeded_db)
    flt = SearchFilter(duration_bucket="quarter", include_trials=True)
    items = await query_tariffs(seeded_db, flt, rates, limit=None)
    assert items
    assert all(75 <= t["duration_days"] <= 105 for t in items)
    # 90 дней за 249 ₽ (Vesna / Gonka-эквиваленты) -> 83 ₽/мес
    cheapest = items[0]
    assert cheapest["monthly_native"] == pytest.approx(83.0, abs=0.5)


async def test_unlimited_devices_and_search_filters(seeded_db):
    rates = await get_fx_rates(seeded_db)
    unlimited = await query_tariffs(seeded_db, SearchFilter(unlimited_only=True), rates, limit=None)
    assert unlimited and all(t["traffic_gb"] is None for t in unlimited)

    fam = await query_tariffs(seeded_db, SearchFilter(min_devices=5), rates, limit=None)
    assert fam and all((t["devices"] or 0) >= 5 for t in fam)

    found = await query_tariffs(seeded_db, SearchFilter(query="gonka"), rates, limit=None)
    assert found and all(t["provider_name"] == "Gonka VPN" for t in found)


async def test_fx_rates_and_budget_filter(seeded_db):
    rates = await get_fx_rates(seeded_db)
    # Без курса EUR тарифы в евро не должны попадать под рублёвый бюджет
    budget_no_fx = await query_tariffs(seeded_db, SearchFilter(max_monthly_rub=150), rates, limit=None)
    assert all(t["currency"] == "RUB" for t in budget_no_fx)

    # Задаём курс EUR=90: GenVPN VIP за 8.99 EUR/мес (~809 ₽/мес) попадает в бюджет 1000 ₽/мес
    rates["EUR"] = 90.0
    budget_fx = await query_tariffs(seeded_db, SearchFilter(max_monthly_rub=1000), rates, limit=None)
    eur_items = [t for t in budget_fx if t["currency"] == "EUR"]
    assert eur_items and all(t["monthly_rub"] <= 1000 for t in budget_fx)

    tight = await query_tariffs(seeded_db, SearchFilter(max_monthly_rub=100), rates, limit=None)
    assert all(t["currency"] == "RUB" for t in tight)


async def test_cards_render_cleanly(seeded_db):
    rates = await get_fx_rates(seeded_db)
    items = await query_tariffs(seeded_db, SearchFilter(), rates, limit=5)
    card = format_tariff_card(items[0], rates)
    assert "<b>" in card and "Цена" in card
    cmp_text = format_compare(items[:5], rates)
    assert "Сравнение" in cmp_text
    assert count_filtered_tariffs is not None

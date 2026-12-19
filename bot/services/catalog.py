from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

from bot.db import Database, utcnow
from bot.utils.text import (
    CURRENCY_SYMBOLS,
    devices_label,
    duration_label,
    fmt_money,
    fmt_num,
    h,
    short_button,
    traffic_label,
)

DURATION_BUCKETS: dict[str, tuple[str, tuple[int, int] | None]] = {
    "any": ("Любой срок", None),
    "month": ("~1 месяц (20–35 дн.)", (20, 35)),
    "quarter": ("~3 месяца (75–105 дн.)", (75, 105)),
    "halfyear": ("~6 месяцев (160–200 дн.)", (160, 200)),
    "year": ("~1 год (340–380 дн.)", (340, 380)),
}

SORTS = {
    "monthly": "₽/мес. (выгодная цена за месяц)",
    "total": "По итоговой цене за весь срок",
    "devices": "По числу устройств",
}

TARIFF_SELECT = """
SELECT t.*, p.name AS provider_name, p.bot_username, p.ref_start, p.affiliate_url,
       p.website_url, p.is_verified, p.notes AS provider_notes
FROM tariffs t
JOIN providers p ON p.id = t.provider_id
"""


@dataclass
class SearchFilter:
    query: str = ""
    duration_bucket: str = "any"
    unlimited_only: bool = False
    include_trials: bool = False
    max_monthly_rub: float | None = None
    min_devices: int | None = None
    sort_by: str = "monthly"
    page: int = 0

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "SearchFilter":
        if not isinstance(data, dict):
            return cls()
        allowed = {k: v for k, v in data.items() if k in cls.__dataclass_fields__}
        obj = cls(**allowed)
        if obj.duration_bucket not in DURATION_BUCKETS:
            obj.duration_bucket = "any"
        if obj.sort_by not in SORTS:
            obj.sort_by = "monthly"
        return obj

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


async def get_fx_rates(db: Database) -> dict[str, float]:
    """Курсы: сколько RUB стоит 1 единица валюты. 0 = курс не задан, сравнение в рублях не выполняется."""
    rates = {"RUB": 1.0, "USD": 0.0, "EUR": 0.0, "XTR": 0.0}
    rows = await db.fetchall("SELECT key, value FROM settings WHERE key LIKE 'rate_%'")
    for row in rows:
        code = row["key"].removeprefix("rate_")
        if code in rates and code != "RUB":
            try:
                rates[code] = max(0.0, float(row["value"]))
            except ValueError:
                rates[code] = 0.0
    return rates


async def set_fx_rates(db: Database, rates: dict[str, float]) -> None:
    for code, value in rates.items():
        if code in {"USD", "EUR", "XTR"} and value >= 0:
            await db.execute(
                "INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (f"rate_{code}", str(value)),
            )


def to_rub(amount: float, currency: str, rates: dict[str, float]) -> float | None:
    if currency == "RUB":
        return float(amount)
    rate = rates.get(currency, 0.0)
    return float(amount) * rate if rate and rate > 0 else None


def monthly_price(amount: float, duration_days: int) -> float:
    return round(amount * 30.0 / duration_days, 2)


def _enrich(item: dict[str, Any], rates: dict[str, float]) -> dict[str, Any]:
    item = dict(item)
    item["monthly_native"] = monthly_price(item["price"], item["duration_days"])
    item["price_rub"] = to_rub(item["price"], item["currency"], rates)
    item["monthly_rub"] = (
        round(item["price_rub"] * 30.0 / item["duration_days"], 2)
        if item["price_rub"] is not None
        else None
    )
    return item


async def query_tariffs(
    db: Database,
    flt: SearchFilter,
    rates: dict[str, float],
    *,
    limit: int | None = 10,
    offset: int = 0,
    provider_id: int | None = None,
    only_ids: list[int] | None = None,
) -> list[dict[str, Any]]:
    where = ["p.is_active = 1", "t.is_active = 1"]
    params: list[Any] = []

    if provider_id is not None:
        where.append("t.provider_id = ?")
        params.append(provider_id)
    if only_ids is not None:
        if not only_ids:
            return []
        where.append(f"t.id IN ({','.join('?' for _ in only_ids)})")
        params.extend(only_ids)
    if not flt.include_trials:
        where.append("t.is_trial = 0")

    bucket = DURATION_BUCKETS.get(flt.duration_bucket, DURATION_BUCKETS["any"])[1]
    if bucket is not None:
        where.append("t.duration_days BETWEEN ? AND ?")
        params.extend(bucket)
    if flt.unlimited_only:
        where.append("t.traffic_gb IS NULL")
    if flt.min_devices is not None:
        where.append("t.devices >= ?")
        params.append(flt.min_devices)
    if flt.query.strip():
        q = f"%{flt.query.strip()}%"
        where.append("(p.name LIKE ? OR t.title LIKE ? OR p.description LIKE ? OR p.bot_username LIKE ?)")
        params.extend([q, q, q, q])

    rows = await db.fetchall(f"{TARIFF_SELECT} WHERE {' AND '.join(where)}", tuple(params))
    items = [_enrich(r, rates) for r in rows]

    if flt.max_monthly_rub is not None:
        items = [i for i in items if i["monthly_rub"] is not None and i["monthly_rub"] <= flt.max_monthly_rub]

    def sort_key(i: dict[str, Any]) -> tuple:
        rub_ok = i["monthly_rub"] is not None
        if flt.sort_by == "devices":
            return (-(i["devices"] or 0), 0 if rub_ok else 1, i["monthly_rub"] if rub_ok else i["monthly_native"], i["id"])
        value = i["monthly_rub"] if rub_ok else i["monthly_native"]
        total = i["price_rub"] if rub_ok else i["price"]
        first = value if flt.sort_by == "monthly" else total
        return (0 if rub_ok else 1, first, i["duration_days"], i["id"])

    items.sort(key=sort_key)
    if limit is None:
        return items
    return items[max(0, offset) : max(0, offset) + limit]


async def count_filtered_tariffs(
    db: Database, flt: SearchFilter, rates: dict[str, float]
) -> int:
    items = await query_tariffs(db, flt, rates, limit=None)
    return len(items)


async def get_tariff(db: Database, tariff_id: int, rates: dict[str, float] | None = None) -> dict[str, Any] | None:
    row = await db.fetchone(f"{TARIFF_SELECT} WHERE t.id = ?", (tariff_id,))
    if row is None:
        return None
    if rates is not None:
        return _enrich(row, rates)
    return _enrich(row, await get_fx_rates(db))


async def get_provider(db: Database, provider_id: int) -> dict[str, Any] | None:
    return await db.fetchone("SELECT * FROM providers WHERE id = ?", (provider_id,))


async def list_providers(db: Database, *, include_inactive: bool = False) -> list[dict[str, Any]]:
    where = "" if include_inactive else "WHERE p.is_active = 1"
    providers = await db.fetchall(
        f"""SELECT p.*,
                   COUNT(t.id) AS tariff_count
            FROM providers p
            LEFT JOIN tariffs t ON t.provider_id = p.id AND t.is_active = 1 AND t.is_trial = 0
            {where}
            GROUP BY p.id
            ORDER BY p.name COLLATE NOCASE""",
    )
    rates = await get_fx_rates(db)
    all_items = await query_tariffs(db, SearchFilter(), rates, limit=None)
    by_prov: dict[int, list[dict[str, Any]]] = {}
    for item in all_items:
        by_prov.setdefault(item["provider_id"], []).append(item)
    for p in providers:
        items = by_prov.get(p["id"], [])
        p["min_monthly_label"] = fmt_money(items[0]["monthly_native"], items[0]["currency"]) if items else "—"
    return providers


def tariff_button_text(t: dict[str, Any]) -> str:
    mark = "🧪 " if t["is_trial"] else ""
    unlim = "∞" if t["traffic_gb"] is None else f"{t['traffic_gb']}ГБ"
    return short_button(
        f"{mark}{t['provider_name']} · {t['title']} · {fmt_money(t['price'], t['currency'])} ({fmt_money(t['monthly_native'], t['currency'])}/мес, {unlim})"
    )


def format_filter_summary(flt: SearchFilter, rates: dict[str, float]) -> str:
    parts = [f"Срок: {DURATION_BUCKETS.get(flt.duration_bucket, DURATION_BUCKETS['any'])[0]}"]
    if flt.query:
        parts.append(f"Поиск: «{h(flt.query)}»")
    if flt.unlimited_only:
        parts.append("только безлимит")
    if flt.min_devices:
        parts.append(f"от {flt.min_devices} устройств")
    if flt.max_monthly_rub is not None:
        parts.append(f"не дороже {fmt_num(flt.max_monthly_rub)} ₽/мес")
    parts.append("с пробными" if flt.include_trials else "без пробных тарифов")
    missing_rates = [c for c in ("USD", "EUR", "XTR") if rates.get(c, 0) <= 0]
    extra = (
        f"\n⚠️ Курс не задан для {', '.join(missing_rates)} — такие цены показываются в своей валюте в конце списка."
        if missing_rates
        else ""
    )
    return " · ".join(parts) + f"\nСортировка: {SORTS.get(flt.sort_by, SORTS['monthly'])}{extra}"


def format_tariff_card(t: dict[str, Any], rates: dict[str, float]) -> str:
    verified = "✅ " if t["is_verified"] else "⚠️ "
    lines = [
        f"{verified}<b>{h(t['provider_name'])}</b> — {h(t['title'])}",
        "",
        f"💰 Цена: <b>{fmt_money(t['price'], t['currency'])}</b> за {duration_label(t['duration_days'])}",
        f"📊 Эквивалент: <b>{fmt_money(t['monthly_native'], t['currency'])}/мес</b> ({fmt_money(t['price'] / t['duration_days'], t['currency'])}/день)",
    ]
    if t.get("old_price") and t["old_price"] > t["price"]:
        lines.append(f"🏷 Старая цена: <s>{fmt_money(t['old_price'], t['currency'])}</s>")
    if t.get("price_rub") is not None and t["currency"] != "RUB":
        lines.append(f"≈ {fmt_money(t['price_rub'], 'RUB')} по заданному курсу")
    lines.append(f"📦 Трафик: {traffic_label(t['traffic_gb'])} · 📱 Устройств: {devices_label(t['devices'])}")
    if t["is_trial"]:
        lines.append("🧪 Это тестовый / пробный период")
    if t.get("promo_note"):
        lines.append(f"🎟 Примечание: {h(t['promo_note'])}")
    lines.append(f"🕒 Цена обновлена: {h(str(t['updated_at'])[:16].replace('T', ' '))} UTC")
    if t.get("provider_notes"):
        lines.append(f"ℹ️ {h(t['provider_notes'])}")
    if not t.get("bot_username") or (not t.get("ref_start") and not t.get("affiliate_url")):
        lines.append("\nℹ️ Реф-ссылка не настроена — кнопка ведёт напрямую в сервис.")
    lines.append("\n<i>Цены и условия могут меняться. Итоговую стоимость проверяйте в боте продавца перед оплатой.</i>")
    return "\n".join(lines)


def format_compare(items: list[dict[str, Any]], rates: dict[str, float]) -> str:
    if not items:
        return "Список сравнения пуст. Добавь тарифы кнопкой «📊 К сравнению» в карточке тарифа."
    enriched = [_enrich(i, rates) for i in items]
    lines = [f"<b>📊 Сравнение ({len(enriched)} из 5)</b>", ""]
    for idx, t in enumerate(enriched, start=1):
        per_day = t["price"] / t["duration_days"]
        lines.append(
            f"<b>{idx}) {h(t['provider_name'])} — {h(t['title'])}</b>\n"
            f"   • Цена: <b>{fmt_money(t['price'], t['currency'])}</b> за {t['duration_days']} дн.\n"
            f"   • В месяц: {fmt_money(t['monthly_native'], t['currency'])} · в день: {fmt_money(per_day, t['currency'])}\n"
            f"   • Трафик: {traffic_label(t['traffic_gb'])} · Устройства: {devices_label(t['devices'])}"
            + (" · 🧪 пробный" if t["is_trial"] else "")
        )
    currencies = {i["currency"] for i in enriched}
    if len(currencies) > 1:
        lines.append("\n⚠️ В сравнении разные валюты — сравнивай эквивалент в месяц и учитывай валюту оплаты.")
    lines.append("\nНиже кнопки перехода к оплате каждого варианта:")
    return "\n".join(lines)


async def format_price_history(db: Database, tariff_id: int, limit: int = 10) -> str:
    rows = await db.fetchall(
        "SELECT * FROM price_history WHERE tariff_id = ? ORDER BY id DESC LIMIT ?", (tariff_id, limit)
    )
    if not rows:
        return "История цен пока пуста."
    lines = ["<b>📈 История цены</b>", ""]
    for r in rows:
        when = str(r["changed_at"])[:16].replace("T", " ")
        if r["old_price"] is None:
            lines.append(f"• {when} UTC — первая запись: {fmt_money(r['new_price'], r['currency'])}")
        else:
            arrow = "↓" if r["new_price"] < r["old_price"] else "↑"
            lines.append(
                f"• {when} UTC — {arrow} {fmt_money(r['old_price'], r['currency'])} → <b>{fmt_money(r['new_price'], r['currency'])}</b>"
            )
    return "\n".join(lines)


def currency_symbol(code: str) -> str:
    return CURRENCY_SYMBOLS.get(code, code)

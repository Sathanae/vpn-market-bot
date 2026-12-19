from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from bot.db import Database, utcnow
from bot.models import ProviderIn, TariffIn


async def get_or_create_provider(
    db: Database, data: ProviderIn, *, preserve_refs: bool = True
) -> tuple[int, bool]:
    """Возвращает (provider_id, created). Никогда не затирает реф-поля пустыми значениями из прайс-импорта."""
    existing = None
    if data.bot_username:
        existing = await db.fetchone(
            "SELECT * FROM providers WHERE bot_username = ? COLLATE NOCASE", (data.bot_username,)
        )
    if existing is None:
        existing = await db.fetchone("SELECT * FROM providers WHERE name = ? COLLATE NOCASE", (data.name,))

    now = utcnow()
    if existing is None:
        pid = await db.execute(
            """INSERT INTO providers
               (name, bot_username, channel_username, website_url, description, notes, source_url,
                ref_start, affiliate_url, price_feed_url, is_verified, is_active, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)""",
            (
                data.name,
                data.bot_username,
                data.channel_username,
                data.website_url,
                data.description,
                data.notes,
                data.source_url,
                data.ref_start,
                data.affiliate_url,
                data.price_feed_url,
                int(data.is_verified),
                now,
                now,
            ),
        )
        return pid, True

    fields: dict[str, Any] = {
        "name": data.name,
        "bot_username": data.bot_username or existing["bot_username"],
        "is_verified": int(bool(existing["is_verified"] or data.is_verified)),
        "updated_at": now,
    }
    for col in ("channel_username", "website_url", "description", "notes", "source_url"):
        value = getattr(data, col)
        if value:
            fields[col] = value
    for col in ("ref_start", "affiliate_url", "price_feed_url"):
        value = getattr(data, col)
        if value or not preserve_refs:
            fields[col] = value

    assignments = ", ".join(f"{k} = ?" for k in fields)
    await db.execute(
        f"UPDATE providers SET {assignments} WHERE id = ?", (*fields.values(), existing["id"])
    )
    return int(existing["id"]), False


async def upsert_tariff(
    db: Database, provider_id: int, t: TariffIn, *, default_source_url: str = ""
) -> dict[str, Any]:
    """Создаёт или обновляет тариф по (provider_id, title, duration_days) и пишет историю цен."""
    existing = await db.fetchone(
        """SELECT * FROM tariffs
           WHERE provider_id = ? AND title = ? COLLATE NOCASE AND duration_days = ?""",
        (provider_id, t.title, t.duration_days),
    )
    now = utcnow()
    source_url = t.source_url or default_source_url

    if existing is None:
        tid = await db.execute(
            """INSERT INTO tariffs
               (provider_id, title, duration_days, price, currency, old_price, traffic_gb, devices,
                is_trial, promo_note, source_url, is_active, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)""",
            (
                provider_id,
                t.title,
                t.duration_days,
                t.price,
                t.currency,
                t.old_price,
                t.traffic_gb,
                t.devices,
                int(t.is_trial),
                t.promo_note,
                source_url,
                now,
                now,
            ),
        )
        await db.execute(
            "INSERT INTO price_history (tariff_id, old_price, new_price, currency, changed_at) VALUES (?, NULL, ?, ?, ?)",
            (tid, t.price, t.currency, now),
        )
        return {"id": tid, "is_new": True, "price_changed": False, "old_price": None}

    price_changed = abs(float(existing["price"]) - t.price) > 1e-9 or existing["currency"] != t.currency
    old_price_display = t.old_price
    if old_price_display is None:
        if price_changed:
            old_price_display = float(existing["price"])
        else:
            old_price_display = existing["old_price"]

    await db.execute(
        """UPDATE tariffs SET price = ?, currency = ?, old_price = ?, traffic_gb = ?, devices = ?,
           is_trial = ?, promo_note = ?, source_url = ?, is_active = 1, updated_at = ? WHERE id = ?""",
        (
            t.price,
            t.currency,
            old_price_display,
            t.traffic_gb,
            t.devices,
            int(t.is_trial),
            t.promo_note,
            source_url or existing["source_url"],
            now,
            existing["id"],
        ),
    )
    if price_changed:
        await db.execute(
            "INSERT INTO price_history (tariff_id, old_price, new_price, currency, changed_at) VALUES (?, ?, ?, ?, ?)",
            (existing["id"], existing["price"], t.price, t.currency, now),
        )
    return {
        "id": int(existing["id"]),
        "is_new": False,
        "price_changed": price_changed,
        "old_price": float(existing["price"]),
    }


async def collect_due_alerts(
    db: Database, tariff_ids: Iterable[int] | None = None
) -> list[dict[str, Any]]:
    """Находит сработавшие подписки на снижение цены и сразу отключает их, чтобы не спамить."""
    ids = [int(i) for i in tariff_ids] if tariff_ids is not None else []
    if tariff_ids is not None and not ids:
        return []
    where = "pa.active = 1 AND t.is_active = 1 AND p.is_active = 1 AND t.currency = pa.currency AND t.price <= pa.target_price"
    params: list[Any] = []
    if ids:
        placeholders = ",".join("?" for _ in ids)
        where += f" AND t.id IN ({placeholders})"
        params.extend(ids)
    rows = await db.fetchall(
        f"""SELECT pa.id AS alert_id, pa.user_id, pa.target_price, t.id AS tariff_id, t.title AS tariff_title,
                   t.price AS new_price, t.currency, p.name AS provider_name
            FROM price_alerts pa
            JOIN tariffs t ON t.id = pa.tariff_id
            JOIN providers p ON p.id = t.provider_id
            WHERE {where}""",
        tuple(params),
    )
    if rows:
        alert_ids = [r["alert_id"] for r in rows]
        placeholders = ",".join("?" for _ in alert_ids)
        await db.execute(f"UPDATE price_alerts SET active = 0 WHERE id IN ({placeholders})", tuple(alert_ids))
    return rows

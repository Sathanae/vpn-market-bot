from __future__ import annotations

import re
import uuid
from typing import Any
from urllib.parse import quote

from aiogram.types import User

from bot.db import Database, utcnow

_SELF_REF_RE = re.compile(r"^ref_(\d+)$")


def has_ref_link(provider: dict[str, Any]) -> bool:
    return bool((provider.get("ref_start") or "").strip() or (provider.get("affiliate_url") or "").strip())


def build_provider_url(provider: dict[str, Any], click_id: str | None = None) -> str:
    """Строит ссылку на оплату у провайдера.

    Приоритет: affiliate_url (с макросом {click_id}/{sub1}) → t.me/<bot>?start=<ref_start>
    → прямая ссылка на бота → сайт провайдера.
    """
    affiliate_url = (provider.get("affiliate_url") or "").strip()
    if affiliate_url:
        cid = click_id or ""
        if "{click_id}" in affiliate_url:
            return affiliate_url.replace("{click_id}", cid)
        if "{sub1}" in affiliate_url:
            return affiliate_url.replace("{sub1}", cid)
        return affiliate_url

    bot_username = (provider.get("bot_username") or "").strip().lstrip("@")
    if bot_username:
        base = f"https://t.me/{bot_username}"
        ref_start = (provider.get("ref_start") or "").strip()
        if ref_start:
            return f"{base}?start={quote(ref_start, safe='-_')}"
        return base

    return (provider.get("website_url") or "").strip()


async def record_click(
    db: Database, user_id: int, provider: dict[str, Any], tariff_id: int | None = None
) -> tuple[str, str]:
    click_id = uuid.uuid4().hex
    await db.execute(
        "INSERT INTO referral_clicks (click_id, user_id, provider_id, tariff_id, created_at) VALUES (?, ?, ?, ?, ?)",
        (click_id, user_id, provider["id"], tariff_id, utcnow()),
    )
    return click_id, build_provider_url(provider, click_id)


async def register_user_and_referral(db: Database, user: User, start_param: str | None) -> bool:
    """Регистрирует пользователя и при первом запуске привязывает реферера (ref_<id>). Возвращает True, если засчитан новый реферал."""
    now = utcnow()
    existing = await db.fetchone("SELECT user_id, referred_by FROM users WHERE user_id = ?", (user.id,))

    referrer_id: int | None = None
    if existing is None and start_param:
        m = _SELF_REF_RE.match(start_param.strip())
        if m:
            candidate = int(m.group(1))
            if candidate != user.id:
                ref_row = await db.fetchone("SELECT user_id FROM users WHERE user_id = ?", (candidate,))
                if ref_row is not None:
                    referrer_id = candidate

    await db.execute(
        """INSERT INTO users (user_id, username, first_name, referred_by, created_at, last_seen_at)
           VALUES (?, ?, ?, ?, ?, ?)
           ON CONFLICT(user_id) DO UPDATE SET
             username = excluded.username,
             first_name = excluded.first_name,
             last_seen_at = excluded.last_seen_at""",
        (user.id, user.username or "", user.first_name or "", referrer_id, now, now),
    )
    return referrer_id is not None


async def get_referral_stats(db: Database, user_id: int) -> dict[str, int]:
    row = await db.fetchone("SELECT COUNT(*) AS cnt FROM users WHERE referred_by = ?", (user_id,))
    return {"invited": int(row["cnt"] if row else 0)}


async def get_top_referrers(db: Database, limit: int = 5) -> list[dict[str, Any]]:
    return await db.fetchall(
        """SELECT u.user_id, u.username, u.first_name, COUNT(*) AS invited
           FROM users u WHERE u.referred_by IS NOT NULL
           GROUP BY u.user_id ORDER BY invited DESC, u.user_id ASC LIMIT ?""",
        (limit,),
    )

from __future__ import annotations

import hmac
import json
import logging
from typing import Any

from aiohttp import web

from bot.db import Database, utcnow
from bot.models import normalize_currency

logger = logging.getLogger(__name__)

_STATUS_MAP = {
    "approved": "approved",
    "approve": "approved",
    "paid": "approved",
    "success": "approved",
    "completed": "approved",
    "confirm": "approved",
    "confirmed": "approved",
    "hold": "pending",
    "pending": "pending",
    "new": "pending",
    "process": "pending",
    "processing": "pending",
    "rejected": "rejected",
    "reject": "rejected",
    "cancel": "rejected",
    "cancelled": "rejected",
    "canceled": "rejected",
    "decline": "rejected",
    "declined": "rejected",
    "refund": "rejected",
    "refunded": "rejected",
}


def _first(params: dict[str, Any], keys: tuple[str, ...], default: Any = "") -> Any:
    for k in keys:
        if k in params and params[k] is not None and str(params[k]) != "":
            return params[k]
    return default


def _to_float(value: Any) -> float:
    try:
        num = float(str(value).replace(",", ".").replace(" ", ""))
        return num if num >= 0 else 0.0
    except (TypeError, ValueError):
        return 0.0


def normalize_status(raw: Any) -> str:
    return _STATUS_MAP.get(str(raw or "").strip().lower(), "pending")


async def handle_postback(request: web.Request) -> web.Response:
    db: Database = request.app[DB_KEY]
    expected_secret: str = request.app[SECRET_KEY]

    provided = request.headers.get("X-Postback-Secret", "") or request.query.get("secret", "")
    if not expected_secret or not hmac.compare_digest(provided, expected_secret):
        return web.json_response({"ok": False, "error": "invalid secret"}, status=403)

    params: dict[str, Any] = dict(request.query)
    if request.method == "POST":
        try:
            if request.content_type == "application/json":
                body = await request.json()
                if isinstance(body, dict):
                    params.update(body)
            else:
                form = await request.post()
                params.update({k: v for k, v in form.items()})
        except Exception as exc:
            return web.json_response({"ok": False, "error": f"bad body: {exc}"}, status=400)

    # Получаем динамические макросы (часто сами передаются в GET)
    click_id = str(_first(params, ("click_id", "subid", "sub_id", "sub1"), "")).strip() or None
    provider_id: int | None = None

    click_row = None
    if click_id:
        click_row = await db.fetchone("SELECT * FROM referral_clicks WHERE click_id = ?", (click_id,))

    provider_param = str(_first(params, ("provider", "bot", "bot_username"), "")).strip().lstrip("@")
    provider_id_param = str(_first(params, ("provider_id",), "")).strip()

    if click_row is not None:
        provider_id = int(click_row["provider_id"])
        effective_click_id: str | None = click_id
    else:
        effective_click_id = None  # не привязываем к несуществующему click_id
        if provider_param:
            p = await db.fetchone("SELECT id FROM providers WHERE bot_username = ? COLLATE NOCASE", (provider_param,))
            if p:
                provider_id = int(p["id"])
        if provider_id is None and provider_id_param.isdigit():
            p = await db.fetchone("SELECT id FROM providers WHERE id = ?", (int(provider_id_param),))
            if p:
                provider_id = int(p["id"])
        if click_id and provider_id is None:
            return web.json_response(
                {"ok": False, "error": "unknown click_id and provider not specified"}, status=404
            )

    tx_id = str(_first(params, ("tx_id", "transaction_id", "order_id", "payment_id", "id"), "")).strip() or None
    status = normalize_status(_first(params, ("status", "state", "action"), "pending"))
    order_amount = _to_float(_first(params, ("order_amount", "sale_amount", "amount", "sum"), 0))
    # Важно: комиссия — это НАШ доход, а не сумма чека клиента
    commission = _to_float(_first(params, ("commission", "payout", "profit", "reward"), 0))
    try:
        currency = normalize_currency(_first(params, ("currency",), "RUB"))
    except ValueError:
        currency = "RUB"

    now = utcnow()
    raw_payload = json.dumps(params, ensure_ascii=False, default=str)[:4000]

    if tx_id:
        existing = await db.fetchone("SELECT id FROM conversions WHERE tx_id = ?", (tx_id,))
        if existing:
            await db.execute(
                """UPDATE conversions SET click_id = COALESCE(?, click_id),
                   provider_id = COALESCE(?, provider_id), status = ?, order_amount = ?,
                   commission = ?, currency = ?, raw_payload = ?, updated_at = ? WHERE id = ?""",
                (effective_click_id, provider_id, status, order_amount, commission, currency, raw_payload, now, existing["id"]),
            )
            return web.json_response({"ok": True, "id": existing["id"], "updated": True})

    cid = await db.execute(
        """INSERT INTO conversions (click_id, provider_id, tx_id, status, order_amount, commission, currency, raw_payload, created_at, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (effective_click_id, provider_id, tx_id, status, order_amount, commission, currency, raw_payload, now, now),
    )
    return web.json_response({"ok": True, "id": cid, "updated": False})


async def handle_health(request: web.Request) -> web.Response:
    return web.json_response({"ok": True})


DB_KEY: web.AppKey[Database] = web.AppKey("db", Database)
SECRET_KEY: web.AppKey[str] = web.AppKey("postback_secret", str)


def create_postback_app(db: Database, secret: str) -> web.Application:
    app = web.Application()
    app[DB_KEY] = db
    app[SECRET_KEY] = secret
    app.router.add_get("/health", handle_health)
    app.router.add_get("/postback", handle_postback)
    app.router.add_post("/postback", handle_postback)
    app.router.add_get("/postback/", handle_postback)
    app.router.add_post("/postback/", handle_postback)
    return app

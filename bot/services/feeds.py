from __future__ import annotations

import asyncio
import ipaddress
import logging
import socket
from typing import Any
from urllib.parse import urlparse

import aiohttp

from bot.db import Database
from bot.services.io_import import ImportReport, import_json_data

logger = logging.getLogger(__name__)

_FORBIDDEN_HOSTNAMES = {"localhost", "localhost.localdomain", "metadata.google.internal"}


def is_public_ip(ip_str: str) -> bool:
    ip = ipaddress.ip_address(ip_str)
    return not (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def validate_feed_url_static(url: str) -> None:
    """Базовая защита от SSRF: только HTTP(S), без localhost и явно приватных IP."""
    parsed = urlparse((url or "").strip())
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("URL фида должен начинаться с http:// или https://")
    host = parsed.hostname.lower()
    if host in _FORBIDDEN_HOSTNAMES or host.endswith(".local") or host.endswith(".internal"):
        raise ValueError(f"запрещённый хост для фида: {host}")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return  # доменное имя — проверим резолвом в async-проверке
    if not is_public_ip(host):
        raise ValueError("нельзя использовать приватный или локальный IP для фида")


async def assert_safe_feed_url(url: str) -> None:
    validate_feed_url_static(url)
    host = urlparse(url).hostname
    if not host:
        return
    try:
        ipaddress.ip_address(host)
        return
    except ValueError:
        pass
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    for info in infos:
        ip_str = info[4][0]
        if not is_public_ip(ip_str):
            raise ValueError(f"домен фида резолвится в приватный IP {ip_str}")


async def fetch_feed_json(session: aiohttp.ClientSession, url: str) -> Any:
    await assert_safe_feed_url(url)
    timeout = aiohttp.ClientTimeout(total=15, connect=5)
    async with session.get(url, timeout=timeout, headers={"Accept": "application/json"}) as resp:
        resp.raise_for_status()
        raw = await resp.read()
        if len(raw) > 5 * 1024 * 1024:
            raise ValueError("ответ фида больше 5 МБ")
        return await resp.json(content_type=None)


async def sync_provider_feed(
    db: Database, session: aiohttp.ClientSession, provider: dict[str, Any]
) -> ImportReport:
    url = (provider.get("price_feed_url") or "").strip()
    if not url:
        rep = ImportReport()
        rep.errors.append(f"{provider['name']}: не задан price_feed_url")
        return rep
    try:
        payload = await fetch_feed_json(session, url)
        # Формат фида конкретного сервиса: {"tariffs": [...]} или просто массив тарифов [...]
        if isinstance(payload, list) and payload and all(
            isinstance(x, dict) and "title" in x and "price" in x and "tariffs" not in x
            for x in payload
        ):
            payload = {"tariffs": payload}
        return await import_json_data(
            db,
            payload,
            preserve_refs=True,
            default_source_url=url,
            expected_provider_id=int(provider["id"]),
        )
    except Exception as exc:
        rep = ImportReport()
        rep.errors.append(f"{provider['name']}: {type(exc).__name__}: {str(exc)[:180]}")
        return rep


async def sync_all_feeds(db: Database, session: aiohttp.ClientSession) -> ImportReport:
    providers = await db.fetchall(
        "SELECT * FROM providers WHERE is_active = 1 AND price_feed_url != '' ORDER BY id"
    )
    total = ImportReport()
    for p in providers:
        rep = await sync_provider_feed(db, session, p)
        total.providers_created += rep.providers_created
        total.providers_updated += rep.providers_updated
        total.tariffs_created += rep.tariffs_created
        total.tariffs_updated += rep.tariffs_updated
        total.errors.extend(rep.errors)
        total.changed_tariff_ids.extend(rep.changed_tariff_ids)
    return total

from __future__ import annotations

import csv
import io
import json
from dataclasses import dataclass, field
from typing import Any

from pydantic import ValidationError

from bot.db import Database
from bot.models import ProviderIn, TariffIn
from bot.services.storage import get_or_create_provider, upsert_tariff
from bot.utils.text import h


@dataclass
class ImportReport:
    providers_created: int = 0
    providers_updated: int = 0
    tariffs_created: int = 0
    tariffs_updated: int = 0
    errors: list[str] = field(default_factory=list)
    changed_tariff_ids: list[int] = field(default_factory=list)

    def summary_text(self) -> str:
        lines = [
            "<b>Результат импорта</b>",
            f"Сервисов добавлено: {self.providers_created}, обновлено: {self.providers_updated}",
            f"Тарифов добавлено: {self.tariffs_created}, обновлено: {self.tariffs_updated}",
        ]
        if self.errors:
            lines.append(f"\n⚠️ Ошибок: {len(self.errors)}")
            for err in self.errors[:12]:
                lines.append(f"• {h(err)}")
            if len(self.errors) > 12:
                lines.append(f"…и ещё {len(self.errors) - 12} (исправь и загрузи файл повторно)")
        return "\n".join(lines)


def _format_validation_error(exc: Exception) -> str:
    if isinstance(exc, ValidationError):
        parts = []
        for err in exc.errors()[:3]:
            loc = ".".join(str(x) for x in err["loc"])
            parts.append(f"{loc}: {err['msg']}" if loc else err["msg"])
        return "; ".join(parts)
    return str(exc)


async def _import_one_provider(
    db: Database,
    raw: Any,
    report: ImportReport,
    *,
    idx_label: str,
    preserve_refs: bool = True,
    default_source_url: str = "",
    expected_provider_id: int | None = None,
) -> None:
    if not isinstance(raw, dict):
        report.errors.append(f"{idx_label}: ожидался объект сервиса")
        return

    raw_copy = dict(raw)
    raw_tariffs = raw_copy.pop("tariffs", None) or []
    if not isinstance(raw_tariffs, list):
        report.errors.append(f"{idx_label}: поле tariffs должно быть массивом")
        raw_tariffs = []

    if expected_provider_id is not None:
        provider_row = await db.fetchone("SELECT * FROM providers WHERE id = ?", (expected_provider_id,))
        if provider_row is None:
            report.errors.append(f"{idx_label}: сервис id={expected_provider_id} не найден")
            return
        pid = expected_provider_id
    else:
        try:
            prov = ProviderIn.model_validate(raw_copy)
        except Exception as exc:
            report.errors.append(f"{idx_label}: {_format_validation_error(exc)}")
            return
        pid, created = await get_or_create_provider(db, prov, preserve_refs=preserve_refs)
        if created:
            report.providers_created += 1
        else:
            report.providers_updated += 1

    source_url = default_source_url
    if isinstance(raw_copy.get("source_url"), str) and raw_copy["source_url"]:
        source_url = raw_copy["source_url"]
    if not source_url:
        prov_row = await db.fetchone("SELECT source_url FROM providers WHERE id = ?", (pid,))
        source_url = (prov_row or {}).get("source_url", "")

    for j, t_raw in enumerate(raw_tariffs, start=1):
        try:
            tariff = TariffIn.model_validate(t_raw)
        except Exception as exc:
            report.errors.append(f"{idx_label}, тариф #{j}: {_format_validation_error(exc)}")
            continue
        res = await upsert_tariff(db, pid, tariff, default_source_url=source_url)
        if res["is_new"]:
            report.tariffs_created += 1
        else:
            report.tariffs_updated += 1
        if res["price_changed"]:
            report.changed_tariff_ids.append(int(res["id"]))


async def import_json_data(
    db: Database,
    payload: Any,
    *,
    preserve_refs: bool = True,
    default_source_url: str = "",
    expected_provider_id: int | None = None,
) -> ImportReport:
    report = ImportReport()
    if isinstance(payload, list):
        items = payload
    elif isinstance(payload, dict):
        # Поддержка одиночного объекта {"name": ..., "tariffs": [...]}
        items = payload.get("providers") if "providers" in payload else [payload]
    else:
        report.errors.append("Корневой JSON должен быть объектом с полем providers или массивом сервисов")
        return report

    if not isinstance(items, list):
        report.errors.append("Поле providers должно быть массивом")
        return report
    if not items:
        report.errors.append("В файле нет ни одного сервиса")
        return report

    for idx, item in enumerate(items, start=1):
        label = f"сервис #{idx}"
        if isinstance(item, dict) and item.get("name"):
            label = f"«{str(item['name'])[:40]}»"
        await _import_one_provider(
            db,
            item,
            report,
            idx_label=label,
            preserve_refs=preserve_refs,
            default_source_url=default_source_url,
            expected_provider_id=expected_provider_id,
        )
    await db.commit()
    return report


_CSV_ALIASES = {
    "provider_name": "provider_name",
    "сервис": "provider_name",
    "название сервиса": "provider_name",
    "bot_username": "bot_username",
    "бот": "bot_username",
    "website_url": "website_url",
    "source_url": "source_url",
    "источник": "source_url",
    "notes": "notes",
    "ref_start": "ref_start",
    "реф": "ref_start",
    "реф ссылка": "ref_start",
    "affiliate_url": "affiliate_url",
    "price_feed_url": "price_feed_url",
    "description": "description",
    "tariff_title": "tariff_title",
    "тариф": "tariff_title",
    "duration_days": "duration_days",
    "дней": "duration_days",
    "price": "price",
    "цена": "price",
    "old_price": "old_price",
    "currency": "currency",
    "валюта": "currency",
    "traffic_gb": "traffic_gb",
    "трафик_гб": "traffic_gb",
    "devices": "devices",
    "устройств": "devices",
    "is_trial": "is_trial",
    "пробный": "is_trial",
    "promo_note": "promo_note",
    "price_source_url": "price_source_url",
}

CSV_HEADERS = [
    "provider_name",
    "bot_username",
    "website_url",
    "source_url",
    "description",
    "notes",
    "ref_start",
    "affiliate_url",
    "price_feed_url",
    "tariff_title",
    "duration_days",
    "price",
    "currency",
    "old_price",
    "traffic_gb",
    "devices",
    "is_trial",
    "promo_note",
    "price_source_url",
]


def _clean_opt_int(value: Any) -> Any:
    if value is None:
        return None
    s = str(value).strip()
    if not s or s.lower() in {"безлимит", "безл", "∞", "-", "none"}:
        return None
    return s


async def import_csv_text(db: Database, text: str) -> ImportReport:
    text = text.lstrip("\ufeff")
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        rep = ImportReport()
        rep.errors.append("Пустой CSV или не найдена строка заголовков")
        return rep

    grouped: dict[str, dict[str, Any]] = {}
    order: list[str] = []

    for line_no, row in enumerate(reader, start=2):
        if not row or not any((v or "").strip() for v in row.values() if isinstance(v, str)):
            continue
        clean: dict[str, str] = {}
        for k, v in row.items():
            if k is None:
                continue
            key = _CSV_ALIASES.get(k.strip().lower(), k.strip().lower())
            clean[key] = (v or "").strip()

        bot_u = clean.get("bot_username", "")
        prov_name = clean.get("provider_name", "")
        if not bot_u and not prov_name:
            continue
        key = bot_u.lower() if bot_u else f"name:{prov_name.lower()}"
        if key not in grouped:
            prov_dict: dict[str, Any] = {}
            for field_name in (
                "provider_name",
                "bot_username",
                "website_url",
                "source_url",
                "description",
                "notes",
                "ref_start",
                "affiliate_url",
                "price_feed_url",
            ):
                val = clean.get(field_name, "")
                if val:
                    prov_dict[field_name] = val
            prov_dict["name"] = prov_dict.pop("provider_name", prov_name)
            prov_dict["tariffs"] = []
            grouped[key] = prov_dict
            order.append(key)

        has_tariff = bool(clean.get("tariff_title") or clean.get("price"))
        if has_tariff:
            grouped[key]["tariffs"].append(
                {
                    "title": clean.get("tariff_title") or f"Тариф {clean.get('duration_days', '')} дн.".strip(),
                    "duration_days": clean.get("duration_days") or "30",
                    "price": str(clean.get("price", "")).replace(",", ".").replace("₽", "").strip(),
                    "currency": clean.get("currency") or "RUB",
                    "old_price": clean["old_price"].replace(",", ".")
                    if clean.get("old_price")
                    else None,
                    "traffic_gb": _clean_opt_int(clean.get("traffic_gb")),
                    "devices": _clean_opt_int(clean.get("devices")),
                    "is_trial": clean.get("is_trial", ""),
                    "promo_note": clean.get("promo_note", ""),
                    "source_url": clean.get("price_source_url", ""),
                }
            )

    payload = {"version": 1, "providers": [grouped[k] for k in order]}
    return await import_json_data(db, payload, preserve_refs=True)


async def export_json_text(db: Database, *, include_inactive: bool = False) -> str:
    where_p = "" if include_inactive else "WHERE p.is_active = 1"
    providers = await db.fetchall(
        f"SELECT * FROM providers p {where_p} ORDER BY p.name COLLATE NOCASE"
    )
    out_providers = []
    for p in providers:
        where_t = "provider_id = ?" + ("" if include_inactive else " AND is_active = 1")
        tariffs = await db.fetchall(
            f"SELECT * FROM tariffs WHERE {where_t} ORDER BY duration_days, price", (p["id"],)
        )
        out_providers.append(
            {
                "name": p["name"],
                "bot_username": p["bot_username"],
                "channel_username": p["channel_username"],
                "website_url": p["website_url"],
                "description": p["description"],
                "notes": p["notes"],
                "source_url": p["source_url"],
                "ref_start": p["ref_start"],
                "affiliate_url": p["affiliate_url"],
                "price_feed_url": p["price_feed_url"],
                "is_verified": bool(p["is_verified"]),
                "tariffs": [
                    {
                        "title": t["title"],
                        "duration_days": t["duration_days"],
                        "price": t["price"],
                        "currency": t["currency"],
                        "old_price": t["old_price"],
                        "traffic_gb": t["traffic_gb"],
                        "devices": t["devices"],
                        "is_trial": bool(t["is_trial"]),
                        "promo_note": t["promo_note"],
                        "source_url": t["source_url"],
                    }
                    for t in tariffs
                ],
            }
        )
    return json.dumps({"version": 1, "providers": out_providers}, ensure_ascii=False, indent=2)


async def export_csv_bytes(db: Database, *, include_inactive: bool = True) -> bytes:
    where_p = "" if include_inactive else "WHERE p.is_active = 1"
    providers = await db.fetchall(f"SELECT * FROM providers p {where_p} ORDER BY p.name COLLATE NOCASE")
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=CSV_HEADERS)
    writer.writeheader()
    for p in providers:
        tariffs = await db.fetchall(
            "SELECT * FROM tariffs WHERE provider_id = ? ORDER BY duration_days, price", (p["id"],)
        )
        if not tariffs:
            writer.writerow(
                {
                    "provider_name": p["name"],
                    "bot_username": p["bot_username"] or "",
                    "website_url": p["website_url"],
                    "source_url": p["source_url"],
                    "description": p["description"],
                    "notes": p["notes"],
                    "ref_start": p["ref_start"],
                    "affiliate_url": p["affiliate_url"],
                    "price_feed_url": p["price_feed_url"],
                }
            )
        for t in tariffs:
            writer.writerow(
                {
                    "provider_name": p["name"],
                    "bot_username": p["bot_username"] or "",
                    "website_url": p["website_url"],
                    "source_url": p["source_url"],
                    "description": p["description"],
                    "notes": p["notes"],
                    "ref_start": p["ref_start"],
                    "affiliate_url": p["affiliate_url"],
                    "price_feed_url": p["price_feed_url"],
                    "tariff_title": t["title"],
                    "duration_days": t["duration_days"],
                    "price": t["price"],
                    "currency": t["currency"],
                    "old_price": t["old_price"] or "",
                    "traffic_gb": t["traffic_gb"] if t["traffic_gb"] is not None else "безлимит",
                    "devices": t["devices"] or "",
                    "is_trial": "да" if t["is_trial"] else "нет",
                    "promo_note": t["promo_note"],
                    "price_source_url": t["source_url"],
                }
            )
    # utf-8-sig, чтобы Excel сразу корректно открывал кириллицу
    return buf.getvalue().encode("utf-8-sig")

from __future__ import annotations

import re
from typing import Any
from urllib.parse import parse_qs, urlparse

from pydantic import BaseModel, ConfigDict, Field, field_validator

SUPPORTED_CURRENCIES = ("RUB", "USD", "EUR", "XTR")

_CURRENCY_MAP = {
    "RUB": "RUB",
    "РУБ": "RUB",
    "РУБЛЬ": "RUB",
    "₽": "RUB",
    "RUR": "RUB",
    "USD": "USD",
    "$": "USD",
    "EUR": "EUR",
    "€": "EUR",
    "XTR": "XTR",
    "STAR": "XTR",
    "STARS": "XTR",
    "⭐️": "XTR",
    "⭐": "XTR",
}

_URL_RE = re.compile(r"^https?://", re.IGNORECASE)
_USERNAME_RE = re.compile(r"^[A-Za-z0-9_]{4,32}$")
_REF_START_RE = re.compile(r"^[A-Za-z0-9_\-]{1,64}$")


def normalize_currency(value: Any) -> str:
    raw = str(value or "RUB").strip().upper()
    if raw in _CURRENCY_MAP:
        return _CURRENCY_MAP[raw]
    raise ValueError(f"неподдерживаемая валюта {value!r} (доступны RUB, USD, EUR, XTR)")


def extract_bot_username(value: str) -> str | None:
    """Принимает '@name', 'name' или 'https://t.me/name?...' и возвращает username в нижнем регистре."""
    raw = (value or "").strip()
    if not raw or raw.lower() in {"-", "нет", "none", "пропустить"}:
        return None
    if raw.startswith("@"):
        raw = raw[1:]
    elif "t.me/" in raw.lower() or "telegram.me/" in raw.lower():
        if "://" not in raw:
            raw = "https://" + raw
        path = urlparse(raw).path.strip("/")
        parts = path.split("/")
        if not parts or not parts[0] or parts[0].startswith("+"):
            raise ValueError("не удалось извлечь username бота из ссылки t.me")
        raw = parts[0]
    raw = raw.split("?")[0].split("/")[0]
    if not _USERNAME_RE.fullmatch(raw):
        raise ValueError(f"некорректный username бота: {value!r}")
    return raw.lower()


def extract_ref_start(value: str) -> str:
    """Из ссылки https://t.me/bot?start=CODE достаёт CODE, иначе проверяет код как есть."""
    raw = (value or "").strip()
    if not raw or raw.lower() in {"-", "пропустить", "нет"}:
        return ""
    if raw.startswith("@"):
        raw = raw[1:]
    if "://" in raw or "t.me/" in raw.lower():
        candidate = raw if "://" in raw else "https://" + raw
        parsed = urlparse(candidate)
        params = parse_qs(parsed.query)
        codes = params.get("start", [])
        raw = codes[0] if codes else ""
    if not raw:
        return ""
    if not _REF_START_RE.fullmatch(raw):
        raise ValueError("start-параметр может содержать только латиницу, цифры, '_' и '-' (до 64 символов)")
    return raw


def _check_http_url(value: str) -> str:
    value = (value or "").strip()
    if value and not _URL_RE.match(value):
        raise ValueError("ссылка должна начинаться с http:// или https://")
    return value


def parse_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    return str(value).strip().lower() in {"1", "true", "yes", "да", "y", "пробный", "trial"}


class TariffIn(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    title: str = Field(min_length=1, max_length=120)
    duration_days: int = Field(ge=1, le=3650)
    price: float = Field(gt=0, le=100_000_000)
    currency: str = "RUB"
    old_price: float | None = Field(default=None, gt=0)
    traffic_gb: int | None = Field(default=None, ge=1, le=1_000_000)
    devices: int | None = Field(default=None, ge=1, le=1000)
    is_trial: bool = False
    promo_note: str = Field(default="", max_length=300)
    source_url: str = Field(default="", max_length=500)

    @field_validator("title", mode="before")
    @classmethod
    def strip_title(cls, v: Any) -> str:
        title = str(v or "").strip()
        if not title:
            raise ValueError("пустое название тарифа")
        return title

    @field_validator("currency", mode="before")
    @classmethod
    def validate_currency(cls, v: Any) -> str:
        return normalize_currency(v)

    @field_validator("is_trial", mode="before")
    @classmethod
    def validate_bool(cls, v: Any) -> bool:
        return parse_bool(v)

    @field_validator("source_url")
    @classmethod
    def validate_url(cls, v: str) -> str:
        return _check_http_url(v)


class ProviderIn(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str = Field(min_length=1, max_length=100)
    bot_username: str | None = None
    channel_username: str = Field(default="", max_length=64)
    website_url: str = Field(default="", max_length=500)
    description: str = Field(default="", max_length=600)
    notes: str = Field(default="", max_length=600)
    source_url: str = Field(default="", max_length=500)
    ref_start: str = Field(default="", max_length=200)
    affiliate_url: str = Field(default="", max_length=700)
    price_feed_url: str = Field(default="", max_length=500)
    is_verified: bool = False
    tariffs: list[TariffIn] = Field(default_factory=list)

    @field_validator("name", mode="before")
    @classmethod
    def strip_name(cls, v: Any) -> str:
        name = str(v or "").strip()
        if not name:
            raise ValueError("пустое название сервиса")
        return name

    @field_validator("bot_username", mode="before")
    @classmethod
    def validate_bot(cls, v: Any) -> str | None:
        return extract_bot_username(str(v)) if v is not None and str(v).strip() else None

    @field_validator("channel_username", mode="before")
    @classmethod
    def clean_channel(cls, v: Any) -> str:
        raw = str(v or "").strip().lstrip("@")
        return raw.lower()

    @field_validator("ref_start", mode="before")
    @classmethod
    def validate_ref_start(cls, v: Any) -> str:
        return extract_ref_start(str(v or ""))

    @field_validator("website_url", "affiliate_url", "price_feed_url", "source_url")
    @classmethod
    def validate_urls(cls, v: str) -> str:
        return _check_http_url(v)


class CatalogImport(BaseModel):
    version: int = 1
    providers: list[ProviderIn] = Field(min_length=1)


class QuickParseResult(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    tariffs: list[TariffIn] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)


def parse_quick_provider(text: str) -> ProviderIn:
    """Формат: Название | @bot | реф-ссылка (опц.) | описание (опц.)"""
    parts = [p.strip() for p in text.strip().split("|")]
    if len(parts) < 2:
        raise ValueError(
            "Нужно минимум 2 части через «|»: Название | @username_bot | реф-ссылка (необязательно) | описание (необязательно)"
        )
    return ProviderIn(
        name=parts[0],
        bot_username=parts[1],
        ref_start=parts[2] if len(parts) > 2 else "",
        description=parts[3] if len(parts) > 3 else "",
    )


def parse_quick_tariffs(text: str, default_currency: str = "RUB") -> QuickParseResult:
    """Построчный формат: Название | дней | цена | трафик ГБ или «безлимит» | устройств | валюта | пробный(yes/no)."""
    tariffs: list[TariffIn] = []
    errors: list[str] = []
    for line_no, line in enumerate(text.splitlines(), start=1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = [p.strip() for p in line.split("|")]
        try:
            if len(parts) < 3:
                raise ValueError("нужно минимум «Название | дней | цена»")
            duration_raw = parts[1].replace("дней", "").replace("дн.", "").replace("дн", "").strip()
            price_raw = parts[2].replace("₽", "").replace("руб", "").replace(" ", "").replace(",", ".").strip()

            traffic: int | None = None
            if len(parts) > 3 and parts[3] and parts[3].lower() not in {"безлимит", "безл", "∞", "inf", "-", "нет"}:
                traffic = int(float(parts[3].replace("гб", "").replace("gb", "").strip()))
            if traffic is not None and traffic == 0:
                traffic = None

            devices: int | None = None
            if len(parts) > 4 and parts[4] and parts[4].lower() not in {"-", "любое", "не важно"}:
                devices = int(float(parts[4].split()[0]))

            currency = normalize_currency(parts[5]) if len(parts) > 5 and parts[5] else default_currency
            is_trial = parse_bool(parts[6]) if len(parts) > 6 and parts[6] else False

            tariffs.append(
                TariffIn(
                    title=parts[0],
                    duration_days=int(float(duration_raw)),
                    price=float(price_raw),
                    currency=currency,
                    traffic_gb=traffic,
                    devices=devices,
                    is_trial=is_trial,
                )
            )
        except Exception as exc:  # Pydantic ValidationError или ValueError
            errors.append(f"строка {line_no}: {exc}")
    return QuickParseResult(tariffs=tariffs, errors=errors)

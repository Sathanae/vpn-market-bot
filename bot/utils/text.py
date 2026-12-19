from __future__ import annotations

from html import escape


def h(value: object) -> str:
    return escape(str(value if value is not None else ""), quote=True)


def fmt_num(value: float | int | None) -> str:
    if value is None:
        return "—"
    if abs(value - round(value)) < 1e-9:
        return f"{int(round(value)):,}".replace(",", " ")
    text = f"{value:,.2f}".rstrip("0").rstrip(".")
    return text.replace(",", " ").replace(".", ",")


CURRENCY_SYMBOLS = {"RUB": "₽", "USD": "$", "EUR": "€", "XTR": "⭐️"}


def fmt_money(amount: float | int, currency: str = "RUB") -> str:
    return f"{fmt_num(amount)} {CURRENCY_SYMBOLS.get(currency, currency)}"


def plural_days(days: int) -> str:
    if days % 10 == 1 and days % 100 != 11:
        word = "день"
    elif days % 10 in (2, 3, 4) and days % 100 not in (12, 13, 14):
        word = "дня"
    else:
        word = "дней"
    return f"{days} {word}"


def duration_label(days: int) -> str:
    if days % 30 == 0 and days >= 30:
        months = days // 30
        if months % 10 == 1 and months != 11:
            m_word = "месяц"
        elif months % 10 in (2, 3, 4) and months not in (12, 13, 14):
            m_word = "месяца"
        else:
            m_word = "месяцев"
        return f"{plural_days(days)} ({months} {m_word})"
    return plural_days(days)


def traffic_label(traffic_gb: int | None) -> str:
    return "безлимит" if traffic_gb is None else f"{traffic_gb} ГБ"


def devices_label(devices: int | None) -> str:
    return "не указано" if devices is None else f"{devices} шт."


def short_button(text: str, max_len: int = 64) -> str:
    return text if len(text) <= max_len else text[: max_len - 1] + "…"

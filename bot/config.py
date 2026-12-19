from __future__ import annotations

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    bot_token: str = ""
    admin_ids: str = ""
    database_path: str = "data/bot.sqlite3"
    seed_path: str = "data/seed_catalog.json"
    price_stale_days: int = 7
    feed_sync_interval_minutes: int = 360

    enable_postback: bool = False
    postback_host: str = "0.0.0.0"
    postback_port: int = 8080
    postback_secret: str = ""
    public_postback_url: str = ""
    log_level: str = "INFO"

    @property
    def admin_id_set(self) -> set[int]:
        result: set[int] = set()
        for part in self.admin_ids.replace(";", ",").replace(" ", ",").split(","):
            part = part.strip()
            if part.isdigit():
                result.add(int(part))
        return result


@lru_cache
def get_settings() -> Settings:
    return Settings()

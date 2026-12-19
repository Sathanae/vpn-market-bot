PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS providers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    bot_username TEXT COLLATE NOCASE UNIQUE,
    channel_username TEXT NOT NULL DEFAULT '',
    website_url TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    source_url TEXT NOT NULL DEFAULT '',
    ref_start TEXT NOT NULL DEFAULT '',
    affiliate_url TEXT NOT NULL DEFAULT '',
    price_feed_url TEXT NOT NULL DEFAULT '',
    is_verified INTEGER NOT NULL DEFAULT 0,
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tariffs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    provider_id INTEGER NOT NULL REFERENCES providers(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    duration_days INTEGER NOT NULL CHECK (duration_days > 0),
    price REAL NOT NULL CHECK (price >= 0),
    currency TEXT NOT NULL DEFAULT 'RUB',
    old_price REAL,
    traffic_gb INTEGER,
    devices INTEGER,
    is_trial INTEGER NOT NULL DEFAULT 0,
    promo_note TEXT NOT NULL DEFAULT '',
    source_url TEXT NOT NULL DEFAULT '',
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (provider_id, title, duration_days)
);

CREATE INDEX IF NOT EXISTS idx_tariffs_provider ON tariffs(provider_id, is_active);
CREATE INDEX IF NOT EXISTS idx_tariffs_duration ON tariffs(duration_days);

CREATE TABLE IF NOT EXISTS price_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tariff_id INTEGER NOT NULL REFERENCES tariffs(id) ON DELETE CASCADE,
    old_price REAL,
    new_price REAL NOT NULL,
    currency TEXT NOT NULL,
    changed_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_price_history_tariff ON price_history(tariff_id, id DESC);

CREATE TABLE IF NOT EXISTS users (
    user_id INTEGER PRIMARY KEY,
    username TEXT NOT NULL DEFAULT '',
    first_name TEXT NOT NULL DEFAULT '',
    referred_by INTEGER REFERENCES users(user_id) ON DELETE SET NULL,
    created_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_users_referrer ON users(referred_by);

CREATE TABLE IF NOT EXISTS referral_clicks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    click_id TEXT NOT NULL UNIQUE,
    user_id INTEGER NOT NULL,
    provider_id INTEGER NOT NULL REFERENCES providers(id) ON DELETE CASCADE,
    tariff_id INTEGER REFERENCES tariffs(id) ON DELETE SET NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_clicks_provider ON referral_clicks(provider_id);
CREATE INDEX IF NOT EXISTS idx_clicks_created ON referral_clicks(created_at);

CREATE TABLE IF NOT EXISTS conversions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    click_id TEXT,
    provider_id INTEGER REFERENCES providers(id) ON DELETE SET NULL,
    tx_id TEXT,
    status TEXT NOT NULL DEFAULT 'pending',
    order_amount REAL NOT NULL DEFAULT 0,
    commission REAL NOT NULL DEFAULT 0,
    currency TEXT NOT NULL DEFAULT 'RUB',
    raw_payload TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_conversions_tx
    ON conversions(tx_id) WHERE tx_id IS NOT NULL AND tx_id != '';
CREATE INDEX IF NOT EXISTS idx_conversions_provider ON conversions(provider_id);

CREATE TABLE IF NOT EXISTS favorites (
    user_id INTEGER NOT NULL,
    tariff_id INTEGER NOT NULL REFERENCES tariffs(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL,
    PRIMARY KEY (user_id, tariff_id)
);

CREATE TABLE IF NOT EXISTS compare_items (
    user_id INTEGER NOT NULL,
    tariff_id INTEGER NOT NULL REFERENCES tariffs(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL,
    PRIMARY KEY (user_id, tariff_id)
);

CREATE TABLE IF NOT EXISTS price_alerts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    tariff_id INTEGER NOT NULL REFERENCES tariffs(id) ON DELETE CASCADE,
    target_price REAL NOT NULL CHECK (target_price > 0),
    currency TEXT NOT NULL DEFAULT 'RUB',
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    UNIQUE (user_id, tariff_id)
);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

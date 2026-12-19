from bot.services.referral import (
    build_provider_url,
    record_click,
    register_user_and_referral,
)
from aiogram.types import User


def _provider(**kw):
    base = {
        "id": 1,
        "bot_username": "some_vpn_bot",
        "ref_start": "refABC",
        "affiliate_url": "",
        "website_url": "https://example.com",
    }
    base.update(kw)
    return base


def test_build_provider_url_priorities():
    p = _provider()
    assert build_provider_url(p) == "https://t.me/some_vpn_bot?start=refABC"

    # Партнёрский URL важнее start-кода и поддерживает макрос click_id
    p2 = _provider(affiliate_url="https://aff.example/land?sub={click_id}&p=1")
    u2 = build_provider_url(p2, "abc123")
    assert u2 == "https://aff.example/land?sub=abc123&p=1"

    p3 = _provider(ref_start="")
    assert build_provider_url(p3) == "https://t.me/some_vpn_bot"

    p4 = _provider(bot_username=None, ref_start="")
    assert build_provider_url(p4) == "https://example.com"


async def test_record_click_stores_click_id(seeded_db):
    row = await seeded_db.fetchone("SELECT * FROM providers LIMIT 1")
    cid, url = await record_click(seeded_db, 101, row)
    saved = await seeded_db.fetchone("SELECT * FROM referral_clicks WHERE click_id = ?", (cid,))
    assert saved is not None and saved["provider_id"] == row["id"]
    assert url


async def test_self_referral_attribution_rules(seeded_db):
    alice = User(id=1001, is_bot=False, first_name="Alice", username="alice")
    bob = User(id=1002, is_bot=False, first_name="Bob", username="bob")
    carol = User(id=1003, is_bot=False, first_name="Carol", username="carol")

    assert await register_user_and_referral(seeded_db, alice, None) is False
    # Боб пришёл по рефке Алисы — засчитываем
    assert await register_user_and_referral(seeded_db, bob, "ref_1001") is True
    # Повторный /start Боба с чужим кодом не перезаписывает реферера
    assert await register_user_and_referral(seeded_db, bob, "ref_1003") is False
    # Самореферал не засчитывается
    assert await register_user_and_referral(seeded_db, carol, "ref_1003") is False
    # Несуществующий реферер игнорируется
    dave = User(id=1004, is_bot=False, first_name="Dave")
    assert await register_user_and_referral(seeded_db, dave, "ref_999999") is False

    bob_row = await seeded_db.fetchone("SELECT * FROM users WHERE user_id = 1002")
    carol_row = await seeded_db.fetchone("SELECT * FROM users WHERE user_id = 1003")
    assert bob_row["referred_by"] == 1001
    assert carol_row["referred_by"] is None

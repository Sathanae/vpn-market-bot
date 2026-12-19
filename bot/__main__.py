import asyncio

from bot.config import get_settings
from bot.main import run_bot


def main() -> None:
    asyncio.run(run_bot(get_settings()))


if __name__ == "__main__":
    main()

"""Run the bot with only the Workshops cog (no Pretix, no other cogs).

FOR TESTING PURPOSES ONLY: this is not used in production, use ``run-bot`` there.

Usage: DISCORD_BOT_TOKEN=... uv run python scripts/run_workshops_only.py [config-file]
"""

import asyncio
import contextlib
import logging
import os
import sys
from pathlib import Path

import discord
import tomllib
from discord.ext import commands

from europython_discord.workshops.cog import WorkshopsCog
from europython_discord.workshops.config import WorkshopsConfig


async def main(config_file: Path) -> None:
    config = tomllib.loads(config_file.read_text())
    workshops_config = WorkshopsConfig(**config["workshops"])
    logging.basicConfig(
        level="INFO",
        stream=sys.stdout,
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    )
    logging.getLogger("europython_discord").setLevel("DEBUG")

    intents = discord.Intents.all()
    intents.presences = False
    async with commands.Bot(intents=intents, command_prefix="$") as bot:
        await bot.add_cog(WorkshopsCog(bot, workshops_config))
        await bot.start(os.environ["DISCORD_BOT_TOKEN"])


if __name__ == "__main__":
    config_path = Path(sys.argv[1] if len(sys.argv) > 1 else "prod-config.toml")
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(main(config_path))

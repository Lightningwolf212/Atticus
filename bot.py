"""Star Citizen org bot entry point."""
import logging
import os
from pathlib import Path

import discord
from discord import app_commands
from discord.ext import commands
from dotenv import load_dotenv

from database import Database
from utils.perms import MissingLevel

load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("orgbot")

BASE = Path(__file__).parent
EXTENSIONS = [
    "cogs.admin",
    "cogs.ships",
    "cogs.operations",
    "cogs.buylist",
    "cogs.fleet",
]


class OrgBot(commands.Bot):
    def __init__(self):
        # No privileged intents needed: everything works through slash commands
        # and interaction data.
        super().__init__(command_prefix=commands.when_mentioned, intents=discord.Intents.default())
        self.db = Database(os.getenv("DATABASE_PATH", str(BASE / "data" / "bot.db")))

    async def setup_hook(self):
        await self.db.connect()
        overwrite = os.getenv("SHIPS_OVERWRITE", "").strip().lower() in ("1", "true", "yes")
        await self.db.seed_ship_types(BASE / "data" / "ships.json", overwrite=overwrite)
        for ext in EXTENSIONS:
            await self.load_extension(ext)  # cogs register their persistent views

        self.tree.on_error = self.on_tree_error
        guild_id = os.getenv("GUILD_ID", "").strip()
        if guild_id:
            guild = discord.Object(int(guild_id))
            self.tree.copy_global_to(guild=guild)
            await self.tree.sync(guild=guild)
            log.info("Synced commands to guild %s", guild_id)
        else:
            await self.tree.sync()
            log.info("Synced commands globally")

    async def close(self):
        await self.db.close()
        await super().close()

    async def on_ready(self):
        log.info("Logged in as %s (%s)", self.user, self.user.id)

    async def on_tree_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError):
        if isinstance(error, MissingLevel):
            msg = f"You need **{error.level.name.title()}** access to use that command."
        elif isinstance(error, app_commands.NoPrivateMessage):
            msg = "This command only works inside a server."
        elif isinstance(error, app_commands.CheckFailure):
            msg = "You can't use that command."
        else:
            log.exception("Unhandled command error", exc_info=error)
            msg = "Something went wrong. Please tell an officer."
        if interaction.response.is_done():
            await interaction.followup.send(msg, ephemeral=True)
        else:
            await interaction.response.send_message(msg, ephemeral=True)


def main():
    token = os.getenv("DISCORD_TOKEN")
    if not token:
        raise SystemExit("DISCORD_TOKEN is not set. Copy .env.example to .env and fill it in.")
    OrgBot().run(token, log_handler=None)


if __name__ == "__main__":
    main()

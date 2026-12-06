"""Role-based permission levels.

Admins map Discord roles -> a bot level with /perms set. A user's level is the
highest level among their roles. Server owner / users with the Discord
"Administrator" permission are always ADMIN (so you can bootstrap the setup).

If at least one role is mapped to MEMBER, people without any mapped role are
GUESTS and cannot use the bot. If no MEMBER role is mapped, everyone is a MEMBER.
"""
from enum import IntEnum

import discord
from discord import app_commands


class Level(IntEnum):
    GUEST = 0
    MEMBER = 1
    OFFICER = 2
    ADMIN = 3


class MissingLevel(app_commands.CheckFailure):
    def __init__(self, level: Level):
        self.level = level
        super().__init__(f"Requires {level.name}")


async def get_level(bot, member: discord.Member) -> Level:
    if member.guild_permissions.administrator or member.id == member.guild.owner_id:
        return Level.ADMIN
    rows = await bot.db.fetchall(
        "SELECT role_id, level FROM guild_roles WHERE guild_id = ?", (member.guild.id,)
    )
    role_ids = {r.id for r in member.roles}
    best = None
    member_roles_configured = False
    for row in rows:
        if row["level"] == Level.MEMBER:
            member_roles_configured = True
        if row["role_id"] in role_ids:
            best = row["level"] if best is None else max(best, row["level"])
    if best is not None:
        return Level(best)
    return Level.GUEST if member_roles_configured else Level.MEMBER


def require(level: Level):
    """Decorator for slash commands: @require(Level.OFFICER)."""
    async def predicate(interaction: discord.Interaction) -> bool:
        if interaction.guild is None:
            raise app_commands.NoPrivateMessage()
        if await get_level(interaction.client, interaction.user) < level:
            raise MissingLevel(level)
        return True
    return app_commands.check(predicate)


async def ensure_level(interaction: discord.Interaction, level: Level) -> bool:
    """Same check for buttons/selects. Replies and returns False if denied."""
    if interaction.guild is None:
        return False
    if await get_level(interaction.client, interaction.user) >= level:
        return True
    await interaction.response.send_message(
        f"You need **{level.name.title()}** access for that.", ephemeral=True
    )
    return False

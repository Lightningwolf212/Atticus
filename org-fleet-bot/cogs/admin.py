"""Permission mapping (Discord role -> bot level) and guild settings."""
from typing import Literal, Optional

import discord
from discord import app_commands
from discord.ext import commands

from utils.perms import Level, get_level, require

LEVELS = {"member": Level.MEMBER, "officer": Level.OFFICER, "admin": Level.ADMIN}


class Admin(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    perms = app_commands.Group(name="perms", description="Map Discord roles to bot permission levels", guild_only=True)
    settings = app_commands.Group(name="settings", description="Org-wide bot settings", guild_only=True)

    @perms.command(name="set", description="Give a Discord role a bot permission level")
    @app_commands.describe(role="Discord role", level="member = basic use, officer = manage ops/fleet, admin = everything")
    @require(Level.ADMIN)
    async def perms_set(self, interaction: discord.Interaction, role: discord.Role,
                        level: Literal["member", "officer", "admin"]):
        await self.bot.db.execute(
            "INSERT OR REPLACE INTO guild_roles(guild_id, role_id, level) VALUES (?,?,?)",
            (interaction.guild_id, role.id, int(LEVELS[level])),
        )
        await interaction.response.send_message(
            f"{role.mention} is now **{level}**.", ephemeral=True, allowed_mentions=discord.AllowedMentions.none()
        )

    @perms.command(name="remove", description="Remove a role's bot permission mapping")
    @require(Level.ADMIN)
    async def perms_remove(self, interaction: discord.Interaction, role: discord.Role):
        await self.bot.db.execute(
            "DELETE FROM guild_roles WHERE guild_id=? AND role_id=?", (interaction.guild_id, role.id)
        )
        await interaction.response.send_message(
            f"Removed mapping for {role.mention}.", ephemeral=True, allowed_mentions=discord.AllowedMentions.none()
        )

    @perms.command(name="list", description="Show all role mappings")
    @require(Level.ADMIN)
    async def perms_list(self, interaction: discord.Interaction):
        rows = await self.bot.db.fetchall(
            "SELECT role_id, level FROM guild_roles WHERE guild_id=? ORDER BY level DESC", (interaction.guild_id,)
        )
        if not rows:
            text = ("No roles mapped yet — everyone counts as a **member**, and only server "
                    "admins can manage things. Use `/perms set` to map roles.")
        else:
            text = "\n".join(f"<@&{r['role_id']}> → **{Level(r['level']).name.title()}**" for r in rows)
        await interaction.response.send_message(text, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

    @perms.command(name="whoami", description="Check your own bot permission level")
    async def perms_whoami(self, interaction: discord.Interaction):
        lvl = await get_level(self.bot, interaction.user)
        await interaction.response.send_message(f"Your level: **{lvl.name.title()}**", ephemeral=True)

    @settings.command(name="default_max_ships", description="Default max ships for new operations")
    @require(Level.ADMIN)
    async def set_default_max(self, interaction: discord.Interaction, value: app_commands.Range[int, 1, 24]):
        await self.bot.db.execute(
            """INSERT INTO guild_settings(guild_id, default_max_ships) VALUES (?,?)
               ON CONFLICT(guild_id) DO UPDATE SET default_max_ships=excluded.default_max_ships""",
            (interaction.guild_id, value),
        )
        await interaction.response.send_message(f"Default max ships per operation: **{value}**.", ephemeral=True)


async def setup(bot):
    await bot.add_cog(Admin(bot))

"""Personal ship registration + the ship-type database."""
from typing import Optional

import aiosqlite
import discord
from discord import app_commands
from discord.ext import commands

from utils.fmt import ship_label, stats_line
from utils.perms import Level, require


async def type_autocomplete(interaction: discord.Interaction, current: str):
    rows = await interaction.client.db.fetchall(
        "SELECT name FROM ship_types WHERE name LIKE ? ORDER BY name LIMIT 25", (f"%{current}%",)
    )
    return [app_commands.Choice(name=r["name"], value=r["name"]) for r in rows]


async def my_ship_autocomplete(interaction: discord.Interaction, current: str):
    rows = await interaction.client.db.fetchall(
        """SELECT us.id, us.nickname, st.name FROM user_ships us
           JOIN ship_types st ON st.id = us.ship_type_id
           WHERE us.guild_id=? AND us.user_id=? AND (st.name LIKE ? OR us.nickname LIKE ?)
           ORDER BY st.name LIMIT 25""",
        (interaction.guild_id, interaction.user.id, f"%{current}%", f"%{current}%"),
    )
    return [app_commands.Choice(name=f"{ship_label(r['nickname'], r['name'])} #{r['id']}"[:100],
                                value=str(r["id"])) for r in rows]


async def _notify_fleet(bot, guild_id):
    fleet = bot.get_cog("Fleet")
    if fleet:
        await fleet.refresh(guild_id)


class Ships(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    ship = app_commands.Group(name="ship", description="Your personal ships", guild_only=True)
    shiptype = app_commands.Group(name="shiptype", description="Ship database (stats, crew counts)", guild_only=True)

    # ---------- personal ships ----------
    @ship.command(name="add", description="Register a ship you own")
    @app_commands.describe(ship_type="Ship model", nickname="Optional name for your ship")
    @app_commands.autocomplete(ship_type=type_autocomplete)
    @require(Level.MEMBER)
    async def ship_add(self, interaction: discord.Interaction, ship_type: str, nickname: Optional[str] = None):
        st = await self.bot.db.fetchone("SELECT * FROM ship_types WHERE name=?", (ship_type,))
        if not st:
            return await interaction.response.send_message(
                "I don't know that ship. Pick one from the list, or ask an officer to add it with `/shiptype upsert`.",
                ephemeral=True)
        await self.bot.db.execute(
            "INSERT INTO user_ships(guild_id, user_id, ship_type_id, nickname) VALUES (?,?,?,?)",
            (interaction.guild_id, interaction.user.id, st["id"], nickname),
        )
        await interaction.response.send_message(
            f"Registered **{ship_label(nickname, st['name'])}**\n{stats_line(st)}", ephemeral=True)
        await _notify_fleet(self.bot, interaction.guild_id)

    @ship.command(name="list", description="List your ships (or another member's)")
    @require(Level.MEMBER)
    async def ship_list(self, interaction: discord.Interaction, member: Optional[discord.Member] = None):
        member = member or interaction.user
        rows = await self.bot.db.fetchall(
            """SELECT us.id, us.nickname, st.* FROM user_ships us
               JOIN ship_types st ON st.id = us.ship_type_id
               WHERE us.guild_id=? AND us.user_id=? ORDER BY st.name""",
            (interaction.guild_id, member.id))
        if not rows:
            return await interaction.response.send_message(f"{member.display_name} has no ships registered.", ephemeral=True)
        desc = "\n".join(f"`#{r['id']}` **{ship_label(r['nickname'], r['name'])}** — {stats_line(r)}" for r in rows)
        embed = discord.Embed(title=f"{member.display_name}'s ships", description=desc[:4000], colour=discord.Colour.blurple())
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @ship.command(name="remove", description="Remove one of your ships")
    @app_commands.autocomplete(ship=my_ship_autocomplete)
    @require(Level.MEMBER)
    async def ship_remove(self, interaction: discord.Interaction, ship: str):
        try:
            ship_id = int(ship)
        except ValueError:
            return await interaction.response.send_message("Pick a ship from the list.", ephemeral=True)
        cur = await self.bot.db.execute(
            "DELETE FROM user_ships WHERE id=? AND user_id=? AND guild_id=?",
            (ship_id, interaction.user.id, interaction.guild_id))
        if not cur.rowcount:
            return await interaction.response.send_message("Couldn't find that ship on your account.", ephemeral=True)
        await interaction.response.send_message("Ship removed (and withdrawn from any operations).", ephemeral=True)
        await _notify_fleet(self.bot, interaction.guild_id)
        ops = self.bot.get_cog("Operations")
        if ops:
            await ops.refresh_all_open(interaction.guild_id)

    # ---------- ship database ----------
    @shiptype.command(name="info", description="Show stats for a ship model")
    @app_commands.autocomplete(ship_type=type_autocomplete)
    @require(Level.MEMBER)
    async def type_info(self, interaction: discord.Interaction, ship_type: str):
        st = await self.bot.db.fetchone("SELECT * FROM ship_types WHERE name=?", (ship_type,))
        if not st:
            return await interaction.response.send_message("Unknown ship.", ephemeral=True)
        embed = discord.Embed(title=st["name"], description=st["notes"] or None, colour=discord.Colour.blurple())
        embed.add_field(name="Manufacturer", value=st["manufacturer"] or "—")
        embed.add_field(name="Role", value=st["role"] or "—")
        embed.add_field(name="Size", value=st["size"] or "—")
        embed.add_field(name="Crew", value=f"{st['crew_min']}–{st['crew_max']} (1 captain + {max(st['crew_max']-1,0)} crew)")
        embed.add_field(name="Cargo", value=f"{st['cargo_scu']} SCU")
        embed.add_field(name="SCM speed", value=f"{st['scm_speed']} m/s")
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @shiptype.command(name="list", description="List every ship model in the database")
    @require(Level.MEMBER)
    async def type_list(self, interaction: discord.Interaction):
        rows = await self.bot.db.fetchall("SELECT * FROM ship_types ORDER BY manufacturer, name")
        text = "\n".join(f"**{r['name']}** — {stats_line(r)}" for r in rows) or "Empty."
        await interaction.response.send_message(text[:1900], ephemeral=True)

    @shiptype.command(name="upsert", description="Add a ship model or update its stats (blank fields stay unchanged)")
    @app_commands.describe(crew_max="Total seats INCLUDING the captain", crew_min="Minimum crew to fly it")
    @app_commands.autocomplete(name=type_autocomplete)
    @require(Level.OFFICER)
    async def type_upsert(self, interaction: discord.Interaction, name: str,
                          manufacturer: Optional[str] = None, role: Optional[str] = None, size: Optional[str] = None,
                          crew_min: Optional[app_commands.Range[int, 1, 100]] = None,
                          crew_max: Optional[app_commands.Range[int, 1, 100]] = None,
                          cargo_scu: Optional[app_commands.Range[int, 0, 100000]] = None,
                          scm_speed: Optional[app_commands.Range[int, 0, 2000]] = None,
                          notes: Optional[str] = None):
        db = self.bot.db
        existing = await db.fetchone("SELECT * FROM ship_types WHERE name=?", (name,))
        new = dict(manufacturer=manufacturer, role=role, size=size, crew_min=crew_min, crew_max=crew_max,
                   cargo_scu=cargo_scu, scm_speed=scm_speed, notes=notes)
        if existing:
            merged = {k: (v if v is not None else existing[k]) for k, v in new.items()}
            if merged["crew_min"] > merged["crew_max"]:
                merged["crew_min"] = merged["crew_max"]
            await db.execute(
                """UPDATE ship_types SET manufacturer=:manufacturer, role=:role, size=:size, crew_min=:crew_min,
                   crew_max=:crew_max, cargo_scu=:cargo_scu, scm_speed=:scm_speed, notes=:notes WHERE id=:id""",
                {**merged, "id": existing["id"]})
            verb = "Updated"
        else:
            merged = {k: v for k, v in new.items() if v is not None}
            merged.setdefault("crew_min", 1)
            merged.setdefault("crew_max", max(1, merged["crew_min"]))
            await db.execute(
                """INSERT INTO ship_types(name, manufacturer, role, size, crew_min, crew_max, cargo_scu, scm_speed, notes)
                   VALUES (:name,:manufacturer,:role,:size,:crew_min,:crew_max,:cargo_scu,:scm_speed,:notes)""",
                {"name": name, "manufacturer": None, "role": None, "size": None, "cargo_scu": 0,
                 "scm_speed": 0, "notes": None, **merged})
            verb = "Added"
        await interaction.response.send_message(f"{verb} **{name}**.", ephemeral=True)
        await _notify_fleet(self.bot, interaction.guild_id)

    @shiptype.command(name="remove", description="Delete a ship model (only if nobody owns it)")
    @app_commands.autocomplete(name=type_autocomplete)
    @require(Level.ADMIN)
    async def type_remove(self, interaction: discord.Interaction, name: str):
        try:
            cur = await self.bot.db.execute("DELETE FROM ship_types WHERE name=?", (name,))
        except aiosqlite.IntegrityError:
            return await interaction.response.send_message("Players still have that ship registered.", ephemeral=True)
        msg = "Deleted." if cur.rowcount else "No such ship."
        await interaction.response.send_message(msg, ephemeral=True)


async def setup(bot):
    await bot.add_cog(Ships(bot))

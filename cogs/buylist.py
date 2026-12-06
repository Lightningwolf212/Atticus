"""Wishlist (1 ship per person) and the rotating 'buy list'.

Everyone on the buy list commits to helping the CURRENT recipient (first in line)
get their wished ship. When an officer runs /buylist advance, that person is
recorded as completed, goes to the back of the line, and the next person is up.
"""
from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands

from cogs.ships import type_autocomplete
from utils.fmt import stats_line
from utils.perms import Level, require


async def queue_rows(db, guild_id):
    return await db.fetchall(
        """SELECT q.user_id, q.position, st.id AS ship_id, st.name AS wish
           FROM buy_queue q
           LEFT JOIN wishes w ON w.guild_id=q.guild_id AND w.user_id=q.user_id
           LEFT JOIN ship_types st ON st.id=w.ship_type_id
           WHERE q.guild_id=? ORDER BY q.position""", (guild_id,))


async def _move_to_back(db, guild_id, user_id):
    await db.execute(
        """UPDATE buy_queue SET position=(SELECT COALESCE(MAX(position),0)+1 FROM buy_queue WHERE guild_id=?)
           WHERE guild_id=? AND user_id=?""", (guild_id, guild_id, user_id))


def _queue_embed(rows, title="Buy list") -> discord.Embed:
    embed = discord.Embed(title=title, colour=discord.Colour.gold())
    if not rows:
        embed.description = "Nobody is on the buy list yet. Set a wish with `/wish set`, then `/buylist join`."
        return embed
    cur = rows[0]
    embed.add_field(name="🎯 Current recipient",
                    value=f"<@{cur['user_id']}> — **{cur['wish'] or '(no wish set!)'}**\nEveryone on the list helps them get it.",
                    inline=False)
    lines = []
    for i, r in enumerate(rows, 1):
        marker = "▶" if i == 1 else f"{i}."
        lines.append(f"{marker} <@{r['user_id']}> — {r['wish'] or '*no wish set*'}")
    embed.add_field(name="Order", value="\n".join(lines)[:1024], inline=False)
    return embed


class BuyList(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    wish = app_commands.Group(name="wish", description="Your ship wishlist (one wish)", guild_only=True)
    buylist = app_commands.Group(name="buylist", description="Rotating org buy list", guild_only=True)

    # ---------- wishes ----------
    @wish.command(name="set", description="Set your one wished-for ship (replaces any previous wish)")
    @app_commands.autocomplete(ship_type=type_autocomplete)
    @require(Level.MEMBER)
    async def wish_set(self, interaction: discord.Interaction, ship_type: str):
        st = await self.bot.db.fetchone("SELECT * FROM ship_types WHERE name=?", (ship_type,))
        if not st:
            return await interaction.response.send_message("Unknown ship — pick from the list.", ephemeral=True)
        await self.bot.db.execute(
            """INSERT INTO wishes(guild_id, user_id, ship_type_id) VALUES (?,?,?)
               ON CONFLICT(guild_id, user_id) DO UPDATE SET ship_type_id=excluded.ship_type_id""",
            (interaction.guild_id, interaction.user.id, st["id"]))
        await interaction.response.send_message(f"Your wish is now **{st['name']}**.\n{stats_line(st)}", ephemeral=True)

    @wish.command(name="clear", description="Clear your wish (also removes you from the buy list)")
    @require(Level.MEMBER)
    async def wish_clear(self, interaction: discord.Interaction):
        await self.bot.db.execute("DELETE FROM wishes WHERE guild_id=? AND user_id=?", (interaction.guild_id, interaction.user.id))
        await self.bot.db.execute("DELETE FROM buy_queue WHERE guild_id=? AND user_id=?", (interaction.guild_id, interaction.user.id))
        await interaction.response.send_message("Wish cleared.", ephemeral=True)

    @wish.command(name="view", description="See your wish (or another member's)")
    @require(Level.MEMBER)
    async def wish_view(self, interaction: discord.Interaction, member: Optional[discord.Member] = None):
        member = member or interaction.user
        r = await self.bot.db.fetchone(
            "SELECT st.* FROM wishes w JOIN ship_types st ON st.id=w.ship_type_id WHERE w.guild_id=? AND w.user_id=?",
            (interaction.guild_id, member.id))
        text = f"{member.display_name} wants: **{r['name']}**\n{stats_line(r)}" if r else f"{member.display_name} has no wish set."
        await interaction.response.send_message(text, ephemeral=True)

    @wish.command(name="all", description="Everyone's wishes, grouped by ship")
    @require(Level.MEMBER)
    async def wish_all(self, interaction: discord.Interaction):
        rows = await self.bot.db.fetchall(
            """SELECT st.name, w.user_id FROM wishes w JOIN ship_types st ON st.id=w.ship_type_id
               WHERE w.guild_id=? ORDER BY st.name""", (interaction.guild_id,))
        if not rows:
            return await interaction.response.send_message("No wishes yet.", ephemeral=True)
        grouped = {}
        for r in rows:
            grouped.setdefault(r["name"], []).append(f"<@{r['user_id']}>")
        embed = discord.Embed(title="Org wishlist", colour=discord.Colour.gold(),
                              description="\n".join(f"**{n}** — {', '.join(u)}" for n, u in grouped.items())[:4000])
        await interaction.response.send_message(embed=embed, ephemeral=True)

    # ---------- buy list ----------
    @buylist.command(name="join", description="Join the buy list (requires a wish)")
    @require(Level.MEMBER)
    async def bl_join(self, interaction: discord.Interaction):
        db, gid, uid = self.bot.db, interaction.guild_id, interaction.user.id
        if not await db.fetchone("SELECT 1 FROM wishes WHERE guild_id=? AND user_id=?", (gid, uid)):
            return await interaction.response.send_message("Set a wish first with `/wish set`.", ephemeral=True)
        cur = await db.execute(
            """INSERT OR IGNORE INTO buy_queue(guild_id, user_id, position)
               SELECT ?, ?, COALESCE(MAX(position),0)+1 FROM buy_queue WHERE guild_id=?""", (gid, uid, gid))
        await interaction.response.send_message(
            "You're on the buy list — you've committed to helping everyone ahead of you." if cur.rowcount
            else "You're already on the buy list.", ephemeral=True)

    @buylist.command(name="leave", description="Leave the buy list")
    @require(Level.MEMBER)
    async def bl_leave(self, interaction: discord.Interaction):
        cur = await self.bot.db.execute("DELETE FROM buy_queue WHERE guild_id=? AND user_id=?",
                                        (interaction.guild_id, interaction.user.id))
        await interaction.response.send_message("Removed from the buy list." if cur.rowcount else "You weren't on it.", ephemeral=True)

    @buylist.command(name="view", description="Show the buy list and who's up")
    @require(Level.MEMBER)
    async def bl_view(self, interaction: discord.Interaction):
        rows = await queue_rows(self.bot.db, interaction.guild_id)
        await interaction.response.send_message(embed=_queue_embed(rows), ephemeral=True)

    @buylist.command(name="post", description="Post the buy list publicly in this channel")
    @require(Level.OFFICER)
    async def bl_post(self, interaction: discord.Interaction):
        rows = await queue_rows(self.bot.db, interaction.guild_id)
        await interaction.response.send_message(embed=_queue_embed(rows))

    @buylist.command(name="advance", description="Current recipient got their ship — move to the next person")
    @app_commands.describe(add_to_fleet="Also register the ship to the recipient's hangar (default yes)",
                           clear_wish="Clear the recipient's wish so they can pick a new one (default yes)")
    @require(Level.OFFICER)
    async def bl_advance(self, interaction: discord.Interaction, add_to_fleet: bool = True, clear_wish: bool = True):
        db, gid = self.bot.db, interaction.guild_id
        rows = await queue_rows(db, gid)
        if not rows:
            return await interaction.response.send_message("The buy list is empty.", ephemeral=True)
        cur = rows[0]
        if not cur["ship_id"]:
            return await interaction.response.send_message(
                f"<@{cur['user_id']}> has no wish set. Use `/buylist skip` or have them `/wish set`.", ephemeral=True)
        await db.execute("INSERT INTO buy_history(guild_id, user_id, ship_type_id) VALUES (?,?,?)",
                         (gid, cur["user_id"], cur["ship_id"]))
        if add_to_fleet:
            await db.execute("INSERT INTO user_ships(guild_id, user_id, ship_type_id) VALUES (?,?,?)",
                             (gid, cur["user_id"], cur["ship_id"]))
        if clear_wish:
            await db.execute("DELETE FROM wishes WHERE guild_id=? AND user_id=?", (gid, cur["user_id"]))
        await _move_to_back(db, gid, cur["user_id"])
        rows = await queue_rows(db, gid)
        nxt = rows[0]
        embed = _queue_embed(rows, title=f"🎉 {cur['wish']} delivered!")
        await interaction.response.send_message(
            content=f"Congrats <@{cur['user_id']}>! Next up: <@{nxt['user_id']}>"
                    + (f" ({nxt['wish']})" if nxt["wish"] else ""),
            embed=embed)
        fleet = self.bot.get_cog("Fleet")
        if fleet and add_to_fleet:
            await fleet.refresh(gid)

    @buylist.command(name="skip", description="Move the current recipient to the back without completing")
    @require(Level.OFFICER)
    async def bl_skip(self, interaction: discord.Interaction):
        rows = await queue_rows(self.bot.db, interaction.guild_id)
        if len(rows) < 2:
            return await interaction.response.send_message("Nothing to skip.", ephemeral=True)
        await _move_to_back(self.bot.db, interaction.guild_id, rows[0]["user_id"])
        rows = await queue_rows(self.bot.db, interaction.guild_id)
        await interaction.response.send_message(embed=_queue_embed(rows, "Buy list (skipped)"))

    @buylist.command(name="remove", description="Remove a member from the buy list")
    @require(Level.OFFICER)
    async def bl_remove(self, interaction: discord.Interaction, member: discord.Member):
        cur = await self.bot.db.execute("DELETE FROM buy_queue WHERE guild_id=? AND user_id=?", (interaction.guild_id, member.id))
        await interaction.response.send_message("Removed." if cur.rowcount else "They aren't on the list.", ephemeral=True)

    @buylist.command(name="history", description="Recently completed buys")
    @require(Level.MEMBER)
    async def bl_history(self, interaction: discord.Interaction):
        rows = await self.bot.db.fetchall(
            """SELECT h.user_id, h.completed_at, st.name FROM buy_history h
               LEFT JOIN ship_types st ON st.id=h.ship_type_id
               WHERE h.guild_id=? ORDER BY h.id DESC LIMIT 15""", (interaction.guild_id,))
        text = "\n".join(f"{r['completed_at'][:10]} — <@{r['user_id']}> got **{r['name']}**" for r in rows) or "No completed buys yet."
        await interaction.response.send_message(text, ephemeral=True)


async def setup(bot):
    await bot.add_cog(BuyList(bot))

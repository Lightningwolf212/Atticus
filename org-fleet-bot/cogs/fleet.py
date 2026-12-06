"""Org fleet overview + a browsable, self-updating fleet message.

Page 1 is a summary of the whole fleet; every following page is one ship model with
its stats and the members who own it. The page number lives in the embed footer
("Page 2/9"), so the persistent buttons work for everyone and survive restarts.
"""
import logging
import re
from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands

from utils.fmt import ship_label, stats_line
from utils.perms import Level, ensure_level, require

log = logging.getLogger(__name__)


async def fleet_rows(db, guild_id):
    return await db.fetchall(
        """SELECT st.*, COUNT(us.id) AS qty
           FROM user_ships us JOIN ship_types st ON st.id = us.ship_type_id
           WHERE us.guild_id=?
           GROUP BY st.id ORDER BY st.manufacturer COLLATE NOCASE, st.name COLLATE NOCASE""",
        (guild_id,))


async def render(bot, guild_id, page: int):
    """Return (embed, view) for a fleet page (0 = overview)."""
    db = bot.db
    rows = await fleet_rows(db, guild_id)
    total_pages = len(rows) + 1
    page = max(0, min(page, total_pages - 1))

    if page == 0:
        embed = discord.Embed(title="🛰️ Org Fleet", colour=discord.Colour.blurple())
        if not rows:
            embed.description = "No ships registered yet. Members can add theirs with `/ship add`."
        else:
            ships = sum(r["qty"] for r in rows)
            seats = sum(r["qty"] * r["crew_max"] for r in rows)
            cargo = sum(r["qty"] * r["cargo_scu"] for r in rows)
            lines = [f"**{ships}** ships · **{seats}** crew seats · **{cargo:,}** SCU cargo", ""]
            current_mfr = None
            for r in rows:
                if r["manufacturer"] != current_mfr:
                    current_mfr = r["manufacturer"]
                    lines.append(f"__{current_mfr or 'Other'}__")
                lines.append(f"• **{r['qty']}×** {r['name']} — {r['role'] or '—'}")
            embed.description = "\n".join(lines)[:4000]
            embed.set_author(name="Use the menu or arrows to browse")
    else:
        r = rows[page - 1]
        owners = await db.fetchall(
            "SELECT user_id, nickname FROM user_ships WHERE guild_id=? AND ship_type_id=? ORDER BY user_id",
            (guild_id, r["id"]))
        embed = discord.Embed(title=f"{r['name']}  ×{r['qty']}", description=r["notes"] or None,
                              colour=discord.Colour.blurple())
        embed.add_field(name="Manufacturer", value=r["manufacturer"] or "—")
        embed.add_field(name="Role / Size", value=f"{r['role'] or '—'} / {r['size'] or '—'}")
        embed.add_field(name="Crew", value=f"{r['crew_min']}–{r['crew_max']} (1 captain + {max(r['crew_max']-1, 0)})")
        embed.add_field(name="Cargo", value=f"{r['cargo_scu']} SCU")
        embed.add_field(name="SCM speed", value=f"{r['scm_speed']} m/s")
        owner_lines = [f"<@{o['user_id']}>" + (f" — *{o['nickname']}*" if o["nickname"] else "") for o in owners]
        embed.add_field(name="Owners", value="\n".join(owner_lines)[:1024] or "—", inline=False)
    embed.set_footer(text=f"Page {page + 1}/{total_pages}")
    return embed, FleetView(page, rows)


def _current_page(interaction: discord.Interaction) -> int:
    try:
        m = re.search(r"Page (\d+)/", interaction.message.embeds[0].footer.text or "")
        return int(m.group(1)) - 1 if m else 0
    except (IndexError, AttributeError):
        return 0


class FleetView(discord.ui.View):
    """Persistent browse controls. Pass rows to build the jump menu; omit for registration."""

    def __init__(self, page: int = 0, rows=None):
        super().__init__(timeout=None)
        total = (len(rows) + 1) if rows is not None else 1
        self.prev_btn.disabled = page <= 0
        self.next_btn.disabled = page >= total - 1
        self.home_btn.disabled = page == 0

        if rows is None:  # bare instance used only so Discord can route clicks after restart
            options = [discord.SelectOption(label="…", value="0")]
        else:
            # Select menus hold 25 options, so show the 25-ship window containing the current page.
            start = (max(page - 1, 0) // 25) * 25
            options = [discord.SelectOption(label=f"{r['name']} ×{r['qty']}"[:100], value=str(start + i + 1),
                                            default=(start + i + 1 == page))
                       for i, r in enumerate(rows[start:start + 25])]
        if options:
            self.select = discord.ui.Select(custom_id="fleet:jump", placeholder="Jump to a ship…", options=options, row=0)
            self.select.callback = self.on_select
            self.add_item(self.select)

    async def _show(self, interaction: discord.Interaction, page: int):
        embed, view = await render(interaction.client, interaction.guild_id, page)
        await interaction.response.edit_message(embed=embed, view=view)

    async def on_select(self, interaction: discord.Interaction):
        if not await ensure_level(interaction, Level.MEMBER):
            return
        await self._show(interaction, int(interaction.data["values"][0]))

    @discord.ui.button(label="Overview", emoji="🏠", style=discord.ButtonStyle.secondary, custom_id="fleet:home", row=1)
    async def home_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if await ensure_level(interaction, Level.MEMBER):
            await self._show(interaction, 0)

    @discord.ui.button(label="Prev", emoji="◀️", style=discord.ButtonStyle.primary, custom_id="fleet:prev", row=1)
    async def prev_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if await ensure_level(interaction, Level.MEMBER):
            await self._show(interaction, _current_page(interaction) - 1)

    @discord.ui.button(label="Next", emoji="▶️", style=discord.ButtonStyle.primary, custom_id="fleet:next", row=1)
    async def next_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if await ensure_level(interaction, Level.MEMBER):
            await self._show(interaction, _current_page(interaction) + 1)


class Fleet(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    async def cog_load(self):
        self.bot.add_view(FleetView())

    async def refresh(self, guild_id):
        """Re-render every posted fleet message for this guild, keeping each one's current page."""
        rows = await self.bot.db.fetchall("SELECT * FROM fleet_messages WHERE guild_id=?", (guild_id,))
        for r in rows:
            channel = self.bot.get_channel(r["channel_id"])
            if channel is None:
                continue
            try:
                msg = await channel.fetch_message(r["message_id"])
                m = re.search(r"Page (\d+)/", msg.embeds[0].footer.text or "") if msg.embeds else None
                embed, view = await render(self.bot, guild_id, int(m.group(1)) - 1 if m else 0)
                await msg.edit(embed=embed, view=view)
            except discord.NotFound:
                await self.bot.db.execute("DELETE FROM fleet_messages WHERE guild_id=? AND message_id=?",
                                          (guild_id, r["message_id"]))
            except discord.HTTPException:
                log.warning("Couldn't refresh fleet message %s", r["message_id"])

    fleet = app_commands.Group(name="fleet", description="The org fleet", guild_only=True)

    @fleet.command(name="view", description="Browse the org fleet (private to you)")
    @require(Level.MEMBER)
    async def fleet_view(self, interaction: discord.Interaction):
        embed, view = await render(self.bot, interaction.guild_id, 0)
        await interaction.response.send_message(embed=embed, view=view, ephemeral=True)

    @fleet.command(name="post", description="Post a browsable fleet message that keeps itself up to date")
    @require(Level.OFFICER)
    async def fleet_post(self, interaction: discord.Interaction, channel: Optional[discord.TextChannel] = None):
        channel = channel or interaction.channel
        embed, view = await render(self.bot, interaction.guild_id, 0)
        await interaction.response.defer(ephemeral=True)
        try:
            msg = await channel.send(embed=embed, view=view)
        except discord.Forbidden:
            return await interaction.followup.send(f"I can't post in {channel.mention}.", ephemeral=True)
        await self.bot.db.execute("INSERT INTO fleet_messages(guild_id, channel_id, message_id) VALUES (?,?,?)",
                                  (interaction.guild_id, channel.id, msg.id))
        await interaction.followup.send(f"Fleet message posted in {channel.mention}. It updates automatically.", ephemeral=True)

    @fleet.command(name="refresh", description="Force-refresh posted fleet messages")
    @require(Level.OFFICER)
    async def fleet_refresh(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        await self.refresh(interaction.guild_id)
        await interaction.followup.send("Refreshed.", ephemeral=True)


async def setup(bot):
    await bot.add_cog(Fleet(bot))

"""Operations: create, register, commit ships, take captain/crew seats.

Rules
- Each operation has a max number of ships (default from /settings, override per op).
- A member commits one of THEIR registered ships. They can captain it themselves
  or leave the captain seat open for someone else.
- A ship has (crew_max - 1) crew seats plus 1 captain seat.
- A person can hold only one seat (captain OR crew) per operation.
- The operation message has buttons so people can do everything without typing.
"""
import logging
from datetime import datetime, timezone
from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands

from utils.fmt import ship_label
from utils.perms import Level, ensure_level, require

log = logging.getLogger(__name__)
MAX_SHIPS_LIMIT = 24  # embeds allow 25 fields; one is reserved for "Unassigned"


# --------------------------------------------------------------------------- queries
async def seat_rows(db, op_id):
    return await db.fetchall(
        """SELECT os.id, os.captain_id, us.user_id AS owner_id, us.nickname, st.name,
                  MAX(st.crew_max - 1, 0) AS slots,
                  (SELECT COUNT(*) FROM op_crew oc WHERE oc.op_ship_id = os.id) AS crew_n
           FROM op_ships os
           JOIN user_ships us ON us.id = os.user_ship_id
           JOIN ship_types st ON st.id = us.ship_type_id
           WHERE os.op_id = ? ORDER BY os.id""",
        (op_id,),
    )


async def _assigned(db, op_id, user_id) -> bool:
    a = await db.fetchone("SELECT 1 FROM op_ships WHERE op_id=? AND captain_id=?", (op_id, user_id))
    b = await db.fetchone("SELECT 1 FROM op_crew WHERE op_id=? AND user_id=?", (op_id, user_id))
    return bool(a or b)


async def _open_op(bot, op_id, guild_id):
    op = await bot.db.fetchone("SELECT * FROM operations WHERE id=? AND guild_id=?", (op_id, guild_id))
    if not op:
        return None, "Operation not found."
    if op["status"] != "open":
        return None, "That operation is closed."
    return op, None


async def _ensure_registered(db, op_id, user_id):
    await db.execute("INSERT OR IGNORE INTO op_registrations(op_id, user_id) VALUES (?,?)", (op_id, user_id))


# --------------------------------------------------------------------------- actions
# Each returns a user-facing message string. Used by both slash commands and buttons.
async def act_register(bot, guild_id, op_id, user_id) -> str:
    op, err = await _open_op(bot, op_id, guild_id)
    if err:
        return err
    cur = await bot.db.execute("INSERT OR IGNORE INTO op_registrations(op_id, user_id) VALUES (?,?)", (op_id, user_id))
    return "✅ You're registered. Commit a ship or grab a seat to get assigned." if cur.rowcount else "You're already registered."


async def act_leave(bot, guild_id, op_id, user_id) -> str:
    op, err = await _open_op(bot, op_id, guild_id)
    if err:
        return err
    db = bot.db
    # Withdraw ships they own (their crews become unassigned), then free their seats.
    await db.execute(
        "DELETE FROM op_ships WHERE op_id=? AND user_ship_id IN (SELECT id FROM user_ships WHERE user_id=?)",
        (op_id, user_id))
    await db.execute("UPDATE op_ships SET captain_id=NULL WHERE op_id=? AND captain_id=?", (op_id, user_id))
    await db.execute("DELETE FROM op_crew WHERE op_id=? AND user_id=?", (op_id, user_id))
    cur = await db.execute("DELETE FROM op_registrations WHERE op_id=? AND user_id=?", (op_id, user_id))
    return "You left the operation (your committed ships were withdrawn)." if cur.rowcount else "You weren't registered."


async def act_commit(bot, guild_id, op_id, user_id, user_ship_id, captain: bool) -> str:
    op, err = await _open_op(bot, op_id, guild_id)
    if err:
        return err
    db = bot.db
    us = await db.fetchone("SELECT id FROM user_ships WHERE id=? AND user_id=? AND guild_id=?",
                           (user_ship_id, user_id, guild_id))
    if not us:
        return "That ship isn't registered to you."
    if await db.fetchone("SELECT 1 FROM op_ships WHERE op_id=? AND user_ship_id=?", (op_id, user_ship_id)):
        return "That ship is already committed to this operation."
    count = (await db.fetchone("SELECT COUNT(*) c FROM op_ships WHERE op_id=?", (op_id,)))["c"]
    if count >= op["max_ships"]:
        return f"This operation is full ({op['max_ships']} ships max)."
    if captain and await _assigned(db, op_id, user_id):
        return "You already hold a seat in this operation. Use **Leave seat** first, or commit with the captain seat left open."
    await db.execute("INSERT INTO op_ships(op_id, user_ship_id, captain_id) VALUES (?,?,?)",
                     (op_id, user_ship_id, user_id if captain else None))
    await _ensure_registered(db, op_id, user_id)
    return "🚀 Ship committed — you're its captain." if captain else "🚀 Ship committed with the captain seat open."


async def act_uncommit(bot, guild_id, op_id, user_id, user_ship_id) -> str:
    op, err = await _open_op(bot, op_id, guild_id)
    if err:
        return err
    cur = await bot.db.execute(
        """DELETE FROM op_ships WHERE op_id=? AND user_ship_id=?
           AND user_ship_id IN (SELECT id FROM user_ships WHERE user_id=?)""",
        (op_id, user_ship_id, user_id))
    return "Ship withdrawn." if cur.rowcount else "That ship isn't committed by you."


async def act_captain(bot, guild_id, op_id, user_id, op_ship_id) -> str:
    op, err = await _open_op(bot, op_id, guild_id)
    if err:
        return err
    db = bot.db
    if await _assigned(db, op_id, user_id):
        return "You already hold a seat in this operation. Leave it first."
    cur = await db.execute(
        "UPDATE op_ships SET captain_id=? WHERE id=? AND op_id=? AND captain_id IS NULL",
        (user_id, op_ship_id, op_id))
    if not cur.rowcount:
        return "That captain seat isn't available."
    await _ensure_registered(db, op_id, user_id)
    return "🧑‍✈️ You're now captain."


async def act_join_crew(bot, guild_id, op_id, user_id, op_ship_id) -> str:
    op, err = await _open_op(bot, op_id, guild_id)
    if err:
        return err
    db = bot.db
    if await _assigned(db, op_id, user_id):
        return "You already hold a seat in this operation. Leave it first."
    ship = await db.fetchone(
        """SELECT MAX(st.crew_max - 1, 0) AS slots FROM op_ships os
           JOIN user_ships us ON us.id = os.user_ship_id
           JOIN ship_types st ON st.id = us.ship_type_id
           WHERE os.id=? AND os.op_id=?""", (op_ship_id, op_id))
    if not ship:
        return "Ship not found in this operation."
    cur = await db.execute(
        """INSERT INTO op_crew(op_ship_id, op_id, user_id)
           SELECT ?, ?, ? WHERE (SELECT COUNT(*) FROM op_crew WHERE op_ship_id=?) < ?""",
        (op_ship_id, op_id, user_id, op_ship_id, ship["slots"]))
    if not cur.rowcount:
        return "That ship's crew is full."
    await _ensure_registered(db, op_id, user_id)
    return "🪑 You joined the crew."


async def act_unseat(bot, guild_id, op_id, user_id) -> str:
    op, err = await _open_op(bot, op_id, guild_id)
    if err:
        return err
    a = await bot.db.execute("UPDATE op_ships SET captain_id=NULL WHERE op_id=? AND captain_id=?", (op_id, user_id))
    b = await bot.db.execute("DELETE FROM op_crew WHERE op_id=? AND user_id=?", (op_id, user_id))
    return "You left your seat (still registered)." if (a.rowcount or b.rowcount) else "You don't hold a seat."


# --------------------------------------------------------------------------- embed
async def build_op_embed(bot, op_id) -> Optional[discord.Embed]:
    db = bot.db
    op = await db.fetchone("SELECT * FROM operations WHERE id=?", (op_id,))
    if op is None:
        return None
    seats = await seat_rows(db, op_id)
    crew = await db.fetchall("SELECT op_ship_id, user_id FROM op_crew WHERE op_id=? ORDER BY rowid", (op_id,))
    regs = [r["user_id"] for r in await db.fetchall(
        "SELECT user_id FROM op_registrations WHERE op_id=? ORDER BY rowid", (op_id,))]
    is_open = op["status"] == "open"

    lines = []
    if op["starts_at"]:
        lines.append(f"🕒 <t:{op['starts_at']}:F> (<t:{op['starts_at']}:R>)")
    lines.append(f"🚀 Ships: **{len(seats)}/{op['max_ships']}**  ·  👥 Registered: **{len(regs)}**")
    if not is_open:
        lines.append("🔒 **Closed**")
    if op["description"]:
        lines += ["", op["description"]]
    embed = discord.Embed(
        title=f"Operation: {op['name']}", description="\n".join(lines),
        colour=discord.Colour.green() if is_open else discord.Colour.dark_grey())
    embed.set_footer(text=f"Operation #{op_id}")

    by_ship, assigned = {}, set()
    for c in crew:
        by_ship.setdefault(c["op_ship_id"], []).append(c["user_id"])
        assigned.add(c["user_id"])
    for s in seats:
        if s["captain_id"]:
            assigned.add(s["captain_id"])
        cap = f"<@{s['captain_id']}>" if s["captain_id"] else "*open*"
        members = by_ship.get(s["id"], [])
        crew_txt = ", ".join(f"<@{u}>" for u in members) or "—"
        value = (f"**Owner:** <@{s['owner_id']}>\n**Captain:** {cap}\n"
                 f"**Crew ({len(members)}/{s['slots']}):** {crew_txt}")
        embed.add_field(name=ship_label(s["nickname"], s["name"])[:256], value=value[:1024])
    unassigned = [u for u in regs if u not in assigned]
    if unassigned:
        embed.add_field(name="Registered, no seat yet", value=", ".join(f"<@{u}>" for u in unassigned)[:1024], inline=False)
    return embed


async def refresh_op_message(bot, op_id):
    op = await bot.db.fetchone("SELECT * FROM operations WHERE id=?", (op_id,))
    if not op or not op["message_id"]:
        return
    channel = bot.get_channel(op["channel_id"])
    if channel is None:
        return
    try:
        msg = await channel.fetch_message(op["message_id"])
        await msg.edit(embed=await build_op_embed(bot, op_id),
                       view=OpView() if op["status"] == "open" else None)
    except discord.HTTPException:
        log.warning("Couldn't refresh operation message for op %s", op_id)


# --------------------------------------------------------------------------- autocomplete
async def op_autocomplete(interaction: discord.Interaction, current: str):
    rows = await interaction.client.db.fetchall(
        "SELECT id, name FROM operations WHERE guild_id=? AND status='open' AND name LIKE ? ORDER BY id DESC LIMIT 25",
        (interaction.guild_id, f"%{current}%"))
    return [app_commands.Choice(name=f"#{r['id']} {r['name']}"[:100], value=r["id"]) for r in rows]


def _ns_op(interaction):
    v = getattr(interaction.namespace, "op_id", None)
    return v if isinstance(v, int) else None


async def commit_ship_autocomplete(interaction: discord.Interaction, current: str):
    op_id = _ns_op(interaction) or 0
    rows = await interaction.client.db.fetchall(
        """SELECT us.id, us.nickname, st.name FROM user_ships us JOIN ship_types st ON st.id=us.ship_type_id
           WHERE us.guild_id=? AND us.user_id=? AND us.id NOT IN (SELECT user_ship_id FROM op_ships WHERE op_id=?)
           AND (st.name LIKE ? OR us.nickname LIKE ?) ORDER BY st.name LIMIT 25""",
        (interaction.guild_id, interaction.user.id, op_id, f"%{current}%", f"%{current}%"))
    return [app_commands.Choice(name=f"{ship_label(r['nickname'], r['name'])} #{r['id']}"[:100], value=str(r["id"])) for r in rows]


async def committed_ship_autocomplete(interaction: discord.Interaction, current: str):
    op_id = _ns_op(interaction) or 0
    rows = await interaction.client.db.fetchall(
        """SELECT us.id, us.nickname, st.name FROM op_ships os
           JOIN user_ships us ON us.id=os.user_ship_id JOIN ship_types st ON st.id=us.ship_type_id
           WHERE os.op_id=? AND us.user_id=? LIMIT 25""", (op_id, interaction.user.id))
    return [app_commands.Choice(name=ship_label(r["nickname"], r["name"])[:100], value=str(r["id"])) for r in rows]


async def captain_seat_autocomplete(interaction: discord.Interaction, current: str):
    op_id = _ns_op(interaction)
    if not op_id:
        return []
    rows = await seat_rows(interaction.client.db, op_id)
    return [app_commands.Choice(name=f"{ship_label(r['nickname'], r['name'])} — captain open"[:100], value=r["id"])
            for r in rows if r["captain_id"] is None][:25]


async def crew_seat_autocomplete(interaction: discord.Interaction, current: str):
    op_id = _ns_op(interaction)
    if not op_id:
        return []
    rows = await seat_rows(interaction.client.db, op_id)
    return [app_commands.Choice(
        name=f"{ship_label(r['nickname'], r['name'])} — crew {r['crew_n']}/{r['slots']}"[:100], value=r["id"])
        for r in rows if r["crew_n"] < r["slots"]][:25]


# --------------------------------------------------------------------------- views
async def _op_for_message(interaction: discord.Interaction):
    op = await interaction.client.db.fetchone(
        "SELECT * FROM operations WHERE message_id=? AND guild_id=?", (interaction.message.id, interaction.guild_id))
    if not op:
        await interaction.response.send_message("I can't find that operation any more.", ephemeral=True)
    return op


class OpView(discord.ui.View):
    """Persistent buttons attached to every operation message."""

    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Register", emoji="✅", style=discord.ButtonStyle.success, custom_id="op:register")
    async def register(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await ensure_level(interaction, Level.MEMBER):
            return
        op = await _op_for_message(interaction)
        if not op:
            return
        msg = await act_register(interaction.client, interaction.guild_id, op["id"], interaction.user.id)
        await interaction.response.send_message(msg, ephemeral=True)
        await refresh_op_message(interaction.client, op["id"])

    @discord.ui.button(label="Commit ship", emoji="🚀", style=discord.ButtonStyle.primary, custom_id="op:commit")
    async def commit(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await ensure_level(interaction, Level.MEMBER):
            return
        op = await _op_for_message(interaction)
        if not op:
            return
        ships = await interaction.client.db.fetchall(
            """SELECT us.id, us.nickname, st.name FROM user_ships us JOIN ship_types st ON st.id=us.ship_type_id
               WHERE us.guild_id=? AND us.user_id=? AND us.id NOT IN (SELECT user_ship_id FROM op_ships WHERE op_id=?)
               ORDER BY st.name LIMIT 25""", (interaction.guild_id, interaction.user.id, op["id"]))
        if not ships:
            return await interaction.response.send_message(
                "You have no ships left to commit. Add some with `/ship add`.", ephemeral=True)
        await interaction.response.send_message(
            "Pick a ship, then choose whether you'll captain it:", ephemeral=True,
            view=CommitView(interaction.client, op["id"], ships))

    @discord.ui.button(label="Captain / Crew a ship", emoji="🪑", style=discord.ButtonStyle.primary, custom_id="op:seat")
    async def seat(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await ensure_level(interaction, Level.MEMBER):
            return
        op = await _op_for_message(interaction)
        if not op:
            return
        rows = await seat_rows(interaction.client.db, op["id"])
        options = []
        for r in rows:
            label = ship_label(r["nickname"], r["name"])
            if r["captain_id"] is None:
                options.append(discord.SelectOption(label=f"Captain: {label}"[:100], value=f"c:{r['id']}"))
            if r["crew_n"] < r["slots"]:
                options.append(discord.SelectOption(
                    label=f"Crew: {label} ({r['crew_n']}/{r['slots']})"[:100], value=f"m:{r['id']}"))
        if not options:
            return await interaction.response.send_message("No open seats right now.", ephemeral=True)
        await interaction.response.send_message(
            "Choose a seat:", ephemeral=True, view=SeatView(interaction.client, op["id"], options[:25]))

    @discord.ui.button(label="Leave seat", emoji="↩️", style=discord.ButtonStyle.secondary, custom_id="op:unseat")
    async def unseat(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await ensure_level(interaction, Level.MEMBER):
            return
        op = await _op_for_message(interaction)
        if not op:
            return
        msg = await act_unseat(interaction.client, interaction.guild_id, op["id"], interaction.user.id)
        await interaction.response.send_message(msg, ephemeral=True)
        await refresh_op_message(interaction.client, op["id"])

    @discord.ui.button(label="Leave operation", emoji="🚪", style=discord.ButtonStyle.danger, custom_id="op:leave")
    async def leave(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await ensure_level(interaction, Level.MEMBER):
            return
        op = await _op_for_message(interaction)
        if not op:
            return
        msg = await act_leave(interaction.client, interaction.guild_id, op["id"], interaction.user.id)
        await interaction.response.send_message(msg, ephemeral=True)
        await refresh_op_message(interaction.client, op["id"])


class CommitView(discord.ui.View):
    def __init__(self, bot, op_id, ships):
        super().__init__(timeout=120)
        self.bot, self.op_id, self.chosen = bot, op_id, None
        self.select = discord.ui.Select(
            placeholder="Choose a ship",
            options=[discord.SelectOption(label=ship_label(s["nickname"], s["name"])[:100], value=str(s["id"])) for s in ships])
        self.select.callback = self.on_select
        self.add_item(self.select)

    async def on_select(self, interaction: discord.Interaction):
        self.chosen = int(self.select.values[0])
        await interaction.response.defer()

    async def _go(self, interaction: discord.Interaction, captain: bool):
        if self.chosen is None:
            return await interaction.response.send_message("Choose a ship first.", ephemeral=True)
        msg = await act_commit(self.bot, interaction.guild_id, self.op_id, interaction.user.id, self.chosen, captain)
        await interaction.response.edit_message(content=msg, view=None)
        await refresh_op_message(self.bot, self.op_id)

    @discord.ui.button(label="Commit & captain it", style=discord.ButtonStyle.success)
    async def as_captain(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._go(interaction, True)

    @discord.ui.button(label="Commit, leave captain seat open", style=discord.ButtonStyle.secondary)
    async def open_seat(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._go(interaction, False)


class SeatView(discord.ui.View):
    def __init__(self, bot, op_id, options):
        super().__init__(timeout=120)
        self.bot, self.op_id = bot, op_id
        self.select = discord.ui.Select(placeholder="Captain or crew seat", options=options)
        self.select.callback = self.on_select
        self.add_item(self.select)

    async def on_select(self, interaction: discord.Interaction):
        kind, ship_id = self.select.values[0].split(":")
        fn = act_captain if kind == "c" else act_join_crew
        msg = await fn(self.bot, interaction.guild_id, self.op_id, interaction.user.id, int(ship_id))
        await interaction.response.edit_message(content=msg, view=None)
        await refresh_op_message(self.bot, self.op_id)


# --------------------------------------------------------------------------- cog
class Operations(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    async def cog_load(self):
        self.bot.add_view(OpView())  # keeps buttons working after restarts

    async def refresh_all_open(self, guild_id):
        rows = await self.bot.db.fetchall("SELECT id FROM operations WHERE guild_id=? AND status='open'", (guild_id,))
        for r in rows:
            await refresh_op_message(self.bot, r["id"])

    op = app_commands.Group(name="op", description="Operations", guild_only=True)

    async def _finish(self, interaction, op_id, msg):
        await interaction.response.send_message(msg, ephemeral=True)
        await refresh_op_message(self.bot, op_id)

    # ----- officer commands
    @op.command(name="create", description="Create an operation and post its sign-up message")
    @app_commands.describe(name="Operation name", starts_at="UTC date & time, e.g. 2026-12-12 20:00",
                           max_ships="Max ships (defaults to the org setting)", description="Briefing / details",
                           channel="Where to post it (defaults to this channel)")
    @require(Level.OFFICER)
    async def op_create(self, interaction: discord.Interaction, name: str, starts_at: str,
                        max_ships: Optional[app_commands.Range[int, 1, MAX_SHIPS_LIMIT]] = None,
                        description: Optional[str] = None, channel: Optional[discord.TextChannel] = None):
        try:
            ts = int(datetime.strptime(starts_at.strip(), "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc).timestamp())
        except ValueError:
            return await interaction.response.send_message(
                "Use the format `YYYY-MM-DD HH:MM` in **UTC**, e.g. `2026-12-12 20:00`.", ephemeral=True)
        if max_ships is None:
            row = await self.bot.db.fetchone("SELECT default_max_ships FROM guild_settings WHERE guild_id=?", (interaction.guild_id,))
            max_ships = min(row["default_max_ships"] if row else 10, MAX_SHIPS_LIMIT)
        channel = channel or interaction.channel
        await interaction.response.defer(ephemeral=True)
        cur = await self.bot.db.execute(
            """INSERT INTO operations(guild_id, name, description, starts_at, max_ships, channel_id, created_by)
               VALUES (?,?,?,?,?,?,?)""",
            (interaction.guild_id, name, description, ts, max_ships, channel.id, interaction.user.id))
        op_id = cur.lastrowid
        try:
            msg = await channel.send(embed=await build_op_embed(self.bot, op_id), view=OpView())
        except discord.Forbidden:
            await self.bot.db.execute("DELETE FROM operations WHERE id=?", (op_id,))
            return await interaction.followup.send(f"I can't post in {channel.mention}. Check my permissions there.", ephemeral=True)
        await self.bot.db.execute("UPDATE operations SET message_id=? WHERE id=?", (msg.id, op_id))
        await interaction.followup.send(f"Created operation **#{op_id}** in {channel.mention}.", ephemeral=True)

    @op.command(name="setmax", description="Change the max number of ships for an operation")
    @app_commands.autocomplete(op_id=op_autocomplete)
    @require(Level.OFFICER)
    async def op_setmax(self, interaction: discord.Interaction, op_id: int,
                        max_ships: app_commands.Range[int, 1, MAX_SHIPS_LIMIT]):
        cur = await self.bot.db.execute("UPDATE operations SET max_ships=? WHERE id=? AND guild_id=?",
                                        (max_ships, op_id, interaction.guild_id))
        await self._finish(interaction, op_id, f"Max ships set to **{max_ships}**." if cur.rowcount else "Operation not found.")

    @op.command(name="close", description="Close an operation (locks sign-ups)")
    @app_commands.autocomplete(op_id=op_autocomplete)
    @require(Level.OFFICER)
    async def op_close(self, interaction: discord.Interaction, op_id: int):
        cur = await self.bot.db.execute("UPDATE operations SET status='closed' WHERE id=? AND guild_id=?",
                                        (op_id, interaction.guild_id))
        await self._finish(interaction, op_id, "Operation closed." if cur.rowcount else "Operation not found.")

    @op.command(name="reopen", description="Reopen a closed operation")
    @require(Level.OFFICER)
    async def op_reopen(self, interaction: discord.Interaction, op_id: int):
        cur = await self.bot.db.execute("UPDATE operations SET status='open' WHERE id=? AND guild_id=?",
                                        (op_id, interaction.guild_id))
        await self._finish(interaction, op_id, "Operation reopened." if cur.rowcount else "Operation not found.")

    @op.command(name="delete", description="Delete an operation and its message")
    @app_commands.autocomplete(op_id=op_autocomplete)
    @require(Level.OFFICER)
    async def op_delete(self, interaction: discord.Interaction, op_id: int):
        row = await self.bot.db.fetchone("SELECT * FROM operations WHERE id=? AND guild_id=?", (op_id, interaction.guild_id))
        if not row:
            return await interaction.response.send_message("Operation not found.", ephemeral=True)
        await self.bot.db.execute("DELETE FROM operations WHERE id=?", (op_id,))
        await interaction.response.send_message("Operation deleted.", ephemeral=True)
        channel = self.bot.get_channel(row["channel_id"]) if row["channel_id"] else None
        if channel and row["message_id"]:
            try:
                await (await channel.fetch_message(row["message_id"])).delete()
            except discord.HTTPException:
                pass

    # ----- member commands
    @op.command(name="list", description="List open operations")
    @require(Level.MEMBER)
    async def op_list(self, interaction: discord.Interaction):
        rows = await self.bot.db.fetchall(
            """SELECT o.*, (SELECT COUNT(*) FROM op_ships WHERE op_id=o.id) AS ships
               FROM operations o WHERE guild_id=? AND status='open' ORDER BY starts_at""", (interaction.guild_id,))
        if not rows:
            return await interaction.response.send_message("No open operations.", ephemeral=True)
        lines = []
        for r in rows:
            link = f"https://discord.com/channels/{interaction.guild_id}/{r['channel_id']}/{r['message_id']}"
            when = f"<t:{r['starts_at']}:f>" if r["starts_at"] else "TBD"
            lines.append(f"`#{r['id']}` [{r['name']}]({link}) — {when} — ships {r['ships']}/{r['max_ships']}")
        await interaction.response.send_message("\n".join(lines)[:1900], ephemeral=True)

    @op.command(name="view", description="Show an operation's current roster")
    @app_commands.autocomplete(op_id=op_autocomplete)
    @require(Level.MEMBER)
    async def op_view(self, interaction: discord.Interaction, op_id: int):
        embed = await build_op_embed(self.bot, op_id)
        row = await self.bot.db.fetchone("SELECT guild_id FROM operations WHERE id=?", (op_id,))
        if not embed or row["guild_id"] != interaction.guild_id:
            return await interaction.response.send_message("Operation not found.", ephemeral=True)
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @op.command(name="register", description="Sign up for an operation")
    @app_commands.autocomplete(op_id=op_autocomplete)
    @require(Level.MEMBER)
    async def op_register(self, interaction: discord.Interaction, op_id: int):
        await self._finish(interaction, op_id, await act_register(self.bot, interaction.guild_id, op_id, interaction.user.id))

    @op.command(name="leave", description="Leave an operation entirely")
    @app_commands.autocomplete(op_id=op_autocomplete)
    @require(Level.MEMBER)
    async def op_leave(self, interaction: discord.Interaction, op_id: int):
        await self._finish(interaction, op_id, await act_leave(self.bot, interaction.guild_id, op_id, interaction.user.id))

    @op.command(name="commit", description="Commit one of your ships to an operation")
    @app_commands.describe(captain="Captain it yourself (default). Choose False to leave the captain seat open.")
    @app_commands.autocomplete(op_id=op_autocomplete, ship=commit_ship_autocomplete)
    @require(Level.MEMBER)
    async def op_commit(self, interaction: discord.Interaction, op_id: int, ship: str, captain: bool = True):
        try:
            ship_id = int(ship)
        except ValueError:
            return await interaction.response.send_message("Pick a ship from the list.", ephemeral=True)
        await self._finish(interaction, op_id, await act_commit(self.bot, interaction.guild_id, op_id, interaction.user.id, ship_id, captain))

    @op.command(name="uncommit", description="Withdraw one of your ships from an operation")
    @app_commands.autocomplete(op_id=op_autocomplete, ship=committed_ship_autocomplete)
    @require(Level.MEMBER)
    async def op_uncommit(self, interaction: discord.Interaction, op_id: int, ship: str):
        try:
            ship_id = int(ship)
        except ValueError:
            return await interaction.response.send_message("Pick a ship from the list.", ephemeral=True)
        await self._finish(interaction, op_id, await act_uncommit(self.bot, interaction.guild_id, op_id, interaction.user.id, ship_id))

    @op.command(name="captain", description="Take an open captain seat on a committed ship")
    @app_commands.describe(ship="Ship with an open captain seat")
    @app_commands.autocomplete(op_id=op_autocomplete, ship=captain_seat_autocomplete)
    @require(Level.MEMBER)
    async def op_captain(self, interaction: discord.Interaction, op_id: int, ship: int):
        await self._finish(interaction, op_id, await act_captain(self.bot, interaction.guild_id, op_id, interaction.user.id, ship))

    @op.command(name="join", description="Join the crew of a committed ship")
    @app_commands.describe(ship="Ship with an open crew seat")
    @app_commands.autocomplete(op_id=op_autocomplete, ship=crew_seat_autocomplete)
    @require(Level.MEMBER)
    async def op_join(self, interaction: discord.Interaction, op_id: int, ship: int):
        await self._finish(interaction, op_id, await act_join_crew(self.bot, interaction.guild_id, op_id, interaction.user.id, ship))

    @op.command(name="unseat", description="Give up your captain/crew seat but stay registered")
    @app_commands.autocomplete(op_id=op_autocomplete)
    @require(Level.MEMBER)
    async def op_unseat(self, interaction: discord.Interaction, op_id: int):
        await self._finish(interaction, op_id, await act_unseat(self.bot, interaction.guild_id, op_id, interaction.user.id))


async def setup(bot):
    await bot.add_cog(Operations(bot))

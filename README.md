# Star Citizen Org Bot

A Discord bot (Python, discord.py 2.x, SQLite) for managing an org's ships, operations,
buy list and fleet. Everything is slash commands + buttons; **no privileged intents needed**.

## 1. Create the bot in Discord
1. Go to https://discord.com/developers/applications -> **New Application**.
2. **Bot** tab -> **Reset Token** -> copy it (this is `DISCORD_TOKEN`).
3. **OAuth2 -> URL Generator**: scopes `bot` and `applications.commands`.
   Bot permissions: View Channels, Send Messages, Embed Links, Read Message History.
4. Open the generated URL and invite the bot to your server.
5. (Optional, recommended while testing) In Discord enable Developer Mode, right-click your
   server -> Copy Server ID (this is `GUILD_ID`; makes commands appear instantly).

## 2. Run it
Requires Python 3.10+.

```bash
cd org-fleet-bot
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env               # then edit .env: DISCORD_TOKEN (and GUILD_ID)
python bot.py
```
The database (`data/bot.db`) is created automatically and seeded from `data/ships.json`.

To keep it running 24/7, use a small VPS / Raspberry Pi with a systemd service (or Docker, or
a host like Railway/Fly). Back up `data/bot.db` — it holds everything.

## 3. First-time setup (in Discord)
1. The server owner / anyone with Discord's *Administrator* permission is automatically bot-admin.
2. Map your roles:
   - `/perms set role:@Member level:member`
   - `/perms set role:@Officer level:officer`
   - `/perms set role:@Leadership level:admin`
   Once any role is mapped to *member*, people without a mapped role can't use the bot.
3. `/settings default_max_ships value:10` (default max ships for new operations).
4. `/fleet post` in your fleet channel to publish the self-updating, browsable fleet message.
5. Replace the starter ship table with real data (see **Importing ship data** below), then review
   it with `/shiptype list`. Fix or add individual ships with `/shiptype upsert`
   (`crew_max` = total seats including the captain).

## Importing ship data
The `data/ships.json` that ships in the zip is only a small, approximate starter list. Generate the
real one from the Star Citizen Wiki API (the data source behind starcitizen.tools):

```bash
python tools/import_ships.py --dry-run   # preview: counts + what gets included/excluded
python tools/import_ships.py              # write data/ships.json (old file saved as ships.json.bak)
```
It needs internet access and nothing but Python (no pip packages). Run it on your own computer, then
upload the new `data/ships.json` to the host. It can take a minute or two.

- Default scope = **pledge vehicles** (anything with a pledge SKU, current or retired), which is what
  the wiki's "List of pledge vehicles" covers: ships, ground vehicles and gravlevs.
- `--ships-only` drops ground vehicles/gravlevs; `--all` also includes in-game-only vehicles.
- Duplicate records with the same name (e.g. `*_Display` variants) are collapsed to the real one.
- A report (`data/ships_import_report.txt`) lists what was excluded, which duplicates were resolved,
  and which entries have unknown speed, so you can compare against the wiki list.
- Stored per ship: manufacturer, career/role, size, crew min/max, cargo SCU, SCM speed (ore capacity and
  non-flight-ready status go into the notes).
- **Applying it to the bot:** if nobody has registered ships yet, delete `data/bot.db` and start the bot
  (it re-seeds from the new file). If you already have data, set `SHIPS_OVERWRITE=1` in `.env` for one
  start to refresh stats of existing ships, then clear it again. Ships already owned by members are never deleted.
- Please credit api.star-citizen.wiki if you publish anything built on this data.

## Commands
| Area | Command | Who |
|---|---|---|
| Permissions | `/perms set / remove / list`, `/settings default_max_ships` | admin |
| | `/perms whoami` | anyone |
| My ships | `/ship add / list / remove` | member |
| Ship DB | `/shiptype info / list` | member |
| | `/shiptype upsert` | officer |
| | `/shiptype remove` | admin |
| Operations | `/op create / setmax / close / reopen / delete` | officer |
| | `/op list / view / register / leave / commit / uncommit / captain / join / unseat` | member |
| Wishlist | `/wish set / clear / view / all` | member |
| Buy list | `/buylist join / leave / view / history` | member |
| | `/buylist post / advance / skip / remove` | officer |
| Fleet | `/fleet view` | member |
| | `/fleet post / refresh` | officer |

Operation messages also have buttons: Register, Commit ship, Captain/Crew a ship, Leave seat,
Leave operation.

## How things work
- **Seats:** a ship has 1 captain seat + (`crew_max` - 1) crew seats. Committing a ship lets the
  owner captain it or leave the captain seat open for another registrant. One seat per person per op.
- **Max ships:** set per operation (`/op create max_ships:` or `/op setmax`), defaulting to the org
  setting. Hard cap is 24 per operation (Discord embed limit).
- **Buy list:** members need a wish (one max) to join. First in line is the current recipient.
  `/buylist advance` records the buy, optionally adds the ship to their hangar and clears their wish,
  and sends them to the back of the line.
- **Fleet:** built live from every member's registered ships. Posted fleet messages refresh whenever
  ships change.
- Operation times are entered in UTC (`2026-12-12 20:00`) and shown in each viewer's local time.

## Project layout
```
bot.py            entry point, loads cogs, syncs commands
database.py       SQLite schema + helpers
data/ships.json   ship table (regenerate with tools/import_ships.py)
tools/import_ships.py  builds ships.json from the Star Citizen Wiki API
utils/perms.py    role -> permission level logic
cogs/admin.py     /perms, /settings
cogs/ships.py     /ship, /shiptype
cogs/operations.py /op + persistent buttons
cogs/buylist.py   /wish, /buylist
cogs/fleet.py     /fleet + browsable message
```

## Ideas for later
Auto-reminders before operations (discord.ext.tasks), pings for assigned crews,
ship loaners, UEX/fleetyards API import for ship stats, an `/op export` command.

# The Hub (web board)

A browser version of the Desk Hub display, called The Hub here, for a tablet (a Fire tablet in Fully Kiosk, for example) or any screen.

The Windows companion keeps collecting the data. It connects to this server the same way it connects to the ESP32 board, and the server shows everything on a web page. Taps on the page (media, shortcuts, Steam, alerts, speed test) go back to the companion.

## Install (Debian or Ubuntu)

    sudo sh install.sh

This installs a service that listens on port 80 and prints a token. It reads `/etc/deskhub-web.env` (`DESKHUB_TOKEN`, `DESKHUB_PORT`, `DESKHUB_CONTROLS=0` for view-only).

## Connect the companion

In the companion's `config.toml`, set the host and token to the server's:

    [hub]
    host = "SERVER-IP"
    token = "THE-TOKEN"

Restart the companion. The page shows "PC connected". (The companion talks to one hub at a time, so the ESP32 board and this server take turns.)

## Open the page

Go to `http://SERVER-IP/` and type the short page code (`DESKHUB_PIN` in `/etc/deskhub-web.env`, printed by the installer). The page remembers it on that device, so you only type it once. It only forgets a code the server says is wrong; a restart or an outage keeps it.

For weather, set `DESKHUB_LAT`, `DESKHUB_LON` and optionally `DESKHUB_UNIT=c` in the same file, then `sudo systemctl restart deskhub-web`.

## More options

All of these go in `/etc/deskhub-web.env`, then `sudo systemctl restart deskhub-web`.

- `DESKHUB_CHECKS="pve1=10.0.0.5:8006,NAS=10.0.0.9:5001"`: hosts to watch. They show as Lab status and keep working when the PC is off.
- `DESKHUB_LAT`, `DESKHUB_LON`, `DESKHUB_UNIT`: weather place (the forecast card and header).
- `DESKHUB_CONTROLS=0`: view-only page.

The page also has a timer, a GitHub chart (when the companion has a GitHub token), and dims itself from 10 pm to 6 am.

## Two Claude logins

To show two Claude accounts side by side, give each its own Claude Code config folder and list them in the companion's `config.toml`:

    [claude]
    live_limits = true

    [[claude.accounts]]
    name = "Personal"
    config_dir = "~/.claude"

    [[claude.accounts]]
    name = "Work"
    config_dir = "~/.claude-work"

Sign the second login in once: set `CLAUDE_CONFIG_DIR` to its folder, run `claude`, then `/login`. Keep the `[[claude.accounts]]` blocks last in the `[claude]` section. Limits for any login other than `~/.claude` need `live_limits = true`; token counts work either way. The ESP32 board shows the first login.

## Set up a PC with one line

On a Windows PC, run this in PowerShell (use your server's address and page code). It downloads the companion, installs what it needs, writes `config.toml` with the right token and starts it:

    irm "http://SERVER-IP/setup.ps1?code=PAGE-CODE" | iex

The script comes from the server, so the token never has to be copied by hand. Anyone with the page code can fetch it, so keep the server on a trusted network.

## Read-only data feeds (NAS, doors, calls, alerts, website traffic)

Put a JSON file at `/etc/deskhub-feeds.json` (or set `DESKHUB_FEEDS`) and restart the service. Each entry turns on one card:

    {
      "nas":    {"host": "10.0.0.9", "conf_dir": "/etc/deskhub-snmp"},
      "doors":  {"url": "http://door-server/hub-feed", "token": "..."},
      "calls":  {"url": "http://pbx/hub-feed", "token": "..."},
      "jarvis": {"url": "http://jarvis/hub-feed", "token": "..."},
      "traffic":  {"url": "http://stats-server/summary", "token": "...", "host": "stats.example.com", "link": "https://stats.example.com/"},
      "visitors": {"url": "http://stats-server/api/live?limit=60", "token": "...", "host": "stats.example.com"}
    }

- **NAS** (Synology): read with SNMP, which only reads. Install `snmp` on the server, enable SNMPv3 on the NAS, and put the user in `conf_dir/snmp.conf` (`defVersion 3`, `defSecurityLevel authPriv`, `defSecurityName`, `defAuthType SHA`, `defAuthPassphrase`, `defPrivType AES`, `defPrivPassphrase`).
- **doors, calls, jarvis** (examples in `feeds/`): the server fetches the URL every 10 seconds with `Authorization: Bearer <token>`. The reply is JSON: `{"events": [{"t": epoch, "door", "who", "result": "granted|denied"}]}`, `{"calls": [{"t", "dir": "in|out|missed", "from", "to", "name", "secs"}]}` or `{"alerts": [{"t", "level": "info|warn|crit", "title", "detail", "resolved"}]}`. Only these fields are kept, trimmed to length.
- **traffic, visitors** (website statistics): use a read-only key as `token`; it stays on the server. `host` is optional, for a server reached by its address that answers only to its name. `traffic` (every minute) shows `{"numbers": [{"label", "value"}], "sites": [{"name", "up"}]}`, with the sites that are down in red and `link` below. `visitors` (every 5 seconds) shows `{"online", "sites": [{"id", "name", "online", "today", "views_today"}], "visitors": [{"site", "page", "title", "city", "region", "country", "device": "phone|tablet|computer", "since"}], "more"}`. Titles and places come from strangers: they are shown as plain text and cut.

## Home Assistant (lights and switches)

Add an `ha` entry to `/etc/deskhub-feeds.json`. The Hub polls Home Assistant every 5 seconds, and tapping a button toggles that entity.

    "ha": {"url": "http://HOME-ASSISTANT:8123", "token": "<long-lived access token>",
           "toggle": ["light.porch", "switch.desk_lamp"],
           "watch": ["binary_sensor.shed_door"],
           "thermostats": {"climate.hallway": "Hallway"},
           "names": {"switch.desk_lamp": "Desk"}}

- `toggle`: entities with a button, shown in a full-width section at the top of the page, in as many rows as they need. Only `light`, `switch`, `fan`, `input_boolean` and `valve` can ever be toggled, whatever the list says (turning water on asks twice), so a lock, cover or alarm entity is refused. The server also refuses anything not on this list.
- `watch`: entities shown in the Home sensors card below as read-only status (open or closed for door sensors).
- `names` (optional): what to call a button or sensor here, when Home Assistant's own name does not say enough.
- `thermostats`: Home Assistant `climate` entities and the name to show for each. The Thermostats card has the current temperature, + and - for the target, heat, cool, auto and off (off asks twice), and the fan. The server refuses any other thermostat, a mode or fan setting the thermostat does not report, and a temperature outside its own limits. After a change The Hub asks Home Assistant for fresh readings for about a minute, because some makers' clouds report a change late.
- Create the token in Home Assistant under your profile, Security, Long-lived access tokens, and name it "The Hub" so you can revoke it. A Home Assistant token is not limited to the entities listed here; the limit is enforced by The Hub, so keep the token on the server only.

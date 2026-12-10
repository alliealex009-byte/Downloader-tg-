# URL DOWNLOADER BOT

MongoDB-backed Telegram video downloader bot (`aiogram 3` + `motor` + `yt-dlp` + `ffmpeg`) tuned for **4 vCPU / 8 GB RAM / 10 GB storage** servers.

- **Owner Support:** `@Advik_prakashh`
- **Default Force Join:** `https://t.me/thebotcore`

## Commands & Interactive Colored Sub-Menus
Automatically registered in Telegram's Bot Menu on startup:

**User Commands:**
- `/start` — Welcome screen & main menu
- `/download` — Platform picker sub-menu (or `/download <url>`)
- `/status` — Daily quota, referral bonus credits, stats & share sub-menu
- `/refer` — Referral sub-menu (+15 bonus videos per invite across all platforms)
- `/platforms` — Live platform status & duration rules sub-menu
- `/help` — Guide, commands & limits sub-menu
- `/support` — Owner support (`@Advik_prakashh`) & channel sub-menu

**Owner Commands (visible only to `OWNER_IDS`):**
- `/admin` or `/owner` — Full Owner Control Panel
- `/stats` — Live bot stats & CPU/RAM/Disk server health sub-menu
- `/broadcast` — Broadcast any text/media post to all users
- `/fsub` — Dynamic multi-channel Force-Join sub-menu
- `/settings` — Live max size (≤ 45 MB), auto-delete timer & daily quota sub-menu
- `/users` — Ban, unban, lookup & add bonus credits sub-menu
- `/cleandisk` — One-tap temp download cleaner

## Setup (Ubuntu / Debian)

```bash
sudo apt update && sudo apt install -y python3 python3-venv python3-pip ffmpeg
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
nano .env   # Add BOT_TOKEN, OWNER_IDS, and MONGO_URI
python3 bot.py
```

Make sure the bot is added as an **admin** in `@thebotcore` so Force Join verification works.

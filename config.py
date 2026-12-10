import os
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent
DOWNLOAD_DIR = BASE_DIR / "downloads"

BOT_NAME = "URL DOWNLOADER BOT"
OWNER_SUPPORT_USERNAME = os.getenv("OWNER_SUPPORT_USERNAME", "@Advik_prakashh").strip()
OWNER_SUPPORT_URL = f"https://t.me/{OWNER_SUPPORT_USERNAME.lstrip('@')}"

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
if not BOT_TOKEN:
    raise RuntimeError("BOT_TOKEN is missing in .env")

MONGO_URI = os.getenv("MONGO_URI", "").strip()
if not MONGO_URI:
    raise RuntimeError("MONGO_URI is missing in .env")

MONGO_DB_NAME = os.getenv("MONGO_DB_NAME", "url_downloader_bot").strip()

OWNER_IDS = {
    int(x.strip())
    for x in os.getenv("OWNER_IDS", "").split(",")
    if x.strip().isdigit()
}

# Default Force-Join channel seeded into MongoDB on first startup
INITIAL_FORCE_CHANNEL = os.getenv("FORCE_SUB_CHANNEL", "@thebotcore").strip()
INITIAL_FORCE_URL = os.getenv("FORCE_SUB_URL", "https://t.me/thebotcore").strip()

# Defaults (adjustable live from /admin; max file size strictly capped at 45 MB)
DEFAULT_MAX_FILESIZE_MB = min(int(os.getenv("MAX_FILESIZE_MB", "45")), 45)
DEFAULT_AUTO_DELETE_SECONDS = int(os.getenv("AUTO_DELETE_SECONDS", "300"))
DEFAULT_FREE_DAILY_LIMIT = int(os.getenv("FREE_DAILY_LIMIT", "5"))
REFERRAL_BONUS_DOWNLOADS = int(os.getenv("REFERRAL_BONUS_DOWNLOADS", "15"))
USER_COOLDOWN_SECONDS = int(os.getenv("USER_COOLDOWN_SECONDS", "5"))

# Platform duration rules
YOUTUBE_SHORTS_MAX_SECONDS = 180   # YouTube Shorts only (<= 3 min)
FACEBOOK_MAX_SECONDS = 300         # Facebook videos within 5 minutes

# Tuned for 4 vCPU / 8 GB RAM / 10 GB storage
MAX_CONCURRENT_DOWNLOADS = int(os.getenv("MAX_CONCURRENT_DOWNLOADS", "4"))

# Optional comma-separated SOCKS5/HTTP proxies (e.g. wireproxy/WARP) for rotation
PROXY_LIST = [
    p.strip()
    for p in os.getenv("PROXY_LIST", "").split(",")
    if p.strip()
]

# Optional API key for standalone api.py FastAPI server
API_SECRET_KEY = os.getenv("API_SECRET_KEY", "").strip()

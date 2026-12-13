import os
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent
DOWNLOAD_DIR = BASE_DIR / "downloads"
ASSETS_DIR = BASE_DIR / "assets"
DELETED_IMAGE_PATH = ASSETS_DIR / "video_deleted.png"

BOT_NAME = "URL DOWNLOADER BOT"
OWNER_SUPPORT_USERNAME = os.getenv("OWNER_SUPPORT_USERNAME", "@Advik_prakashh").strip()
OWNER_SUPPORT_URL = f"https://t.me/{OWNER_SUPPORT_USERNAME.lstrip('@')}"

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
if not BOT_TOKEN:
    raise RuntimeError("BOT_TOKEN is missing in .env")

# Local SQLite WAL database path
DB_PATH = Path(os.getenv("SQLITE_DB_PATH", str(BASE_DIR / "bot_data.db")))

# Optional Netscape cookies file used ONLY for YouTube Shorts (managed live via /ytcookies or /admin)
YOUTUBE_COOKIES_PATH = Path(os.getenv("YOUTUBE_COOKIES_FILE", str(BASE_DIR / "cookies_youtube.txt")))

OWNER_IDS = {
    int(x.strip())
    for x in os.getenv("OWNER_IDS", "").split(",")
    if x.strip().isdigit()
}

# Default Force-Join channel seeded on first startup
INITIAL_FORCE_CHANNEL = os.getenv("FORCE_SUB_CHANNEL", "@thebotcore").strip()
INITIAL_FORCE_URL = os.getenv("FORCE_SUB_URL", "https://t.me/thebotcore").strip()

# Resolution & Size Limits
DEFAULT_MAX_FILESIZE_MB = min(int(os.getenv("MAX_FILESIZE_MB", "45")), 45)
YOUTUBE_MAX_HEIGHT = int(os.getenv("YOUTUBE_MAX_HEIGHT", "480"))       # YouTube capped at 480p or below
OTHER_PLATFORMS_MAX_HEIGHT = int(os.getenv("OTHER_MAX_HEIGHT", "720")) # Other platforms capped at 720p or below

# 72-hour instant video cache (stored via Telegram file_id -> 0 bytes local disk!)
VIDEO_CACHE_TTL_SECONDS = int(os.getenv("VIDEO_CACHE_TTL_HOURS", "72")) * 3600

# Quotas, timers & cooldowns
DEFAULT_AUTO_DELETE_SECONDS = int(os.getenv("AUTO_DELETE_SECONDS", "300"))
DEFAULT_FREE_DAILY_LIMIT = int(os.getenv("FREE_DAILY_LIMIT", "5"))
REFERRAL_BONUS_DOWNLOADS = int(os.getenv("REFERRAL_BONUS_DOWNLOADS", "15"))
USER_COOLDOWN_SECONDS = int(os.getenv("USER_COOLDOWN_SECONDS", "5"))

# Platform duration rules
YOUTUBE_SHORTS_MAX_SECONDS = 180   # YouTube Shorts only (<= 3 min)
FACEBOOK_MAX_SECONDS = 300         # Facebook videos within 5 minutes

# Tuned for 4 vCPU / 8 GB RAM / 10 GB storage
MAX_CONCURRENT_DOWNLOADS = int(os.getenv("MAX_CONCURRENT_DOWNLOADS", "4"))

# Proxy auto-check & auto-remove settings
PROXY_MAX_FAILS = int(os.getenv("PROXY_MAX_FAILS", "3"))
PROXY_CHECK_INTERVAL_SECONDS = int(os.getenv("PROXY_CHECK_INTERVAL_SECONDS", "600"))
PROXY_CHECK_URL = os.getenv("PROXY_CHECK_URL", "https://www.instagram.com/robots.txt").strip()
INITIAL_PROXIES = [p.strip() for p in os.getenv("PROXY_LIST", "").split(",") if p.strip()]

API_SECRET_KEY = os.getenv("API_SECRET_KEY", "").strip()

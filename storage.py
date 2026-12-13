import logging
import time
from datetime import datetime, timezone
from typing import Optional

import aiosqlite

from config import (
    DB_PATH,
    DEFAULT_AUTO_DELETE_SECONDS,
    DEFAULT_FREE_DAILY_LIMIT,
    DEFAULT_MAX_FILESIZE_MB,
    INITIAL_FORCE_CHANNEL,
    INITIAL_FORCE_URL,
    INITIAL_PROXIES,
    PROXY_MAX_FAILS,
    REFERRAL_BONUS_DOWNLOADS,
    VIDEO_CACHE_TTL_SECONDS,
)

logger = logging.getLogger("url_downloader_bot.storage")

DEFAULT_SETTINGS = {
    "force_sub_enabled": "1",
    "maintenance_mode": "0",
    "proxies_enabled": "1",
    "max_filesize_mb": str(DEFAULT_MAX_FILESIZE_MB),
    "auto_delete_seconds": str(DEFAULT_AUTO_DELETE_SECONDS),
    "daily_limit": str(DEFAULT_FREE_DAILY_LIMIT),
    "deleted_image_file_id": "",
    "plat_instagram": "1",
    "plat_youtube": "1",
    "plat_facebook": "1",
    "plat_pinterest": "1",
    "plat_snapchat": "1",
}


def _today_str() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def get_backend_name() -> str:
    return "SQLite WAL"


async def init_db() -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("PRAGMA journal_mode=WAL;")
        await db.execute("PRAGMA synchronous=NORMAL;")

        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                username TEXT DEFAULT '',
                full_name TEXT DEFAULT '',
                first_seen REAL NOT NULL,
                last_active REAL NOT NULL,
                downloads INTEGER NOT NULL DEFAULT 0,
                bonus_credits INTEGER NOT NULL DEFAULT 0,
                referrals_count INTEGER NOT NULL DEFAULT 0,
                referred_by INTEGER,
                is_banned INTEGER NOT NULL DEFAULT 0,
                daily_day TEXT NOT NULL,
                daily_count INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        await db.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        await db.execute(
            "CREATE TABLE IF NOT EXISTS force_channels (chat_id TEXT PRIMARY KEY, title TEXT NOT NULL, invite_url TEXT NOT NULL)"
        )
        await db.execute(
            "CREATE TABLE IF NOT EXISTS platform_stats (platform TEXT PRIMARY KEY, downloads INTEGER NOT NULL DEFAULT 0)"
        )
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS scheduled_deletions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id INTEGER NOT NULL,
                message_id INTEGER NOT NULL,
                platform TEXT NOT NULL DEFAULT '',
                delete_at REAL NOT NULL
            )
            """
        )
        # Safe migration for existing DBs that lacked the platform column
        cur_cols = await db.execute("PRAGMA table_info(scheduled_deletions)")
        col_names = {row[1] for row in await cur_cols.fetchall()}
        if "platform" not in col_names:
            await db.execute("ALTER TABLE scheduled_deletions ADD COLUMN platform TEXT NOT NULL DEFAULT ''")

        await db.execute("CREATE INDEX IF NOT EXISTS idx_del_at ON scheduled_deletions (delete_at)")

        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS proxies (
                proxy_url TEXT PRIMARY KEY,
                fail_count INTEGER NOT NULL DEFAULT 0,
                last_checked REAL NOT NULL DEFAULT 0,
                last_latency_ms INTEGER NOT NULL DEFAULT 0,
                added_at REAL NOT NULL
            )
            """
        )

        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS video_cache (
                cache_key TEXT PRIMARY KEY,
                platform TEXT NOT NULL,
                file_id TEXT NOT NULL,
                filesize INTEGER NOT NULL DEFAULT 0,
                duration INTEGER,
                width INTEGER,
                height INTEGER,
                created_at REAL NOT NULL,
                expires_at REAL NOT NULL
            )
            """
        )
        await db.execute("CREATE INDEX IF NOT EXISTS idx_cache_exp ON video_cache (expires_at)")

        for k, v in DEFAULT_SETTINGS.items():
            await db.execute("INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)", (k, v))
        for plat in ("instagram", "youtube", "facebook", "pinterest", "snapchat"):
            await db.execute("INSERT OR IGNORE INTO platform_stats (platform, downloads) VALUES (?, 0)", (plat,))

        cur = await db.execute("SELECT COUNT(*) FROM force_channels")
        (cnt,) = await cur.fetchone()
        if INITIAL_FORCE_CHANNEL and cnt == 0:
            url = INITIAL_FORCE_URL or (
                f"https://t.me/{INITIAL_FORCE_CHANNEL.lstrip('@')}"
                if INITIAL_FORCE_CHANNEL.startswith("@")
                else ""
            )
            if url:
                await db.execute(
                    "INSERT OR IGNORE INTO force_channels (chat_id, title, invite_url) VALUES (?, ?, ?)",
                    (INITIAL_FORCE_CHANNEL, INITIAL_FORCE_CHANNEL, url),
                )

        now = time.time()
        for px in INITIAL_PROXIES:
            await db.execute(
                "INSERT OR IGNORE INTO proxies (proxy_url, fail_count, last_checked, last_latency_ms, added_at) "
                "VALUES (?, 0, 0, 0, ?)",
                (px, now),
            )
        await db.commit()
    logger.info("Initialized SQLite WAL database at %s", DB_PATH)


async def close_db() -> None:
    return None


# ---------------- Settings ----------------

async def get_all_settings() -> dict[str, str]:
    data = dict(DEFAULT_SETTINGS)
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("SELECT key, value FROM settings")
        for k, v in await cur.fetchall():
            data[k] = str(v)
    return data


async def get_setting(key: str) -> str:
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("SELECT value FROM settings WHERE key = ?", (key,))
        row = await cur.fetchone()
        return str(row[0]) if row else DEFAULT_SETTINGS.get(key, "")


async def set_setting(key: str, value: str) -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, str(value)),
        )
        await db.commit()


async def toggle_setting(key: str) -> bool:
    curr = await get_setting(key)
    new_val = "0" if curr == "1" else "1"
    await set_setting(key, new_val)
    return new_val == "1"


# ---------------- 72-Hour Video Cache ----------------

async def get_cached_video(cache_key: str) -> Optional[dict]:
    now = time.time()
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "SELECT platform, file_id, filesize, duration, width, height, expires_at "
            "FROM video_cache WHERE cache_key = ?",
            (cache_key,),
        )
        row = await cur.fetchone()
        if not row:
            return None
        if float(row[6]) <= now:
            await db.execute("DELETE FROM video_cache WHERE cache_key = ?", (cache_key,))
            await db.commit()
            return None
        return {
            "platform": row[0],
            "file_id": row[1],
            "filesize": int(row[2]),
            "duration": row[3],
            "width": row[4],
            "height": row[5],
            "expires_at": float(row[6]),
        }


async def save_cached_video(
    cache_key: str,
    platform: str,
    file_id: str,
    filesize: int,
    duration: Optional[int],
    width: Optional[int],
    height: Optional[int],
    ttl_seconds: int = VIDEO_CACHE_TTL_SECONDS,
) -> None:
    now = time.time()
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            """
            INSERT INTO video_cache (cache_key, platform, file_id, filesize, duration, width, height, created_at, expires_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(cache_key) DO UPDATE SET
                file_id = excluded.file_id,
                filesize = excluded.filesize,
                duration = excluded.duration,
                width = excluded.width,
                height = excluded.height,
                created_at = excluded.created_at,
                expires_at = excluded.expires_at
            """,
            (cache_key, platform, file_id, filesize, duration, width, height, now, now + ttl_seconds),
        )
        await db.commit()


async def purge_expired_cache() -> int:
    now = time.time()
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("DELETE FROM video_cache WHERE expires_at <= ?", (now,))
        await db.commit()
        return cur.rowcount


# ---------------- Force Join Channels ----------------

async def list_force_channels() -> list[tuple[str, str, str]]:
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("SELECT chat_id, title, invite_url FROM force_channels ORDER BY rowid ASC")
        return await cur.fetchall()


async def add_force_channel(chat_id: str, title: str, invite_url: str) -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT INTO force_channels (chat_id, title, invite_url) VALUES (?, ?, ?) "
            "ON CONFLICT(chat_id) DO UPDATE SET title = excluded.title, invite_url = excluded.invite_url",
            (chat_id, title, invite_url),
        )
        await db.commit()


async def remove_force_channel(chat_id: str) -> bool:
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("DELETE FROM force_channels WHERE chat_id = ?", (chat_id,))
        await db.commit()
        return cur.rowcount > 0


# ---------------- Proxy Pool (Auto-Remove After 3 Fails) ----------------

async def list_proxies() -> list[dict]:
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "SELECT proxy_url, fail_count, last_checked, last_latency_ms FROM proxies ORDER BY added_at ASC"
        )
        return [
            {
                "proxy_url": r[0],
                "fail_count": int(r[1]),
                "last_checked": float(r[2]),
                "last_latency_ms": int(r[3]),
            }
            for r in await cur.fetchall()
        ]


async def add_proxies(proxy_urls: list[str]) -> int:
    now = time.time()
    added = 0
    async with aiosqlite.connect(DB_PATH) as db:
        for px in proxy_urls:
            cur = await db.execute(
                "INSERT OR IGNORE INTO proxies (proxy_url, fail_count, last_checked, last_latency_ms, added_at) "
                "VALUES (?, 0, 0, 0, ?)",
                (px, now),
            )
            added += cur.rowcount
        await db.commit()
    return added


async def remove_proxy(proxy_url: str) -> bool:
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("DELETE FROM proxies WHERE proxy_url = ?", (proxy_url,))
        await db.commit()
        return cur.rowcount > 0


async def clear_all_proxies() -> int:
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("DELETE FROM proxies")
        await db.commit()
        return cur.rowcount


async def mark_proxy_ok(proxy_url: str, latency_ms: int = 0) -> None:
    now = time.time()
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "UPDATE proxies SET fail_count = 0, last_checked = ?, last_latency_ms = ? WHERE proxy_url = ?",
            (now, latency_ms, proxy_url),
        )
        await db.commit()


async def record_proxy_fail(proxy_url: str) -> tuple[int, bool]:
    now = time.time()
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("SELECT fail_count FROM proxies WHERE proxy_url = ?", (proxy_url,))
        row = await cur.fetchone()
        if not row:
            return 0, False
        fails = int(row[0]) + 1
        if fails >= PROXY_MAX_FAILS:
            await db.execute("DELETE FROM proxies WHERE proxy_url = ?", (proxy_url,))
            await db.commit()
            return fails, True
        await db.execute(
            "UPDATE proxies SET fail_count = ?, last_checked = ? WHERE proxy_url = ?",
            (fails, now, proxy_url),
        )
        await db.commit()
        return fails, False


# ---------------- Users, Quotas & Referrals ----------------

async def register_or_update_user(
    user_id: int,
    username: str = "",
    full_name: str = "",
    referred_by: Optional[int] = None,
) -> Optional[int]:
    now = time.time()
    today = _today_str()
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("SELECT user_id FROM users WHERE user_id = ?", (user_id,))
        if await cur.fetchone():
            await db.execute(
                "UPDATE users SET username = ?, full_name = ?, last_active = ? WHERE user_id = ?",
                (username or "", full_name or "", now, user_id),
            )
            await db.commit()
            return None

        valid_referrer = None
        if referred_by and referred_by != user_id:
            c2 = await db.execute("SELECT user_id FROM users WHERE user_id = ?", (referred_by,))
            if await c2.fetchone():
                valid_referrer = referred_by

        await db.execute(
            """
            INSERT INTO users (
                user_id, username, full_name, first_seen, last_active,
                downloads, bonus_credits, referrals_count, referred_by,
                is_banned, daily_day, daily_count
            ) VALUES (?, ?, ?, ?, ?, 0, 0, 0, ?, 0, ?, 0)
            """,
            (user_id, username or "", full_name or "", now, now, valid_referrer, today),
        )
        if valid_referrer:
            await db.execute(
                "UPDATE users SET bonus_credits = bonus_credits + ?, referrals_count = referrals_count + 1 "
                "WHERE user_id = ?",
                (REFERRAL_BONUS_DOWNLOADS, valid_referrer),
            )
        await db.commit()
        return valid_referrer


async def is_user_banned(user_id: int) -> bool:
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("SELECT is_banned FROM users WHERE user_id = ?", (user_id,))
        row = await cur.fetchone()
        return bool(row and row[0] == 1)


async def set_user_ban(user_id: int, banned: bool) -> None:
    now = time.time()
    today = _today_str()
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            """
            INSERT INTO users (user_id, first_seen, last_active, is_banned, daily_day)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET is_banned = excluded.is_banned
            """,
            (user_id, now, now, 1 if banned else 0, today),
        )
        await db.commit()


async def add_bonus_credits(user_id: int, amount: int) -> bool:
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "UPDATE users SET bonus_credits = bonus_credits + ? WHERE user_id = ?", (amount, user_id)
        )
        await db.commit()
        return cur.rowcount > 0


async def get_user_status(user_id: int) -> Optional[dict]:
    today = _today_str()
    daily_limit = int(await get_setting("daily_limit"))
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "SELECT user_id, username, full_name, first_seen, last_active, downloads, "
            "bonus_credits, referrals_count, is_banned, daily_day, daily_count "
            "FROM users WHERE user_id = ?",
            (user_id,),
        )
        row = await cur.fetchone()
        if not row:
            return None
        daily_used = int(row[10]) if row[9] == today else 0
        free_rem = max(0, daily_limit - daily_used) if daily_limit > 0 else -1
        bonus = int(row[6])
        return {
            "user_id": row[0],
            "username": row[1],
            "full_name": row[2],
            "first_seen": float(row[3]),
            "last_active": float(row[4]),
            "downloads": int(row[5]),
            "daily_used": daily_used,
            "daily_limit": daily_limit,
            "free_remaining": free_rem,
            "bonus_credits": bonus,
            "total_available": -1 if daily_limit == 0 else (free_rem + bonus),
            "referrals_count": int(row[7]),
            "is_banned": bool(row[8]),
        }


async def check_user_can_download(user_id: int) -> tuple[bool, str]:
    status = await get_user_status(user_id)
    if not status:
        return True, "free"
    if status["daily_limit"] == 0:
        return True, "free"
    if status["free_remaining"] > 0:
        return True, "free"
    if status["bonus_credits"] > 0:
        return True, "bonus"
    return False, "limit_reached"


async def consume_download_quota(user_id: int, platform: str, use_bonus: bool) -> None:
    now = time.time()
    today = _today_str()
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("SELECT daily_day, bonus_credits FROM users WHERE user_id = ?", (user_id,))
        row = await cur.fetchone()
        if row:
            if use_bonus and int(row[1]) > 0:
                await db.execute(
                    "UPDATE users SET downloads = downloads + 1, bonus_credits = bonus_credits - 1, last_active = ? "
                    "WHERE user_id = ?",
                    (now, user_id),
                )
            elif row[0] == today:
                await db.execute(
                    "UPDATE users SET downloads = downloads + 1, daily_count = daily_count + 1, last_active = ? "
                    "WHERE user_id = ?",
                    (now, user_id),
                )
            else:
                await db.execute(
                    "UPDATE users SET downloads = downloads + 1, daily_day = ?, daily_count = 1, last_active = ? "
                    "WHERE user_id = ?",
                    (today, now, user_id),
                )
        await db.execute(
            "INSERT INTO platform_stats (platform, downloads) VALUES (?, 1) "
            "ON CONFLICT(platform) DO UPDATE SET downloads = downloads + 1",
            (platform,),
        )
        await db.commit()


async def get_all_user_ids(exclude_banned: bool = True) -> list[int]:
    async with aiosqlite.connect(DB_PATH) as db:
        q = "SELECT user_id FROM users WHERE is_banned = 0" if exclude_banned else "SELECT user_id FROM users"
        cur = await db.execute(q)
        return [r[0] for r in await cur.fetchall()]


async def get_dashboard_stats() -> dict:
    now = time.time()
    day_ago = now - 86400
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "SELECT COUNT(*), COALESCE(SUM(downloads),0), COALESCE(SUM(referrals_count),0), "
            "SUM(CASE WHEN is_banned=1 THEN 1 ELSE 0 END), "
            "SUM(CASE WHEN last_active>=? THEN 1 ELSE 0 END) FROM users",
            (day_ago,),
        )
        total_users, total_dl, total_ref, banned_users, active_24h = await cur.fetchone()
        (pending_deletes,) = await (await db.execute("SELECT COUNT(*) FROM scheduled_deletions")).fetchone()
        (active_proxies,) = await (await db.execute("SELECT COUNT(*) FROM proxies")).fetchone()
        (cached_videos,) = await (
            await db.execute("SELECT COUNT(*) FROM video_cache WHERE expires_at > ?", (now,))
        ).fetchone()
        platforms = {
            p: int(d) for p, d in await (await db.execute("SELECT platform, downloads FROM platform_stats")).fetchall()
        }

    return {
        "total_users": total_users or 0,
        "active_24h": active_24h or 0,
        "banned_users": banned_users or 0,
        "total_downloads": total_dl or 0,
        "total_referrals": total_ref or 0,
        "pending_deletes": pending_deletes or 0,
        "active_proxies": active_proxies or 0,
        "cached_videos": cached_videos or 0,
        "platforms": platforms,
        "db_backend": get_backend_name(),
    }


# ---------------- Scheduled Auto-Delete ----------------

async def schedule_deletion(chat_id: int, message_id: int, platform: str, delay_seconds: int) -> None:
    delete_at = time.time() + delay_seconds
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT INTO scheduled_deletions (chat_id, message_id, platform, delete_at) VALUES (?, ?, ?, ?)",
            (chat_id, message_id, platform, delete_at),
        )
        await db.commit()


async def pop_due_deletions(limit: int = 50) -> list[tuple[int, int, str]]:
    now = time.time()
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "SELECT id, chat_id, message_id, platform FROM scheduled_deletions "
            "WHERE delete_at <= ? ORDER BY delete_at ASC LIMIT ?",
            (now, limit),
        )
        rows = await cur.fetchall()
        if rows:
            await db.executemany("DELETE FROM scheduled_deletions WHERE id = ?", [(r[0],) for r in rows])
            await db.commit()
        return [(int(r[1]), int(r[2]), str(r[3] or "")) for r in rows]

import time
from datetime import datetime, timezone
from typing import Optional
from motor.motor_asyncio import AsyncIOMotorClient

from config import (
    DEFAULT_AUTO_DELETE_SECONDS,
    DEFAULT_FREE_DAILY_LIMIT,
    DEFAULT_MAX_FILESIZE_MB,
    INITIAL_FORCE_CHANNEL,
    INITIAL_FORCE_URL,
    MONGO_DB_NAME,
    MONGO_URI,
    REFERRAL_BONUS_DOWNLOADS,
)

DEFAULT_SETTINGS = {
    "force_sub_enabled": "1",
    "maintenance_mode": "0",
    "max_filesize_mb": str(DEFAULT_MAX_FILESIZE_MB),
    "auto_delete_seconds": str(DEFAULT_AUTO_DELETE_SECONDS),
    "daily_limit": str(DEFAULT_FREE_DAILY_LIMIT),
    "plat_instagram": "1",
    "plat_youtube": "1",
    "plat_facebook": "1",
    "plat_pinterest": "1",
    "plat_snapchat": "1",
}

_client: Optional[AsyncIOMotorClient] = None
_db = None


def _today_str() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def get_db():
    if _db is None:
        raise RuntimeError("MongoDB not initialized. Call init_db() first.")
    return _db


async def init_db() -> None:
    global _client, _db
    _client = AsyncIOMotorClient(MONGO_URI)
    _db = _client[MONGO_DB_NAME]

    await _client.admin.command("ping")

    await _db.scheduled_deletions.create_index("delete_at")
    await _db.users.create_index("last_active")

    for k, v in DEFAULT_SETTINGS.items():
        await _db.settings.update_one(
            {"_id": k},
            {"$setOnInsert": {"value": v}},
            upsert=True,
        )

    for plat in ("instagram", "youtube", "facebook", "pinterest", "snapchat"):
        await _db.platform_stats.update_one(
            {"_id": plat},
            {"$setOnInsert": {"downloads": 0}},
            upsert=True,
        )

    if INITIAL_FORCE_CHANNEL and await _db.force_channels.count_documents({}) == 0:
        url = INITIAL_FORCE_URL or (
            f"https://t.me/{INITIAL_FORCE_CHANNEL.lstrip('@')}"
            if INITIAL_FORCE_CHANNEL.startswith("@")
            else ""
        )
        if url:
            await _db.force_channels.update_one(
                {"_id": INITIAL_FORCE_CHANNEL},
                {"$setOnInsert": {"title": INITIAL_FORCE_CHANNEL, "invite_url": url}},
                upsert=True,
            )


async def close_db() -> None:
    if _client is not None:
        _client.close()


# ---------------- Settings ----------------

async def get_all_settings() -> dict[str, str]:
    db = get_db()
    data = dict(DEFAULT_SETTINGS)
    async for doc in db.settings.find({}):
        data[doc["_id"]] = str(doc.get("value", ""))
    return data


async def get_setting(key: str) -> str:
    db = get_db()
    doc = await db.settings.find_one({"_id": key})
    if doc and "value" in doc:
        return str(doc["value"])
    return DEFAULT_SETTINGS.get(key, "")


async def set_setting(key: str, value: str) -> None:
    db = get_db()
    await db.settings.update_one(
        {"_id": key},
        {"$set": {"value": str(value)}},
        upsert=True,
    )


async def toggle_setting(key: str) -> bool:
    curr = await get_setting(key)
    new_val = "0" if curr == "1" else "1"
    await set_setting(key, new_val)
    return new_val == "1"


# ---------------- Force Join Channels ----------------

async def list_force_channels() -> list[tuple[str, str, str]]:
    db = get_db()
    result = []
    async for doc in db.force_channels.find({}):
        result.append((str(doc["_id"]), str(doc.get("title", doc["_id"])), str(doc.get("invite_url", ""))))
    return result


async def add_force_channel(chat_id: str, title: str, invite_url: str) -> None:
    db = get_db()
    await db.force_channels.update_one(
        {"_id": chat_id},
        {"$set": {"title": title, "invite_url": invite_url}},
        upsert=True,
    )


async def remove_force_channel(chat_id: str) -> bool:
    db = get_db()
    res = await db.force_channels.delete_one({"_id": chat_id})
    return res.deleted_count > 0


# ---------------- Users, Quotas & Referrals ----------------

async def register_or_update_user(
    user_id: int,
    username: str = "",
    full_name: str = "",
    referred_by: Optional[int] = None,
) -> Optional[int]:
    db = get_db()
    now = time.time()
    today = _today_str()

    existing = await db.users.find_one({"_id": user_id}, {"_id": 1})
    if existing:
        await db.users.update_one(
            {"_id": user_id},
            {
                "$set": {
                    "username": username or "",
                    "full_name": full_name or "",
                    "last_active": now,
                }
            },
        )
        return None

    valid_referrer = None
    if referred_by and referred_by != user_id:
        ref_doc = await db.users.find_one({"_id": referred_by}, {"_id": 1})
        if ref_doc:
            valid_referrer = referred_by

    await db.users.insert_one(
        {
            "_id": user_id,
            "username": username or "",
            "full_name": full_name or "",
            "first_seen": now,
            "last_active": now,
            "downloads": 0,
            "bonus_credits": 0,
            "referrals_count": 0,
            "referred_by": valid_referrer,
            "is_banned": False,
            "daily_day": today,
            "daily_count": 0,
        }
    )

    if valid_referrer:
        await db.users.update_one(
            {"_id": valid_referrer},
            {
                "$inc": {
                    "bonus_credits": REFERRAL_BONUS_DOWNLOADS,
                    "referrals_count": 1,
                }
            },
        )
        return valid_referrer

    return None


async def is_user_banned(user_id: int) -> bool:
    db = get_db()
    doc = await db.users.find_one({"_id": user_id}, {"is_banned": 1})
    return bool(doc and doc.get("is_banned", False))


async def set_user_ban(user_id: int, banned: bool) -> None:
    db = get_db()
    now = time.time()
    await db.users.update_one(
        {"_id": user_id},
        {
            "$set": {"is_banned": banned},
            "$setOnInsert": {
                "username": "",
                "full_name": "",
                "first_seen": now,
                "last_active": now,
                "downloads": 0,
                "bonus_credits": 0,
                "referrals_count": 0,
                "referred_by": None,
                "daily_day": _today_str(),
                "daily_count": 0,
            },
        },
        upsert=True,
    )


async def add_bonus_credits(user_id: int, amount: int) -> bool:
    db = get_db()
    res = await db.users.update_one(
        {"_id": user_id},
        {"$inc": {"bonus_credits": amount}},
    )
    return res.matched_count > 0


async def get_user_status(user_id: int) -> Optional[dict]:
    db = get_db()
    doc = await db.users.find_one({"_id": user_id})
    if not doc:
        return None
    today = _today_str()
    daily_used = doc.get("daily_count", 0) if doc.get("daily_day") == today else 0
    daily_limit = int(await get_setting("daily_limit"))
    free_remaining = max(0, daily_limit - daily_used) if daily_limit > 0 else -1
    bonus = int(doc.get("bonus_credits", 0))
    return {
        "user_id": doc["_id"],
        "username": doc.get("username", ""),
        "full_name": doc.get("full_name", ""),
        "first_seen": doc.get("first_seen", 0.0),
        "last_active": doc.get("last_active", 0.0),
        "downloads": int(doc.get("downloads", 0)),
        "daily_used": daily_used,
        "daily_limit": daily_limit,
        "free_remaining": free_remaining,
        "bonus_credits": bonus,
        "total_available": -1 if daily_limit == 0 else (free_remaining + bonus),
        "referrals_count": int(doc.get("referrals_count", 0)),
        "is_banned": bool(doc.get("is_banned", False)),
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
    db = get_db()
    now = time.time()
    today = _today_str()

    doc = await db.users.find_one({"_id": user_id}, {"daily_day": 1, "daily_count": 1, "bonus_credits": 1})
    if doc:
        if use_bonus and int(doc.get("bonus_credits", 0)) > 0:
            await db.users.update_one(
                {"_id": user_id},
                {
                    "$inc": {"downloads": 1, "bonus_credits": -1},
                    "$set": {"last_active": now},
                },
            )
        else:
            if doc.get("daily_day") == today:
                await db.users.update_one(
                    {"_id": user_id},
                    {
                        "$inc": {"downloads": 1, "daily_count": 1},
                        "$set": {"last_active": now},
                    },
                )
            else:
                await db.users.update_one(
                    {"_id": user_id},
                    {
                        "$inc": {"downloads": 1},
                        "$set": {"daily_day": today, "daily_count": 1, "last_active": now},
                    },
                )

    await db.platform_stats.update_one(
        {"_id": platform},
        {"$inc": {"downloads": 1}},
        upsert=True,
    )


async def get_all_user_ids(exclude_banned: bool = True) -> list[int]:
    db = get_db()
    query = {"is_banned": {"$ne": True}} if exclude_banned else {}
    return [doc["_id"] async for doc in db.users.find(query, {"_id": 1})]


async def get_dashboard_stats() -> dict:
    db = get_db()
    day_ago = time.time() - 86400

    total_users = await db.users.count_documents({})
    active_24h = await db.users.count_documents({"last_active": {"$gte": day_ago}})
    banned_users = await db.users.count_documents({"is_banned": True})
    pending_deletes = await db.scheduled_deletions.count_documents({})

    agg = db.users.aggregate(
        [
            {
                "$group": {
                    "_id": None,
                    "total_downloads": {"$sum": "$downloads"},
                    "total_referrals": {"$sum": "$referrals_count"},
                }
            }
        ]
    )
    totals = await agg.to_list(length=1)
    total_downloads = int(totals[0]["total_downloads"]) if totals else 0
    total_referrals = int(totals[0]["total_referrals"]) if totals else 0

    platforms = {}
    async for doc in db.platform_stats.find({}):
        platforms[doc["_id"]] = int(doc.get("downloads", 0))

    return {
        "total_users": total_users,
        "active_24h": active_24h,
        "banned_users": banned_users,
        "total_downloads": total_downloads,
        "total_referrals": total_referrals,
        "pending_deletes": pending_deletes,
        "platforms": platforms,
    }


# ---------------- Scheduled Auto-Delete ----------------

async def schedule_deletion(chat_id: int, message_id: int, delay_seconds: int) -> None:
    db = get_db()
    await db.scheduled_deletions.insert_one(
        {
            "chat_id": chat_id,
            "message_id": message_id,
            "delete_at": time.time() + delay_seconds,
        }
    )


async def pop_due_deletions(limit: int = 50) -> list[tuple[int, int]]:
    db = get_db()
    now = time.time()
    cursor = db.scheduled_deletions.find({"delete_at": {"$lte": now}}).sort("delete_at", 1).limit(limit)
    docs = await cursor.to_list(length=limit)
    if not docs:
        return []
    ids = [d["_id"] for d in docs]
    await db.scheduled_deletions.delete_many({"_id": {"$in": ids}})
    return [(int(d["chat_id"]), int(d["message_id"])) for d in docs]

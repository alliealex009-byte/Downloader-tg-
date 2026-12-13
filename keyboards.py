from typing import Optional
from urllib.parse import quote
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from config import (
    BOT_NAME,
    INITIAL_FORCE_URL,
    OWNER_SUPPORT_URL,
    OWNER_SUPPORT_USERNAME,
    REFERRAL_BONUS_DOWNLOADS,
    YOUTUBE_COOKIES_PATH,
)
from proxy_checker import mask_proxy

_SUPPORTS_STYLE = "style" in getattr(InlineKeyboardButton, "model_fields", {})


def styled_btn(
    text: str,
    *,
    callback_data: Optional[str] = None,
    url: Optional[str] = None,
    style: Optional[str] = None,
) -> InlineKeyboardButton:
    kwargs = {"text": text}
    if callback_data is not None:
        kwargs["callback_data"] = callback_data
    if url is not None:
        kwargs["url"] = url
    if style and _SUPPORTS_STYLE:
        kwargs["style"] = style
    return InlineKeyboardButton(**kwargs)


# ---------------- User Command & Sub-Menu Keyboards ----------------

def start_keyboard(is_owner: bool = False) -> InlineKeyboardMarkup:
    rows = [
        [styled_btn("🎬 Download Video", callback_data="menu:download", style="success")],
        [
            styled_btn("📊 My Status", callback_data="menu:status", style="primary"),
            styled_btn(f"🎁 Refer & Earn (+{REFERRAL_BONUS_DOWNLOADS})", callback_data="menu:refer", style="success"),
        ],
        [
            styled_btn("🧩 Platforms", callback_data="menu:platforms", style="primary"),
            styled_btn("ℹ️ Help & Rules", callback_data="menu:help", style="primary"),
        ],
        [
            styled_btn("💬 Support", callback_data="menu:support", style="primary"),
            styled_btn("📢 Official Channel", url=INITIAL_FORCE_URL, style="primary"),
        ],
    ]
    if is_owner:
        rows.append([styled_btn("👑 Owner Panel", callback_data="adm:home", style="danger")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def deleted_notice_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                styled_btn("🎬 Download Again", callback_data="menu:download", style="success"),
                styled_btn("📊 My Status", callback_data="menu:status", style="primary"),
            ]
        ]
    )


def platform_keyboard(settings: dict[str, str]) -> InlineKeyboardMarkup:
    buttons = []
    if settings.get("plat_instagram", "1") == "1":
        buttons.append(styled_btn("📸 Instagram", callback_data="pick:instagram", style="primary"))
    if settings.get("plat_youtube", "1") == "1":
        buttons.append(styled_btn("▶️ YT Shorts (480p)", callback_data="pick:youtube", style="danger"))
    if settings.get("plat_facebook", "1") == "1":
        buttons.append(styled_btn("📘 Facebook (≤5m)", callback_data="pick:facebook", style="primary"))
    if settings.get("plat_pinterest", "1") == "1":
        buttons.append(styled_btn("📌 Pinterest", callback_data="pick:pinterest", style="danger"))
    if settings.get("plat_snapchat", "1") == "1":
        buttons.append(styled_btn("👻 Snapchat", callback_data="pick:snapchat", style="success"))

    rows = [buttons[i : i + 2] for i in range(0, len(buttons), 2)]
    if not rows:
        rows = [[styled_btn("⚠️ All platforms paused", callback_data="noop", style="danger")]]

    rows.append(
        [
            styled_btn("📊 My Status", callback_data="menu:status", style="primary"),
            styled_btn("⬅️ Main Menu", callback_data="menu:home", style="primary"),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def selected_platform_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                styled_btn("🔄 Switch Platform", callback_data="menu:download", style="primary"),
                styled_btn("❌ Cancel", callback_data="pick:cancel", style="danger"),
            ]
        ]
    )


def status_keyboard(referral_link: str) -> InlineKeyboardMarkup:
    share_text = quote(
        f"🔥 Download Instagram, YouTube Shorts, Facebook, Pinterest & Snapchat videos fast with {BOT_NAME}! "
        f"Join with my link:"
    )
    share_url = f"https://t.me/share/url?url={quote(referral_link)}&text={share_text}"
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [styled_btn(f"📤 Share Referral Link (+{REFERRAL_BONUS_DOWNLOADS} Videos)", url=share_url, style="success")],
            [
                styled_btn("🎬 Download Video", callback_data="menu:download", style="success"),
                styled_btn("🔄 Refresh Status", callback_data="menu:status", style="primary"),
            ],
            [
                styled_btn("🎁 Referral Menu", callback_data="menu:refer", style="primary"),
                styled_btn("⬅️ Main Menu", callback_data="menu:home", style="primary"),
            ],
        ]
    )


def refer_keyboard(referral_link: str) -> InlineKeyboardMarkup:
    share_text = quote(
        f"⚡ Free & fast video downloads (Instagram, YT Shorts, Facebook, Pinterest, Snapchat) with {BOT_NAME}!"
    )
    share_url = f"https://t.me/share/url?url={quote(referral_link)}&text={share_text}"
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [styled_btn(f"📤 Invite Friends (+{REFERRAL_BONUS_DOWNLOADS} Each)", url=share_url, style="success")],
            [
                styled_btn("📊 My Status", callback_data="menu:status", style="primary"),
                styled_btn("🎬 Download Video", callback_data="menu:download", style="success"),
            ],
            [styled_btn("⬅️ Main Menu", callback_data="menu:home", style="primary")],
        ]
    )


def platforms_info_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [styled_btn("🎬 Start Downloading", callback_data="menu:download", style="success")],
            [
                styled_btn("ℹ️ Help & Rules", callback_data="menu:help", style="primary"),
                styled_btn("⬅️ Main Menu", callback_data="menu:home", style="primary"),
            ],
        ]
    )


def help_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                styled_btn("🎬 Download Video", callback_data="menu:download", style="success"),
                styled_btn("🧩 Platforms", callback_data="menu:platforms", style="primary"),
            ],
            [
                styled_btn("📊 My Status", callback_data="menu:status", style="primary"),
                styled_btn("🎁 Refer & Earn", callback_data="menu:refer", style="success"),
            ],
            [
                styled_btn("💬 Support", callback_data="menu:support", style="primary"),
                styled_btn("⬅️ Main Menu", callback_data="menu:home", style="primary"),
            ],
        ]
    )


def support_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [styled_btn(f"💬 Message {OWNER_SUPPORT_USERNAME}", url=OWNER_SUPPORT_URL, style="success")],
            [styled_btn("📢 Join Official Channel", url=INITIAL_FORCE_URL, style="primary")],
            [
                styled_btn("ℹ️ Help & Rules", callback_data="menu:help", style="primary"),
                styled_btn("⬅️ Main Menu", callback_data="menu:home", style="primary"),
            ],
        ]
    )


def limit_reached_keyboard(referral_link: str) -> InlineKeyboardMarkup:
    share_text = quote(f"🔥 Fast free video downloader bot ({BOT_NAME})! Try it:")
    share_url = f"https://t.me/share/url?url={quote(referral_link)}&text={share_text}"
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [styled_btn(f"🎁 Invite Friends (+{REFERRAL_BONUS_DOWNLOADS} Videos Each)", url=share_url, style="success")],
            [
                styled_btn("📊 My Status", callback_data="menu:status", style="primary"),
                styled_btn("💬 Support", url=OWNER_SUPPORT_URL, style="primary"),
            ],
        ]
    )


def force_sub_keyboard(unjoined: list[tuple[str, str, str]]) -> InlineKeyboardMarkup:
    rows = []
    for idx, (_chat_id, title, invite_url) in enumerate(unjoined, start=1):
        label = title if title and not title.startswith("-100") else f"Channel {idx}"
        rows.append([styled_btn(f"📢 Join {label}", url=invite_url, style="primary")])
    rows.append([styled_btn("✅ I Joined — Verify", callback_data="check_sub", style="success")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


# ---------------- Owner Panel & Sub-Menu Keyboards ----------------

def admin_home_keyboard(settings: dict[str, str]) -> InlineKeyboardMarkup:
    maint = settings.get("maintenance_mode", "0") == "1"
    fsub = settings.get("force_sub_enabled", "1") == "1"
    px_on = settings.get("proxies_enabled", "1") == "1"
    has_ytc = YOUTUBE_COOKIES_PATH.is_file() and YOUTUBE_COOKIES_PATH.stat().st_size > 0
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                styled_btn("📊 Dashboard & Server", callback_data="adm:stats", style="primary"),
                styled_btn("📢 Broadcast", callback_data="adm:broadcast", style="primary"),
            ],
            [
                styled_btn(
                    f"🔒 Force Join: {'ON' if fsub else 'OFF'}",
                    callback_data="adm:fsub",
                    style="success" if fsub else "danger",
                ),
                styled_btn(
                    f"🌐 Proxies: {'ON' if px_on else 'OFF'}",
                    callback_data="adm:proxies",
                    style="success" if px_on else "danger",
                ),
            ],
            [
                styled_btn(
                    f"🍪 YT Cookies: {'SET' if has_ytc else 'NONE'}",
                    callback_data="adm:ytcookies",
                    style="success" if has_ytc else "danger",
                ),
                styled_btn("🖼 Delete Banner", callback_data="adm:delimg", style="primary"),
            ],
            [
                styled_btn("🧩 Platforms", callback_data="adm:platforms", style="primary"),
                styled_btn("⚙️ Limits & Timer", callback_data="adm:settings", style="primary"),
            ],
            [
                styled_btn("👤 Users / Credits", callback_data="adm:users", style="danger"),
                styled_btn("🧹 Clean Disk", callback_data="adm:clean_disk", style="success"),
            ],
            [
                styled_btn(
                    f"🛠 Maintenance: {'ON' if maint else 'OFF'}",
                    callback_data="adm:toggle_maint",
                    style="danger" if maint else "success",
                ),
                styled_btn("🏠 User Menu", callback_data="menu:home", style="primary"),
            ],
        ]
    )


def admin_yt_cookies_keyboard(has_cookies: bool) -> InlineKeyboardMarkup:
    rows = [[styled_btn("➕ Add / Update YT Cookies", callback_data="adm:ytc_add", style="success")]]
    if has_cookies:
        rows.append([styled_btn("🗑 Remove YT Cookies", callback_data="adm:ytc_del", style="danger")])
    rows.append([styled_btn("⬅️ Back to Owner Panel", callback_data="adm:home", style="primary")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def admin_delimg_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [styled_btn("📤 Upload Custom Delete Image", callback_data="adm:delimg_set", style="success")],
            [styled_btn("♻️ Reset to Default Banner", callback_data="adm:delimg_reset", style="danger")],
            [styled_btn("⬅️ Back to Owner Panel", callback_data="adm:home", style="primary")],
        ]
    )


def admin_proxies_keyboard(proxies: list[dict], enabled: bool) -> InlineKeyboardMarkup:
    rows = [
        [
            styled_btn(
                f"🌐 Use Proxies: {'ON' if enabled else 'OFF'}",
                callback_data="adm:px_toggle",
                style="success" if enabled else "danger",
            ),
            styled_btn("🔍 Check All Now", callback_data="adm:px_check", style="primary"),
        ],
        [
            styled_btn("➕ Add Proxies (DM)", callback_data="adm:px_add", style="success"),
            styled_btn("🗑 Clear All", callback_data="adm:px_clear", style="danger"),
        ],
    ]
    for idx, p in enumerate(proxies[:8]):
        label = mask_proxy(p["proxy_url"])[:26]
        rows.append(
            [styled_btn(f"🗑 {label} ({p['fail_count']}/3)", callback_data=f"adm:px_del:{idx}", style="danger")]
        )
    rows.append([styled_btn("⬅️ Back to Owner Panel", callback_data="adm:home", style="primary")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def admin_stats_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                styled_btn("🔄 Refresh Stats", callback_data="adm:stats", style="success"),
                styled_btn("🧹 Clean Disk", callback_data="adm:clean_disk", style="primary"),
            ],
            [styled_btn("⬅️ Back to Owner Panel", callback_data="adm:home", style="primary")],
        ]
    )


def admin_back_keyboard(target: str = "adm:home") -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[styled_btn("⬅️ Back to Owner Panel", callback_data=target, style="primary")]]
    )


def admin_fsub_keyboard(channels: list[tuple[str, str, str]], enabled: bool) -> InlineKeyboardMarkup:
    rows = [
        [
            styled_btn(
                f"🔒 Force Join: {'ON' if enabled else 'OFF'}",
                callback_data="adm:fsub_toggle",
                style="success" if enabled else "danger",
            )
        ],
        [styled_btn("➕ Add Force-Join Channel", callback_data="adm:fsub_add", style="success")],
    ]
    for chat_id, title, _url in channels:
        short_label = title[:24] if title else chat_id
        rows.append(
            [styled_btn(f"🗑 Remove {short_label}", callback_data=f"adm:fsub_del:{chat_id}", style="danger")]
        )
    rows.append([styled_btn("⬅️ Back to Owner Panel", callback_data="adm:home", style="primary")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def admin_platforms_keyboard(settings: dict[str, str]) -> InlineKeyboardMarkup:
    items = [
        ("instagram", "📸 Instagram (≤720p)"),
        ("youtube", "▶️ YT Shorts (≤480p)"),
        ("facebook", "📘 Facebook (≤720p, ≤5m)"),
        ("pinterest", "📌 Pinterest (≤720p)"),
        ("snapchat", "👻 Snapchat (≤720p)"),
    ]
    rows = []
    for key, label in items:
        on = settings.get(f"plat_{key}", "1") == "1"
        rows.append(
            [
                styled_btn(
                    f"{label}: {'ON' if on else 'OFF'}",
                    callback_data=f"adm:plat:{key}",
                    style="success" if on else "danger",
                )
            ]
        )
    rows.append([styled_btn("⬅️ Back to Owner Panel", callback_data="adm:home", style="primary")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def admin_settings_keyboard(settings: dict[str, str]) -> InlineKeyboardMarkup:
    max_mb = settings.get("max_filesize_mb", "45")
    del_min = int(settings.get("auto_delete_seconds", "300")) // 60
    daily = int(settings.get("daily_limit", "5"))
    daily_text = "Unlimited" if daily == 0 else f"{daily}/day"

    return InlineKeyboardMarkup(
        inline_keyboard=[
            [styled_btn(f"📦 Max Size: {max_mb} MB (Cycle)", callback_data="adm:cycle_size", style="primary")],
            [styled_btn(f"⏱ Auto-Delete: {del_min} min (Cycle)", callback_data="adm:cycle_del", style="primary")],
            [styled_btn(f"🚦 Free Daily Limit: {daily_text} (Cycle)", callback_data="adm:cycle_daily", style="success")],
            [styled_btn("⬅️ Back to Owner Panel", callback_data="adm:home", style="primary")],
        ]
    )


def admin_users_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                styled_btn("🚫 Ban User", callback_data="adm:user_ban", style="danger"),
                styled_btn("✅ Unban User", callback_data="adm:user_unban", style="success"),
            ],
            [
                styled_btn("🎁 Add Bonus Credits", callback_data="adm:user_bonus", style="success"),
                styled_btn("🔍 Lookup User", callback_data="adm:user_info", style="primary"),
            ],
            [styled_btn("⬅️ Back to Owner Panel", callback_data="adm:home", style="primary")],
        ]
    )


def admin_cancel_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[styled_btn("❌ Cancel", callback_data="adm:cancel", style="danger")]]
    )

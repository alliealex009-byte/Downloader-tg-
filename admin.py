import asyncio
import html
import shutil
from datetime import datetime, timezone

import psutil
from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message

from config import (
    BOT_NAME,
    DELETED_IMAGE_PATH,
    DOWNLOAD_DIR,
    MAX_CONCURRENT_DOWNLOADS,
    OWNER_IDS,
    PROXY_MAX_FAILS,
    YOUTUBE_COOKIES_PATH,
)
from downloader import sweep_orphaned_files
from keyboards import (
    admin_back_keyboard,
    admin_cancel_keyboard,
    admin_delimg_keyboard,
    admin_fsub_keyboard,
    admin_home_keyboard,
    admin_platforms_keyboard,
    admin_proxies_keyboard,
    admin_settings_keyboard,
    admin_stats_keyboard,
    admin_users_keyboard,
    admin_yt_cookies_keyboard,
)
from proxy_checker import check_all_proxies, mask_proxy, normalize_proxy
from storage import (
    add_bonus_credits,
    add_force_channel,
    add_proxies,
    clear_all_proxies,
    get_all_settings,
    get_all_user_ids,
    get_dashboard_stats,
    get_setting,
    get_user_status,
    list_force_channels,
    list_proxies,
    purge_expired_cache,
    remove_force_channel,
    remove_proxy,
    set_setting,
    set_user_ban,
    toggle_setting,
)

admin_router = Router()


class AdminStates(StatesGroup):
    waiting_broadcast = State()
    waiting_fsub_add = State()
    waiting_proxies_add = State()
    waiting_yt_cookies = State()
    waiting_delimg_photo = State()
    waiting_ban_id = State()
    waiting_unban_id = State()
    waiting_user_info_id = State()
    waiting_user_bonus = State()


def is_owner(user_id: int) -> bool:
    return user_id in OWNER_IDS


def _server_health_text() -> str:
    cpu = psutil.cpu_percent(interval=0.2)
    mem = psutil.virtual_memory()
    disk = shutil.disk_usage(DOWNLOAD_DIR if DOWNLOAD_DIR.exists() else ".")
    return (
        f"• CPU: <b>{cpu:.1f}%</b>\n"
        f"• RAM: <b>{mem.used / (1024**3):.2f} / {mem.total / (1024**3):.2f} GB</b> ({mem.percent:.0f}%)\n"
        f"• Disk Free: <b>{disk.free / (1024**3):.2f} / {disk.total / (1024**3):.2f} GB</b>"
    )


async def _send_or_edit(target: Message | CallbackQuery, text: str, reply_markup, disable_preview: bool = False) -> None:
    if isinstance(target, CallbackQuery) and target.message:
        try:
            await target.message.edit_text(
                text, reply_markup=reply_markup, disable_web_page_preview=disable_preview
            )
        except TelegramBadRequest:
            pass
    elif isinstance(target, Message):
        await target.reply(text, reply_markup=reply_markup, disable_web_page_preview=disable_preview)


async def _render_home(target: Message | CallbackQuery) -> None:
    settings = await get_all_settings()
    text = (
        f"👑 <b>{BOT_NAME} — Owner Control Panel</b>\n\n"
        "Use the colored buttons below or quick slash commands:\n"
        "<code>/stats</code> • <code>/proxies</code> • <code>/ytcookies</code> • <code>/broadcast</code> • "
        "<code>/fsub</code> • <code>/settings</code> • <code>/users</code> • <code>/cleandisk</code>"
    )
    await _send_or_edit(target, text, admin_home_keyboard(settings))


async def _render_stats(target: Message | CallbackQuery) -> None:
    stats = await get_dashboard_stats()
    plats = stats["platforms"]
    health = _server_health_text()
    text = (
        f"📊 <b>{BOT_NAME} Dashboard</b>\n"
        f"• Database: <b>{stats['db_backend']}</b>\n"
        f"• Total Users: <b>{stats['total_users']}</b> (Active 24h: <b>{stats['active_24h']}</b>)\n"
        f"• Banned Users: <b>{stats['banned_users']}</b>\n"
        f"• Total Downloads: <b>{stats['total_downloads']}</b>\n"
        f"• Total Referrals: <b>{stats['total_referrals']}</b>\n"
        f"• 72h Cached Videos: <b>{stats['cached_videos']}</b>\n"
        f"• Active Proxies: <b>{stats['active_proxies']}</b>\n"
        f"• Pending Auto-Deletes: <b>{stats['pending_deletes']}</b>\n"
        f"• Concurrency Cap: <b>{MAX_CONCURRENT_DOWNLOADS}</b>\n\n"
        "🎬 <b>By Platform</b>\n"
        f"• 📸 Instagram (≤720p): <b>{plats.get('instagram', 0)}</b>\n"
        f"• ▶️ YT Shorts (≤480p): <b>{plats.get('youtube', 0)}</b>\n"
        f"• 📘 Facebook (≤720p): <b>{plats.get('facebook', 0)}</b>\n"
        f"• 📌 Pinterest (≤720p): <b>{plats.get('pinterest', 0)}</b>\n"
        f"• 👻 Snapchat (≤720p): <b>{plats.get('snapchat', 0)}</b>\n\n"
        "🖥 <b>Server Health</b>\n"
        f"{health}"
    )
    await _send_or_edit(target, text, admin_stats_keyboard())


async def _render_proxies(target: Message | CallbackQuery) -> None:
    proxies = await list_proxies()
    enabled = (await get_setting("proxies_enabled")) == "1"
    lines = [
        "🌐 <b>Proxy Pool Manager</b>",
        f"Status: <b>{'ENABLED' if enabled else 'DISABLED'}</b> | Saved: <b>{len(proxies)}</b>",
        f"Auto-check runs periodically and removes any proxy after <b>{PROXY_MAX_FAILS} consecutive fails</b>.\n",
    ]
    if proxies:
        for idx, p in enumerate(proxies[:15], start=1):
            badge = "🟢" if p["fail_count"] == 0 else "🟡"
            lat = f"{p['last_latency_ms']}ms" if p["last_latency_ms"] else "untested"
            lines.append(
                f"{idx}. {badge} <code>{html.escape(mask_proxy(p['proxy_url']))}</code> "
                f"— fails: <b>{p['fail_count']}/{PROXY_MAX_FAILS}</b> ({lat})"
            )
        if len(proxies) > 15:
            lines.append(f"<i>...and {len(proxies) - 15} more</i>")
    else:
        lines.append("<i>No proxies added yet. Tap ➕ Add Proxies (DM) to paste your proxy list.</i>")
    await _send_or_edit(target, "\n".join(lines), admin_proxies_keyboard(proxies, enabled))


async def _render_yt_cookies(target: Message | CallbackQuery) -> None:
    has_file = YOUTUBE_COOKIES_PATH.is_file() and YOUTUBE_COOKIES_PATH.stat().st_size > 0
    if has_file:
        stat = YOUTUBE_COOKIES_PATH.stat()
        size_kb = stat.st_size / 1024
        updated = datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        lines = [
            ln for ln in YOUTUBE_COOKIES_PATH.read_text(encoding="utf-8", errors="ignore").splitlines()
            if ln.strip() and not ln.lstrip().startswith("#")
        ]
        text = (
            "🍪 <b>YouTube Cookies Manager</b>\n\n"
            "• Status: <b>🟢 ACTIVE (YouTube only)</b>\n"
            f"• Entries: <b>{len(lines)}</b> cookies ({size_kb:.1f} KB)\n"
            f"• Updated: <b>{updated}</b>\n\n"
            "<i>Other platforms (Instagram, Facebook, Pinterest, Snapchat) do not use these cookies.</i>"
        )
    else:
        text = (
            "🍪 <b>YouTube Cookies Manager</b>\n\n"
            "• Status: <b>🔴 NOT SET</b>\n\n"
            "Tap <b>➕ Add / Update YT Cookies</b> to upload a Netscape <code>cookies.txt</code> file "
            "or paste cookie text directly in DM. Used for <b>YouTube Shorts only</b>."
        )
    await _send_or_edit(target, text, admin_yt_cookies_keyboard(has_file))


async def _render_delimg(target: Message | CallbackQuery) -> None:
    custom_id = await get_setting("deleted_image_file_id")
    mode = "Custom uploaded photo" if custom_id else ("Built-in dark banner" if DELETED_IMAGE_PATH.is_file() else "None")
    text = (
        "🖼 <b>Auto-Delete Notification Image</b>\n\n"
        f"• Current Banner: <b>{mode}</b>\n\n"
        "Sent automatically with the deletion notice whenever a video is deleted after 5 minutes."
    )
    await _send_or_edit(target, text, admin_delimg_keyboard())


async def _render_fsub(target: Message | CallbackQuery) -> None:
    channels = await list_force_channels()
    enabled = (await get_setting("force_sub_enabled")) == "1"
    lines = [
        "🔒 <b>Force-Join Manager</b>",
        f"Status: <b>{'ENABLED' if enabled else 'DISABLED'}</b>",
        f"Configured channels: <b>{len(channels)}</b>\n",
    ]
    for cid, title, url in channels:
        lines.append(f"• <b>{html.escape(title)}</b> (<code>{html.escape(cid)}</code>)\n  {url}")
    if not channels:
        lines.append("<i>No channels added yet. Make sure the bot is admin in any channel you add.</i>")
    await _send_or_edit(target, "\n".join(lines), admin_fsub_keyboard(channels, enabled), disable_preview=True)


async def _render_settings(target: Message | CallbackQuery) -> None:
    settings = await get_all_settings()
    text = (
        "⚙️ <b>Limits & Auto-Delete Settings</b>\n"
        "• YouTube Shorts cap: <b>≤ 480p</b> | Other platforms: <b>≤ 720p</b>\n"
        "• Max file size: <b>≤ 45 MB</b> | Video cache: <b>72 hours</b>"
    )
    await _send_or_edit(target, text, admin_settings_keyboard(settings))


async def _render_users(target: Message | CallbackQuery) -> None:
    await _send_or_edit(
        target,
        "👤 <b>User & Credits Management</b>\nChoose an action from the sub-menu:",
        admin_users_keyboard(),
    )


# ---------------- Owner Slash Commands ----------------

@admin_router.message(Command("admin", "owner"))
async def cmd_admin(message: Message, state: FSMContext) -> None:
    if not message.from_user or not is_owner(message.from_user.id):
        return
    await state.clear()
    await _render_home(message)


@admin_router.message(Command("stats"))
async def cmd_stats(message: Message, state: FSMContext) -> None:
    if not message.from_user or not is_owner(message.from_user.id):
        return
    await state.clear()
    await _render_stats(message)


@admin_router.message(Command("proxies"))
async def cmd_proxies(message: Message, state: FSMContext) -> None:
    if not message.from_user or not is_owner(message.from_user.id):
        return
    await state.clear()
    await _render_proxies(message)


@admin_router.message(Command("ytcookies"))
async def cmd_ytcookies(message: Message, state: FSMContext) -> None:
    if not message.from_user or not is_owner(message.from_user.id):
        return
    await state.clear()
    await _render_yt_cookies(message)


@admin_router.message(Command("fsub"))
async def cmd_fsub(message: Message, state: FSMContext) -> None:
    if not message.from_user or not is_owner(message.from_user.id):
        return
    await state.clear()
    await _render_fsub(message)


@admin_router.message(Command("settings"))
async def cmd_settings(message: Message, state: FSMContext) -> None:
    if not message.from_user or not is_owner(message.from_user.id):
        return
    await state.clear()
    await _render_settings(message)


@admin_router.message(Command("users"))
async def cmd_users(message: Message, state: FSMContext) -> None:
    if not message.from_user or not is_owner(message.from_user.id):
        return
    await state.clear()
    await _render_users(message)


@admin_router.message(Command("broadcast"))
async def cmd_broadcast(message: Message, state: FSMContext) -> None:
    if not message.from_user or not is_owner(message.from_user.id):
        return
    await state.set_state(AdminStates.waiting_broadcast)
    await message.reply(
        "📢 <b>Broadcast Message</b>\n\n"
        "Send any text, photo, video, or forwarded post now.\n"
        "It will be copied to all non-banned users.",
        reply_markup=admin_cancel_keyboard(),
    )


@admin_router.message(Command("cleandisk"))
async def cmd_cleandisk(message: Message) -> None:
    if not message.from_user or not is_owner(message.from_user.id):
        return
    removed = sweep_orphaned_files(max_age_seconds=0)
    expired = await purge_expired_cache()
    await message.reply(
        f"🧹 Cleaned <b>{removed}</b> temp file(s) and purged <b>{expired}</b> expired cache entries.",
        reply_markup=admin_back_keyboard(),
    )


# ---------------- Owner Callbacks ----------------

@admin_router.callback_query(F.data == "adm:home")
async def cb_adm_home(callback: CallbackQuery, state: FSMContext) -> None:
    if not callback.from_user or not is_owner(callback.from_user.id):
        await callback.answer("Owner only.", show_alert=True)
        return
    await state.clear()
    await callback.answer()
    await _render_home(callback)


@admin_router.callback_query(F.data == "adm:cancel")
async def cb_adm_cancel(callback: CallbackQuery, state: FSMContext) -> None:
    if not callback.from_user or not is_owner(callback.from_user.id):
        return
    await state.clear()
    await callback.answer("Cancelled.")
    await _render_home(callback)


@admin_router.callback_query(F.data == "adm:stats")
async def cb_adm_stats(callback: CallbackQuery) -> None:
    if not callback.from_user or not is_owner(callback.from_user.id):
        return
    await callback.answer("Updated!")
    await _render_stats(callback)


@admin_router.callback_query(F.data == "adm:toggle_maint")
async def cb_toggle_maint(callback: CallbackQuery) -> None:
    if not callback.from_user or not is_owner(callback.from_user.id):
        return
    enabled = await toggle_setting("maintenance_mode")
    await callback.answer(f"Maintenance Mode {'ENABLED' if enabled else 'DISABLED'}", show_alert=True)
    await _render_home(callback)


@admin_router.callback_query(F.data == "adm:clean_disk")
async def cb_clean_disk(callback: CallbackQuery) -> None:
    if not callback.from_user or not is_owner(callback.from_user.id):
        return
    removed = sweep_orphaned_files(max_age_seconds=0)
    expired = await purge_expired_cache()
    await callback.answer(f"Cleaned {removed} temp files & {expired} expired cache.", show_alert=True)


# ---------------- Deleted Banner Image Callbacks ----------------

@admin_router.callback_query(F.data == "adm:delimg")
async def cb_adm_delimg(callback: CallbackQuery) -> None:
    if not callback.from_user or not is_owner(callback.from_user.id):
        return
    await callback.answer()
    await _render_delimg(callback)


@admin_router.callback_query(F.data == "adm:delimg_set")
async def cb_adm_delimg_set(callback: CallbackQuery, state: FSMContext) -> None:
    if not callback.from_user or not is_owner(callback.from_user.id):
        return
    await state.set_state(AdminStates.waiting_delimg_photo)
    await callback.answer()
    if callback.message:
        await callback.message.edit_text(
            "📤 <b>Upload Custom Auto-Delete Banner</b>\n\n"
            "Send any photo right now and it will be used for all 5-minute video deletion notices.",
            reply_markup=admin_cancel_keyboard(),
        )


@admin_router.message(AdminStates.waiting_delimg_photo)
async def msg_delimg_save(message: Message, state: FSMContext) -> None:
    if not message.from_user or not is_owner(message.from_user.id):
        return
    if not message.photo:
        await message.reply("❌ Please send a photo (not a text message).")
        return
    file_id = message.photo[-1].file_id
    await set_setting("deleted_image_file_id", file_id)
    await state.clear()
    await message.reply(
        "✅ Custom auto-delete banner saved!",
        reply_markup=admin_back_keyboard("adm:delimg"),
    )


@admin_router.callback_query(F.data == "adm:delimg_reset")
async def cb_adm_delimg_reset(callback: CallbackQuery) -> None:
    if not callback.from_user or not is_owner(callback.from_user.id):
        return
    await set_setting("deleted_image_file_id", "")
    await callback.answer("Reset to built-in dark banner!", show_alert=True)
    await _render_delimg(callback)


# ---------------- Proxy Manager Callbacks ----------------

@admin_router.callback_query(F.data == "adm:proxies")
async def cb_adm_proxies(callback: CallbackQuery) -> None:
    if not callback.from_user or not is_owner(callback.from_user.id):
        return
    await callback.answer()
    await _render_proxies(callback)


@admin_router.callback_query(F.data == "adm:px_toggle")
async def cb_adm_px_toggle(callback: CallbackQuery) -> None:
    if not callback.from_user or not is_owner(callback.from_user.id):
        return
    enabled = await toggle_setting("proxies_enabled")
    await callback.answer(f"Proxy Mode {'ON' if enabled else 'OFF'}")
    await _render_proxies(callback)


@admin_router.callback_query(F.data == "adm:px_add")
async def cb_adm_px_add(callback: CallbackQuery, state: FSMContext) -> None:
    if not callback.from_user or not is_owner(callback.from_user.id):
        return
    await state.set_state(AdminStates.waiting_proxies_add)
    await callback.answer()
    if callback.message:
        await callback.message.edit_text(
            "➕ <b>Add Proxies in DM</b>\n\n"
            "Send one or multiple proxies (one per line) in any of these formats:\n"
            "• <code>socks5://user:pass@ip:port</code>\n"
            "• <code>http://user:pass@ip:port</code>\n"
            "• <code>ip:port</code> or <code>ip:port:user:pass</code>\n\n"
            f"Proxies are auto-checked and removed after <b>{PROXY_MAX_FAILS} consecutive fails</b>.",
            reply_markup=admin_cancel_keyboard(),
        )


@admin_router.message(AdminStates.waiting_proxies_add)
async def msg_proxies_add(message: Message, state: FSMContext) -> None:
    if not message.from_user or not is_owner(message.from_user.id) or not message.text:
        return
    valid = []
    invalid = 0
    for line in message.text.splitlines():
        line = line.strip()
        if not line:
            continue
        norm = normalize_proxy(line)
        if norm:
            valid.append(norm)
        else:
            invalid += 1

    if not valid:
        await message.reply("❌ No valid proxy lines found. Try <code>http://ip:port</code> or <code>socks5://ip:port</code>.")
        return

    added = await add_proxies(valid)
    await state.clear()
    status = await message.reply(
        f"✅ Added <b>{added}</b> new proxy/proxies (invalid lines: {invalid}).\n"
        "🔍 Running auto-check now..."
    )
    summary = await check_all_proxies()
    await status.edit_text(
        f"✅ <b>Proxies Added & Checked</b>\n"
        f"• Added: <b>{added}</b>\n"
        f"• Working: <b>{summary['ok']} / {summary['total']}</b>\n"
        f"• Failed: <b>{summary['failed']}</b> | Auto-removed: <b>{len(summary['removed'])}</b>",
        reply_markup=admin_back_keyboard("adm:proxies"),
    )


@admin_router.callback_query(F.data == "adm:px_check")
async def cb_adm_px_check(callback: CallbackQuery) -> None:
    if not callback.from_user or not is_owner(callback.from_user.id):
        return
    await callback.answer("Checking all proxies...")
    summary = await check_all_proxies()
    if callback.message:
        await callback.message.answer(
            f"🔍 <b>Proxy Check Complete</b>\n"
            f"• Total Checked: <b>{summary['total']}</b>\n"
            f"• 🟢 Working: <b>{summary['ok']}</b>\n"
            f"• 🔴 Failed: <b>{summary['failed']}</b>\n"
            f"• 🗑 Auto-Removed (≥{PROXY_MAX_FAILS} fails): <b>{len(summary['removed'])}</b>"
        )
    await _render_proxies(callback)


@admin_router.callback_query(F.data.startswith("adm:px_del:"))
async def cb_adm_px_del(callback: CallbackQuery) -> None:
    if not callback.from_user or not is_owner(callback.from_user.id):
        return
    idx_str = callback.data.split(":", 2)[2]
    proxies = await list_proxies()
    if idx_str.isdigit() and int(idx_str) < len(proxies):
        await remove_proxy(proxies[int(idx_str)]["proxy_url"])
        await callback.answer("Proxy removed.")
    else:
        await callback.answer("Proxy not found.", show_alert=True)
    await _render_proxies(callback)


@admin_router.callback_query(F.data == "adm:px_clear")
async def cb_adm_px_clear(callback: CallbackQuery) -> None:
    if not callback.from_user or not is_owner(callback.from_user.id):
        return
    removed = await clear_all_proxies()
    await callback.answer(f"Cleared {removed} proxies.", show_alert=True)
    await _render_proxies(callback)


# ---------------- YouTube Cookies Manager Callbacks ----------------

@admin_router.callback_query(F.data == "adm:ytcookies")
async def cb_adm_ytcookies(callback: CallbackQuery) -> None:
    if not callback.from_user or not is_owner(callback.from_user.id):
        return
    await callback.answer()
    await _render_yt_cookies(callback)


@admin_router.callback_query(F.data == "adm:ytc_add")
async def cb_adm_ytc_add(callback: CallbackQuery, state: FSMContext) -> None:
    if not callback.from_user or not is_owner(callback.from_user.id):
        return
    await state.set_state(AdminStates.waiting_yt_cookies)
    await callback.answer()
    if callback.message:
        await callback.message.edit_text(
            "🍪 <b>Upload or Paste YouTube Cookies</b>\n\n"
            "Send your Netscape-format <code>cookies.txt</code> file as a document, "
            "or paste the cookie text directly here.\n\n"
            "<i>Used for YouTube Shorts only.</i>",
            reply_markup=admin_cancel_keyboard(),
        )


@admin_router.message(AdminStates.waiting_yt_cookies)
async def msg_yt_cookies_save(message: Message, state: FSMContext, bot: Bot) -> None:
    if not message.from_user or not is_owner(message.from_user.id):
        return
    raw_text = ""
    if message.document:
        if message.document.file_size and message.document.file_size > 2 * 1024 * 1024:
            await message.reply("❌ Cookies file is too large (max 2 MB).")
            return
        buf = await bot.download(message.document)
        raw_text = buf.read().decode("utf-8", errors="ignore")
    elif message.text:
        raw_text = message.text
    else:
        await message.reply("❌ Please upload a <code>cookies.txt</code> file or paste Netscape cookie text.")
        return

    cookie_rows = [
        ln for ln in raw_text.splitlines()
        if ln.strip() and not ln.lstrip().startswith("#") and "\t" in ln
    ]
    if not cookie_rows:
        await message.reply(
            "❌ No valid Netscape tab-separated cookie lines found.\n"
            "Please export in <b>Netscape HTTP Cookie File</b> format and try again."
        )
        return

    header = "# Netscape HTTP Cookie File\n"
    content = raw_text if raw_text.lstrip().startswith("# Netscape") else (header + raw_text)
    YOUTUBE_COOKIES_PATH.parent.mkdir(parents=True, exist_ok=True)
    YOUTUBE_COOKIES_PATH.write_text(content, encoding="utf-8")
    await state.clear()
    await message.reply(
        f"✅ Saved <b>{len(cookie_rows)}</b> YouTube cookie entries!\n"
        "YouTube Shorts downloads will now use these cookies automatically.",
        reply_markup=admin_back_keyboard("adm:ytcookies"),
    )


@admin_router.callback_query(F.data == "adm:ytc_del")
async def cb_adm_ytc_del(callback: CallbackQuery) -> None:
    if not callback.from_user or not is_owner(callback.from_user.id):
        return
    if YOUTUBE_COOKIES_PATH.is_file():
        YOUTUBE_COOKIES_PATH.unlink(missing_ok=True)
        await callback.answer("YouTube cookies removed!", show_alert=True)
    else:
        await callback.answer("No YouTube cookies found.", show_alert=True)
    await _render_yt_cookies(callback)


# ---------------- Force-Join, Platforms, Settings, Users, Broadcast ----------------

@admin_router.callback_query(F.data == "adm:fsub")
async def cb_adm_fsub(callback: CallbackQuery) -> None:
    if not callback.from_user or not is_owner(callback.from_user.id):
        return
    await callback.answer()
    await _render_fsub(callback)


@admin_router.callback_query(F.data == "adm:fsub_toggle")
async def cb_adm_fsub_toggle(callback: CallbackQuery) -> None:
    if not callback.from_user or not is_owner(callback.from_user.id):
        return
    enabled = await toggle_setting("force_sub_enabled")
    await callback.answer(f"Force Join {'ON' if enabled else 'OFF'}")
    await _render_fsub(callback)


@admin_router.callback_query(F.data == "adm:fsub_add")
async def cb_adm_fsub_add(callback: CallbackQuery, state: FSMContext) -> None:
    if not callback.from_user or not is_owner(callback.from_user.id):
        return
    await state.set_state(AdminStates.waiting_fsub_add)
    await callback.answer()
    if callback.message:
        await callback.message.edit_text(
            "➕ <b>Add Force-Join Channel</b>\n\n"
            "Send the channel in this format:\n"
            "<code>@thebotcore</code>\n"
            "or for private channels:\n"
            "<code>-1001234567890 | https://t.me/+InviteHash | Channel Name</code>\n\n"
            "⚠️ Make sure this bot is an <b>admin</b> in that channel first.",
            reply_markup=admin_cancel_keyboard(),
        )


@admin_router.message(AdminStates.waiting_fsub_add)
async def msg_fsub_add(message: Message, state: FSMContext, bot: Bot) -> None:
    if not message.from_user or not is_owner(message.from_user.id) or not message.text:
        return
    parts = [p.strip() for p in message.text.split("|")]
    chat_id = parts[0]
    invite_url = parts[1] if len(parts) >= 2 else (
        f"https://t.me/{chat_id.lstrip('@')}" if chat_id.startswith("@") else ""
    )
    title = parts[2] if len(parts) >= 3 else chat_id

    if not invite_url.startswith("http"):
        await message.reply("❌ Include a valid invite URL (e.g. <code>-100123 | https://t.me/+abc</code>).")
        return

    try:
        chat = await bot.get_chat(chat_id)
        if chat.title and len(parts) < 3:
            title = chat.title
    except (TelegramBadRequest, TelegramForbiddenError) as exc:
        await message.reply(f"⚠️ Couldn't verify channel (<code>{html.escape(str(exc))}</code>). Make sure the bot is admin.")
        return

    await add_force_channel(chat_id, title, invite_url)
    await state.clear()
    await message.reply(
        f"✅ Added <b>{html.escape(title)}</b> (<code>{html.escape(chat_id)}</code>) to Force Join.",
        reply_markup=admin_back_keyboard("adm:fsub"),
    )


@admin_router.callback_query(F.data.startswith("adm:fsub_del:"))
async def cb_adm_fsub_del(callback: CallbackQuery) -> None:
    if not callback.from_user or not is_owner(callback.from_user.id):
        return
    chat_id = callback.data.split(":", 2)[2]
    await remove_force_channel(chat_id)
    await callback.answer("Channel removed.")
    await _render_fsub(callback)


@admin_router.callback_query(F.data == "adm:platforms")
async def cb_adm_platforms(callback: CallbackQuery) -> None:
    if not callback.from_user or not is_owner(callback.from_user.id):
        return
    await callback.answer()
    settings = await get_all_settings()
    if callback.message:
        await callback.message.edit_text(
            "🧩 <b>Enable / Disable Platforms</b>\nTap any button to toggle live:",
            reply_markup=admin_platforms_keyboard(settings),
        )


@admin_router.callback_query(F.data.startswith("adm:plat:"))
async def cb_adm_toggle_plat(callback: CallbackQuery) -> None:
    if not callback.from_user or not is_owner(callback.from_user.id):
        return
    plat = callback.data.split(":", 2)[2]
    enabled = await toggle_setting(f"plat_{plat}")
    await callback.answer(f"{plat.title()}: {'ON' if enabled else 'OFF'}")
    settings = await get_all_settings()
    if callback.message:
        await callback.message.edit_reply_markup(reply_markup=admin_platforms_keyboard(settings))


@admin_router.callback_query(F.data == "adm:settings")
async def cb_adm_settings(callback: CallbackQuery) -> None:
    if not callback.from_user or not is_owner(callback.from_user.id):
        return
    await callback.answer()
    await _render_settings(callback)


@admin_router.callback_query(F.data == "adm:cycle_size")
async def cb_cycle_size(callback: CallbackQuery) -> None:
    if not callback.from_user or not is_owner(callback.from_user.id):
        return
    options = ["25", "35", "45"]
    curr = await get_setting("max_filesize_mb")
    nxt = options[(options.index(curr) + 1) % len(options)] if curr in options else "45"
    await set_setting("max_filesize_mb", nxt)
    await callback.answer(f"Max file size set to {nxt} MB")
    settings = await get_all_settings()
    if callback.message:
        await callback.message.edit_reply_markup(reply_markup=admin_settings_keyboard(settings))


@admin_router.callback_query(F.data == "adm:cycle_del")
async def cb_cycle_del(callback: CallbackQuery) -> None:
    if not callback.from_user or not is_owner(callback.from_user.id):
        return
    options = ["180", "300", "600"]
    curr = await get_setting("auto_delete_seconds")
    nxt = options[(options.index(curr) + 1) % len(options)] if curr in options else "300"
    await set_setting("auto_delete_seconds", nxt)
    await callback.answer(f"Auto-delete set to {int(nxt) // 60} min")
    settings = await get_all_settings()
    if callback.message:
        await callback.message.edit_reply_markup(reply_markup=admin_settings_keyboard(settings))


@admin_router.callback_query(F.data == "adm:cycle_daily")
async def cb_cycle_daily(callback: CallbackQuery) -> None:
    if not callback.from_user or not is_owner(callback.from_user.id):
        return
    options = ["5", "10", "25", "0"]
    curr = await get_setting("daily_limit")
    nxt = options[(options.index(curr) + 1) % len(options)] if curr in options else "5"
    await set_setting("daily_limit", nxt)
    label = "Unlimited" if nxt == "0" else f"{nxt}/day"
    await callback.answer(f"Free daily limit set to {label}")
    settings = await get_all_settings()
    if callback.message:
        await callback.message.edit_reply_markup(reply_markup=admin_settings_keyboard(settings))


@admin_router.callback_query(F.data == "adm:users")
async def cb_adm_users(callback: CallbackQuery) -> None:
    if not callback.from_user or not is_owner(callback.from_user.id):
        return
    await callback.answer()
    await _render_users(callback)


@admin_router.callback_query(F.data.in_({"adm:user_ban", "adm:user_unban", "adm:user_info", "adm:user_bonus"}))
async def cb_adm_user_action(callback: CallbackQuery, state: FSMContext) -> None:
    if not callback.from_user or not is_owner(callback.from_user.id):
        return
    await callback.answer()
    action = callback.data
    if action == "adm:user_ban":
        await state.set_state(AdminStates.waiting_ban_id)
        prompt = "🚫 Send the numeric <b>User ID</b> to ban:"
    elif action == "adm:user_unban":
        await state.set_state(AdminStates.waiting_unban_id)
        prompt = "✅ Send the numeric <b>User ID</b> to unban:"
    elif action == "adm:user_bonus":
        await state.set_state(AdminStates.waiting_user_bonus)
        prompt = "🎁 Send <code>USER_ID AMOUNT</code> (e.g. <code>123456789 15</code>) to grant bonus downloads:"
    else:
        await state.set_state(AdminStates.waiting_user_info_id)
        prompt = "🔍 Send the numeric <b>User ID</b> to inspect:"

    if callback.message:
        await callback.message.edit_text(prompt, reply_markup=admin_cancel_keyboard())


@admin_router.message(AdminStates.waiting_ban_id)
async def msg_ban_user(message: Message, state: FSMContext) -> None:
    if not message.from_user or not is_owner(message.from_user.id) or not message.text:
        return
    if not message.text.strip().isdigit():
        await message.reply("❌ Send a valid numeric User ID.")
        return
    uid = int(message.text.strip())
    if uid in OWNER_IDS:
        await message.reply("❌ You cannot ban an owner.")
        return
    await set_user_ban(uid, True)
    await state.clear()
    await message.reply(f"🚫 Banned user <code>{uid}</code>.", reply_markup=admin_back_keyboard("adm:users"))


@admin_router.message(AdminStates.waiting_unban_id)
async def msg_unban_user(message: Message, state: FSMContext) -> None:
    if not message.from_user or not is_owner(message.from_user.id) or not message.text:
        return
    if not message.text.strip().isdigit():
        await message.reply("❌ Send a valid numeric User ID.")
        return
    uid = int(message.text.strip())
    await set_user_ban(uid, False)
    await state.clear()
    await message.reply(f"✅ Unbanned user <code>{uid}</code>.", reply_markup=admin_back_keyboard("adm:users"))


@admin_router.message(AdminStates.waiting_user_bonus)
async def msg_user_bonus(message: Message, state: FSMContext) -> None:
    if not message.from_user or not is_owner(message.from_user.id) or not message.text:
        return
    parts = message.text.strip().split()
    if len(parts) != 2 or not parts[0].isdigit() or not parts[1].lstrip("-").isdigit():
        await message.reply("❌ Format: <code>USER_ID AMOUNT</code> (e.g. <code>123456789 15</code>)")
        return
    uid, amt = int(parts[0]), int(parts[1])
    ok = await add_bonus_credits(uid, amt)
    await state.clear()
    if ok:
        await message.reply(
            f"🎁 Added <b>{amt:+d}</b> bonus downloads to user <code>{uid}</code>.",
            reply_markup=admin_back_keyboard("adm:users"),
        )
    else:
        await message.reply("ℹ️ User not found in database.", reply_markup=admin_back_keyboard("adm:users"))


@admin_router.message(AdminStates.waiting_user_info_id)
async def msg_user_info(message: Message, state: FSMContext) -> None:
    if not message.from_user or not is_owner(message.from_user.id) or not message.text:
        return
    if not message.text.strip().isdigit():
        await message.reply("❌ Send a valid numeric User ID.")
        return
    uid = int(message.text.strip())
    info = await get_user_status(uid)
    await state.clear()
    if not info:
        await message.reply("ℹ️ User not found in database.", reply_markup=admin_back_keyboard("adm:users"))
        return
    joined = datetime.fromtimestamp(info["first_seen"], tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    safe_name = html.escape(info["full_name"] or "—")
    uname = f"@{html.escape(info['username'])}" if info["username"] else "—"
    await message.reply(
        f"👤 <b>User Info</b>\n"
        f"• ID: <code>{info['user_id']}</code>\n"
        f"• Name: {safe_name}\n"
        f"• Username: {uname}\n"
        f"• Joined: <b>{joined}</b>\n"
        f"• Daily Used: <b>{info['daily_used']} / {info['daily_limit'] or '∞'}</b>\n"
        f"• Referral Bonus Credits: <b>{info['bonus_credits']}</b>\n"
        f"• Referrals Invited: <b>{info['referrals_count']}</b>\n"
        f"• Total Downloads: <b>{info['downloads']}</b>\n"
        f"• Banned: <b>{'Yes' if info['is_banned'] else 'No'}</b>",
        reply_markup=admin_back_keyboard("adm:users"),
    )


@admin_router.callback_query(F.data == "adm:broadcast")
async def cb_adm_broadcast(callback: CallbackQuery, state: FSMContext) -> None:
    if not callback.from_user or not is_owner(callback.from_user.id):
        return
    await state.set_state(AdminStates.waiting_broadcast)
    await callback.answer()
    if callback.message:
        await callback.message.edit_text(
            "📢 <b>Broadcast Message</b>\n\n"
            "Send any text, photo, video, or forwarded post now.\n"
            "It will be copied to all non-banned users.",
            reply_markup=admin_cancel_keyboard(),
        )


@admin_router.message(AdminStates.waiting_broadcast)
async def msg_broadcast(message: Message, state: FSMContext) -> None:
    if not message.from_user or not is_owner(message.from_user.id):
        return
    await state.clear()
    user_ids = await get_all_user_ids(exclude_banned=True)
    status = await message.reply(f"📢 Broadcasting to <b>{len(user_ids)}</b> users...")

    sent = 0
    failed = 0
    for idx, uid in enumerate(user_ids, start=1):
        try:
            await message.copy_to(chat_id=uid)
            sent += 1
        except TelegramRetryAfter as exc:
            await asyncio.sleep(exc.retry_after + 0.5)
            try:
                await message.copy_to(chat_id=uid)
                sent += 1
            except Exception:
                failed += 1
        except (TelegramForbiddenError, TelegramBadRequest):
            failed += 1
        except Exception:
            failed += 1

        if idx % 25 == 0:
            await asyncio.sleep(1.0)

    await status.edit_text(
        f"✅ <b>Broadcast Complete</b>\n"
        f"• Sent: <b>{sent}</b>\n"
        f"• Failed/Blocked: <b>{failed}</b>",
        reply_markup=admin_back_keyboard(),
    )

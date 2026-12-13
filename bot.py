import asyncio
import html
import logging
import time
from pathlib import Path
from typing import AsyncGenerator, Optional

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ChatMemberStatus, ParseMode
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    BotCommand,
    BotCommandScopeChat,
    BotCommandScopeDefault,
    CallbackQuery,
    FSInputFile,
    Message,
)

from admin import admin_router, is_owner
from config import (
    BOT_NAME,
    BOT_TOKEN,
    DELETED_IMAGE_PATH,
    DOWNLOAD_DIR,
    INITIAL_FORCE_URL,
    MAX_CONCURRENT_DOWNLOADS,
    OTHER_PLATFORMS_MAX_HEIGHT,
    OWNER_IDS,
    OWNER_SUPPORT_USERNAME,
    PROXY_CHECK_INTERVAL_SECONDS,
    PROXY_MAX_FAILS,
    REFERRAL_BONUS_DOWNLOADS,
    USER_COOLDOWN_SECONDS,
    YOUTUBE_MAX_HEIGHT,
)
from downloader import (
    DownloadError,
    DurationLimitError,
    FileTooLargeError,
    UnsupportedOrPrivateError,
    cleanup_job_dir,
    detect_platform,
    download_video,
    extract_url,
    is_regular_youtube_url,
    normalize_cache_key,
    sweep_orphaned_files,
    validate_platform_url,
)
from keyboards import (
    deleted_notice_keyboard,
    force_sub_keyboard,
    help_keyboard,
    limit_reached_keyboard,
    platform_keyboard,
    platforms_info_keyboard,
    refer_keyboard,
    selected_platform_keyboard,
    start_keyboard,
    status_keyboard,
    support_keyboard,
)
from proxy_checker import check_all_proxies, mask_proxy
from storage import (
    check_user_can_download,
    close_db,
    consume_download_quota,
    get_all_settings,
    get_backend_name,
    get_cached_video,
    get_setting,
    get_user_status,
    init_db,
    is_user_banned,
    list_force_channels,
    pop_due_deletions,
    purge_expired_cache,
    register_or_update_user,
    save_cached_video,
    schedule_deletion,
    set_setting,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
logger = logging.getLogger("url_downloader_bot")

user_router = Router()
download_semaphore = asyncio.Semaphore(MAX_CONCURRENT_DOWNLOADS)

pending_selection: dict[tuple[int, int], tuple[str, float]] = {}
user_cooldowns: dict[int, float] = {}
SELECTION_TTL_SECONDS = 300
BOT_USERNAME = ""

PLATFORM_LABELS = {
    "instagram": "📸 Instagram",
    "youtube": "▶️ YouTube Shorts",
    "facebook": "📘 Facebook",
    "pinterest": "📌 Pinterest",
    "snapchat": "👻 Snapchat",
}


# ---------------- Live Progress Tracker & Upload Streamer ----------------

def _progress_bar(pct: float, width: int = 10) -> str:
    clamped = max(0.0, min(100.0, pct))
    filled = int(round((clamped / 100.0) * width))
    return "█" * filled + "░" * (width - filled)


def _fmt_mb(num_bytes: int) -> str:
    return f"{num_bytes / (1024 * 1024):.1f} MB"


class LiveProgressTracker:
    """Throttled live status updater (Fetching -> Downloading -> Merging -> Uploading)."""

    def __init__(self, status_msg: Message, platform_label: str, loop: asyncio.AbstractEventLoop):
        self.status_msg = status_msg
        self.platform_label = platform_label
        self.loop = loop
        self._last_edit = 0.0
        self._last_text = ""
        self._last_stage = ""
        self._pending_task: Optional[asyncio.Task] = None

    def _format_text(self, stage: str, done: int, total: int, speed: float) -> str:
        if stage == "fetching":
            return f"🔎 <b>Getting video info</b> from {self.platform_label}..."
        if stage == "downloading":
            if total > 0:
                pct = (done / total) * 100.0
                bar = _progress_bar(pct)
                spd = f" • {_fmt_mb(int(speed))}/s" if speed > 0 else ""
                return (
                    f"⬇️ <b>Downloading</b> ({self.platform_label})\n"
                    f"<code>[{bar}] {pct:4.0f}%</code>\n"
                    f"📦 {_fmt_mb(done)} / {_fmt_mb(total)}{spd}"
                )
            return f"⬇️ <b>Downloading</b> ({self.platform_label})\n📦 {_fmt_mb(done)} received..."
        if stage == "merging":
            return f"⚙️ <b>Processing & merging</b> ({self.platform_label})..."
        if stage == "uploading":
            if total > 0:
                pct = (done / total) * 100.0
                bar = _progress_bar(pct)
                return (
                    f"📤 <b>Uploading to Telegram</b> ({self.platform_label})\n"
                    f"<code>[{bar}] {pct:4.0f}%</code>\n"
                    f"📦 {_fmt_mb(done)} / {_fmt_mb(total)}"
                )
            return f"📤 <b>Uploading to Telegram</b> ({self.platform_label})..."
        return f"⏳ Working on {self.platform_label}..."

    def update_from_thread(self, stage: str, done: int, total: int, speed: float = 0.0) -> None:
        now = time.monotonic()
        stage_changed = stage != self._last_stage
        if not stage_changed and (now - self._last_edit) < 1.6:
            return
        text = self._format_text(stage, done, total, speed)
        if text == self._last_text:
            return
        self._last_stage = stage
        self._last_edit = now
        self._last_text = text
        self.loop.call_soon_threadsafe(self._schedule_edit, text)

    def _schedule_edit(self, text: str) -> None:
        if self._pending_task and not self._pending_task.done():
            return
        self._pending_task = self.loop.create_task(self._safe_edit(text))

    async def _safe_edit(self, text: str) -> None:
        try:
            await self.status_msg.edit_text(text)
        except Exception:
            pass


class ProgressFSInputFile(FSInputFile):
    """Streams local file chunks to Telegram while reporting live upload progress."""

    def __init__(self, path: Path, tracker: LiveProgressTracker, total_size: int):
        super().__init__(path=path)
        self._tracker = tracker
        self._total_size = total_size

    async def read(self, bot: Bot) -> AsyncGenerator[bytes, None]:
        sent = 0
        self._tracker.update_from_thread("uploading", 0, self._total_size, 0.0)
        async for chunk in super().read(bot):
            sent += len(chunk)
            self._tracker.update_from_thread("uploading", sent, self._total_size, 0.0)
            yield chunk


def _referral_link(user_id: int) -> str:
    return f"https://t.me/{BOT_USERNAME}?start=ref_{user_id}"


async def register_bot_commands(bot: Bot) -> None:
    user_commands = [
        BotCommand(command="start", description="Main menu & welcome"),
        BotCommand(command="download", description="Download video from supported apps"),
        BotCommand(command="status", description="Check daily quota & bonus credits"),
        BotCommand(command="refer", description="Invite friends (+15 bonus videos each)"),
        BotCommand(command="platforms", description="Supported platforms & resolution caps"),
        BotCommand(command="help", description="How to use, commands & limits"),
        BotCommand(command="support", description="Contact owner support"),
    ]
    await bot.set_my_commands(user_commands, scope=BotCommandScopeDefault())

    owner_commands = user_commands + [
        BotCommand(command="admin", description="Open Owner Control Panel"),
        BotCommand(command="stats", description="Live bot & server health dashboard"),
        BotCommand(command="proxies", description="Manage & auto-check proxy pool"),
        BotCommand(command="ytcookies", description="Add or remove YouTube cookies"),
        BotCommand(command="broadcast", description="Broadcast message to all users"),
        BotCommand(command="fsub", description="Manage Force-Join channels"),
        BotCommand(command="settings", description="Live limits & auto-delete settings"),
        BotCommand(command="users", description="Ban, unban, lookup & add bonus credits"),
        BotCommand(command="cleandisk", description="Clean temporary downloads & expired cache"),
    ]
    for oid in OWNER_IDS:
        try:
            await bot.set_my_commands(owner_commands, scope=BotCommandScopeChat(chat_id=oid))
        except Exception as exc:
            logger.warning("Could not register owner commands for %s: %s", oid, exc)


async def get_unjoined_channels(bot: Bot, user_id: int) -> list[tuple[str, str, str]]:
    if is_owner(user_id):
        return []
    if (await get_setting("force_sub_enabled")) != "1":
        return []

    channels = await list_force_channels()
    unjoined = []
    for chat_id, title, invite_url in channels:
        try:
            member = await bot.get_chat_member(chat_id=chat_id, user_id=user_id)
            if member.status not in {
                ChatMemberStatus.MEMBER,
                ChatMemberStatus.ADMINISTRATOR,
                ChatMemberStatus.CREATOR,
            }:
                unjoined.append((chat_id, title, invite_url))
        except (TelegramBadRequest, TelegramForbiddenError) as exc:
            logger.warning("Force-sub check failed for %s: %s", chat_id, exc)
    return unjoined


def _set_pending(chat_id: int, user_id: int, platform: str) -> None:
    pending_selection[(chat_id, user_id)] = (platform, time.time() + SELECTION_TTL_SECONDS)


def _pop_pending(chat_id: int, user_id: int) -> Optional[str]:
    entry = pending_selection.pop((chat_id, user_id), None)
    if not entry:
        return None
    platform, expires_at = entry
    return platform if time.time() <= expires_at else None


async def _check_access(message: Message, bot: Bot, referred_by: Optional[int] = None) -> bool:
    if not message.from_user:
        return False
    uid = message.from_user.id
    rewarded_referrer = await register_or_update_user(
        uid,
        message.from_user.username or "",
        message.from_user.full_name or "",
        referred_by=referred_by,
    )
    if rewarded_referrer:
        try:
            await bot.send_message(
                chat_id=rewarded_referrer,
                text=(
                    f"🎉 <b>New Referral Joined!</b>\n\n"
                    f"You earned <b>+{REFERRAL_BONUS_DOWNLOADS} bonus video downloads</b> "
                    f"(valid across all platforms)!\n"
                    f"Check your balance anytime with /status."
                ),
            )
        except Exception:
            pass

    if await is_user_banned(uid):
        await message.reply(
            f"🚫 You are restricted from using {BOT_NAME}.\n"
            f"Contact support: {OWNER_SUPPORT_USERNAME}"
        )
        return False

    if not is_owner(uid) and (await get_setting("maintenance_mode")) == "1":
        await message.reply(
            f"🛠 <b>{BOT_NAME}</b> is currently under maintenance.\n"
            f"Please check back shortly or contact {OWNER_SUPPORT_USERNAME}."
        )
        return False

    unjoined = await get_unjoined_channels(bot, uid)
    if unjoined:
        await message.reply(
            f"🔒 <b>Join Required to Use {BOT_NAME}</b>\n\n"
            "Please join our official channel(s) below, then tap <b>✅ I Joined — Verify</b>:",
            reply_markup=force_sub_keyboard(unjoined),
        )
        return False
    return True


# ---------------- Shared Screen Builders ----------------

async def _welcome_text(first_name: str) -> str:
    settings = await get_all_settings()
    max_mb = settings.get("max_filesize_mb", "45")
    del_min = int(settings.get("auto_delete_seconds", "300")) // 60
    daily = int(settings.get("daily_limit", "5"))
    safe_name = html.escape(first_name or "there")
    return (
        f"⚡ <b>Welcome to {BOT_NAME}, {safe_name}!</b>\n\n"
        "Download public videos fast with live progress & 72h instant cache:\n"
        f"📸 <b>Instagram</b> — Reels & videos (up to {OTHER_PLATFORMS_MAX_HEIGHT}p)\n"
        f"▶️ <b>YouTube</b> — Shorts only (up to {YOUTUBE_MAX_HEIGHT}p)\n"
        f"📘 <b>Facebook</b> — Reels & videos ≤ 5 min (up to {OTHER_PLATFORMS_MAX_HEIGHT}p)\n"
        f"📌 <b>Pinterest</b> — Video pins (up to {OTHER_PLATFORMS_MAX_HEIGHT}p)\n"
        f"👻 <b>Snapchat</b> — Spotlight & public videos (up to {OTHER_PLATFORMS_MAX_HEIGHT}p)\n\n"
        f"🎁 <b>Free Quota:</b> {daily} free videos/day + <b>+{REFERRAL_BONUS_DOWNLOADS} bonus videos</b> per referral\n"
        f"📦 <b>Max Size:</b> {max_mb} MB | ⏱ <b>Auto-Delete:</b> {del_min} min\n"
        f"💬 <b>Support:</b> {OWNER_SUPPORT_USERNAME}\n\n"
        "Tap a button below, send /download, or paste any supported link directly!"
    )


async def _status_text(user_id: int) -> str:
    st = await get_user_status(user_id)
    if not st:
        return "ℹ️ Send /start first to initialize your account."

    ref_link = _referral_link(user_id)
    if st["daily_limit"] == 0:
        daily_line = "• Free Daily Quota: <b>Unlimited</b>"
        avail_line = "• Ready to Download Now: <b>Unlimited</b>"
    else:
        daily_line = f"• Free Daily Quota: <b>{st['free_remaining']} / {st['daily_limit']}</b> left today"
        avail_line = f"• Ready to Download Now: <b>{st['total_available']} videos</b>"

    return (
        f"📊 <b>Your {BOT_NAME} Status</b>\n\n"
        f"{daily_line}\n"
        f"• Referral Bonus Credits: <b>{st['bonus_credits']} videos</b> (all platforms)\n"
        f"{avail_line}\n"
        f"• Friends Invited: <b>{st['referrals_count']}</b>\n"
        f"• Total Downloads: <b>{st['downloads']}</b>\n\n"
        f"🎁 <b>Referral Link (+{REFERRAL_BONUS_DOWNLOADS} Videos/Invite):</b>\n"
        f"<code>{ref_link}</code>"
    )


async def _refer_text(user_id: int) -> str:
    st = await get_user_status(user_id)
    refs = st["referrals_count"] if st else 0
    bonus = st["bonus_credits"] if st else 0
    ref_link = _referral_link(user_id)
    return (
        f"🎁 <b>Refer & Earn — {BOT_NAME}</b>\n\n"
        f"Invite your friends and earn <b>+{REFERRAL_BONUS_DOWNLOADS} bonus video downloads</b> "
        f"for every friend who joins — usable across <b>all platforms</b>!\n\n"
        f"• Friends Invited: <b>{refs}</b>\n"
        f"• Available Bonus Credits: <b>{bonus} videos</b>\n\n"
        f"🔗 <b>Your Personal Referral Link:</b>\n"
        f"<code>{ref_link}</code>"
    )


async def _platforms_text() -> str:
    s = await get_all_settings()
    max_mb = s.get("max_filesize_mb", "45")
    def _tag(k: str) -> str:
        return "🟢 ON" if s.get(f"plat_{k}", "1") == "1" else "🔴 PAUSED"

    return (
        f"🧩 <b>{BOT_NAME} — Supported Platforms</b>\n\n"
        f"• 📸 <b>Instagram</b> ({_tag('instagram')}) — Public Reels & videos (≤ {OTHER_PLATFORMS_MAX_HEIGHT}p)\n"
        f"• ▶️ <b>YouTube Shorts</b> ({_tag('youtube')}) — <code>/shorts/</code> only (≤ {YOUTUBE_MAX_HEIGHT}p)\n"
        f"• 📘 <b>Facebook</b> ({_tag('facebook')}) — Reels & videos ≤ 5 min (≤ {OTHER_PLATFORMS_MAX_HEIGHT}p)\n"
        f"• 📌 <b>Pinterest</b> ({_tag('pinterest')}) — Public video pins (≤ {OTHER_PLATFORMS_MAX_HEIGHT}p)\n"
        f"• 👻 <b>Snapchat</b> ({_tag('snapchat')}) — Spotlight & public links (≤ {OTHER_PLATFORMS_MAX_HEIGHT}p)\n\n"
        f"📦 <b>Max Size:</b> {max_mb} MB | ⚡ <b>72h Instant Cache</b> | 💎 Public posts only"
    )


async def _help_text() -> str:
    s = await get_all_settings()
    max_mb = s.get("max_filesize_mb", "45")
    del_min = int(s.get("auto_delete_seconds", "300")) // 60
    daily = int(s.get("daily_limit", "5"))
    return (
        f"ℹ️ <b>{BOT_NAME} — Help & Commands</b>\n\n"
        "<b>Commands:</b>\n"
        "• /start — Main menu\n"
        "• /download — Pick a platform or <code>/download &lt;url&gt;</code>\n"
        "• /status — View your daily quota & bonus credits\n"
        "• /refer — Get your +15 referral link\n"
        "• /platforms — Check active platforms & resolution caps\n"
        "• /support — Contact owner support\n\n"
        "<b>Rules & Limits:</b>\n"
        f"• Free daily quota: <b>{daily} videos/day</b> + <b>+{REFERRAL_BONUS_DOWNLOADS}</b> per referral\n"
        f"• Quality caps: YouTube <b>≤ {YOUTUBE_MAX_HEIGHT}p</b> | Others <b>≤ {OTHER_PLATFORMS_MAX_HEIGHT}p</b>\n"
        f"• Max size: <b>{max_mb} MB</b> | Auto-delete: <b>{del_min} min</b> | Cache: <b>72 hours</b>\n"
        f"• Support: {OWNER_SUPPORT_USERNAME}"
    )


def _support_text() -> str:
    return (
        f"💬 <b>{BOT_NAME} — Support & Updates</b>\n\n"
        f"Need help, found a broken link, or want to report an issue?\n"
        f"• Owner Support: <b>{OWNER_SUPPORT_USERNAME}</b>\n"
        f"• Official Channel: {INITIAL_FORCE_URL}"
    )


# ---------------- User Slash Commands ----------------

@user_router.message(CommandStart())
async def cmd_start(message: Message, command: CommandObject, bot: Bot) -> None:
    referred_by = None
    if command.args and command.args.startswith("ref_"):
        raw = command.args[4:].strip()
        if raw.isdigit():
            referred_by = int(raw)

    if not await _check_access(message, bot, referred_by=referred_by):
        return

    text = await _welcome_text(message.from_user.first_name or "there")
    await message.reply(text, reply_markup=start_keyboard(is_owner=is_owner(message.from_user.id)))


@user_router.message(Command("status", "myinfo"))
async def cmd_status(message: Message, bot: Bot) -> None:
    if not await _check_access(message, bot):
        return
    uid = message.from_user.id
    await message.reply(await _status_text(uid), reply_markup=status_keyboard(_referral_link(uid)))


@user_router.message(Command("refer"))
async def cmd_refer(message: Message, bot: Bot) -> None:
    if not await _check_access(message, bot):
        return
    uid = message.from_user.id
    await message.reply(await _refer_text(uid), reply_markup=refer_keyboard(_referral_link(uid)))


@user_router.message(Command("platforms"))
async def cmd_platforms(message: Message, bot: Bot) -> None:
    if not await _check_access(message, bot):
        return
    await message.reply(await _platforms_text(), reply_markup=platforms_info_keyboard())


@user_router.message(Command("help"))
async def cmd_help(message: Message) -> None:
    await message.reply(await _help_text(), reply_markup=help_keyboard())


@user_router.message(Command("support"))
async def cmd_support(message: Message) -> None:
    await message.reply(_support_text(), reply_markup=support_keyboard(), disable_web_page_preview=True)


@user_router.message(Command("download"))
async def cmd_download(message: Message, command: CommandObject, bot: Bot) -> None:
    if not await _check_access(message, bot):
        return

    settings = await get_all_settings()
    if command.args:
        url = extract_url(command.args)
        if not url:
            await message.reply("❌ Please provide a valid link after /download.")
            return
        if is_regular_youtube_url(url):
            await message.reply("❌ Only <b>YouTube Shorts</b> (/shorts/) are supported—long YouTube videos are disabled.")
            return
        platform = detect_platform(url)
        if not platform:
            await message.reply(
                "❌ Unsupported link. Supported: Instagram, YouTube Shorts, Facebook (≤5 min), Pinterest, Snapchat."
            )
            return
        await process_download(message, url, platform, settings)
        return

    await message.reply(
        "👇 <b>Choose a platform to download from:</b>",
        reply_markup=platform_keyboard(settings),
    )


# ---------------- User Sub-Menu Callbacks ----------------

@user_router.callback_query(F.data == "menu:home")
async def cb_menu_home(callback: CallbackQuery) -> None:
    if not callback.from_user or not callback.message:
        return
    await callback.answer()
    text = await _welcome_text(callback.from_user.first_name or "there")
    kb = start_keyboard(is_owner=is_owner(callback.from_user.id))
    if callback.message.photo:
        await callback.message.answer(text, reply_markup=kb)
    else:
        try:
            await callback.message.edit_text(text, reply_markup=kb)
        except TelegramBadRequest:
            pass


@user_router.callback_query(F.data == "menu:download")
async def cb_menu_download(callback: CallbackQuery, bot: Bot) -> None:
    if not callback.from_user or not callback.message:
        return
    unjoined = await get_unjoined_channels(bot, callback.from_user.id)
    if unjoined:
        await callback.answer("Please join the required channel(s) first.", show_alert=True)
        await callback.message.answer(
            "🔒 Please join our channel(s) first:", reply_markup=force_sub_keyboard(unjoined)
        )
        return
    settings = await get_all_settings()
    await callback.answer()
    text = "👇 <b>Choose a platform to download from:</b>"
    kb = platform_keyboard(settings)
    if callback.message.photo:
        await callback.message.answer(text, reply_markup=kb)
    else:
        try:
            await callback.message.edit_text(text, reply_markup=kb)
        except TelegramBadRequest:
            pass


@user_router.callback_query(F.data == "menu:status")
async def cb_menu_status(callback: CallbackQuery) -> None:
    if not callback.from_user or not callback.message:
        return
    uid = callback.from_user.id
    await callback.answer("Status refreshed!")
    text = await _status_text(uid)
    kb = status_keyboard(_referral_link(uid))
    if callback.message.photo:
        await callback.message.answer(text, reply_markup=kb)
    else:
        try:
            await callback.message.edit_text(text, reply_markup=kb)
        except TelegramBadRequest:
            pass


@user_router.callback_query(F.data == "menu:refer")
async def cb_menu_refer(callback: CallbackQuery) -> None:
    if not callback.from_user or not callback.message:
        return
    uid = callback.from_user.id
    await callback.answer()
    try:
        await callback.message.edit_text(
            await _refer_text(uid), reply_markup=refer_keyboard(_referral_link(uid))
        )
    except TelegramBadRequest:
        pass


@user_router.callback_query(F.data == "menu:platforms")
async def cb_menu_platforms(callback: CallbackQuery) -> None:
    if not callback.from_user or not callback.message:
        return
    await callback.answer()
    try:
        await callback.message.edit_text(await _platforms_text(), reply_markup=platforms_info_keyboard())
    except TelegramBadRequest:
        pass


@user_router.callback_query(F.data == "menu:help")
async def cb_menu_help(callback: CallbackQuery) -> None:
    if not callback.from_user or not callback.message:
        return
    await callback.answer()
    try:
        await callback.message.edit_text(await _help_text(), reply_markup=help_keyboard())
    except TelegramBadRequest:
        pass


@user_router.callback_query(F.data == "menu:support")
async def cb_menu_support(callback: CallbackQuery) -> None:
    if not callback.from_user or not callback.message:
        return
    await callback.answer()
    try:
        await callback.message.edit_text(
            _support_text(), reply_markup=support_keyboard(), disable_web_page_preview=True
        )
    except TelegramBadRequest:
        pass


@user_router.callback_query(F.data == "check_sub")
async def cb_check_sub(callback: CallbackQuery, bot: Bot) -> None:
    if not callback.from_user or not callback.message:
        return
    unjoined = await get_unjoined_channels(bot, callback.from_user.id)
    if not unjoined:
        settings = await get_all_settings()
        await callback.answer("Verified! You can download now.")
        await callback.message.edit_text(
            "✅ <b>Verified!</b> Pick a platform below or paste a link:",
            reply_markup=platform_keyboard(settings),
        )
    else:
        await callback.answer("Please join all listed channels first.", show_alert=True)
        try:
            await callback.message.edit_reply_markup(reply_markup=force_sub_keyboard(unjoined))
        except TelegramBadRequest:
            pass


@user_router.callback_query(F.data == "pick:cancel")
async def cb_pick_cancel(callback: CallbackQuery) -> None:
    if not callback.from_user or not callback.message:
        return
    pending_selection.pop((callback.message.chat.id, callback.from_user.id), None)
    await callback.answer("Selection cancelled.")
    text = await _welcome_text(callback.from_user.first_name or "there")
    try:
        await callback.message.edit_text(
            text, reply_markup=start_keyboard(is_owner=is_owner(callback.from_user.id))
        )
    except TelegramBadRequest:
        pass


@user_router.callback_query(F.data.startswith("pick:"))
async def cb_pick_platform(callback: CallbackQuery, bot: Bot) -> None:
    if not callback.from_user or not callback.message:
        return
    unjoined = await get_unjoined_channels(bot, callback.from_user.id)
    if unjoined:
        await callback.answer("Please join the required channel(s) first.", show_alert=True)
        return

    platform = callback.data.split(":", 1)[1]
    if platform not in PLATFORM_LABELS:
        await callback.answer("Unknown platform.", show_alert=True)
        return

    settings = await get_all_settings()
    if settings.get(f"plat_{platform}", "1") != "1":
        await callback.answer("This platform is temporarily paused.", show_alert=True)
        return

    _set_pending(callback.message.chat.id, callback.from_user.id, platform)
    max_mb = settings.get("max_filesize_mb", "45")
    cap_p = YOUTUBE_MAX_HEIGHT if platform == "youtube" else OTHER_PLATFORMS_MAX_HEIGHT
    extra = ""
    if platform == "youtube":
        extra = " (Shorts links only)"
    elif platform == "facebook":
        extra = " (max 5 minutes length)"
    elif platform == "snapchat":
        extra = " (public Spotlight / Story links)"

    await callback.answer(f"Selected {PLATFORM_LABELS[platform]}")
    await callback.message.edit_text(
        f"{PLATFORM_LABELS[platform]} selected!\n\n"
        f"Send your public link now{extra} — max <b>{cap_p}p / {max_mb} MB</b>.",
        reply_markup=selected_platform_keyboard(),
    )


@user_router.message(F.text)
async def handle_link_message(message: Message, bot: Bot) -> None:
    if not message.from_user or not message.text or message.text.startswith("/"):
        return

    url = extract_url(message.text)
    if not url:
        return

    chat_id = message.chat.id
    user_id = message.from_user.id
    selected = _pop_pending(chat_id, user_id)

    if message.chat.type != "private" and not selected:
        return

    if is_regular_youtube_url(url):
        await message.reply("❌ Only <b>YouTube Shorts</b> (/shorts/) are supported—long YouTube videos are disabled.")
        return

    detected = detect_platform(url)
    platform = selected or detected
    if not platform:
        if selected:
            await message.reply("❌ That doesn't look like a supported video link.")
        return

    if selected and not validate_platform_url(url, selected):
        if detected:
            platform = detected
        else:
            await message.reply(f"❌ That doesn't look like a valid public <b>{PLATFORM_LABELS[selected]}</b> link.")
            return

    if not await _check_access(message, bot):
        return

    settings = await get_all_settings()
    await process_download(message, url, platform, settings)


async def process_download(message: Message, url: str, platform: str, settings: dict[str, str]) -> None:
    if not message.from_user:
        return
    uid = message.from_user.id

    if settings.get(f"plat_{platform}", "1") != "1" and not is_owner(uid):
        await message.reply(f"⚠️ {PLATFORM_LABELS[platform]} downloads are currently paused.")
        return

    use_bonus = False
    if not is_owner(uid):
        now = time.time()
        last = user_cooldowns.get(uid, 0.0)
        if now - last < USER_COOLDOWN_SECONDS:
            wait = int(USER_COOLDOWN_SECONDS - (now - last)) + 1
            await message.reply(f"⏳ Please wait {wait}s before your next download.")
            return

        allowed, source = await check_user_can_download(uid)
        if not allowed:
            ref_link = _referral_link(uid)
            await message.reply(
                f"🚦 <b>Daily Free Limit Reached!</b>\n\n"
                f"You've used your free daily downloads and have <b>0</b> bonus credits left.\n"
                f"Invite a friend to get <b>+{REFERRAL_BONUS_DOWNLOADS} bonus video downloads</b> "
                f"(valid on any platform)!\n\n"
                f"Your link: <code>{ref_link}</code>",
                reply_markup=limit_reached_keyboard(ref_link),
            )
            return
        use_bonus = (source == "bonus")
        user_cooldowns[uid] = now

    max_mb = min(int(settings.get("max_filesize_mb", "45")), 45)
    del_seconds = int(settings.get("auto_delete_seconds", "300"))
    del_mins = del_seconds // 60
    plat_label = PLATFORM_LABELS[platform]
    credit_note = " (used 1 referral credit)" if use_bonus else ""

    cache_key = normalize_cache_key(url, platform)
    cached = await get_cached_video(cache_key)

    # -------- 1. Instant 72-Hour Cache Hit --------
    if cached:
        status_msg = await message.reply(f"⚡ <b>Found in 72h Cache!</b> Sending {plat_label} video...")
        try:
            size_mb = cached["filesize"] / (1024 * 1024) if cached["filesize"] else 0.0
            size_str = f" ({size_mb:.1f} MB)" if size_mb > 0 else ""
            caption = (
                f"🎬 <b>{plat_label}</b>{size_str} • ⚡ <i>Instant Cache</i>{credit_note}\n"
                f"⚠️ <i>Auto-deletes in {del_mins} minutes — save it right away!</i>\n"
                f"⚡ Powered by <b>{BOT_NAME}</b>"
            )
            sent = await message.reply_video(
                video=cached["file_id"],
                caption=caption,
                duration=cached["duration"],
                width=cached["width"],
                height=cached["height"],
                supports_streaming=True,
            )
            await consume_download_quota(uid, platform, use_bonus=use_bonus)
            await schedule_deletion(sent.chat.id, sent.message_id, platform, del_seconds)
            try:
                await status_msg.delete()
            except TelegramBadRequest:
                pass
            return
        except TelegramBadRequest:
            # Stale file_id fallback -> re-download fresh
            await status_msg.edit_text(f"🔎 <b>Getting video info</b> from {plat_label}...")
    else:
        status_msg = await message.reply(f"🔎 <b>Getting video info</b> from {plat_label}...")

    # -------- 2. Live Download & Upload --------
    loop = asyncio.get_running_loop()
    tracker = LiveProgressTracker(status_msg, plat_label, loop)
    result = None

    try:
        async with download_semaphore:
            result = await download_video(
                url,
                platform,
                max_mb=max_mb,
                on_progress=tracker.update_from_thread,
            )

        size_mb = result.filesize / (1024 * 1024)
        caption = (
            f"🎬 <b>{plat_label}</b> ({size_mb:.1f} MB){credit_note}\n"
            f"⚠️ <i>Auto-deletes in {del_mins} minutes — save it right away!</i>\n"
            f"⚡ Powered by <b>{BOT_NAME}</b>"
        )

        upload_file = ProgressFSInputFile(result.file_path, tracker, result.filesize)
        sent = await message.reply_video(
            video=upload_file,
            caption=caption,
            duration=result.duration,
            width=result.width,
            height=result.height,
            supports_streaming=True,
        )

        # Save Telegram file_id in 72-hour cache (0 bytes disk usage!)
        if sent.video and sent.video.file_id:
            await save_cached_video(
                cache_key=cache_key,
                platform=platform,
                file_id=sent.video.file_id,
                filesize=result.filesize,
                duration=result.duration,
                width=result.width,
                height=result.height,
            )

        await consume_download_quota(uid, platform, use_bonus=use_bonus)
        await schedule_deletion(sent.chat.id, sent.message_id, platform, del_seconds)
        try:
            await status_msg.delete()
        except TelegramBadRequest:
            pass

    except (FileTooLargeError, DurationLimitError) as exc:
        await status_msg.edit_text(f"⚠️ {exc}")
    except (UnsupportedOrPrivateError, DownloadError) as exc:
        await status_msg.edit_text(f"❌ {exc}")
    except Exception as exc:
        logger.exception("Unhandled error during download: %s", exc)
        await status_msg.edit_text(
            f"❌ Something went wrong while processing your video.\nSupport: {OWNER_SUPPORT_USERNAME}"
        )
    finally:
        if result is not None:
            cleanup_job_dir(result.job_dir)


async def _send_deleted_notice(bot: Bot, chat_id: int, platform: str) -> None:
    del_mins = int(await get_setting("auto_delete_seconds") or "300") // 60
    plat_label = PLATFORM_LABELS.get(platform, "🎬 Video")
    caption = (
        f"🗑 <b>Video Auto-Deleted</b>\n\n"
        f"Your <b>{plat_label}</b> video was automatically deleted after <b>{del_mins} minutes</b>.\n"
        f"⚡ Need it again? Just resend the link — it stays in our <b>72-hour cache</b> for instant re-download!"
    )
    kb = deleted_notice_keyboard()

    cached_img_id = await get_setting("deleted_image_file_id")
    try:
        if cached_img_id:
            await bot.send_photo(chat_id=chat_id, photo=cached_img_id, caption=caption, reply_markup=kb)
            return
        if DELETED_IMAGE_PATH.is_file():
            sent = await bot.send_photo(
                chat_id=chat_id,
                photo=FSInputFile(DELETED_IMAGE_PATH),
                caption=caption,
                reply_markup=kb,
            )
            if sent.photo:
                await set_setting("deleted_image_file_id", sent.photo[-1].file_id)
            return
        await bot.send_message(chat_id=chat_id, text=caption, reply_markup=kb)
    except (TelegramBadRequest, TelegramForbiddenError):
        # Fallback if cached photo ID expired or user blocked bot
        if cached_img_id and DELETED_IMAGE_PATH.is_file():
            try:
                sent = await bot.send_photo(
                    chat_id=chat_id,
                    photo=FSInputFile(DELETED_IMAGE_PATH),
                    caption=caption,
                    reply_markup=kb,
                )
                if sent.photo:
                    await set_setting("deleted_image_file_id", sent.photo[-1].file_id)
            except Exception:
                pass


async def background_worker(bot: Bot) -> None:
    """Handles 5-min auto-delete (+ deleted banner notice), 72h cache cleanup, disk sweep, and auto-proxy checks."""
    last_sweep = 0.0
    last_proxy_check = 0.0
    while True:
        try:
            due = await pop_due_deletions(limit=50)
            for chat_id, message_id, platform in due:
                deleted_ok = False
                try:
                    await bot.delete_message(chat_id=chat_id, message_id=message_id)
                    deleted_ok = True
                except (TelegramBadRequest, TelegramForbiddenError):
                    pass
                if deleted_ok:
                    await _send_deleted_notice(bot, chat_id, platform)

            now = time.time()
            if now - last_sweep >= 300:
                removed = sweep_orphaned_files(max_age_seconds=600)
                expired = await purge_expired_cache()
                if removed or expired:
                    logger.info("Maintenance: swept %d temp items, purged %d expired cache.", removed, expired)
                last_sweep = now

            if now - last_proxy_check >= PROXY_CHECK_INTERVAL_SECONDS:
                last_proxy_check = now
                if (await get_setting("proxies_enabled")) == "1":
                    summary = await check_all_proxies()
                    if summary["removed"]:
                        removed_text = "\n".join(
                            f"• <code>{html.escape(mask_proxy(px))}</code>" for px in summary["removed"]
                        )
                        notice = (
                            f"🗑 <b>Auto-Removed Dead Proxies (≥{PROXY_MAX_FAILS} fails)</b>\n"
                            f"{removed_text}\n\n"
                            f"Remaining working: <b>{summary['ok']}</b>"
                        )
                        for oid in OWNER_IDS:
                            try:
                                await bot.send_message(chat_id=oid, text=notice)
                            except Exception:
                                pass
        except Exception as exc:
            logger.exception("Background worker error: %s", exc)

        await asyncio.sleep(15)


async def main() -> None:
    global BOT_USERNAME
    DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)
    await init_db()

    bot = Bot(
        token=BOT_TOKEN,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    me = await bot.get_me()
    BOT_USERNAME = me.username or ""
    await register_bot_commands(bot)

    dp = Dispatcher(storage=MemoryStorage())
    dp.include_router(admin_router)
    dp.include_router(user_router)

    worker_task = asyncio.create_task(background_worker(bot))
    logger.info(
        "%s (@%s) started | db=%s | yt<=%dp | other<=%dp | cache=72h",
        BOT_NAME,
        BOT_USERNAME,
        get_backend_name(),
        YOUTUBE_MAX_HEIGHT,
        OTHER_PLATFORMS_MAX_HEIGHT,
    )
    try:
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
    finally:
        worker_task.cancel()
        await bot.session.close()
        await close_db()


if __name__ == "__main__":
    asyncio.run(main())

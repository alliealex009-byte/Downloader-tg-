import asyncio
import html
import logging
import time
from typing import Optional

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
    DOWNLOAD_DIR,
    INITIAL_FORCE_URL,
    MAX_CONCURRENT_DOWNLOADS,
    OWNER_IDS,
    OWNER_SUPPORT_USERNAME,
    REFERRAL_BONUS_DOWNLOADS,
    USER_COOLDOWN_SECONDS,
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
    sweep_orphaned_files,
    validate_platform_url,
)
from keyboards import (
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
from storage import (
    check_user_can_download,
    close_db,
    consume_download_quota,
    get_all_settings,
    get_setting,
    get_user_status,
    init_db,
    is_user_banned,
    list_force_channels,
    pop_due_deletions,
    register_or_update_user,
    schedule_deletion,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
logger = logging.getLogger("url_downloader_bot")

user_router = Router()
download_semaphore = asyncio.Semaphore(MAX_CONCURRENT_DOWNLOADS)

# (chat_id, user_id) -> (platform, expires_at)
pending_selection: dict[tuple[int, int], tuple[str, float]] = {}
# user_id -> last download timestamp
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


def _referral_link(user_id: int) -> str:
    return f"https://t.me/{BOT_USERNAME}?start=ref_{user_id}"


async def register_bot_commands(bot: Bot) -> None:
    user_commands = [
        BotCommand(command="start", description="Main menu & welcome"),
        BotCommand(command="download", description="Download video from supported apps"),
        BotCommand(command="status", description="Check daily quota & bonus credits"),
        BotCommand(command="refer", description="Invite friends (+15 bonus videos each)"),
        BotCommand(command="platforms", description="Supported platforms & duration rules"),
        BotCommand(command="help", description="How to use, commands & limits"),
        BotCommand(command="support", description="Contact owner support"),
    ]
    await bot.set_my_commands(user_commands, scope=BotCommandScopeDefault())

    owner_commands = user_commands + [
        BotCommand(command="admin", description="Open Owner Control Panel"),
        BotCommand(command="stats", description="Live bot & server health dashboard"),
        BotCommand(command="broadcast", description="Broadcast message to all users"),
        BotCommand(command="fsub", description="Manage Force-Join channels"),
        BotCommand(command="settings", description="Live limits & auto-delete settings"),
        BotCommand(command="users", description="Ban, unban, lookup & add bonus credits"),
        BotCommand(command="cleandisk", description="Clean temporary downloads"),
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


# ---------------- Shared Screen Builders (Commands + Sub-Menus) ----------------

async def _welcome_text(first_name: str) -> str:
    settings = await get_all_settings()
    max_mb = settings.get("max_filesize_mb", "45")
    del_min = int(settings.get("auto_delete_seconds", "300")) // 60
    daily = int(settings.get("daily_limit", "5"))
    safe_name = html.escape(first_name or "there")
    return (
        f"⚡ <b>Welcome to {BOT_NAME}, {safe_name}!</b>\n\n"
        "Download public videos in the best quality in one tap:\n"
        "📸 <b>Instagram</b> — Reels & public videos\n"
        "▶️ <b>YouTube</b> — Shorts only\n"
        "📘 <b>Facebook</b> — Reels & videos (up to 5 min)\n"
        "📌 <b>Pinterest</b> — Video pins\n"
        "👻 <b>Snapchat</b> — Public Spotlight videos\n\n"
        f"🎁 <b>Free Quota:</b> {daily} free videos/day + <b>+{REFERRAL_BONUS_DOWNLOADS} bonus videos</b> per referral (all platforms)\n"
        f"📦 <b>Max Size:</b> {max_mb} MB | ⏱ <b>Auto-Delete:</b> {del_min} min\n"
        f"💬 <b>Support:</b> {OWNER_SUPPORT_USERNAME}\n\n"
        "Use the menu buttons below, run /download, or paste any supported link directly!"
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
        f"• 📸 <b>Instagram</b> ({_tag('instagram')}) — Public Reels & videos\n"
        f"• ▶️ <b>YouTube Shorts</b> ({_tag('youtube')}) — <code>/shorts/</code> only (long videos blocked)\n"
        f"• 📘 <b>Facebook</b> ({_tag('facebook')}) — Reels & videos up to <b>5 minutes</b>\n"
        f"• 📌 <b>Pinterest</b> ({_tag('pinterest')}) — Public video pins\n"
        f"• 👻 <b>Snapchat</b> ({_tag('snapchat')}) — Public Spotlight videos\n\n"
        f"📦 <b>Max File Size:</b> {max_mb} MB | 💎 Public posts only"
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
        "• /platforms — Check active platforms & duration rules\n"
        "• /support — Contact owner support\n\n"
        "<b>Rules & Limits:</b>\n"
        f"• Free daily quota: <b>{daily} videos/day</b> + <b>+{REFERRAL_BONUS_DOWNLOADS}</b> per referral\n"
        f"• Max size: <b>{max_mb} MB</b> | Auto-delete: <b>{del_min} minutes</b>\n"
        "• YouTube: <b>Shorts only</b> | Facebook: <b>≤ 5 minutes</b>\n"
        f"• Works in DMs & groups | Support: {OWNER_SUPPORT_USERNAME}"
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
    try:
        await callback.message.edit_text(
            text, reply_markup=start_keyboard(is_owner=is_owner(callback.from_user.id))
        )
    except TelegramBadRequest:
        pass


@user_router.callback_query(F.data == "menu:download")
async def cb_menu_download(callback: CallbackQuery, bot: Bot) -> None:
    if not callback.from_user or not callback.message:
        return
    unjoined = await get_unjoined_channels(bot, callback.from_user.id)
    if unjoined:
        await callback.answer("Please join the required channel(s) first.", show_alert=True)
        await callback.message.edit_text(
            "🔒 Please join our channel(s) first:", reply_markup=force_sub_keyboard(unjoined)
        )
        return
    settings = await get_all_settings()
    await callback.answer()
    try:
        await callback.message.edit_text(
            "👇 <b>Choose a platform to download from:</b>",
            reply_markup=platform_keyboard(settings),
        )
    except TelegramBadRequest:
        pass


@user_router.callback_query(F.data == "menu:status")
async def cb_menu_status(callback: CallbackQuery) -> None:
    if not callback.from_user or not callback.message:
        return
    uid = callback.from_user.id
    await callback.answer("Status refreshed!")
    try:
        await callback.message.edit_text(
            await _status_text(uid), reply_markup=status_keyboard(_referral_link(uid))
        )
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
    extra = ""
    if platform == "youtube":
        extra = " (Shorts links only)"
    elif platform == "facebook":
        extra = " (max 5 minutes length)"

    await callback.answer(f"Selected {PLATFORM_LABELS[platform]}")
    await callback.message.edit_text(
        f"{PLATFORM_LABELS[platform]} selected!\n\n"
        f"Send your public link now{extra} — max <b>{max_mb} MB</b>.",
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

    status_msg = await message.reply(f"⏳ Downloading from {PLATFORM_LABELS[platform]}...")

    result = None
    try:
        async with download_semaphore:
            result = await download_video(url, platform, max_mb=max_mb)

        await status_msg.edit_text("📤 Uploading video...")

        size_mb = result.filesize / (1024 * 1024)
        del_mins = del_seconds // 60
        credit_note = " (used 1 referral credit)" if use_bonus else ""
        caption = (
            f"🎬 <b>{PLATFORM_LABELS[platform]}</b> ({size_mb:.1f} MB){credit_note}\n"
            f"⚠️ <i>Auto-deletes in {del_mins} minutes — save it right away!</i>\n"
            f"⚡ Powered by <b>{BOT_NAME}</b>"
        )

        sent = await message.reply_video(
            video=FSInputFile(result.file_path),
            caption=caption,
            duration=result.duration,
            width=result.width,
            height=result.height,
            supports_streaming=True,
        )

        await consume_download_quota(uid, platform, use_bonus=use_bonus)
        await schedule_deletion(sent.chat.id, sent.message_id, del_seconds)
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


async def background_worker(bot: Bot) -> None:
    """Deletes expired Telegram videos and sweeps orphaned temp files."""
    last_sweep = 0.0
    while True:
        try:
            due = await pop_due_deletions(limit=50)
            for chat_id, message_id in due:
                try:
                    await bot.delete_message(chat_id=chat_id, message_id=message_id)
                except (TelegramBadRequest, TelegramForbiddenError):
                    pass

            now = time.time()
            if now - last_sweep >= 300:
                removed = sweep_orphaned_files(max_age_seconds=600)
                if removed:
                    logger.info("Swept %d orphaned temp items.", removed)
                last_sweep = now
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
    logger.info("%s (@%s) started | concurrency=%d", BOT_NAME, BOT_USERNAME, MAX_CONCURRENT_DOWNLOADS)
    try:
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
    finally:
        worker_task.cancel()
        await bot.session.close()
        await close_db()


if __name__ == "__main__":
    asyncio.run(main())

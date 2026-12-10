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

from config import BOT_NAME, DOWNLOAD_DIR, MAX_CONCURRENT_DOWNLOADS, OWNER_IDS
from downloader import sweep_orphaned_files
from keyboards import (
    admin_back_keyboard,
    admin_cancel_keyboard,
    admin_fsub_keyboard,
    admin_home_keyboard,
    admin_platforms_keyboard,
    admin_settings_keyboard,
    admin_stats_keyboard,
    admin_users_keyboard,
)
from storage import (
    add_bonus_credits,
    add_force_channel,
    get_all_settings,
    get_all_user_ids,
    get_dashboard_stats,
    get_setting,
    get_user_status,
    list_force_channels,
    remove_force_channel,
    set_setting,
    set_user_ban,
    toggle_setting,
)

admin_router = Router()


class AdminStates(StatesGroup):
    waiting_broadcast = State()
    waiting_fsub_add = State()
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
        "<code>/stats</code> • <code>/broadcast</code> • <code>/fsub</code> • "
        "<code>/settings</code> • <code>/users</code> • <code>/cleandisk</code>"
    )
    await _send_or_edit(target, text, admin_home_keyboard(settings))


async def _render_stats(target: Message | CallbackQuery) -> None:
    stats = await get_dashboard_stats()
    plats = stats["platforms"]
    health = _server_health_text()
    text = (
        f"📊 <b>{BOT_NAME} Dashboard</b>\n"
        f"• Total Users: <b>{stats['total_users']}</b> (Active 24h: <b>{stats['active_24h']}</b>)\n"
        f"• Banned Users: <b>{stats['banned_users']}</b>\n"
        f"• Total Downloads: <b>{stats['total_downloads']}</b>\n"
        f"• Total Referrals: <b>{stats['total_referrals']}</b>\n"
        f"• Pending Auto-Deletes: <b>{stats['pending_deletes']}</b>\n"
        f"• Concurrency Cap: <b>{MAX_CONCURRENT_DOWNLOADS}</b>\n\n"
        "🎬 <b>By Platform</b>\n"
        f"• 📸 Instagram: <b>{plats.get('instagram', 0)}</b>\n"
        f"• ▶️ YT Shorts: <b>{plats.get('youtube', 0)}</b>\n"
        f"• 📘 Facebook: <b>{plats.get('facebook', 0)}</b>\n"
        f"• 📌 Pinterest: <b>{plats.get('pinterest', 0)}</b>\n"
        f"• 👻 Snapchat: <b>{plats.get('snapchat', 0)}</b>\n\n"
        "🖥 <b>Server Health</b>\n"
        f"{health}"
    )
    await _send_or_edit(target, text, admin_stats_keyboard())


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
        "Max video size is capped at 45 MB. Referral bonus (+15 videos) applies on top of the free daily limit."
    )
    await _send_or_edit(target, text, admin_settings_keyboard(settings))


async def _render_users(target: Message | CallbackQuery) -> None:
    await _send_or_edit(
        target,
        "👤 <b>User & Credits Management</b>\nChoose an action from the sub-menu:",
        admin_users_keyboard(),
    )


# ---------------- Owner Slash Commands (Each Opens Its Sub-Menu) ----------------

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
    await message.reply(
        f"🧹 Cleaned <b>{removed}</b> temporary file(s) from disk.",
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
    await callback.answer(f"Cleaned {removed} temporary files.", show_alert=True)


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
        await message.reply("ℹ️ User not found in MongoDB.", reply_markup=admin_back_keyboard("adm:users"))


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
        await message.reply("ℹ️ User not found in MongoDB.", reply_markup=admin_back_keyboard("adm:users"))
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

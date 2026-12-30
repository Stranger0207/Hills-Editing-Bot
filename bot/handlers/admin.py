"""Admin panel handlers (private chat, restricted to configured admin IDs)."""

from __future__ import annotations

from html import escape
from urllib.parse import urlparse

from aiogram import Bot, F, Router
from aiogram.enums import ChatType
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import BaseFilter, Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message

from bot.config import Config, DEFAULT_ALLOW_TAG_CHANGE, TEAMS, TEAMS_BY_KEY
from bot.database import Database
from bot.keyboards import (
    admin_back_keyboard,
    admin_broadcast_back_to_preview_keyboard,
    admin_broadcast_preview_keyboard,
    admin_main_keyboard,
    admin_manual_target_keyboard,
    admin_pending_keyboard,
    admin_teams_keyboard,
    broadcast_message_keyboard,
)
from bot.services import MAX_TAG_LENGTH, apply_member_tag

MAX_BUTTON_TEXT_LENGTH = 64
ALLOWED_BUTTON_URL_SCHEMES = frozenset({"http", "https", "tg"})


def _normalize_button_url(raw: str) -> str | None:
    """Validate and normalize an inline button URL for Telegram."""
    url = raw.strip()
    if not url or any(ch.isspace() for ch in url):
        return None
    if url.lower().startswith(("t.me/", "telegram.me/", "www.")):
        url = f"https://{url}"
    parsed = urlparse(url)
    if parsed.scheme.lower() not in ALLOWED_BUTTON_URL_SCHEMES:
        return None
    if not parsed.netloc:
        return None
    if parsed.scheme.lower() in {"http", "https"} and "." not in parsed.netloc:
        return None
    return url


class AdminStates(StatesGroup):
    waiting_manual_user_id = State()
    waiting_custom_tag = State()
    waiting_log_topic_id = State()
    waiting_invite_link = State()
    waiting_broadcast_topic = State()
    waiting_broadcast_text = State()
    waiting_broadcast_btn_text = State()
    waiting_broadcast_btn_url = State()
    confirming_broadcast = State()


class IsAdminFilter(BaseFilter):
    """Allow updates only from users listed in ADMIN_IDS."""

    def __init__(self, admin_ids: frozenset[int]) -> None:
        self.admin_ids = admin_ids

    async def __call__(self, event: Message | CallbackQuery) -> bool:
        user = event.from_user
        return user is not None and user.id in self.admin_ids


async def _admin_home_text(db: Database, config: Config) -> tuple[str, bool]:
    allow_change = (
        await db.get_setting("allow_tag_change", DEFAULT_ALLOW_TAG_CHANGE)
    ) == "1"
    log_topic = await db.get_setting("log_topic_id", "off")
    invite_link = await db.get_setting("group_invite_link")
    if invite_link is None:
        invite_link = config.group_invite_link or "تنظیم نشده"
    elif invite_link == "":
        invite_link = "تنظیم نشده"

    text = (
        "🛠 <b>پنل مدیریت ربات Hills Editing Community</b>\n\n"
        f"• شناسه گروه: <code>{config.group_id}</code>\n"
        f"• تاپیک لاگ: <code>{escape(str(log_topic))}</code>\n"
        f"• تغییر گروه توسط کاربر: {'آزاد 🔓' if allow_change else 'قفل 🔒'}\n"
        f"• لینک دعوت: <code>{escape(invite_link)}</code>\n\n"
        "گزینه مورد نظر را انتخاب کنید:"
    )
    return text, allow_change


def create_admin_router(admin_ids: frozenset[int]) -> Router:
    """Create the admin panel router restricted to configured admin IDs."""
    router = Router(name="admin")
    admin_filter = IsAdminFilter(admin_ids)

    router.message.filter(F.chat.type == ChatType.PRIVATE, admin_filter)
    router.callback_query.filter(F.message.chat.type == ChatType.PRIVATE, admin_filter)

    @router.message(Command("admin"))
    async def cmd_admin(
        message: Message, state: FSMContext, db: Database, config: Config
    ) -> None:
        await state.clear()
        text, allow_change = await _admin_home_text(db, config)
        await message.answer(
            text, reply_markup=admin_main_keyboard(allow_change)
        )

    @router.callback_query(F.data == "admin:home")
    async def cb_admin_home(
        callback: CallbackQuery, state: FSMContext, db: Database, config: Config
    ) -> None:
        await state.clear()
        text, allow_change = await _admin_home_text(db, config)
        if callback.message is not None:
            await callback.message.edit_text(
                text, reply_markup=admin_main_keyboard(allow_change)
            )
        await callback.answer()

    @router.callback_query(F.data == "admin:stats")
    async def cb_admin_stats(callback: CallbackQuery, db: Database) -> None:
        stats = await db.get_stats()
        team_counts = stats.get("team_counts", {})
        lines = [
            "📊 <b>آمار کلی ربات</b>",
            "",
            f"• کل کاربران ثبت‌شده: <b>{stats.get('total_members', 0)}</b>",
            f"• کاربران دارای پیام در گروه: <b>{stats.get('messaged_members', 0)}</b>",
            f"• تگ‌های ثبت‌شده: <b>{stats.get('tagged_members', 0)}</b>",
            f"• در صف انتظار پیام: <b>{stats.get('pending_members', 0)}</b>",
            "",
            "<b>تفکیک گروه‌ها:</b>",
        ]
        for team in TEAMS:
            cnt = team_counts.get(team.key, 0)
            lines.append(f"• {team.label}: <b>{cnt}</b>")

        if callback.message is not None:
            await callback.message.edit_text(
                "\n".join(lines), reply_markup=admin_back_keyboard()
            )
        await callback.answer()

    @router.callback_query(F.data == "admin:teams")
    async def cb_admin_teams(callback: CallbackQuery) -> None:
        if callback.message is not None:
            await callback.message.edit_text(
                "👥 یکی از گروه‌ها را برای مشاهده اعضا انتخاب کنید:",
                reply_markup=admin_teams_keyboard(),
            )
        await callback.answer()

    @router.callback_query(F.data.startswith("admin:team:"))
    async def cb_admin_team_members(
        callback: CallbackQuery, db: Database
    ) -> None:
        team_key = callback.data.split(":", 2)[2] if callback.data else ""
        team = TEAMS_BY_KEY.get(team_key)
        if team is None:
            await callback.answer("گروه نامعتبر است.", show_alert=True)
            return

        members = await db.get_members_by_team(team_key, limit=40)
        lines = [f"👥 <b>اعضای گروه {team.label}</b> ({len(members)} مورد اخیر)", ""]
        if not members:
            lines.append("هنوز عضوی برای این گروه ثبت نشده است.")
        else:
            for idx, m in enumerate(members, start=1):
                status_icon = "✅" if m.get("tag_applied") else "⏳"
                name = escape(m.get("full_name") or "بدون‌نام")
                uname = f"@{escape(m['username'])}" if m.get("username") else "-"
                lines.append(
                    f"{idx}. {status_icon} {name} ({uname}) | <code>{m['user_id']}</code>"
                )

        if callback.message is not None:
            await callback.message.edit_text(
                "\n".join(lines), reply_markup=admin_teams_keyboard()
            )
        await callback.answer()

    @router.callback_query(F.data == "admin:pending")
    async def cb_admin_pending(callback: CallbackQuery, db: Database) -> None:
        pending = await db.get_pending_members(limit=30)
        lines = [f"⏳ <b>صف انتظار دریافت تگ</b> ({len(pending)} نفر)", ""]
        if not pending:
            lines.append("در حال حاضر کاربری در صف انتظار نیست.")
        else:
            for idx, m in enumerate(pending, start=1):
                name = escape(m.get("full_name") or "بدون‌نام")
                team_key = m.get("selected_team") or "-"
                team_label = (
                    TEAMS_BY_KEY[team_key].label
                    if team_key in TEAMS_BY_KEY
                    else team_key
                )
                lines.append(
                    f"{idx}. {name} | <code>{m['user_id']}</code> → {escape(team_label)}"
                )

        if callback.message is not None:
            await callback.message.edit_text(
                "\n".join(lines), reply_markup=admin_pending_keyboard(pending)
            )
        await callback.answer()

    @router.callback_query(F.data.startswith("admin:force_apply:"))
    async def cb_admin_force_apply(
        callback: CallbackQuery, bot: Bot, db: Database, config: Config
    ) -> None:
        raw_uid = callback.data.split(":", 2)[2] if callback.data else ""
        try:
            target_uid = int(raw_uid)
        except ValueError:
            await callback.answer("شناسه نامعتبر است.", show_alert=True)
            return

        member = await db.get_member(target_uid)
        if member is None or not member.get("selected_team"):
            await callback.answer("اطلاعات انتظار یافت نشد.", show_alert=True)
            return

        team_key = member["selected_team"]
        team = TEAMS_BY_KEY.get(team_key)
        if team is None:
            await callback.answer("گروه نامعتبر است.", show_alert=True)
            return

        ok, err = await apply_member_tag(
            bot=bot,
            db=db,
            config=config,
            user_id=target_uid,
            tag_text=team.tag,
            team_key=team.key,
            actor=f"admin:{callback.from_user.id}",
        )
        if not ok:
            await callback.answer(err[:180], show_alert=True)
            return

        await callback.answer("✅ تگ با موفقیت اعمال شد!", show_alert=True)
        await cb_admin_pending(callback, db)

    @router.callback_query(F.data == "admin:manual_tag")
    async def cb_admin_manual_tag(
        callback: CallbackQuery, state: FSMContext
    ) -> None:
        await state.set_state(AdminStates.waiting_manual_user_id)
        if callback.message is not None:
            await callback.message.edit_text(
                "🏷 آیدی عددی کاربر (<code>user_id</code>) را ارسال کنید:",
                reply_markup=admin_back_keyboard(),
            )
        await callback.answer()

    @router.message(AdminStates.waiting_manual_user_id)
    async def handle_manual_user_id(
        message: Message, state: FSMContext
    ) -> None:
        raw = (message.text or "").strip()
        try:
            target_uid = int(raw)
        except ValueError:
            await message.answer("❌ لطفاً یک آیدی عددی معتبر ارسال کنید.")
            return

        await state.clear()
        await message.answer(
            f"عملیات برای کاربر <code>{target_uid}</code> را انتخاب کنید:",
            reply_markup=admin_manual_target_keyboard(target_uid),
        )

    @router.callback_query(F.data.startswith("admin:setteam:"))
    async def cb_admin_set_team(
        callback: CallbackQuery, bot: Bot, db: Database, config: Config
    ) -> None:
        parts = (callback.data or "").split(":")
        if len(parts) != 4:
            await callback.answer("داده نامعتبر است.", show_alert=True)
            return
        target_uid = int(parts[2])
        team = TEAMS_BY_KEY.get(parts[3])
        if team is None:
            await callback.answer("گروه نامعتبر است.", show_alert=True)
            return

        ok, err = await apply_member_tag(
            bot=bot,
            db=db,
            config=config,
            user_id=target_uid,
            tag_text=team.tag,
            team_key=team.key,
            actor=f"admin:{callback.from_user.id}",
        )
        if ok:
            await callback.answer(f"✅ تگ {team.tag} ثبت شد.", show_alert=True)
        else:
            await callback.answer(err[:180], show_alert=True)

    @router.callback_query(F.data.startswith("admin:removetag:"))
    async def cb_admin_remove_tag(
        callback: CallbackQuery, bot: Bot, db: Database, config: Config
    ) -> None:
        target_uid = int((callback.data or "").split(":")[2])
        ok, err = await apply_member_tag(
            bot=bot,
            db=db,
            config=config,
            user_id=target_uid,
            tag_text="",
            team_key=None,
            actor=f"admin:{callback.from_user.id}",
        )
        if ok:
            await callback.answer("🗑 تگ کاربر حذف شد.", show_alert=True)
        else:
            await callback.answer(err[:180], show_alert=True)

    @router.callback_query(F.data.startswith("admin:customtag:"))
    async def cb_admin_custom_tag(
        callback: CallbackQuery, state: FSMContext
    ) -> None:
        target_uid = int((callback.data or "").split(":")[2])
        await state.set_state(AdminStates.waiting_custom_tag)
        await state.update_data(target_user_id=target_uid)
        if callback.message is not None:
            await callback.message.edit_text(
                f"✏️ متن تگ دلخواه برای <code>{target_uid}</code> را بفرستید "
                f"(حداکثر {MAX_TAG_LENGTH} کاراکتر، بدون ایموجی):",
                reply_markup=admin_back_keyboard(),
            )
        await callback.answer()

    @router.message(AdminStates.waiting_custom_tag)
    async def handle_custom_tag_text(
        message: Message,
        state: FSMContext,
        bot: Bot,
        db: Database,
        config: Config,
    ) -> None:
        data = await state.get_data()
        target_uid = int(data["target_user_id"])
        tag_text = (message.text or "").strip()

        ok, err = await apply_member_tag(
            bot=bot,
            db=db,
            config=config,
            user_id=target_uid,
            tag_text=tag_text,
            team_key=None,
            actor=f"admin:{message.from_user.id}",
        )
        await state.clear()
        if ok:
            await message.answer(
                f"✅ تگ <code>{escape(tag_text)}</code> برای کاربر <code>{target_uid}</code> ثبت شد.",
                reply_markup=admin_back_keyboard(),
            )
        else:
            await message.answer(err, reply_markup=admin_back_keyboard())

    @router.callback_query(F.data == "admin:log_topic")
    async def cb_admin_log_topic(
        callback: CallbackQuery, state: FSMContext
    ) -> None:
        await state.set_state(AdminStates.waiting_log_topic_id)
        if callback.message is not None:
            await callback.message.edit_text(
                "📌 آیدی عددی تاپیک لاگ را بفرستید:\n"
                "• عدد <code>0</code> برای تاپیک General\n"
                "• عبارت <code>off</code> برای غیرفعال کردن لاگ\n"
                "• یا دستور <code>/setlogtopic</code> را مستقیم داخل همان تاپیک در گروه ارسال کنید.",
                reply_markup=admin_back_keyboard(),
            )
        await callback.answer()

    @router.message(AdminStates.waiting_log_topic_id)
    async def handle_log_topic_input(
        message: Message, state: FSMContext, db: Database
    ) -> None:
        val = (message.text or "").strip().lower()
        if val != "off":
            try:
                int(val)
            except ValueError:
                await message.answer("❌ لطفاً عدد معتبر، 0 یا off ارسال کنید.")
                return

        await db.set_setting("log_topic_id", val)
        await state.clear()
        await message.answer(
            f"✅ تنظیم تاپیک لاگ ذخیره شد: <code>{escape(val)}</code>",
            reply_markup=admin_back_keyboard(),
        )

    @router.callback_query(F.data == "admin:invite_link")
    async def cb_admin_invite_link(
        callback: CallbackQuery, state: FSMContext
    ) -> None:
        await state.set_state(AdminStates.waiting_invite_link)
        if callback.message is not None:
            await callback.message.edit_text(
                "🔗 لینک دعوت گروه را ارسال کنید (یا برای حذف عبارت <code>clear</code> را بفرستید):",
                reply_markup=admin_back_keyboard(),
            )
        await callback.answer()

    @router.message(AdminStates.waiting_invite_link)
    async def handle_invite_link_input(
        message: Message, state: FSMContext, db: Database
    ) -> None:
        val = (message.text or "").strip()
        if val.lower() == "clear":
            await db.set_setting("group_invite_link", "")
            msg = "🗑 لینک دعوت پاک شد."
        else:
            await db.set_setting("group_invite_link", val)
            msg = f"✅ لینک دعوت ذخیره شد:\n<code>{escape(val)}</code>"

        await state.clear()
        await message.answer(msg, reply_markup=admin_back_keyboard())

    @router.callback_query(F.data == "admin:toggle_change")
    async def cb_admin_toggle_change(
        callback: CallbackQuery, db: Database, config: Config
    ) -> None:
        current = await db.get_setting("allow_tag_change", DEFAULT_ALLOW_TAG_CHANGE)
        new_val = "0" if current == "1" else "1"
        await db.set_setting("allow_tag_change", new_val)

        text, allow_change = await _admin_home_text(db, config)
        if callback.message is not None:
            await callback.message.edit_text(
                text, reply_markup=admin_main_keyboard(allow_change)
            )
        await callback.answer(
            "🔓 تغییر گروه آزاد شد." if new_val == "1" else "🔒 تغییر گروه قفل شد."
        )

    async def _send_broadcast_preview(
        target_message: Message, state: FSMContext
    ) -> bool:
        """Render the exact broadcast message preview followed by confirm/edit controls."""
        data = await state.get_data()
        topic_id = data.get("broadcast_topic_id")
        text = data.get("broadcast_text")
        buttons: list[dict[str, str]] = list(data.get("broadcast_buttons") or [])
        if topic_id is None or not text:
            await state.clear()
            await target_message.answer(
                "⚠️ اطلاعات پیام برای پیش‌نمایش پیدا نشد. لطفاً دوباره شروع کنید.",
                reply_markup=admin_back_keyboard(),
            )
            return False

        await state.set_state(AdminStates.confirming_broadcast)
        preview_markup = broadcast_message_keyboard(buttons)
        try:
            await target_message.answer(text, reply_markup=preview_markup)
        except TelegramAPIError as exc:
            await state.set_state(AdminStates.waiting_broadcast_text)
            await target_message.answer(
                f"⚠️ پیش‌نمایش پیام با خطا مواجه شد (لطفاً متن یا لینک‌ها را بررسی کنید):\n"
                f"<code>{escape(str(exc))}</code>\n\n"
                "📝 متن جدید پیام را ارسال کنید:",
                reply_markup=admin_back_keyboard(),
            )
            return False

        topic_label = "General (0)" if int(topic_id) == 0 else str(topic_id)
        control_text = (
            "👁 <b>پیش‌نمایش پیام آماده ارسال</b>\n\n"
            f"• تاپیک مقصد: <code>{escape(topic_label)}</code>\n"
            f"• دکمه‌های شیشه‌ای: <b>{len(buttons)}</b>\n\n"
            "پیام بالا دقیقاً به همین شکل در گروه ارسال می‌شود. می‌توانید دکمه شیشه‌ای لینک‌دار اضافه کنید یا ارسال را تایید نمایید:"
        )
        await target_message.answer(
            control_text,
            reply_markup=admin_broadcast_preview_keyboard(has_buttons=bool(buttons)),
        )
        return True

    @router.callback_query(F.data == "admin:broadcast")
    async def cb_admin_broadcast(
        callback: CallbackQuery, state: FSMContext
    ) -> None:
        await state.clear()
        await state.set_state(AdminStates.waiting_broadcast_topic)
        if callback.message is not None:
            await callback.message.edit_text(
                "📢 آیدی تاپیک مقصد را ارسال کنید (عدد <code>0</code> برای General):",
                reply_markup=admin_back_keyboard(),
            )
        await callback.answer()

    @router.message(AdminStates.waiting_broadcast_topic)
    async def handle_broadcast_topic(
        message: Message, state: FSMContext
    ) -> None:
        raw = (message.text or "").strip()
        try:
            topic_id = int(raw)
        except ValueError:
            await message.answer("❌ لطفاً آیدی عددی تاپیک (یا 0) را ارسال کنید.")
            return

        await state.update_data(
            broadcast_topic_id=topic_id,
            broadcast_text="",
            broadcast_buttons=[],
        )
        await state.set_state(AdminStates.waiting_broadcast_text)
        await message.answer(
            "📝 حالا متن پیام ارسالی به تاپیک را بفرستید:\n"
            "<i>(بعد از ارسال متن، می‌توانید دکمه شیشه‌ای لینک‌دار اضافه کنید و پیش‌نمایش را تایید نمایید.)</i>",
            reply_markup=admin_back_keyboard(),
        )

    @router.message(AdminStates.waiting_broadcast_text)
    async def handle_broadcast_text(
        message: Message, state: FSMContext
    ) -> None:
        raw_text = message.text or ""
        if not raw_text.strip():
            await message.answer("❌ متن پیام نمی‌تواند خالی باشد.")
            return

        text = (
            message.html_text
            if getattr(message, "entities", None)
            else raw_text
        )
        await state.update_data(broadcast_text=text)
        await _send_broadcast_preview(message, state)

    @router.callback_query(F.data == "admin:broadcast:add_btn")
    async def cb_broadcast_add_btn(
        callback: CallbackQuery, state: FSMContext
    ) -> None:
        data = await state.get_data()
        if not data.get("broadcast_text"):
            await callback.answer("⚠️ ابتدا متن پیام را وارد کنید.", show_alert=True)
            return

        await state.set_state(AdminStates.waiting_broadcast_btn_text)
        if callback.message is not None:
            await callback.message.edit_text(
                "🔤 متن روی دکمه شیشه‌ای را ارسال کنید (مثلاً: <code>مشاهده ویدیو</code> یا <code>ورود به کانال</code>):",
                reply_markup=admin_broadcast_back_to_preview_keyboard(),
            )
        await callback.answer()

    @router.message(AdminStates.waiting_broadcast_btn_text)
    async def handle_broadcast_btn_text(
        message: Message, state: FSMContext
    ) -> None:
        btn_text = (message.text or "").strip()
        if not btn_text:
            await message.answer("❌ متن دکمه نمی‌تواند خالی باشد.")
            return
        if len(btn_text) > MAX_BUTTON_TEXT_LENGTH:
            await message.answer(
                f"❌ متن دکمه نباید بیشتر از {MAX_BUTTON_TEXT_LENGTH} کاراکتر باشد."
            )
            return

        await state.update_data(pending_btn_text=btn_text)
        await state.set_state(AdminStates.waiting_broadcast_btn_url)
        await message.answer(
            f"🔗 حالا لینک (URL) دکمه «<b>{escape(btn_text)}</b>» را بفرستید:\n"
            "<i>مثال: https://t.me/your_channel یا https://example.com</i>",
            reply_markup=admin_broadcast_back_to_preview_keyboard(),
        )

    @router.message(AdminStates.waiting_broadcast_btn_url)
    async def handle_broadcast_btn_url(
        message: Message, state: FSMContext
    ) -> None:
        normalized_url = _normalize_button_url(message.text or "")
        if normalized_url is None:
            await message.answer(
                "❌ لینک معتبر نیست. لطفاً لینکی که با <code>https://</code>، <code>http://</code> یا <code>tg://</code> شروع می‌شود ارسال کنید."
            )
            return

        data = await state.get_data()
        btn_text = str(data.get("pending_btn_text") or "").strip()
        if not btn_text:
            await _send_broadcast_preview(message, state)
            return

        buttons: list[dict[str, str]] = list(data.get("broadcast_buttons") or [])
        buttons.append({"text": btn_text, "url": normalized_url})
        await state.update_data(broadcast_buttons=buttons, pending_btn_text=None)
        await _send_broadcast_preview(message, state)

    @router.callback_query(F.data == "admin:broadcast:clear_btns")
    async def cb_broadcast_clear_btns(
        callback: CallbackQuery, state: FSMContext
    ) -> None:
        await state.update_data(broadcast_buttons=[], pending_btn_text=None)
        if callback.message is not None:
            await _send_broadcast_preview(callback.message, state)
        await callback.answer("🗑 دکمه‌های شیشه‌ای حذف شدند.")

    @router.callback_query(F.data == "admin:broadcast:edit_text")
    async def cb_broadcast_edit_text(
        callback: CallbackQuery, state: FSMContext
    ) -> None:
        data = await state.get_data()
        if data.get("broadcast_topic_id") is None:
            await callback.answer("⚠️ نشست ارسال منقضی شده است.", show_alert=True)
            return

        await state.set_state(AdminStates.waiting_broadcast_text)
        if callback.message is not None:
            await callback.message.edit_text(
                "✏️ متن جدید پیام را ارسال کنید (دکمه‌های شیشه‌ای فعلی حفظ می‌شوند):",
                reply_markup=admin_broadcast_back_to_preview_keyboard(),
            )
        await callback.answer()

    @router.callback_query(F.data == "admin:broadcast:preview")
    async def cb_broadcast_back_preview(
        callback: CallbackQuery, state: FSMContext
    ) -> None:
        await state.update_data(pending_btn_text=None)
        if callback.message is not None:
            await _send_broadcast_preview(callback.message, state)
        await callback.answer()

    @router.callback_query(F.data == "admin:broadcast:cancel")
    async def cb_broadcast_cancel(
        callback: CallbackQuery, state: FSMContext, db: Database, config: Config
    ) -> None:
        await state.clear()
        text, allow_change = await _admin_home_text(db, config)
        if callback.message is not None:
            await callback.message.edit_text(
                text, reply_markup=admin_main_keyboard(allow_change)
            )
        await callback.answer("❌ ارسال پیام لغو شد.")

    @router.callback_query(F.data == "admin:broadcast:confirm")
    async def cb_broadcast_confirm(
        callback: CallbackQuery, state: FSMContext, bot: Bot, config: Config
    ) -> None:
        data = await state.get_data()
        topic_id = data.get("broadcast_topic_id")
        text = data.get("broadcast_text")
        buttons: list[dict[str, str]] = list(data.get("broadcast_buttons") or [])
        if topic_id is None or not text:
            await state.clear()
            await callback.answer("⚠️ پیامی برای ارسال آماده نیست.", show_alert=True)
            return

        await state.clear()
        reply_markup = broadcast_message_keyboard(buttons)
        try:
            await bot.send_message(
                chat_id=config.group_id,
                text=text,
                message_thread_id=int(topic_id) if int(topic_id) > 0 else None,
                reply_markup=reply_markup,
            )
        except TelegramAPIError as exc:
            if callback.message is not None:
                await callback.message.edit_text(
                    f"⚠️ ارسال پیام به تاپیک ناموفق بود: <code>{escape(str(exc))}</code>",
                    reply_markup=admin_back_keyboard(),
                )
            await callback.answer("❌ ارسال ناموفق بود.", show_alert=True)
            return

        btn_note = f" (با {len(buttons)} دکمه شیشه‌ای)" if buttons else ""
        if callback.message is not None:
            await callback.message.edit_text(
                f"✅ پیام{btn_note} با موفقیت به تاپیک <code>{int(topic_id)}</code> ارسال شد.",
                reply_markup=admin_back_keyboard(),
            )
        await callback.answer("✅ پیام ارسال شد!")

    return router

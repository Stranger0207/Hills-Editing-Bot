"""Automated tests for membership gating, pending/auto tag flow, constraints, and admin actions."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from aiogram.enums import ChatMemberStatus, ChatType
from aiogram.exceptions import TelegramBadRequest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import CallbackQuery, Chat, ChatMemberUpdated, Message, User

from bot.config import Config, TEAMS, TEAMS_BY_KEY
from bot.database import Database
from bot.handlers.admin import (
    AdminStates,
    _normalize_button_url,
    create_admin_router,
)
from bot.handlers.group import create_group_router
from bot.handlers.user import (
    NOT_MEMBER_TEXT,
    handle_private_start,
    handle_team_selection,
)
from bot.keyboards import teams_keyboard
from bot.services import MAX_TAG_LENGTH, apply_member_tag
from bot.welcome_messages import (
    WELCOME_MESSAGES,
    WELCOME_TAG_CTA,
    build_welcome_text,
)


def _make_user(user_id: int, username: str = "dev", full_name: str = "Dev User") -> User:
    return User(id=user_id, is_bot=False, first_name=full_name, username=username)


def _make_private_message(user: User, text: str = "/start") -> AsyncMock:
    msg = AsyncMock(spec=Message)
    msg.from_user = user
    msg.chat = Chat(id=user.id, type=ChatType.PRIVATE)
    msg.text = text
    msg.answer = AsyncMock()
    msg.edit_reply_markup = AsyncMock()
    return msg


def _make_callback(user: User, data: str) -> AsyncMock:
    cb = AsyncMock(spec=CallbackQuery)
    cb.from_user = user
    cb.data = data
    cb.message = _make_private_message(user)
    cb.answer = AsyncMock()
    return cb


@pytest_asyncio.fixture
async def db(tmp_path):
    database = Database(str(tmp_path / "test_hec.db"))
    await database.init()
    yield database
    await database.close()


@pytest.fixture
def config() -> Config:
    return Config(
        bot_token="123456:TEST",
        group_id=-1001234567890,
        admin_ids=frozenset({900001, 900002}),
        db_path=":memory:",
    )


def test_all_team_tags_follow_telegram_constraints():
    assert len(TEAMS) == 8
    for team in TEAMS:
        assert 1 <= len(team.tag) <= MAX_TAG_LENGTH
        assert team.tag.isascii()


@pytest.mark.asyncio
async def test_non_member_is_blocked_with_exact_message(db: Database, config: Config):
    bot = AsyncMock()
    bot.get_chat_member = AsyncMock(
        return_value=SimpleNamespace(status=ChatMemberStatus.LEFT)
    )
    user = _make_user(111111)
    msg = _make_private_message(user)

    await handle_private_start(msg, bot, db, config)

    msg.answer.assert_awaited_once()
    sent_text = msg.answer.call_args.args[0]
    assert sent_text == NOT_MEMBER_TEXT


@pytest.mark.asyncio
async def test_member_without_group_message_is_queued_then_auto_tagged_in_topic(
    db: Database, config: Config
):
    bot = AsyncMock()
    bot.get_chat_member = AsyncMock(
        return_value=SimpleNamespace(status=ChatMemberStatus.MEMBER)
    )
    bot.set_chat_member_tag = AsyncMock(return_value=True)
    bot.send_message = AsyncMock()

    user = _make_user(222222, username="ali", full_name="Ali")
    cb = _make_callback(user, "team:prime")

    # 1. Member selects Prime before sending any group message
    await handle_team_selection(cb, bot, db, config)

    bot.set_chat_member_tag.assert_not_awaited()
    reply_text = cb.message.answer.call_args.args[0]
    assert "تاییده" in reply_text
    assert "یک پیام توی گروه ارسال کنید" in reply_text

    stored = await db.get_member(user.id)
    assert stored is not None
    assert stored["selected_team"] == "prime"
    assert stored["tag_applied"] == 0
    assert stored["has_sent_message"] == 0

    # 2. Simulate member sending a message inside a forum topic (thread 42)
    group_router = create_group_router(config.group_id)
    group_handler = group_router.message.handlers[-1].callback

    group_msg = AsyncMock(spec=Message)
    group_msg.from_user = user
    group_msg.chat = Chat(id=config.group_id, type=ChatType.SUPERGROUP, is_forum=True)
    group_msg.message_thread_id = 42
    group_msg.text = "سلام بچه‌ها"
    group_msg.caption = None
    group_msg.photo = None
    group_msg.video = None
    group_msg.document = None
    group_msg.audio = None
    group_msg.voice = None
    group_msg.sticker = None
    group_msg.animation = None
    group_msg.video_note = None
    group_msg.poll = None
    group_msg.location = None
    group_msg.contact = None

    await group_handler(group_msg, bot, db, config)

    bot.set_chat_member_tag.assert_awaited_once_with(
        chat_id=config.group_id,
        user_id=user.id,
        tag=TEAMS_BY_KEY["prime"].tag,
    )
    bot.send_message.assert_awaited_once()
    dm_text = bot.send_message.call_args.kwargs["text"]
    assert "ثبت و تایید شد" in dm_text

    updated = await db.get_member(user.id)
    assert updated is not None
    assert updated["has_sent_message"] == 1
    assert updated["last_topic_id"] == 42
    assert updated["tag_applied"] == 1
    assert updated["tag_text"] == "Prime"


@pytest.mark.asyncio
async def test_member_who_already_messaged_gets_tagged_immediately(
    db: Database, config: Config
):
    bot = AsyncMock()
    bot.get_chat_member = AsyncMock(
        return_value=SimpleNamespace(status=ChatMemberStatus.MEMBER)
    )
    bot.set_chat_member_tag = AsyncMock(return_value=True)

    user = _make_user(333333, username="sara", full_name="Sara")
    await db.record_group_message(user.id, user.username, user.full_name, topic_id=7)

    cb = _make_callback(user, "team:davinci")
    await handle_team_selection(cb, bot, db, config)

    bot.set_chat_member_tag.assert_awaited_once_with(
        chat_id=config.group_id,
        user_id=user.id,
        tag="Davinci",
    )
    reply_text = cb.message.answer.call_args.args[0]
    assert "ثبت و تایید شد" in reply_text

    updated = await db.get_member(user.id)
    assert updated is not None
    assert updated["tag_applied"] == 1
    assert updated["tag_text"] == "Davinci"


@pytest.mark.asyncio
async def test_admin_stats_pending_and_tag_removal(db: Database, config: Config):
    bot = AsyncMock()
    bot.set_chat_member_tag = AsyncMock(return_value=True)

    await db.set_selected_team(444444, "u1", "User 1", "vanguard")
    await db.record_group_message(555555, "u2", "User 2", topic_id=10)
    await apply_member_tag(
        bot=bot,
        db=db,
        config=config,
        user_id=555555,
        tag_text="Legacy",
        team_key="legacy",
        actor="admin:900001",
    )

    stats = await db.get_stats()
    assert stats["total_members"] == 2
    assert stats["messaged_members"] == 1
    assert stats["tagged_members"] == 1
    assert stats["pending_members"] == 1

    pending = await db.get_pending_members()
    assert len(pending) == 1
    assert pending[0]["user_id"] == 444444

    # Remove tag via empty string
    ok, err = await apply_member_tag(
        bot=bot,
        db=db,
        config=config,
        user_id=555555,
        tag_text="",
        team_key=None,
        actor="admin:900001",
    )
    assert ok is True
    assert err == ""
    bot.set_chat_member_tag.assert_awaited_with(
        chat_id=config.group_id,
        user_id=555555,
        tag="",
    )
    cleared = await db.get_member(555555)
    assert cleared is not None
    assert cleared["tag_applied"] == 0
    assert cleared["selected_team"] is None


def test_welcome_messages_pool_has_100_unique_valid_entries():
    assert len(WELCOME_MESSAGES) == 100
    assert len(set(WELCOME_MESSAGES)) == 100
    forbidden_terms = ("Developer", "توسعه‌دهنده", "توسعه‌دهندگان", "برنامه‌نویس", "دولوپر", "کدنویسی", "HDC")
    for idx, template in enumerate(WELCOME_MESSAGES):
        assert template.count("{mention}") == 1, f"Template {idx} missing {{mention}}"
        assert "<" not in template and ">" not in template, (
            f"Template {idx} contains raw HTML brackets"
        )
        for term in forbidden_terms:
            assert term not in template, f"Template {idx} contains leftover term {term!r}"
        rendered = build_welcome_text(template, 123456, "Ali <Editor>", "alieditor")
        assert '<a href="tg://user?id=123456">Ali &lt;Editor&gt;</a>' in rendered
        assert rendered.endswith(WELCOME_TAG_CTA)


@pytest.mark.asyncio
async def test_pop_next_welcome_index_no_repeats_and_persists_across_restart(tmp_path):
    db_file = str(tmp_path / "welcome_deck.db")
    db1 = Database(db_file)
    await db1.init()
    first_batch = [await db1.pop_next_welcome_index(100) for _ in range(40)]
    await db1.close()

    db2 = Database(db_file)
    await db2.init()
    second_batch = [await db2.pop_next_welcome_index(100) for _ in range(60)]
    hundredth_index = second_batch[-1]
    next_cycle_first = await db2.pop_next_welcome_index(100)
    await db2.close()

    all_hundred = first_batch + second_batch
    assert len(all_hundred) == 100
    assert set(all_hundred) == set(range(100))
    assert 0 <= next_cycle_first < 100
    assert next_cycle_first != hundredth_index


def _get_group_join_handlers(group_id: int):
    router = create_group_router(group_id)
    new_members_handler = next(
        h.callback
        for h in router.message.handlers
        if h.callback.__name__ == "handle_new_chat_members"
    )
    chat_member_handler = next(
        h.callback
        for h in router.chat_member.handlers
        if h.callback.__name__ == "handle_chat_member_joined"
    )
    return new_members_handler, chat_member_handler


def _make_join_message(group_id: int, members: list[User], message_id: int = 1001) -> AsyncMock:
    msg = AsyncMock(spec=Message)
    msg.message_id = message_id
    msg.chat = Chat(id=group_id, type=ChatType.SUPERGROUP, is_forum=True)
    msg.new_chat_members = members
    msg.delete = AsyncMock()
    return msg


def _make_chat_member_event(group_id: int, user: User) -> AsyncMock:
    event = AsyncMock(spec=ChatMemberUpdated)
    event.chat = Chat(id=group_id, type=ChatType.SUPERGROUP, is_forum=True)
    event.new_chat_member = SimpleNamespace(user=user, status=ChatMemberStatus.MEMBER)
    return event


@pytest.mark.asyncio
async def test_new_chat_members_deletes_join_message_and_welcomes_in_general(
    db: Database, config: Config
):
    bot = AsyncMock()
    bot.get_me = AsyncMock(return_value=SimpleNamespace(username="hec_tag_bot"))
    bot.send_message = AsyncMock()

    new_members_handler, _ = _get_group_join_handlers(config.group_id)
    newcomer = _make_user(777001, username="reza_dev", full_name="Reza")
    join_msg = _make_join_message(config.group_id, [newcomer])

    await new_members_handler(join_msg, bot, db, config)

    join_msg.delete.assert_awaited_once()
    bot.send_message.assert_awaited_once()
    kwargs = bot.send_message.call_args.kwargs
    assert kwargs["chat_id"] == config.group_id
    assert kwargs.get("message_thread_id") is None
    assert '<a href="tg://user?id=777001">Reza</a>' in kwargs["text"]
    assert WELCOME_TAG_CTA in kwargs["text"]

    markup = kwargs["reply_markup"]
    assert markup is not None
    btn = markup.inline_keyboard[0][0]
    assert btn.text == "ورود به ربات 🤖"
    assert btn.url == "https://t.me/hec_tag_bot?start=welcome"


@pytest.mark.asyncio
async def test_join_deduplication_between_message_and_chat_member(
    db: Database, config: Config
):
    bot = AsyncMock()
    bot.get_me = AsyncMock(return_value=SimpleNamespace(username="hec_tag_bot"))
    bot.send_message = AsyncMock()

    # Case 1: new_chat_members arrives first, then chat_member
    new_members_handler, chat_member_handler = _get_group_join_handlers(config.group_id)
    user1 = _make_user(888001, username="nima", full_name="Nima")
    join_msg1 = _make_join_message(config.group_id, [user1], message_id=2001)
    cm_event1 = _make_chat_member_event(config.group_id, user1)

    await new_members_handler(join_msg1, bot, db, config)
    await chat_member_handler(cm_event1, bot, db, config)

    join_msg1.delete.assert_awaited_once()
    bot.send_message.assert_awaited_once()

    # Case 2: chat_member arrives first, then new_chat_members (still deletes join msg!)
    bot.send_message.reset_mock()
    user2 = _make_user(888002, username="mina", full_name="Mina")
    join_msg2 = _make_join_message(config.group_id, [user2], message_id=2002)
    cm_event2 = _make_chat_member_event(config.group_id, user2)

    await chat_member_handler(cm_event2, bot, db, config)
    await new_members_handler(join_msg2, bot, db, config)

    join_msg2.delete.assert_awaited_once()
    bot.send_message.assert_awaited_once()


@pytest.mark.asyncio
async def test_join_handles_delete_error_and_ignores_bots(
    db: Database, config: Config
):
    bot = AsyncMock()
    bot.get_me = AsyncMock(return_value=SimpleNamespace(username="hec_tag_bot"))
    bot.send_message = AsyncMock()

    new_members_handler, chat_member_handler = _get_group_join_handlers(config.group_id)
    human = _make_user(999001, username="parham", full_name="Parham")
    other_bot = User(id=999002, is_bot=True, first_name="HelperBot", username="helper_bot")

    join_msg = _make_join_message(config.group_id, [other_bot, human])
    join_msg.delete = AsyncMock(
        side_effect=TelegramBadRequest(method=AsyncMock(), message="message can't be deleted")
    )

    await new_members_handler(join_msg, bot, db, config)

    join_msg.delete.assert_awaited_once()
    bot.send_message.assert_awaited_once()
    assert "999001" in bot.send_message.call_args.kwargs["text"]

    # Bot joining via chat_member is also ignored
    bot.send_message.reset_mock()
    await chat_member_handler(_make_chat_member_event(config.group_id, other_bot), bot, db, config)
    bot.send_message.assert_not_awaited()


def test_normalize_button_url():
    assert _normalize_button_url("https://t.me/hills_edit") == "https://t.me/hills_edit"
    assert _normalize_button_url("t.me/hills_edit") == "https://t.me/hills_edit"
    assert _normalize_button_url("tg://resolve?domain=hills") == "tg://resolve?domain=hills"
    assert _normalize_button_url("javascript:alert(1)") is None
    assert _normalize_button_url("not a url") is None
    assert _normalize_button_url("https://localhost") is None


def _get_admin_handlers(admin_ids: frozenset[int]) -> dict[str, object]:
    router = create_admin_router(admin_ids)
    handlers: dict[str, object] = {}
    for h in router.message.handlers:
        handlers[h.callback.__name__] = h.callback
    for h in router.callback_query.handlers:
        handlers[h.callback.__name__] = h.callback
    return handlers


@pytest.mark.asyncio
async def test_admin_broadcast_with_link_button_preview_and_confirm(
    db: Database, config: Config
):
    admin = _make_user(900001, username="admin", full_name="Admin")
    storage = MemoryStorage()
    state = FSMContext(
        storage=storage,
        key=StorageKey(bot_id=1, chat_id=admin.id, user_id=admin.id),
    )
    handlers = _get_admin_handlers(config.admin_ids)
    bot = AsyncMock()
    bot.send_message = AsyncMock()

    # 1. Start broadcast flow
    cb_start = _make_callback(admin, "admin:broadcast")
    cb_start.message.edit_text = AsyncMock()
    await handlers["cb_admin_broadcast"](cb_start, state)
    assert await state.get_state() == AdminStates.waiting_broadcast_topic.state

    # 2. Enter topic ID
    topic_msg = _make_private_message(admin, "42")
    await handlers["handle_broadcast_topic"](topic_msg, state)
    assert await state.get_state() == AdminStates.waiting_broadcast_text.state

    # 3. Enter message text -> preview shown, NOT sent to group yet
    text_msg = _make_private_message(admin, "چالش جدید تدوین شروع شد!")
    text_msg.entities = None
    await handlers["handle_broadcast_text"](text_msg, state)
    assert await state.get_state() == AdminStates.confirming_broadcast.state
    bot.send_message.assert_not_awaited()
    assert text_msg.answer.await_count == 2
    assert text_msg.answer.call_args_list[0].args[0] == "چالش جدید تدوین شروع شد!"
    assert text_msg.answer.call_args_list[0].kwargs["reply_markup"] is None

    # 4. Click "Add inline link button"
    cb_add = _make_callback(admin, "admin:broadcast:add_btn")
    cb_add.message.edit_text = AsyncMock()
    await handlers["cb_broadcast_add_btn"](cb_add, state)
    assert await state.get_state() == AdminStates.waiting_broadcast_btn_text.state

    # 5. Enter button label
    btn_text_msg = _make_private_message(admin, "شرکت در چالش 🎬")
    await handlers["handle_broadcast_btn_text"](btn_text_msg, state)
    assert await state.get_state() == AdminStates.waiting_broadcast_btn_url.state

    # 6. Invalid URL is rejected without leaving state
    bad_url_msg = _make_private_message(admin, "invalid link")
    await handlers["handle_broadcast_btn_url"](bad_url_msg, state)
    assert await state.get_state() == AdminStates.waiting_broadcast_btn_url.state

    # 7. Valid URL updates preview with actual inline URL button
    good_url_msg = _make_private_message(admin, "t.me/hills_editing")
    await handlers["handle_broadcast_btn_url"](good_url_msg, state)
    assert await state.get_state() == AdminStates.confirming_broadcast.state
    bot.send_message.assert_not_awaited()
    assert good_url_msg.answer.await_count == 2
    preview_markup = good_url_msg.answer.call_args_list[0].kwargs["reply_markup"]
    assert preview_markup is not None
    assert preview_markup.inline_keyboard[0][0].text == "شرکت در چالش 🎬"
    assert preview_markup.inline_keyboard[0][0].url == "https://t.me/hills_editing"

    # 8. Confirm broadcast -> sent to target topic with inline button
    cb_confirm = _make_callback(admin, "admin:broadcast:confirm")
    cb_confirm.message.edit_text = AsyncMock()
    await handlers["cb_broadcast_confirm"](cb_confirm, state, bot, config)

    assert await state.get_state() is None
    bot.send_message.assert_awaited_once()
    sent_kwargs = bot.send_message.call_args.kwargs
    assert sent_kwargs["chat_id"] == config.group_id
    assert sent_kwargs["message_thread_id"] == 42
    assert sent_kwargs["text"] == "چالش جدید تدوین شروع شد!"
    sent_btn = sent_kwargs["reply_markup"].inline_keyboard[0][0]
    assert sent_btn.text == "شرکت در چالش 🎬"
    assert sent_btn.url == "https://t.me/hills_editing"


@pytest.mark.asyncio
async def test_admin_broadcast_cancel_and_clear_buttons(
    db: Database, config: Config
):
    admin = _make_user(900001, username="admin", full_name="Admin")
    storage = MemoryStorage()
    state = FSMContext(
        storage=storage,
        key=StorageKey(bot_id=1, chat_id=admin.id, user_id=admin.id),
    )
    handlers = _get_admin_handlers(config.admin_ids)
    bot = AsyncMock()
    bot.send_message = AsyncMock()

    await state.update_data(
        broadcast_topic_id=0,
        broadcast_text="اعلان مهم",
        broadcast_buttons=[{"text": "لینک", "url": "https://example.com"}],
    )

    # Clear buttons re-renders preview without markup
    cb_clear = _make_callback(admin, "admin:broadcast:clear_btns")
    await handlers["cb_broadcast_clear_btns"](cb_clear, state)
    assert cb_clear.message.answer.call_args_list[0].kwargs["reply_markup"] is None
    assert (await state.get_data())["broadcast_buttons"] == []

    # Cancel clears state and does not send message to group
    cb_cancel = _make_callback(admin, "admin:broadcast:cancel")
    cb_cancel.message.edit_text = AsyncMock()
    await handlers["cb_broadcast_cancel"](cb_cancel, state, db, config)
    assert await state.get_state() is None
    bot.send_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_member_cannot_change_tag_via_start_or_callback_after_selection(
    db: Database, config: Config
):
    bot = AsyncMock()
    bot.get_chat_member = AsyncMock(
        return_value=SimpleNamespace(status=ChatMemberStatus.MEMBER)
    )
    bot.set_chat_member_tag = AsyncMock(return_value=True)

    user = _make_user(610001, username="editor1", full_name="Editor One")
    await db.record_group_message(user.id, user.username, user.full_name, topic_id=1)

    # 1. Select Prime -> applied and inline keyboard removed
    cb1 = _make_callback(user, "team:prime")
    cb1.message.edit_reply_markup = AsyncMock()
    await handle_team_selection(cb1, bot, db, config)
    bot.set_chat_member_tag.assert_awaited_once_with(
        chat_id=config.group_id, user_id=user.id, tag="Prime"
    )
    cb1.message.edit_reply_markup.assert_awaited_once_with(reply_markup=None)

    # 2. Running /start again does NOT show team buttons
    start_msg = _make_private_message(user, "/start")
    await handle_private_start(start_msg, bot, db, config)
    start_msg.answer.assert_awaited_once()
    assert "reply_markup" not in start_msg.answer.call_args.kwargs
    assert "Prime" in start_msg.answer.call_args.args[0]

    # 3. Clicking an old team button cannot change the tag
    bot.set_chat_member_tag.reset_mock()
    cb2 = _make_callback(user, "team:vision")
    cb2.message.edit_reply_markup = AsyncMock()
    await handle_team_selection(cb2, bot, db, config)
    bot.set_chat_member_tag.assert_not_awaited()
    assert cb2.answer.call_args.kwargs.get("show_alert") is True
    assert (await db.get_member(user.id))["selected_team"] == "prime"

    # 4. Pending user (selected before sending a group msg) is also locked on /start
    pending_user = _make_user(610002, username="editor2", full_name="Editor Two")
    cb_pending = _make_callback(pending_user, "team:legacy")
    cb_pending.message.edit_reply_markup = AsyncMock()
    await handle_team_selection(cb_pending, bot, db, config)

    start_pending = _make_private_message(pending_user, "/start")
    await handle_private_start(start_pending, bot, db, config)
    assert "reply_markup" not in start_pending.answer.call_args.kwargs
    assert "Legacy" in start_pending.answer.call_args.args[0]

    cb_pending_change = _make_callback(pending_user, "team:davinci")
    cb_pending_change.message.edit_reply_markup = AsyncMock()
    await handle_team_selection(cb_pending_change, bot, db, config)
    assert (await db.get_member(pending_user.id))["selected_team"] == "legacy"

    # 5. If admin explicitly unlocks allow_tag_change="1", /start shows buttons again
    await db.set_setting("allow_tag_change", "1")
    start_unlocked = _make_private_message(user, "/start")
    await handle_private_start(start_unlocked, bot, db, config)
    assert start_unlocked.answer.call_args.kwargs.get("reply_markup") is not None


def test_teams_keyboard_has_premium_emojis_and_checkerboard_styles():
    expected_emojis = {
        "prime": "5884137579573421194",
        "davinci": "5884457477327562905",
        "infinity": "5884412255616900187",
        "dynasty": "5883975405903290700",
        "vanguard": "5884445756361811515",
        "legacy": "5884030158146381237",
        "aventra": "5884022616183809515",
        "vision": "5884099126731219427",
    }
    markup = teams_keyboard()
    assert len(markup.inline_keyboard) == 4
    expected_styles = [
        ["success", "primary"],
        ["primary", "success"],
        ["success", "primary"],
        ["primary", "success"],
    ]
    for row_idx, row in enumerate(markup.inline_keyboard):
        assert len(row) == 2
        for col_idx, btn in enumerate(row):
            team_key = btn.callback_data.split(":", 1)[1]
            assert btn.icon_custom_emoji_id == expected_emojis[team_key]
            assert btn.style == expected_styles[row_idx][col_idx]
            assert btn.text == TEAMS_BY_KEY[team_key].tag

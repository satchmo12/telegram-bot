import asyncio
import html
from datetime import datetime, timedelta
import logging
import random
import secrets
import time

from telegram import (
    Update,
    ChatPermissions,
    InlineKeyboardMarkup,
    InlineKeyboardButton,
)

from telegram.constants import ChatMemberStatus
from telegram.constants import ParseMode

from telegram.ext import (
    CallbackQueryHandler,
    ChatJoinRequestHandler,
    ChatMemberHandler,
    ContextTypes,
    CommandHandler,
    MessageHandler,
    filters,
)
from telegram.helpers import mention_html
from group.grouplist import load_users, save_users
from group.verification_challenge import (
    EMOJI_ORDER_LENGTH,
    create_emoji_order_challenge,
    emoji_order_keyboard,
    emoji_order_question,
)

from command_router import register_command
from utils import (
    BOT_ID,
    BOT_USER_FILE,
    GROUP_LIST_FILE,
    get_group_whitelist,
    delete_later,
    is_bot_admin,
    load_json,
    save_json,
)

# 验证记录：chat_id -> {user_id: 到期时间}
pending_verification = {}
# 映射用户 ID 到验证群 ID
override_chat_map = {}
# 数字验证题： (chat_id, user_id) -> {"answer": int, "options": set[int], "expires_at": datetime}
math_verification_challenges = {}
# 表情顺序验证题： (chat_id, user_id) -> {"answer": [...], "selected": [...], ...}
emoji_verification_challenges = {}
# Pending join requests have not joined the group yet, so they use their own
# short-lived verification state rather than the mute/unmute member state.
pending_join_request_verifications = {}
join_request_math_challenges = {}
join_request_emoji_challenges = {}

JOIN_VERIFICATION_METHODS = {
    "button": "✅ 单按钮验证",
    "numeric": "🧮 数字验证",
    "emoji_order": "😀 表情顺序验证",
}

VERIFICATION_TIMEOUT = timedelta(minutes=2)
JOIN_EVENT_DEDUP_SECONDS = 15
_recent_join_events = {}


def _is_new_member_join(old_status, new_status) -> bool:
    old_status = str(old_status or "").lower()
    new_status = str(new_status or "").lower()
    return old_status in {"left", "kicked"} and new_status in {
        "member",
        "restricted",
        "administrator",
        "creator",
        "owner",
    }


def _claim_join_event(chat_id: str, user_id: int) -> bool:
    """Avoid duplicate handling when both service and chat_member updates arrive."""
    now = time.monotonic()
    key = (str(chat_id), int(user_id))
    previous = _recent_join_events.get(key, 0.0)
    if previous and now - previous < JOIN_EVENT_DEDUP_SECONDS:
        return False
    _recent_join_events[key] = now
    if len(_recent_join_events) > 2000:
        cutoff = now - JOIN_EVENT_DEDUP_SECONDS
        for stale_key, timestamp in list(_recent_join_events.items()):
            if timestamp < cutoff:
                _recent_join_events.pop(stale_key, None)
    return True


async def _send_join_message(
    chat_id: str, text: str, context: ContextTypes.DEFAULT_TYPE, reply_markup=None
):
    return await context.bot.send_message(
        chat_id=int(chat_id),
        text=text,
        reply_markup=reply_markup,
        parse_mode=ParseMode.HTML,
    )


def _verification_key(chat_id, user_id: int) -> tuple[str, int]:
    return str(chat_id), int(user_id)


def _clear_pending_verification(chat_id, user_id: int):
    """Remove all in-memory state associated with a completed/expired verification."""
    chat_id = str(chat_id)
    user_id = int(user_id)
    pending_verification.get(chat_id, {}).pop(user_id, None)
    math_verification_challenges.pop(_verification_key(chat_id, user_id), None)
    emoji_verification_challenges.pop(_verification_key(chat_id, user_id), None)
    if override_chat_map.get(user_id) == chat_id:
        override_chat_map.pop(user_id, None)


def _is_verification_active(chat_id, user_id: int) -> bool:
    expires_at = pending_verification.get(str(chat_id), {}).get(int(user_id))
    return bool(expires_at and datetime.utcnow() <= expires_at)


def _clear_join_request_verification(chat_id, user_id: int):
    key = _verification_key(chat_id, user_id)
    pending_join_request_verifications.pop(key, None)
    join_request_math_challenges.pop(key, None)
    join_request_emoji_challenges.pop(key, None)


def _is_join_request_verification_active(chat_id, user_id: int) -> bool:
    expires_at = pending_join_request_verifications.get(
        _verification_key(chat_id, user_id)
    )
    return bool(expires_at and datetime.utcnow() <= expires_at)


def _numeric_question_and_options() -> tuple[str, int, list[int]]:
    """Create the common four-choice arithmetic question used by both flows."""
    if random.choice((True, False)):
        left = random.randint(1, 99)
        right = random.randint(1, 100 - left)
        operator = "+"
        answer = left + right
    else:
        left = random.randint(1, 100)
        right = random.randint(1, left)
        operator = "-"
        answer = left - right

    options = {answer}
    while len(options) < 4:
        options.add(random.randint(0, 100))
    result = list(options)
    random.shuffle(result)
    return f"{left} {operator} {right} = ?", answer, result


def _join_verification_method(group_config: dict) -> str:
    """Return the configured mode, preserving the old ``verify_math`` switch."""
    method = str((group_config or {}).get("verify_method") or "").strip()
    if method in JOIN_VERIFICATION_METHODS:
        return method
    return "numeric" if bool((group_config or {}).get("verify_math", False)) else "button"


def _create_math_challenge(chat_id, user_id: int, expires_at: datetime):
    """Create one addition/subtraction challenge whose operands and answer are 0..100."""
    question, answer, options = _numeric_question_and_options()

    chat_id = str(chat_id)
    user_id = int(user_id)
    challenge_token = secrets.token_hex(4)
    math_verification_challenges[_verification_key(chat_id, user_id)] = {
        "answer": answer,
        "options": set(options),
        "expires_at": expires_at,
        "token": challenge_token,
    }
    keyboard = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    str(option),
                    callback_data=(
                        f"verify_math|{chat_id}|{user_id}|{challenge_token}|{option}"
                    ),
                )
                for option in options[index : index + 2]
            ]
            for index in range(0, len(options), 2)
        ]
    )
    return question, keyboard


def _create_emoji_order_challenge(chat_id, user_id: int, expires_at: datetime):
    """Create the shared three-step emoji challenge for a new group member."""
    sequence, options, challenge_token = create_emoji_order_challenge()
    chat_id = str(chat_id)
    user_id = int(user_id)
    emoji_verification_challenges[_verification_key(chat_id, user_id)] = {
        "answer": sequence,
        "options": options,
        "selected": [],
        "expires_at": expires_at,
        "token": challenge_token,
    }
    keyboard = emoji_order_keyboard(
        options,
        lambda index: f"verify_emoji|{chat_id}|{user_id}|{challenge_token}|{index}",
    )
    return emoji_order_question(sequence, []), keyboard


def _create_join_request_math_challenge(chat_id, user_id: int, expires_at: datetime):
    question, answer, options = _numeric_question_and_options()
    chat_id = str(chat_id)
    user_id = int(user_id)
    challenge_token = secrets.token_hex(4)
    join_request_math_challenges[_verification_key(chat_id, user_id)] = {
        "answer": answer,
        "options": set(options),
        "expires_at": expires_at,
        "token": challenge_token,
    }
    keyboard = InlineKeyboardMarkup([
        [
            InlineKeyboardButton(
                str(option),
                callback_data=(
                    f"verify_request_math|{chat_id}|{user_id}|{challenge_token}|{option}"
                ),
            )
            for option in options[index : index + 2]
        ]
        for index in range(0, len(options), 2)
    ])
    return question, keyboard


def _create_join_request_emoji_challenge(chat_id, user_id: int, expires_at: datetime):
    sequence, options, challenge_token = create_emoji_order_challenge()
    chat_id = str(chat_id)
    user_id = int(user_id)
    join_request_emoji_challenges[_verification_key(chat_id, user_id)] = {
        "answer": sequence,
        "options": options,
        "selected": [],
        "expires_at": expires_at,
        "token": challenge_token,
    }
    keyboard = emoji_order_keyboard(
        options,
        lambda index: (
            f"verify_request_emoji|{chat_id}|{user_id}|{challenge_token}|{index}"
        ),
    )
    return emoji_order_question(sequence, []), keyboard


async def _restore_member_permissions(
    context: ContextTypes.DEFAULT_TYPE, chat_id, user_id: int
):
    """Restore the group default permissions after a member passes verification."""
    try:
        chat = await context.bot.get_chat(chat_id)
        permissions = chat.permissions
    except Exception as exc:
        logging.warning(
            "[入群验证] 获取群默认权限失败 chat=%s user=%s: %s",
            chat_id,
            user_id,
            exc,
        )
        permissions = None

    if permissions is None:
        permissions = ChatPermissions(
            can_send_messages=True,
            can_send_audios=True,
            can_send_documents=True,
            can_send_photos=True,
            can_send_videos=True,
            can_send_video_notes=True,
            can_send_voice_notes=True,
            can_send_polls=True,
            can_send_other_messages=True,
            can_add_web_page_previews=True,
            can_change_info=False,
            can_invite_users=True,
            can_pin_messages=False,
            can_manage_topics=False,
        )

    await context.bot.restrict_chat_member(
        chat_id=chat_id,
        user_id=user_id,
        permissions=permissions,
    )


async def _complete_verification(
    context: ContextTypes.DEFAULT_TYPE, chat_id, user_id: int
):
    await _restore_member_permissions(context, chat_id, user_id)
    _clear_pending_verification(chat_id, user_id)


async def _process_new_members(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    chat_id: str,
    members: list,
    *,
    source: str,
):
    members = [member for member in members if member and _claim_join_event(chat_id, member.id)]
    if not members:
        return

    group_config = get_group_whitelist(context).get(chat_id, {})
    welcome_msg_template = str(
        group_config.get("welcome_message") or "欢迎 {name} 🎉"
    )

    if not group_config.get("verify", False):
        if not bool(group_config.get("welcome", False)):
            return
        for member in members:
            try:
                welcome_msg = welcome_msg_template.format(
                    name=mention_html(member.id, member.full_name or "新成员"),
                    username=html.escape(f"@{member.username}") if member.username else "",
                    user_id=member.id,
                )
            except (KeyError, ValueError, IndexError):
                welcome_msg = (
                    f"欢迎 {mention_html(member.id, member.full_name or '新成员')} 🎉"
                )
            try:
                await _send_join_message(chat_id, welcome_msg, context)
                print(f"[入群欢迎] 已发送 chat={chat_id} user={member.id}")
            except Exception as exc:
                print(f"[入群欢迎] 发送失败 chat={chat_id} user={member.id}: {exc}")
        return

    bot_is_admin = await is_bot_admin(update, context)
    bot_username = (getattr(context.bot, "username", "") or "").strip().lstrip("@")
    if not bot_username:
        try:
            bot_username = (await context.bot.get_me()).username or ""
        except Exception as exc:
            print(f"[入群验证] 获取机器人用户名失败 chat={chat_id}: {exc}")

    for user in members:
        user_id = user.id
        keyboard = None
        if bot_username:
            verify_link = f"https://t.me/{bot_username}?start=verify_{user_id}"
            keyboard = InlineKeyboardMarkup(
                [[InlineKeyboardButton("✅ 点此私聊验证身份", url=verify_link)]]
            )

        if bot_is_admin:
            try:
                await context.bot.restrict_chat_member(
                    int(chat_id), user_id, permissions=ChatPermissions(can_send_messages=False)
                )
                pending_verification.setdefault(chat_id, {})[
                    user_id
                ] = datetime.utcnow() + VERIFICATION_TIMEOUT
                override_chat_map[user_id] = chat_id
                tip_msg = await _send_join_message(
                    chat_id,
                    f"👋 欢迎 {mention_html(user.id, user.full_name or '新成员')}！"
                    "请在 2 分钟内私聊我进行验证，否则将被移出群组。",
                    context,
                    reply_markup=keyboard,
                )
                asyncio.create_task(auto_kick_if_not_verified(chat_id, user_id, context))
                asyncio.create_task(delete_later(tip_msg, delay=60 * 2))
                continue
            except Exception as exc:
                print(f"[入群验证] 禁言失败 chat={chat_id} user={user_id}: {exc}")

        try:
            await _send_join_message(
                chat_id,
                f"👋 欢迎 {mention_html(user.id, user.full_name or '新成员')}！"
                "请点击下面按钮私聊我进行验证。",
                context,
                reply_markup=keyboard,
            )
        except Exception as exc:
            print(f"[入群验证] 欢迎提示发送失败 chat={chat_id} user={user_id}: {exc}")


async def handle_new_member_verify(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message or not update.message.new_chat_members or not update.effective_chat:
        return
    await _process_new_members(
        update,
        context,
        str(update.effective_chat.id),
        list(update.message.new_chat_members),
        source="new_chat_members",
    )


async def handle_chat_member_join(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Fallback for groups where Telegram does not deliver new_chat_members messages."""
    change = update.chat_member
    if not change or not change.chat or not _is_new_member_join(
        change.old_chat_member.status, change.new_chat_member.status
    ):
        return
    member = getattr(change.new_chat_member, "user", None)
    if not member or getattr(member, "is_bot", False):
        return
    await _process_new_members(
        update,
        context,
        str(change.chat.id),
        [member],
        source="chat_member",
    )


# /start 私聊入口
async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
 
    args = context.args
    user_id = update.effective_user.id
    user = update.effective_user

    # ✅ 记录用户到固定列表（只记录第一次出现的用户）
    users = load_json(BOT_USER_FILE) or {}
    uid = str(user.id)

    users[uid] = {
        "name": user.first_name or "",
        "username": user.username or "",
        "join_time": users.get(uid, {}).get("join_time", int(time.time())),
        "last_active": int(time.time()),
        "blocked": False
    }

    save_json(BOT_USER_FILE, users)

    # 私聊验证逻辑
    if args and args[0].startswith("verify_"):
        try:
            verify_id = int(args[0].split("_", 1)[1])
        except (IndexError, ValueError):
            await update.message.reply_text("⛔ 无效验证请求。")
            return

        if user_id != verify_id:
            await update.message.reply_text("⛔ 无效验证请求。")
            return

        chat_id = override_chat_map.get(user_id)
        if not chat_id or not _is_verification_active(chat_id, user_id):
            if chat_id:
                _clear_pending_verification(chat_id, user_id)
            await update.message.reply_text("⚠️ 验证已过期或无效。")
            return

        group_config = get_group_whitelist(context).get(str(chat_id), {})
        verification_method = _join_verification_method(group_config)
        if verification_method == "numeric":
            expires_at = pending_verification[str(chat_id)][user_id]
            question, keyboard = _create_math_challenge(chat_id, user_id, expires_at)
            await update.message.reply_text(
                f"🧮 请完成数字验证（100 以内加减法）\n\n题目：{question}\n请选择正确答案：",
                reply_markup=keyboard,
            )
            return
        if verification_method == "emoji_order":
            expires_at = pending_verification[str(chat_id)][user_id]
            question, keyboard = _create_emoji_order_challenge(
                chat_id, user_id, expires_at
            )
            await update.message.reply_text(
                "😀 请完成表情顺序验证\n\n"
                f"{question}\n\n请依次点击下方表情按钮：",
                reply_markup=keyboard,
            )
            return

        try:
            await _complete_verification(context, chat_id, user_id)
        except Exception as exc:
            logging.exception(
                "[入群验证] 解禁失败 chat=%s user=%s: %s", chat_id, user_id, exc
            )
            await update.message.reply_text("❌ 验证失败，请稍后重新点击验证链接。")
            return

        await update.message.reply_text("✅ 验证成功！你现在可以在群里正常发言了。")
        #  群提醒 关掉
        # await context.bot.send_message(
        #     chat_id,
        #     f"✅ 用户 [{update.effective_user.full_name}](tg://user?id={user_id}) 验证成功！",
        #     parse_mode="Markdown",
        # )
    else:
        pass
    
        # 普通 /start，显示机器人介绍
#         await update.message.reply_text(
#             """📖 机器人用法说明！
# 欢迎使用娱乐机器人！本机器人可以学习说话，不定时回复，帮助大家在群聊天中获得更多乐趣！
# 奴隶买卖，结婚系统，我的农场，我的牧场，我的花园，完成订单
# 成语接龙，五子棋，谁是卧底，牛牛排行榜
# 群管功能，广告拦截，频道转发，更多功能尽情期待
# 频道转发有两种模式: 1.添加一个小号，小号为自己频道的管理员，小号关注要搬运的频道。配置好搬运规则便可搬运
# 交流建议群 @iabc6 或私发机器人，机器人会联系开发者 @nuan12。"""
#         )


async def verify_math_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handle a private-chat answer to the optional numerical verification question."""
    query = update.callback_query
    if not query or not query.data or not query.from_user:
        return

    try:
        _, chat_id, target_user_id, challenge_token, selected_answer = query.data.split(
            "|", 4
        )
        target_user_id = int(target_user_id)
        selected_answer = int(selected_answer)
    except (TypeError, ValueError):
        await query.answer("验证题无效，请重新打开验证链接。", show_alert=True)
        return

    if query.from_user.id != target_user_id:
        await query.answer("这不是你的验证题。", show_alert=True)
        return

    if override_chat_map.get(target_user_id) != str(chat_id) or not _is_verification_active(
        chat_id, target_user_id
    ):
        _clear_pending_verification(chat_id, target_user_id)
        await query.answer("验证已过期或无效。", show_alert=True)
        return
    group_config = get_group_whitelist(context).get(str(chat_id), {})
    if _join_verification_method(group_config) != "numeric":
        _clear_pending_verification(chat_id, target_user_id)
        await query.answer("验证方式已变更，请重新打开验证链接。", show_alert=True)
        return

    challenge = math_verification_challenges.get(
        _verification_key(chat_id, target_user_id)
    )
    if (
        not isinstance(challenge, dict)
        or challenge.get("expires_at") is None
        or datetime.utcnow() > challenge["expires_at"]
    ):
        _clear_pending_verification(chat_id, target_user_id)
        await query.answer("验证已过期，请重新打开验证链接。", show_alert=True)
        return

    if challenge.get("token") != challenge_token:
        await query.answer("这道题已失效，请使用最新题目作答。", show_alert=True)
        return

    if selected_answer not in challenge.get("options", set()):
        _clear_pending_verification(chat_id, target_user_id)
        await query.answer("验证已过期，请重新打开验证链接。", show_alert=True)
        return

    if selected_answer != challenge.get("answer"):
        await query.answer("答案不正确，请重新选择。", show_alert=True)
        return

    try:
        await _complete_verification(context, chat_id, target_user_id)
    except Exception as exc:
        logging.exception(
            "[入群验证] 数字验证解禁失败 chat=%s user=%s: %s",
            chat_id,
            target_user_id,
            exc,
        )
        await query.answer("验证失败，请稍后再试。", show_alert=True)
        return

    await query.answer("验证成功！")
    try:
        await query.edit_message_text("✅ 验证成功！你现在可以在群里正常发言了。")
    except Exception:
        await context.bot.send_message(
            chat_id=target_user_id,
            text="✅ 验证成功！你现在可以在群里正常发言了。",
        )


async def verify_emoji_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handle one click in the private emoji-order join verification."""
    query = update.callback_query
    if not query or not query.data or not query.from_user:
        return

    try:
        _, chat_id, target_user_id, challenge_token, selected_index = query.data.split(
            "|", 4
        )
        target_user_id = int(target_user_id)
        selected_index = int(selected_index)
    except (TypeError, ValueError):
        await query.answer("验证题无效，请重新打开验证链接。", show_alert=True)
        return

    if query.from_user.id != target_user_id:
        await query.answer("这不是你的验证题。", show_alert=True)
        return
    if override_chat_map.get(target_user_id) != str(chat_id) or not _is_verification_active(
        chat_id, target_user_id
    ):
        _clear_pending_verification(chat_id, target_user_id)
        await query.answer("验证已过期或无效。", show_alert=True)
        return
    group_config = get_group_whitelist(context).get(str(chat_id), {})
    if _join_verification_method(group_config) != "emoji_order":
        _clear_pending_verification(chat_id, target_user_id)
        await query.answer("验证方式已变更，请重新打开验证链接。", show_alert=True)
        return

    challenge = emoji_verification_challenges.get(
        _verification_key(chat_id, target_user_id)
    )
    if (
        not isinstance(challenge, dict)
        or challenge.get("expires_at") is None
        or datetime.utcnow() > challenge["expires_at"]
        or challenge.get("token") != challenge_token
    ):
        _clear_pending_verification(chat_id, target_user_id)
        await query.answer("验证已过期，请重新打开验证链接。", show_alert=True)
        return

    options = challenge.get("options")
    sequence = challenge.get("answer")
    selected = challenge.get("selected")
    if (
        not isinstance(options, list)
        or not isinstance(sequence, list)
        or not isinstance(selected, list)
        or not 0 <= selected_index < len(options)
        or len(sequence) != EMOJI_ORDER_LENGTH
        or len(selected) >= len(sequence)
    ):
        _clear_pending_verification(chat_id, target_user_id)
        await query.answer("验证已过期，请重新打开验证链接。", show_alert=True)
        return

    emoji = options[selected_index]
    if emoji != sequence[len(selected)]:
        expires_at = pending_verification[str(chat_id)][target_user_id]
        question, keyboard = _create_emoji_order_challenge(
            chat_id, target_user_id, expires_at
        )
        await query.answer("表情顺序不正确，已生成新题目。", show_alert=True)
        return await query.edit_message_text(
            "😀 请完成表情顺序验证\n\n"
            f"{question}\n\n请依次点击下方表情按钮：",
            reply_markup=keyboard,
        )

    selected.append(emoji)
    if len(selected) < len(sequence):
        question = emoji_order_question(sequence, selected)
        keyboard = emoji_order_keyboard(
            options,
            lambda index: f"verify_emoji|{chat_id}|{target_user_id}|{challenge_token}|{index}",
        )
        await query.answer(f"正确，已完成 {len(selected)}/{len(sequence)}")
        return await query.edit_message_text(
            "😀 请完成表情顺序验证\n\n"
            f"{question}\n\n请依次点击下方表情按钮：",
            reply_markup=keyboard,
        )

    try:
        await _complete_verification(context, chat_id, target_user_id)
    except Exception as exc:
        logging.exception(
            "[入群验证] 表情验证解禁失败 chat=%s user=%s: %s",
            chat_id,
            target_user_id,
            exc,
        )
        await query.answer("验证失败，请稍后再试。", show_alert=True)
        return

    await query.answer("验证成功！")
    try:
        await query.edit_message_text("✅ 验证成功！你现在可以在群里正常发言了。")
    except Exception:
        await context.bot.send_message(
            chat_id=target_user_id,
            text="✅ 验证成功！你现在可以在群里正常发言了。",
        )


# 自动踢出未验证用户
async def auto_kick_if_not_verified(chat_id, user_id, context):
    await asyncio.sleep(120)  # 等 2 分钟
    expire = pending_verification.get(chat_id, {}).get(user_id)
    if expire and datetime.utcnow() > expire:
        try:
            await context.bot.ban_chat_member(chat_id, user_id)

            # await context.bot.send_message(
            #     chat_id, f"🚫 用户 {user_id} 未及时验证，已被移出群组。"
            # )
        except:
            pass
        finally:
            _clear_pending_verification(chat_id, user_id)


async def handle_user_left(update: Update, context: ContextTypes.DEFAULT_TYPE):
    return
    left_user = update.message.left_chat_member
    from_user = update.message.from_user

    chat_id = str(update.effective_chat.id)
    user_id = left_user.id

    # 如果被踢的是机器人自己，直接跳过
    if left_user.id == BOT_ID:
        return

    if user_id == from_user.id:
        # 用户主动退出
        await update.message.reply_text(f"👋 用户 {left_user.full_name} 自行退出群组。")
    else:
        #
        await update.message.reply_text(
            f"⚠️ 用户 {left_user.full_name} 被 {from_user.full_name}移出群组！"
        )


# 开关验证功能
@register_command("设置欢迎词")
async def set_welcome(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = str(update.effective_chat.id)

    # 检查用户是否为管理员
    member = await update.effective_chat.get_member(update.effective_user.id)
    if member.status not in ["administrator", "creator"]:
        await update.message.reply_text("❌ 只有管理员才能设置欢迎词。")
        return

    if not context.args:
        await update.message.reply_text(
            "❌ 用法: /setwelcome 欢迎词内容，可以使用 {name} 代表新成员的名字"
        )
        return

    welcome_text = " ".join(context.args)

    # 按群 ID 保存欢迎词
    group_whitelist = get_group_whitelist(context)
    if chat_id not in group_whitelist:
        group_whitelist[chat_id] = {}
    group_whitelist[chat_id]["welcome_message"] = welcome_text
    save_json(GROUP_LIST_FILE, group_whitelist)

    await update.message.reply_text(
        f"✅ 群 {chat_id} 的欢迎词已更新为:\n{welcome_text}"
    )

async def handle_join_request(update: Update, context: ContextTypes.DEFAULT_TYPE):
    request = update.chat_join_request
    if not request:
        return
    user = request.from_user
    chat = request.chat
    group_cfg = get_group_whitelist(context).get(str(chat.id), {})
    if not isinstance(group_cfg, dict) or not bool(group_cfg.get("join_request_enabled", False)):
        return

    # A join request can only be actioned while the bot is an administrator.
    try:
        bot_member = await context.bot.get_chat_member(chat.id, context.bot.id)
        if bot_member.status not in {ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.OWNER}:
            return
    except Exception as exc:
        print(f"入群申请处理跳过：无法确认机器人管理员权限 chat={chat.id}: {exc}")
        return

    # 按钮 callback_data 带 chat_id + user_id
    keyboard = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    "✅ 点击验证加入群", callback_data=f"verify_group|{chat.id}|{user.id}"
                )
            ]
        ]
    )

    try:
        await context.bot.send_message(
            chat_id=user.id,
            text=f"欢迎申请加入 {chat.title} 👋\n\n请点击下方按钮完成验证。",
            reply_markup=keyboard,
        )
  
    except Exception as e:
        pass


# ---------- 2️⃣ 用户点击按钮 ----------
async def _approve_join_request(
    context: ContextTypes.DEFAULT_TYPE, chat_id: int, user
):
    """Approve one verified join request and retain the normal member record."""
    bot_member = await context.bot.get_chat_member(chat_id, context.bot.id)
    if bot_member.status not in {ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.OWNER}:
        raise PermissionError("机器人不是群管理员，无法批准申请。")
    await context.bot.approve_chat_join_request(chat_id=chat_id, user_id=user.id)

    users = load_users(chat_id)
    uid = str(user.id)
    existing = users.get(uid, {}) if isinstance(users.get(uid, {}), dict) else {}
    users[uid] = {
        "full_name": user.full_name,
        "username": user.username,
        "username_history": existing.get("username_history", []),
        "join_time": int(time.time()),
        "last_seen": int(time.time()),
    }
    save_users(chat_id, users)


async def verify_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not query or not query.data or not query.from_user:
        return

    try:
        _, chat_id_str, user_id_str = query.data.split("|")
        chat_id = int(chat_id_str)
        user_id = int(user_id_str)
    except (TypeError, ValueError):
        return await query.answer("验证请求无效。", show_alert=True)

    if query.from_user.id != user_id:
        return await query.answer("这不是你的入群验证。", show_alert=True)

    try:
        group_cfg = get_group_whitelist(context).get(str(chat_id), {})
        if not isinstance(group_cfg, dict) or not bool(group_cfg.get("join_request_enabled", False)):
            return await query.edit_message_text("❌ 入群申请处理功能已关闭。")
        method = _join_verification_method(group_cfg)
        if method == "button":
            await _approve_join_request(context, chat_id, query.from_user)
            await query.answer("验证成功！")
            return await query.edit_message_text("✅ 验证成功，已批准入群。")

        expires_at = datetime.utcnow() + VERIFICATION_TIMEOUT
        pending_join_request_verifications[_verification_key(chat_id, user_id)] = expires_at
        if method == "numeric":
            question, keyboard = _create_join_request_math_challenge(
                chat_id, user_id, expires_at
            )
            await query.answer()
            return await query.edit_message_text(
                "🧮 请完成数字验证（100 以内加减法）\n\n"
                f"题目：{question}\n请选择正确答案：",
                reply_markup=keyboard,
            )
        if method == "emoji_order":
            question, keyboard = _create_join_request_emoji_challenge(
                chat_id, user_id, expires_at
            )
            await query.answer()
            return await query.edit_message_text(
                "😀 请完成表情顺序验证\n\n"
                f"{question}\n\n请依次点击下方表情按钮：",
                reply_markup=keyboard,
            )
        return await query.answer("验证方式无效。", show_alert=True)
    except PermissionError as exc:
        return await query.edit_message_text(f"❌ {exc}")
    except Exception as exc:
        logging.exception("入群申请验证处理失败 chat=%s user=%s: %s", chat_id, user_id, exc)
        await query.answer("审核失败，请稍后重试。", show_alert=True)


async def _complete_join_request_verification(query, context, chat_id, user_id: int):
    try:
        await _approve_join_request(context, int(chat_id), query.from_user)
    except PermissionError as exc:
        await query.answer(str(exc), show_alert=True)
        return False
    except Exception as exc:
        logging.exception(
            "入群申请验证批准失败 chat=%s user=%s: %s", chat_id, user_id, exc
        )
        await query.answer("批准入群失败，请稍后重试。", show_alert=True)
        return False
    _clear_join_request_verification(chat_id, user_id)
    await query.answer("验证成功！")
    await query.edit_message_text("✅ 验证成功，已批准入群。")
    return True


async def verify_request_math_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not query or not query.data or not query.from_user:
        return
    try:
        _, chat_id, target_user_id, challenge_token, selected_answer = query.data.split(
            "|", 4
        )
        target_user_id, selected_answer = int(target_user_id), int(selected_answer)
    except (TypeError, ValueError):
        return await query.answer("验证题无效，请重新开始验证。", show_alert=True)
    if query.from_user.id != target_user_id:
        return await query.answer("这不是你的验证题。", show_alert=True)
    group_cfg = get_group_whitelist(context).get(str(chat_id), {})
    if (
        not isinstance(group_cfg, dict)
        or not bool(group_cfg.get("join_request_enabled", False))
        or _join_verification_method(group_cfg) != "numeric"
    ):
        _clear_join_request_verification(chat_id, target_user_id)
        return await query.answer("验证方式已变更或功能已关闭。", show_alert=True)
    if not _is_join_request_verification_active(chat_id, target_user_id):
        _clear_join_request_verification(chat_id, target_user_id)
        return await query.answer("验证已过期，请重新开始验证。", show_alert=True)
    challenge = join_request_math_challenges.get(
        _verification_key(chat_id, target_user_id)
    )
    if (
        not isinstance(challenge, dict)
        or challenge.get("token") != challenge_token
        or challenge.get("expires_at") is None
        or datetime.utcnow() > challenge["expires_at"]
        or selected_answer not in challenge.get("options", set())
    ):
        _clear_join_request_verification(chat_id, target_user_id)
        return await query.answer("验证已过期，请重新开始验证。", show_alert=True)
    if selected_answer != challenge.get("answer"):
        return await query.answer("答案不正确，请重新选择。", show_alert=True)
    await _complete_join_request_verification(query, context, chat_id, target_user_id)


async def verify_request_emoji_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not query or not query.data or not query.from_user:
        return
    try:
        _, chat_id, target_user_id, challenge_token, selected_index = query.data.split(
            "|", 4
        )
        target_user_id, selected_index = int(target_user_id), int(selected_index)
    except (TypeError, ValueError):
        return await query.answer("验证题无效，请重新开始验证。", show_alert=True)
    if query.from_user.id != target_user_id:
        return await query.answer("这不是你的验证题。", show_alert=True)
    group_cfg = get_group_whitelist(context).get(str(chat_id), {})
    if (
        not isinstance(group_cfg, dict)
        or not bool(group_cfg.get("join_request_enabled", False))
        or _join_verification_method(group_cfg) != "emoji_order"
    ):
        _clear_join_request_verification(chat_id, target_user_id)
        return await query.answer("验证方式已变更或功能已关闭。", show_alert=True)
    if not _is_join_request_verification_active(chat_id, target_user_id):
        _clear_join_request_verification(chat_id, target_user_id)
        return await query.answer("验证已过期，请重新开始验证。", show_alert=True)
    challenge = join_request_emoji_challenges.get(
        _verification_key(chat_id, target_user_id)
    )
    options = challenge.get("options") if isinstance(challenge, dict) else None
    sequence = challenge.get("answer") if isinstance(challenge, dict) else None
    selected = challenge.get("selected") if isinstance(challenge, dict) else None
    if (
        not isinstance(challenge, dict)
        or challenge.get("token") != challenge_token
        or challenge.get("expires_at") is None
        or datetime.utcnow() > challenge["expires_at"]
        or not isinstance(options, list)
        or not isinstance(sequence, list)
        or not isinstance(selected, list)
        or not 0 <= selected_index < len(options)
        or len(sequence) != EMOJI_ORDER_LENGTH
        or len(selected) >= len(sequence)
    ):
        _clear_join_request_verification(chat_id, target_user_id)
        return await query.answer("验证已过期，请重新开始验证。", show_alert=True)

    emoji = options[selected_index]
    if emoji != sequence[len(selected)]:
        expires_at = pending_join_request_verifications[
            _verification_key(chat_id, target_user_id)
        ]
        question, keyboard = _create_join_request_emoji_challenge(
            chat_id, target_user_id, expires_at
        )
        await query.answer("表情顺序不正确，已生成新题目。", show_alert=True)
        return await query.edit_message_text(
            "😀 请完成表情顺序验证\n\n"
            f"{question}\n\n请依次点击下方表情按钮：",
            reply_markup=keyboard,
        )

    selected.append(emoji)
    if len(selected) < len(sequence):
        keyboard = emoji_order_keyboard(
            options,
            lambda index: (
                f"verify_request_emoji|{chat_id}|{target_user_id}|{challenge_token}|{index}"
            ),
        )
        await query.answer(f"正确，已完成 {len(selected)}/{len(sequence)}")
        return await query.edit_message_text(
            "😀 请完成表情顺序验证\n\n"
            f"{emoji_order_question(sequence, selected)}\n\n请依次点击下方表情按钮：",
            reply_markup=keyboard,
        )
    await _complete_join_request_verification(query, context, chat_id, target_user_id)


# 注册
def register_verification_handlers(app):

    app.add_handler(ChatJoinRequestHandler(handle_join_request))
    app.add_handler(CallbackQueryHandler(verify_callback, pattern=r"^verify_group\|"))
    app.add_handler(CallbackQueryHandler(verify_math_callback, pattern=r"^verify_math\|"))
    app.add_handler(CallbackQueryHandler(verify_emoji_callback, pattern=r"^verify_emoji\|"))
    app.add_handler(CallbackQueryHandler(verify_request_math_callback, pattern=r"^verify_request_math\|"))
    app.add_handler(CallbackQueryHandler(verify_request_emoji_callback, pattern=r"^verify_request_emoji\|"))

    app.add_handler(
        MessageHandler(filters.StatusUpdate.NEW_CHAT_MEMBERS, handle_new_member_verify),
        # 与邀请统计（group=10）和用户记录（group=12）分开，避免同组内
        # 第一个匹配的 MessageHandler 截获入群欢迎事件。
        group=11,
    )
    app.add_handler(
        ChatMemberHandler(
            handle_chat_member_join,
            chat_member_types=ChatMemberHandler.CHAT_MEMBER,
        ),
        group=12,
    )

    app.add_handler(
        MessageHandler(filters.StatusUpdate.LEFT_CHAT_MEMBER, handle_user_left)
    )
    app.add_handler(CommandHandler("start", start_command))

    # 命令处理器
    app.add_handler(CommandHandler("setwelcome", set_welcome))

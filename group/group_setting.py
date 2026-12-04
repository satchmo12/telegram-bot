import asyncio
import csv
import io
import html
import json
import os
import re
import time
from typing import Optional

from telegram import ChatPermissions, InlineKeyboardButton, InlineKeyboardMarkup, MessageEntity, Update
from telegram.error import Forbidden, RetryAfter
from telegram.ext import (
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
    ApplicationHandlerStop,
)

from command_router import FEATURE_FRIENDS, FEATURE_NIUNIU, register_command
from feature_flags import is_feature_enabled
from game.points_lottery_core import (
    LOTTERY_COST_MAX,
    LOTTERY_COST_MIN,
    add_prize as add_points_lottery_prize,
    delete_prize as delete_points_lottery_prize,
    get_group_points_lottery,
    get_points_lottery_config,
    get_prize as get_points_lottery_prize,
    list_prizes as list_points_lottery_prizes,
    update_prize as update_points_lottery_prize,
)
from group.points_rules import (
    CHECKIN_POINTS_AMOUNT_MAX,
    CHECKIN_POINTS_AMOUNT_MIN,
    POINTS_DROP_AMOUNT_MAX,
    POINTS_DROP_AMOUNT_MIN,
    POINTS_DROP_FIXED_ITEMS_MAX,
    POINTS_DROP_PROBABILITY_MAX,
    POINTS_DROP_PROBABILITY_MIN,
    INVITE_POINTS_AMOUNT_MAX,
    INVITE_POINTS_AMOUNT_MIN,
    INVITE_POINTS_DAILY_LIMIT_MAX,
    INVITE_POINTS_DAILY_LIMIT_MIN,
    TALK_POINTS_AMOUNT_MAX,
    TALK_POINTS_AMOUNT_MIN,
    TALK_POINTS_DAILY_LIMIT_MAX,
    TALK_POINTS_DAILY_LIMIT_MIN,
    TALK_POINTS_MIN_LENGTH_MAX,
    TALK_POINTS_MIN_LENGTH_MIN,
    get_checkin_points_config,
    get_invite_points_config,
    get_points_drop_config,
    get_talk_points_config,
)
from group.ai_group_reply import (
    get_global_ai_reply_config,
    save_global_ai_reply_config,
)
from group.event_lottery import open_lottery_creator
from group.points_auction import open_auction_creator
from group.points_title import (
    ENABLED_KEY as POINTS_TITLES_ENABLED_KEY,
    MAX_LEVELS as POINTS_TITLES_MAX_LEVELS,
    MAX_TITLE_LENGTH as POINTS_TITLE_MAX_LENGTH,
    RULES_KEY as POINTS_TITLES_RULES_KEY,
    normalize_title_levels,
    resync_known_members,
    title_ranges_overlap,
    title_text_is_valid,
)
from group.group_logger import refresh_tracked_group_memberships
from group.grouplist import load_users
from group.talk_lottery_settings import (
    STAGE_TRIGGER_RATE,
    handle_callback as _handle_talk_lottery_callback,
    handle_text as _handle_talk_lottery_text,
    open_settings_panel as _open_talk_lottery_settings_panel,
)
from game.talk_lottery_core import list_prizes as list_talk_lottery_prizes
from info.economy import clean_point, change_points, get_all_users
from info.storage import group_info_exists, load_group_info
from admin_permissions import has_admin_permission

from utils import (
    GROUP_LIST_FILE,
    bot_now,
    get_bot_timezone,
    get_group_whitelist,
    is_bot_owner,
    is_super_admin,
    load_json,
    safe_reply,
    save_json,
)
from channel.channel_force import (
    get_force_subscribe_targets,
    is_private_force_subscribe_target,
    parse_force_subscribe_targets,
    set_force_subscribe_invite_link,
    set_force_subscribe_targets,
    unmute_force_subscribe_chat,
)
from forward.message_forward import (
    build_message_payload,
    send_message_payload as _send_message_payload,
)
from inline_button_settings import (
    MAX_INLINE_BUTTONS,
    apply_per_row_layout,
    build_reply_markup,
    button_api_kwargs,
    button_at,
    layout_description,
    layout_detail_keyboard,
    layout_overview_keyboard,
    layout_swap_keyboard,
    move_button,
    normalize_buttons,
    parse_button_lines,
    set_button_row_mode,
    swap_buttons,
)

CALLBACK_PREFIX = "gcfg"
FORCE_SUBSCRIBE_FILE = "config_data/force_subscribe.json"
GLOBAL_AD_PUSH_FILE = "data/global_ad_push.json"
AD_PUSH_MESSAGE_KEY = "ad_push_message"
GLOBAL_AD_PUSH_MESSAGE_KEY = "global_ad_push_message"
TOGGLE_FIELDS = [
    ("bot_enabled", "启用机器人"),
    ("custom_qa_enabled", "自定义问答"),
    ("voice_reply_enabled", "语音回复"),
    ("verify", "身份验证"),
    ("join_request_enabled", "处理入群申请"),
    ("welcome", "入群欢迎"),
    ("silent", "隐私模式"),
    ("ad_filter", "广告拦截"),
    ("recommend", "群推荐"),
    ("name_change_notice", "用户名变更提示"),
    ("invite_approval_enabled", "邀请审核"),
    ("online_baby_auto_enabled", "在线宝宝定时调用"),
    ("teacher_auto_enabled", "老师定时调用"),
]
GAME_TOGGLE_FIELDS = [
    ("chengyu_game", "成语接龙"),
    (FEATURE_NIUNIU, "牛牛游戏"),
    ("manor", "庄园系统"),
    (FEATURE_FRIENDS, "群好友功能"),
]
GAME_TOGGLE_KEYS = {item[0] for item in GAME_TOGGLE_FIELDS}


LOTTERY_TOGGLE_FIELDS = [
    ("points_lottery_enabled", "积分抽奖"),
    ("talk_points_enabled", "发言积分"),
    ("checkin_points_enabled", "签到积分"),
    ("invite_points_enabled", "邀请积分"),
    ("points_drop_enabled", "积分掉落"),
    ("invite_username_enabled", "无用户名不加积分"),
]

TALK_LOTTERY_TOGGLE_FIELDS = [
    ("talk_lottery_enabled", "发言抽奖"),
]

LOTTERY_TOGGLE_KEYS = {item[0] for item in LOTTERY_TOGGLE_FIELDS}
BOT_ADMIN_REQUIRED_FIELDS = {
    "verify",
    "join_request_enabled",
    "media_private_view_enabled",
    "ad_filter",
    "spam_limit",
    "force_subscribe",
    "force_subscribe_new_only",
}

JOIN_VERIFICATION_METHODS = {
    "button": "✅ 单按钮验证",
    "numeric": "🧮 数字验证",
    "emoji_order": "😀 表情顺序验证",
}
ONLINE_BABY_MIN_INTERVAL = 1
ONLINE_BABY_MAX_INTERVAL = 1440
ONLINE_BABY_DEFAULT_INTERVAL = 30
TEACHER_MIN_INTERVAL = 1
TEACHER_MAX_INTERVAL = 1440
TEACHER_DEFAULT_INTERVAL = 30
TEACHER_AUTO_PARAMETER_MAX_LENGTH = 100
AD_FILTER_KICK_LIMIT_MIN = 1
AD_FILTER_KICK_LIMIT_MAX = 100
AD_FILTER_KICK_LIMIT_DEFAULT = 3
AI_REPLY_PROBABILITY_MIN = 0
AI_REPLY_PROBABILITY_MAX = 100
AI_REPLY_MAX_PER_HOUR_MIN = 1
AI_REPLY_MAX_PER_HOUR_MAX = 10000
AI_REPLY_MIN_INTERVAL_SEC_MIN = 0
AI_REPLY_MIN_INTERVAL_SEC_MAX = 3600
AI_REPLY_DELAY_SEC_MIN = 0
AI_REPLY_DELAY_SEC_MAX = 300
AI_REPLY_STYLE_MAX_LENGTH = 240
DEFAULT_AI_REPLY_DELAY_MIN_SEC = 2
DEFAULT_AI_REPLY_DELAY_MAX_SEC = 8
AD_PUSH_MIN_INTERVAL = 5
AD_PUSH_MAX_INTERVAL = 1440
MANAGE_CHECK_CACHE_TTL_SEC = 60
# Group-close (lock) settings are stored with each group in GROUP_LIST_FILE.
GROUP_LOCK_COMMAND_DEFAULT = "锁群"
GROUP_UNLOCK_COMMAND_DEFAULT = "解锁群"
GROUP_LOCK_MESSAGE_DEFAULT = "🔒 本群已关闭，暂时禁止成员发言。"
GROUP_UNLOCK_MESSAGE_DEFAULT = "🔓 本群已解锁，成员现在可以正常发言。"
GROUP_LOCK_TIME_DEFAULT = "00:00"
GROUP_UNLOCK_TIME_DEFAULT = "08:00"
GROUP_LOCK_SCHEDULER_INTERVAL_SECONDS = 60
GROUP_LOCK_PERMISSION_FIELDS = (
    "can_send_messages",
    "can_send_audios",
    "can_send_documents",
    "can_send_photos",
    "can_send_videos",
    "can_send_video_notes",
    "can_send_voice_notes",
    "can_send_polls",
    "can_send_other_messages",
    "can_add_web_page_previews",
    "can_change_info",
    "can_invite_users",
    "can_pin_messages",
    "can_manage_topics",
)
GROUP_LOCK_TEXT_STAGES = frozenset({
    "group_lock_command",
    "group_unlock_command",
    "group_lock_message",
    "group_unlock_message",
    "group_lock_schedule",
})
GROUP_LIST_PAGE_SIZE = 10
FROZEN_ACCOUNT_SCAN_KEY = "group_setting_frozen_account_scan"
FROZEN_ACCOUNT_SCAN_MAX_AGE_SECONDS = 10 * 60
# The Bot API does not consistently expose an ``is_deleted`` field.  For
# deleted/frozen accounts it normally exposes one of these display names instead.
FROZEN_ACCOUNT_DISPLAY_NAMES = frozenset({
    "deleted account",
    "deactivated account",
    "已注销账户",
    "已删除账户",
    "账号已注销",
    "账户已注销",
})
FROZEN_SCAN_REQUEST_INTERVAL_SECONDS = 0.08
# Before per-bot data isolation was introduced, group member records were stored
# in this shared directory.  Retain it as a read-only scan source so a bot does
# not lose all previously recorded members (and therefore miss deleted accounts)
# merely because its records have since moved to data/<bot name>/group_users/.
LEGACY_SHARED_GROUP_USER_DIR = os.path.join("data", "group_users")



def _is_group_chat(update: Update) -> bool:
    chat_type = (
        (update.effective_chat.type or "").lower() if update.effective_chat else ""
    )
    return chat_type in {"group", "supergroup"}


def _is_group_feature_enabled(context: ContextTypes.DEFAULT_TYPE) -> bool:
    return is_feature_enabled(context.application, "group")


def _is_current_bot_owner(context: ContextTypes.DEFAULT_TYPE, user_id: int) -> bool:
    try:
        return int(user_id) == int(context.application.bot_data.get("owner_id", 0))
    except Exception:
        return is_bot_owner(user_id)


def _private_chat_url(context: ContextTypes.DEFAULT_TYPE) -> str:
    username = getattr(context.bot, "username", "") or ""
    return f"https://t.me/{username}" if username else ""


def _add_group_url(context: ContextTypes.DEFAULT_TYPE) -> str:
    username = getattr(context.bot, "username", "") or ""
    return f"https://t.me/{username}?startgroup=true" if username else ""


def _group_title(chat_id: str, cfg: dict) -> str:
    title = (cfg or {}).get("title", "") or (cfg or {}).get("username", "")
    return title or f"群 {chat_id}"


def _bot_is_still_in_group(cfg: dict) -> bool:
    """Return whether a persisted group belongs to the current bot.

    ``bot_in_group`` is written as a boolean by the membership handler.  Treat a
    missing value, or legacy string values such as ``"false"``, as not present:
    showing a stale group is worse than hiding a group until Telegram confirms a
    new join event.
    """
    if not isinstance(cfg, dict):
        return False
    value = cfg.get("bot_in_group", False)
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return value is True or value == 1


def _get_force_channels(chat_id: str) -> list[str]:
    return get_force_subscribe_targets(chat_id)


def _set_force_channels(chat_id: str, targets) -> None:
    set_force_subscribe_targets(chat_id, targets)


def _get_force_channel(chat_id: str) -> str:
    """Compatibility helper for old call sites that only display one target."""
    return "、".join(_get_force_channels(chat_id))


def _set_force_channel(chat_id: str, channel_username: str):
    _set_force_channels(chat_id, [channel_username] if channel_username else [])


def _mark_force_subscribe_set_ts(chat_id: str, ts: Optional[int] = None):
    data = load_json(GROUP_LIST_FILE)
    if not isinstance(data, dict):
        data = {}
    cfg = data.get(chat_id, {})
    if not isinstance(cfg, dict):
        cfg = {}
    cfg["force_subscribe_set_ts"] = int(ts or time.time())
    data[chat_id] = cfg
    save_json(GROUP_LIST_FILE, data)


def _toggle_text(enabled: bool) -> str:
    return "✅ 开启" if enabled else "🚫 关闭"


def _group_lock_value(cfg: dict, key: str, default: str = "") -> str:
    return str((cfg or {}).get(key) or default).strip()


def _normalize_group_lock_command(value: str) -> str:
    command = str(value or "").strip()
    if command.startswith("/"):
        command = command[1:].strip()
    if "@" in command:
        command = command.split("@", 1)[0].strip()
    return command


def _normalize_group_lock_time(value: str) -> Optional[str]:
    matched = re.fullmatch(r"(\d{1,2}):(\d{2})", str(value or "").strip())
    if not matched:
        return None
    hour, minute = int(matched.group(1)), int(matched.group(2))
    if minute > 59 or hour > 24 or (hour == 24 and minute != 0):
        return None
    return f"{hour:02d}:{minute:02d}"


def _group_lock_time_minutes(value: str) -> Optional[int]:
    normalized = _normalize_group_lock_time(value)
    if not normalized:
        return None
    hour, minute = (int(part) for part in normalized.split(":"))
    return (0 if hour == 24 else hour) * 60 + minute


def _parse_group_lock_schedule(value: str) -> Optional[tuple[str, str]]:
    parts = [item for item in re.split(r"[\s,，、~～至\-]+", str(value or "").strip()) if item]
    if len(parts) != 2:
        return None
    lock_time = _normalize_group_lock_time(parts[0])
    unlock_time = _normalize_group_lock_time(parts[1])
    if not lock_time or not unlock_time:
        return None
    if _group_lock_time_minutes(lock_time) == _group_lock_time_minutes(unlock_time):
        return None
    return lock_time, unlock_time


def _is_group_lock_schedule_locked(lock_time: str, unlock_time: str, minute_of_day: int) -> bool:
    """Whether a daily lock window should be active at ``minute_of_day``.

    A window such as ``24:00 08:00`` crosses midnight, while ``09:00 18:00``
    locks only during the daytime interval.
    """
    lock_minute = _group_lock_time_minutes(lock_time)
    unlock_minute = _group_lock_time_minutes(unlock_time)
    if lock_minute is None or unlock_minute is None or lock_minute == unlock_minute:
        return False
    minute_of_day %= 24 * 60
    if lock_minute < unlock_minute:
        return lock_minute <= minute_of_day < unlock_minute
    return minute_of_day >= lock_minute or minute_of_day < unlock_minute


def _group_lock_permissions_from_chat(chat) -> dict:
    permissions = getattr(chat, "permissions", None)
    snapshot = {}
    for field in GROUP_LOCK_PERMISSION_FIELDS:
        value = getattr(permissions, field, None) if permissions is not None else None
        if isinstance(value, bool):
            snapshot[field] = value
    return snapshot


def _open_group_lock_permissions() -> ChatPermissions:
    # Fallback for legacy groups without a pre-lock permission snapshot. Open
    # ordinary messaging only; never grant broader chat-management powers.
    message_fields = {
        "can_send_messages",
        "can_send_audios",
        "can_send_documents",
        "can_send_photos",
        "can_send_videos",
        "can_send_video_notes",
        "can_send_voice_notes",
        "can_send_polls",
        "can_send_other_messages",
        "can_add_web_page_previews",
    }
    return ChatPermissions(**{
        field: field in message_fields
        for field in GROUP_LOCK_PERMISSION_FIELDS
    })


def _closed_group_lock_permissions() -> ChatPermissions:
    return ChatPermissions(**{field: False for field in GROUP_LOCK_PERMISSION_FIELDS})


def _restored_group_lock_permissions(cfg: dict) -> ChatPermissions:
    snapshot = (cfg or {}).get("group_lock_restore_permissions")
    if not isinstance(snapshot, dict):
        return _open_group_lock_permissions()
    values = {
        field: value
        for field, value in snapshot.items()
        if field in GROUP_LOCK_PERMISSION_FIELDS and isinstance(value, bool)
    }
    return ChatPermissions(**values) if values else _open_group_lock_permissions()


def _group_lock_settings_text(chat_id_str: str, cfg: dict) -> str:
    enabled = bool((cfg or {}).get("group_lock_enabled", False))
    locked = bool((cfg or {}).get("group_lock_locked", False))
    schedule_enabled = bool((cfg or {}).get("group_lock_schedule_enabled", False))
    lock_command = _group_lock_value(cfg, "group_lock_command", GROUP_LOCK_COMMAND_DEFAULT)
    unlock_command = _group_lock_value(cfg, "group_unlock_command", GROUP_UNLOCK_COMMAND_DEFAULT)
    lock_message = _group_lock_value(cfg, "group_lock_message", GROUP_LOCK_MESSAGE_DEFAULT)
    unlock_message = _group_lock_value(cfg, "group_unlock_message", GROUP_UNLOCK_MESSAGE_DEFAULT)
    lock_time = _group_lock_value(cfg, "group_lock_time", GROUP_LOCK_TIME_DEFAULT)
    unlock_time = _group_lock_value(cfg, "group_unlock_time", GROUP_UNLOCK_TIME_DEFAULT)
    return "\n".join([
        "🔒 <b>关群设置</b>",
        f"群ID：<code>{chat_id_str}</code>",
        "",
        f"功能：{'✅ 已开启' if enabled else '🚫 未开启'}",
        f"当前状态：{'🔒 已锁群' if locked else '🔓 未锁群'}",
        f"锁群命令：<code>{html.escape(lock_command)}</code>",
        f"解锁命令：<code>{html.escape(unlock_command)}</code>",
        f"自动锁群：{'✅ 开启' if schedule_enabled else '🚫 关闭'}",
        f"时间段：<code>{html.escape(lock_time)}</code> 锁群 → <code>{html.escape(unlock_time)}</code> 解锁",
        "",
        f"锁群提示：{html.escape(lock_message[:120])}",
        f"解锁提示：{html.escape(unlock_message[:120])}",
        "",
        f"按机器人时区（{html.escape(get_bot_timezone())}）执行；24:00 可作为当天午夜。",
        "机器人需要“限制成员”管理员权限。",
    ])


def _group_lock_settings_keyboard(chat_id_str: str, cfg: dict) -> InlineKeyboardMarkup:
    enabled = bool((cfg or {}).get("group_lock_enabled", False))
    schedule_enabled = bool((cfg or {}).get("group_lock_schedule_enabled", False))
    rows = [
        [InlineKeyboardButton(
            f"{'✅' if enabled else '🚫'} 启用关群功能",
            callback_data=f"{CALLBACK_PREFIX}:group_lock_toggle:{chat_id_str}",
        )],
        [
            InlineKeyboardButton("🔒 立即锁群", callback_data=f"{CALLBACK_PREFIX}:group_lock_now:{chat_id_str}"),
            InlineKeyboardButton("🔓 立即解锁", callback_data=f"{CALLBACK_PREFIX}:group_unlock_now:{chat_id_str}"),
        ],
        [
            InlineKeyboardButton("✏️ 锁群命令", callback_data=f"{CALLBACK_PREFIX}:group_lock_edit:{chat_id_str}:command"),
            InlineKeyboardButton("✏️ 解锁群命令", callback_data=f"{CALLBACK_PREFIX}:group_lock_edit:{chat_id_str}:unlock_command"),
        ],
        [
            InlineKeyboardButton("💬 锁群提示语", callback_data=f"{CALLBACK_PREFIX}:group_lock_edit:{chat_id_str}:message"),
            InlineKeyboardButton("💬 解锁提示语", callback_data=f"{CALLBACK_PREFIX}:group_lock_edit:{chat_id_str}:unlock_message"),
        ],
        [
            InlineKeyboardButton(
                f"{'✅' if schedule_enabled else '🚫'} 自动锁群",
                callback_data=f"{CALLBACK_PREFIX}:group_lock_schedule_toggle:{chat_id_str}",
            ),
            InlineKeyboardButton("⏰ 设置时间段", callback_data=f"{CALLBACK_PREFIX}:group_lock_edit:{chat_id_str}:schedule"),
        ],
        [InlineKeyboardButton("⬅️ 返回管理与安全", callback_data=f"{CALLBACK_PREFIX}:category:{chat_id_str}:moderation")],
    ]
    return InlineKeyboardMarkup(rows)


async def _bot_can_restrict_group_members(context: ContextTypes.DEFAULT_TYPE, chat_id: int) -> bool:
    try:
        member = await context.bot.get_chat_member(chat_id, context.bot.id)
    except Exception:
        return False
    status = str(getattr(getattr(member, "status", ""), "value", getattr(member, "status", ""))).lower()
    return status in {"creator", "owner"} or bool(getattr(member, "can_restrict_members", False))


async def _apply_group_lock_state(
    context: ContextTypes.DEFAULT_TYPE,
    chat_id: int,
    cfg: dict,
    *,
    locked: bool,
    announce: bool = True,
) -> tuple[bool, str]:
    """Apply lock permissions and update the supplied group config in place."""
    try:
        if locked and not bool(cfg.get("group_lock_locked", False)):
            chat = await context.bot.get_chat(chat_id)
            snapshot = _group_lock_permissions_from_chat(chat)
            if snapshot:
                cfg["group_lock_restore_permissions"] = snapshot
        permissions = _closed_group_lock_permissions() if locked else _restored_group_lock_permissions(cfg)
        await context.bot.set_chat_permissions(
            chat_id=chat_id,
            permissions=permissions,
            use_independent_chat_permissions=True,
        )
    except Forbidden:
        return False, "机器人缺少“限制成员”管理员权限，无法锁群或解锁。"
    except Exception as exc:
        return False, f"锁群操作失败：{str(exc)[:160]}"

    cfg["group_lock_locked"] = locked
    cfg["group_lock_last_changed_at"] = int(time.time())
    if announce:
        message = _group_lock_value(
            cfg,
            "group_lock_message" if locked else "group_unlock_message",
            GROUP_LOCK_MESSAGE_DEFAULT if locked else GROUP_UNLOCK_MESSAGE_DEFAULT,
        )
        if message:
            try:
                await context.bot.send_message(chat_id=chat_id, text=message)
            except Exception as exc:
                print(f"关群状态提示发送失败 chat={chat_id}: {exc}")
    return True, "已锁群。" if locked else "已解锁群。"


async def _open_group_lock_panel(query, context: ContextTypes.DEFAULT_TYPE, chat_id_str: str, user_id: int):
    chat_id = _parse_chat_id(chat_id_str)
    if chat_id is None:
        return await query.answer("群ID无效。", show_alert=True)
    if not await _can_manage_group(context, user_id, chat_id):
        return await query.answer("你不是该群管理员，无法修改。", show_alert=True)
    if not await _bot_can_restrict_group_members(context, chat_id):
        return await query.answer("机器人缺少“限制成员”管理员权限。", show_alert=True)
    cfg = get_group_whitelist(context).get(chat_id_str, {})
    if not isinstance(cfg, dict):
        cfg = {}
    await query.answer()
    return await query.edit_message_text(
        _group_lock_settings_text(chat_id_str, cfg),
        reply_markup=_group_lock_settings_keyboard(chat_id_str, cfg),
        parse_mode="HTML",
        disable_web_page_preview=True,
    )


def _group_lock_command_action(text: str, cfg: dict) -> Optional[bool]:
    """Return True for lock / False for unlock / None when text is unrelated."""
    raw = str(text or "").strip()
    if not raw or any(char.isspace() for char in raw):
        return None
    command = _normalize_group_lock_command(raw)
    lock_command = _group_lock_value(cfg, "group_lock_command", GROUP_LOCK_COMMAND_DEFAULT)
    unlock_command = _group_lock_value(cfg, "group_unlock_command", GROUP_UNLOCK_COMMAND_DEFAULT)
    if command == lock_command:
        return True
    if command == unlock_command:
        return False
    return None


async def _handle_group_lock_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _is_group_feature_enabled(context):
        return
    message = update.message
    chat = update.effective_chat
    user = update.effective_user
    if not message or not chat or not user or str(getattr(chat, "type", "")) not in {"group", "supergroup"}:
        return

    chat_id = int(chat.id)
    chat_id_str = str(chat_id)
    data = get_group_whitelist(context)
    cfg = data.get(chat_id_str, {})
    if not isinstance(cfg, dict) or not bool(cfg.get("group_lock_enabled", False)):
        return
    locked = _group_lock_command_action(message.text, cfg)
    if locked is None:
        return

    if not await _can_manage_group(context, user.id, chat_id):
        await message.reply_text("❌ 仅群管理员可以执行锁群或解锁群。")
        raise ApplicationHandlerStop
    if not await _bot_can_restrict_group_members(context, chat_id):
        await message.reply_text("❌ 机器人缺少“限制成员”管理员权限。")
        raise ApplicationHandlerStop
    if bool(cfg.get("group_lock_locked", False)) == locked:
        await message.reply_text("当前已经是锁群状态。" if locked else "当前已经是解锁状态。")
        raise ApplicationHandlerStop

    ok, detail = await _apply_group_lock_state(
        context, chat_id, cfg, locked=locked, announce=True
    )
    if not ok:
        await message.reply_text(f"❌ {detail}")
        raise ApplicationHandlerStop
    data[chat_id_str] = cfg
    save_json(GROUP_LIST_FILE, data)
    raise ApplicationHandlerStop


async def _run_group_lock_scheduler(context: ContextTypes.DEFAULT_TYPE):
    """Synchronize each enabled group with its configured daily lock window."""
    if not _is_group_feature_enabled(context):
        return
    now = bot_now(context)
    minute_of_day = now.hour * 60 + now.minute
    data = get_group_whitelist(context)
    changed = False
    for chat_id_str, cfg in data.items():
        if not isinstance(cfg, dict):
            continue
        if not bool(cfg.get("group_lock_enabled", False)) or not bool(
            cfg.get("group_lock_schedule_enabled", False)
        ):
            continue
        chat_id = _parse_chat_id(str(chat_id_str))
        if chat_id is None:
            continue
        lock_time = _group_lock_value(cfg, "group_lock_time", GROUP_LOCK_TIME_DEFAULT)
        unlock_time = _group_lock_value(cfg, "group_unlock_time", GROUP_UNLOCK_TIME_DEFAULT)
        desired_locked = _is_group_lock_schedule_locked(
            lock_time, unlock_time, minute_of_day
        )
        if bool(cfg.get("group_lock_locked", False)) == desired_locked:
            continue
        ok, detail = await _apply_group_lock_state(
            context, chat_id, cfg, locked=desired_locked, announce=True
        )
        if not ok:
            print(f"自动锁群失败 chat={chat_id}: {detail}")
            continue
        changed = True
    if changed:
        save_json(GROUP_LIST_FILE, data)


# New groups inherit the default from their saved config.  Existing groups must
# keep their previous custom-Q&A behavior until an admin explicitly disables it.
TOGGLE_DEFAULTS = {
    "custom_qa_enabled": True,
}


def _toggle_value(cfg: dict, key: str) -> bool:
    default = TOGGLE_DEFAULTS.get(key, False)
    value = cfg.get(key, default)
    return value if isinstance(value, bool) else default


def _join_verification_method(cfg: dict) -> str:
    """Read the join-verification mode and preserve old numeric settings."""
    method = str((cfg or {}).get("verify_method") or "").strip()
    if method in JOIN_VERIFICATION_METHODS:
        return method
    return "numeric" if bool((cfg or {}).get("verify_math", False)) else "button"


def _visible_toggle_fields(bot_is_admin: bool) -> list[tuple[str, str]]:
    if bot_is_admin:
        return TOGGLE_FIELDS
    return [item for item in TOGGLE_FIELDS if item[0] not in BOT_ADMIN_REQUIRED_FIELDS]


def _normalize_business_coop_link(raw: str) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    if text.startswith("@"):
        return f"https://t.me/{text[1:]}"
    if text.lower().startswith("t.me/"):
        return f"https://{text}"
    return text


def _build_lottery_prizes_text(chat_id: str) -> str:
    cfg = get_group_whitelist(None).get(chat_id, {})
    lottery_cfg = get_points_lottery_config(cfg if isinstance(cfg, dict) else {})
    prizes = list_points_lottery_prizes(chat_id)
    prize_lines = [
        "🎁 当前奖池：",
        f"抽奖显示文案：{html.escape(str(lottery_cfg.get('display_text', '') or '奖池丰厚，祝您好运。'))}",
        "",
    ]
    if prizes:
        for idx, prize in enumerate(prizes, start=1):
            prize_lines.append(
                f"{idx}. {html.escape(str(prize.get('name', '未命名')))} | 概率 {int(prize.get('rate', 0) or 0)} | 数量 {int(prize.get('stock', 0) or 0)}"
            )
    else:
        prize_lines.append("暂无奖品。")
    return "\n".join(prize_lines)


def _build_lottery_prizes_keyboard(chat_id: str) -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton(
                "📝 抽奖显示文案",
                callback_data=f"{CALLBACK_PREFIX}:lottery_display_text:{chat_id}",
            )
        ],
        [
            InlineKeyboardButton(
                "➕ 添加奖品",
                callback_data=f"{CALLBACK_PREFIX}:lottery_prize_add:{chat_id}",
            )
        ],
        [
            InlineKeyboardButton(
                "✏️ 修改奖品",
                callback_data=f"{CALLBACK_PREFIX}:lottery_prize_edit_menu:{chat_id}",
            )
        ],
        [
            InlineKeyboardButton(
                "🗑 删除奖品",
                callback_data=f"{CALLBACK_PREFIX}:lottery_prize_delete_menu:{chat_id}",
            )
        ],
        [
            InlineKeyboardButton(
                "⬅️ 返回", callback_data=f"{CALLBACK_PREFIX}:lottery_back:{chat_id}"
            )
        ],
    ]
    return InlineKeyboardMarkup(rows)


def _build_lottery_settings_text(chat_id: str, cfg: dict) -> str:
    lottery_cfg = get_points_lottery_config(cfg)
    prize_count = len(list_points_lottery_prizes(chat_id))
    return "\n".join([
        "🎰 积分抽奖设置",
        f"积分抽奖：{_toggle_text(bool(cfg.get('points_lottery_enabled', False)))}",
        f"单次消耗：{lottery_cfg['cost']} 积分",
        f"奖池设置：{prize_count} 个奖品",
        f"抽奖显示文案：{html.escape(str(lottery_cfg.get('display_text', '') or '奖池丰厚，祝您好运。'))}",
    ])


def _build_lottery_settings_keyboard(chat_id: str, cfg: dict) -> InlineKeyboardMarkup:
    enabled = bool(cfg.get("points_lottery_enabled", False))
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(
            f"{'✅' if enabled else '🚫'} 积分抽奖",
            callback_data=f"{CALLBACK_PREFIX}:toggle:{chat_id}:points_lottery_enabled:lottery",
        )],
        [
            InlineKeyboardButton("🎰 抽奖积分", callback_data=f"{CALLBACK_PREFIX}:lottery_cost:{chat_id}"),
            InlineKeyboardButton("🎁 奖池设置", callback_data=f"{CALLBACK_PREFIX}:lottery_prizes:{chat_id}"),
        ],
        [InlineKeyboardButton("📝 抽奖显示文案", callback_data=f"{CALLBACK_PREFIX}:lottery_display_text:{chat_id}")],
        [InlineKeyboardButton("⬅️ 返回积分与抽奖", callback_data=f"{CALLBACK_PREFIX}:category:{chat_id}:points")],
    ])


def _build_points_rules_text(chat_id: str, cfg: dict) -> str:
    talk_points = get_talk_points_config(cfg)
    checkin_points = get_checkin_points_config(cfg)
    invite_points = get_invite_points_config(cfg)
    points_drop = get_points_drop_config(cfg)
    drop_detail = (
        f"随机 {points_drop['min_amount']}-{points_drop['max_amount']} 分"
        if points_drop["mode"] == "random"
        else f"固定 {len(points_drop['fixed_drops'])} 项"
    )
    return "\n".join([
        "🪙 积分规则",
        f"发言积分：{_toggle_text(bool(cfg.get('talk_points_enabled', False)))} ｜每次 {talk_points['amount']} 分，每日上限 {talk_points['daily_limit']} 分",
        f"积分掉落：{_toggle_text(points_drop['enabled'])} ｜触发 {points_drop['probability']}%，{drop_detail}",
        f"签到积分：{_toggle_text(bool(cfg.get('checkin_points_enabled', True)))} ｜每次 {checkin_points['amount']} 分",
        f"邀请积分：{_toggle_text(bool(cfg.get('invite_points_enabled', False)))} ｜每人 {invite_points['amount']} 分，每日上限 {invite_points['daily_limit']} 分",
        f"邀请需用户名：{_toggle_text(bool(cfg.get('invite_username_enabled', False)))}",
        f"积分别名：{html.escape(str(cfg.get('points_alias') or '未设置'))}",
        f"积分自定义头衔：{'✅ 开启' if bool(cfg.get(POINTS_TITLES_ENABLED_KEY, False)) else '🚫 关闭'}"
        f"（{len(normalize_title_levels(cfg))} 个等级）",
    ])


def _build_points_drop_text(chat_id: str, cfg: dict) -> str:
    settings = get_points_drop_config(cfg)
    status = _toggle_text(settings["enabled"])
    lines = [
        "🎁 积分掉落",
        f"开关：{status}",
        f"每条正常发言触发概率：{settings['probability']}%",
        f"掉落模式：{'🎲 随机掉落' if settings['mode'] == 'random' else '📌 固定掉落'}",
    ]
    if settings["mode"] == "random":
        lines.append(
            f"随机掉落区间：{settings['min_amount']} - {settings['max_amount']} 分"
        )
    else:
        fixed_drops = settings["fixed_drops"]
        if fixed_drops:
            lines.append("固定掉落值（命中掉落后按以下概率选择）：")
            lines.extend(
                f"{index}. {item['amount']} 分 ｜ {item['probability']}%"
                for index, item in enumerate(fixed_drops, start=1)
            )
        else:
            lines.append("固定掉落值：暂未添加")
        total = settings["fixed_probability_total"]
        suffix = "✅ 可生效" if total == 100 and fixed_drops else "⚠️ 需合计 100% 才会掉落"
        lines.append(f"固定值概率合计：{total}% ｜{suffix}")
    return "\n".join(lines)


def _build_points_drop_keyboard(chat_id: str, cfg: dict) -> InlineKeyboardMarkup:
    settings = get_points_drop_config(cfg)
    mode = settings["mode"]
    rows = [
        [InlineKeyboardButton(
            f"{'✅' if settings['enabled'] else '🚫'} 积分掉落开关",
            callback_data=f"{CALLBACK_PREFIX}:toggle:{chat_id}:points_drop_enabled:points_drop",
        )],
        [InlineKeyboardButton(
            f"🎯 设置掉落概率（当前 {settings['probability']}%）",
            callback_data=f"{CALLBACK_PREFIX}:points_drop_probability:{chat_id}",
        )],
        [
            InlineKeyboardButton(
                f"{'✅ ' if mode == 'random' else ''}🎲 随机掉落",
                callback_data=f"{CALLBACK_PREFIX}:points_drop_mode:{chat_id}:random",
            ),
            InlineKeyboardButton(
                f"{'✅ ' if mode == 'fixed' else ''}📌 固定掉落",
                callback_data=f"{CALLBACK_PREFIX}:points_drop_mode:{chat_id}:fixed",
            ),
        ],
    ]
    if mode == "random":
        rows.append([InlineKeyboardButton(
            f"🎲 设置掉落区间（当前 {settings['min_amount']}-{settings['max_amount']} 分）",
            callback_data=f"{CALLBACK_PREFIX}:points_drop_range:{chat_id}",
        )])
    else:
        rows.append([InlineKeyboardButton(
            "➕ 添加固定掉落值",
            callback_data=f"{CALLBACK_PREFIX}:points_drop_add:{chat_id}",
        )])
        for index, item in enumerate(settings["fixed_drops"]):
            rows.append([InlineKeyboardButton(
                f"🗑 删除：{item['amount']} 分 / {item['probability']}%",
                callback_data=f"{CALLBACK_PREFIX}:points_drop_delete:{chat_id}:{index}",
            )])
    rows.append([InlineKeyboardButton(
        "⬅️ 返回积分规则",
        callback_data=f"{CALLBACK_PREFIX}:points_rules_menu:{chat_id}",
    )])
    return InlineKeyboardMarkup(rows)


async def _open_points_drop_panel(
    query, context: ContextTypes.DEFAULT_TYPE, chat_id_str: str, user_id: int
):
    chat_id = _parse_chat_id(chat_id_str)
    if chat_id is None:
        return await query.answer("群ID无效。", show_alert=True)
    if not await _can_manage_group(context, user_id, chat_id):
        return await query.answer("你不是该群管理员，无法修改。", show_alert=True)
    if not await _is_bot_group_admin(context, chat_id):
        return await query.answer("机器人不是该群管理员，无法配置积分掉落。", show_alert=True)
    cfg = get_group_whitelist(context).get(chat_id_str, {})
    if not isinstance(cfg, dict):
        cfg = {}
    return await query.edit_message_text(
        _build_points_drop_text(chat_id_str, cfg),
        reply_markup=_build_points_drop_keyboard(chat_id_str, cfg),
    )


def _build_points_rules_keyboard(chat_id: str, cfg: dict) -> InlineKeyboardMarkup:
    fields = LOTTERY_TOGGLE_FIELDS[1:]
    buttons = [InlineKeyboardButton(
        f"{'✅' if bool(cfg.get(key, False)) else '🚫'} {label}",
        callback_data=f"{CALLBACK_PREFIX}:toggle:{chat_id}:{key}:points_rules",
    ) for key, label in fields]
    rows = [buttons[index:index + 2] for index in range(0, len(buttons), 2)]
    rows.extend([
        [
            InlineKeyboardButton("💬 发言积分规则", callback_data=f"{CALLBACK_PREFIX}:talk_points:{chat_id}"),
            InlineKeyboardButton("📅 签到积分规则", callback_data=f"{CALLBACK_PREFIX}:checkin_points:{chat_id}"),
        ],
        [
            InlineKeyboardButton("👥 邀请积分规则", callback_data=f"{CALLBACK_PREFIX}:invite_points:{chat_id}"),
            InlineKeyboardButton("🪙 积分别名", callback_data=f"{CALLBACK_PREFIX}:points_alias:{chat_id}"),
        ],
        [InlineKeyboardButton("🎁 积分掉落设置", callback_data=f"{CALLBACK_PREFIX}:points_drop_menu:{chat_id}")],
        [InlineKeyboardButton("🏷 积分自定义头衔", callback_data=f"{CALLBACK_PREFIX}:points_titles:{chat_id}")],
        [InlineKeyboardButton("📥 从群文件导入", callback_data=f"{CALLBACK_PREFIX}:points_import_group:{chat_id}"),
         InlineKeyboardButton("📄 上传CSV导入", callback_data=f"{CALLBACK_PREFIX}:points_import_csv:{chat_id}")],
        [InlineKeyboardButton("📤 导出积分", callback_data=f"{CALLBACK_PREFIX}:points_export:{chat_id}")],
        [InlineKeyboardButton("🧹 清空积分", callback_data=f"{CALLBACK_PREFIX}:clean_point:{chat_id}")],
        [InlineKeyboardButton("⬅️ 返回积分与抽奖", callback_data=f"{CALLBACK_PREFIX}:category:{chat_id}:points")],
    ])
    return InlineKeyboardMarkup(rows)


async def _open_points_rules_panel(
    query, context: ContextTypes.DEFAULT_TYPE, chat_id_str: str, user_id: int
):
    chat_id = _parse_chat_id(chat_id_str)
    if chat_id is None:
        return await query.answer("群ID无效。", show_alert=True)
    if not await _can_manage_group(context, user_id, chat_id):
        return await query.answer("你不是该群管理员，无法修改。", show_alert=True)
    if not await _is_bot_group_admin(context, chat_id):
        return await query.answer("机器人不是该群管理员，无法配置积分规则。", show_alert=True)
    cfg = get_group_whitelist(context).get(chat_id_str, {})
    if not isinstance(cfg, dict):
        cfg = {}
    return await query.edit_message_text(
        _build_points_rules_text(chat_id_str, cfg),
        reply_markup=_build_points_rules_keyboard(chat_id_str, cfg),
        parse_mode="HTML",
    )


def _points_title_rules_text(chat_id: str, cfg: dict) -> str:
    enabled = bool(cfg.get(POINTS_TITLES_ENABLED_KEY, False))
    levels = normalize_title_levels(cfg)
    lines = [
        "🏷 <b>用户积分自定义头衔</b>",
        "",
        f"状态：{'✅ 开启' if enabled else '🚫 关闭'}",
        f"等级数量：{len(levels)} / {POINTS_TITLES_MAX_LEVELS}",
        "",
        "当用户积分落入某个区间时，机器人会设置 Telegram 群内系统标签。",
        "若用户已有不属于本功能配置的标签，机器人会保留该标签，不覆盖。",
        "",
    ]
    if levels:
        lines.append("<b>当前等级</b>")
        for item in levels:
            lines.append(
                f"等级 {item['level']}：<code>{item['min_points']} ~ {item['max_points']}</code> 分"
                f" → {html.escape(item['title'])}"
            )
    else:
        lines.append("当前未设置等级。")
    lines.extend([
        "",
        "机器人必须具有 Telegram 的“管理标签 / can_manage_tags”管理员权限。",
        f"头衔最长 {POINTS_TITLE_MAX_LENGTH} 个字符，不能包含 emoji。",
    ])
    return "\n".join(lines)


def _points_title_rules_keyboard(chat_id: str, cfg: dict) -> InlineKeyboardMarkup:
    enabled = bool(cfg.get(POINTS_TITLES_ENABLED_KEY, False))
    levels = normalize_title_levels(cfg)
    rows = [[InlineKeyboardButton(
        f"{'✅' if enabled else '🚫'} 启用积分头衔",
        callback_data=f"{CALLBACK_PREFIX}:points_title_toggle:{chat_id}",
    )]]
    for item in levels:
        rows.append([InlineKeyboardButton(
            f"等级 {item['level']} · {item['min_points']}~{item['max_points']} · {item['title']}"[:64],
            callback_data=f"{CALLBACK_PREFIX}:points_title_edit:{chat_id}:{item['level']}",
        )])
    if len(levels) < POINTS_TITLES_MAX_LEVELS:
        rows.append([InlineKeyboardButton(
            "➕ 新增等级",
            callback_data=f"{CALLBACK_PREFIX}:points_title_add:{chat_id}",
        )])
    if levels:
        rows.append([InlineKeyboardButton(
            "🔄 同步已记录成员",
            callback_data=f"{CALLBACK_PREFIX}:points_title_sync:{chat_id}",
        )])
    rows.append([InlineKeyboardButton(
        "⬅️ 返回积分规则", callback_data=f"{CALLBACK_PREFIX}:points_rules_menu:{chat_id}"
    )])
    return InlineKeyboardMarkup(rows)


async def _open_points_title_panel(
    query, context: ContextTypes.DEFAULT_TYPE, chat_id_str: str, user_id: int
):
    chat_id = _parse_chat_id(chat_id_str)
    if chat_id is None:
        return await query.answer("群ID无效。", show_alert=True)
    if not await _can_manage_group(context, user_id, chat_id):
        return await query.answer("你不是该群管理员，无法修改。", show_alert=True)
    if not await _is_bot_group_admin(context, chat_id):
        return await query.answer("机器人不是该群管理员，无法配置积分头衔。", show_alert=True)
    cfg = get_group_whitelist(context).get(chat_id_str, {})
    if not isinstance(cfg, dict):
        cfg = {}
    return await query.edit_message_text(
        _points_title_rules_text(chat_id_str, cfg),
        reply_markup=_points_title_rules_keyboard(chat_id_str, cfg),
        parse_mode="HTML",
    )


def _points_title_parse_level(value) -> Optional[int]:
    try:
        level = int(value)
    except (TypeError, ValueError):
        return None
    return level if level > 0 else None


def _points_title_level_by_number(cfg: dict, level_number: int) -> Optional[dict]:
    return next(
        (item for item in normalize_title_levels(cfg) if item["level"] == level_number),
        None,
    )


def _points_title_input_prompt(*, level_number: int, existing: Optional[dict] = None) -> str:
    current = ""
    if existing:
        current = (
            f"\n\n当前：<code>{existing['min_points']} | {existing['max_points']} | "
            f"{html.escape(existing['title'])}</code>"
        )
    return (
        f"请输入等级 {level_number} 的规则，格式：\n"
        "<code>最低积分 | 最高积分 | 头衔名称</code>\n\n"
        "示例：<code>0 | 999 | 新人</code>\n"
        "积分区间为闭区间，不能和已有等级重叠。"
        + current
    )

async def _open_lottery_settings_panel(
    query, context: ContextTypes.DEFAULT_TYPE, chat_id_str: str, user_id: int
):
    chat_id = _parse_chat_id(chat_id_str)
    if chat_id is None:
        return
    if not await _can_manage_group(context, user_id, chat_id):
        return await query.answer("你不是该群管理员，无法修改。", show_alert=True)
    data = get_group_whitelist(context)
    cfg = data.get(chat_id_str, {})
    if not isinstance(cfg, dict):
        cfg = {}
    return await query.edit_message_text(
        _build_lottery_settings_text(chat_id_str, cfg),
        reply_markup=_build_lottery_settings_keyboard(chat_id_str, cfg),
        parse_mode="HTML",
        disable_web_page_preview=True,
    )
    
    
MAX_GROUP_ADS = 20
MAX_AD_MEDIA = 10
# Telegram supports up to 100 inline buttons per message. Keep advertising
# keyboards below that ceiling while allowing substantially more than the
# former three-button restriction.
MAX_AD_BUTTONS = MAX_INLINE_BUTTONS
AD_BUTTON_STYLE_LABELS = {
    "": "默认",
    "primary": "蓝色",
    "success": "绿色",
    "danger": "红色",
}


def _normalize_ad_buttons(raw_buttons) -> list[dict]:
    """Compatibility wrapper for shared URL-button normalization."""
    return normalize_buttons(raw_buttons, limit=MAX_AD_BUTTONS)

def _ad_button_style_label(button: dict) -> str:
    return AD_BUTTON_STYLE_LABELS.get(str(button.get("style") or "").lower(), "默认")


def _ad_button_summary(button: dict) -> str:
    emoji = " · 会员表情" if button.get("icon_custom_emoji_id") else ""
    return f"{_ad_button_style_label(button)}{emoji}"


def _ad_button_at(ad: dict, index) -> Optional[dict]:
    buttons = ad.get("buttons") if isinstance(ad.get("buttons"), list) else []
    return button_at(buttons, index)

def _ad_button_markup_kwargs(button: dict) -> dict:
    """Compatibility wrapper for the shared Bot API field renderer."""
    return button_api_kwargs(button)

def _ad_button_manager_text(title: str, ad: dict) -> str:
    buttons = ad.get("buttons") if isinstance(ad.get("buttons"), list) else []
    lines = [
        f"🔘 {title}",
        f"当前：{len(buttons)} / {MAX_AD_BUTTONS} 个按钮",
        "",
        "点击已有按钮可单独修改文字、链接、颜色或会员表情。",
        "使用“排版与排序”可把多个按钮放在同一行、调整顺序或交换位置。",
    ]
    if not buttons:
        lines.append("\n当前未设置按钮。")
    else:
        lines.append("")
        for index, button in enumerate(buttons, start=1):
            lines.append(
                f"{index}. {html.escape(str(button.get('text') or '未命名'))}"
                f" · {_ad_button_summary(button)}"
            )
    return "\n".join(lines)


def _ad_button_layout_text(title: str, ad: dict) -> str:
    buttons = ad.get("buttons") if isinstance(ad.get("buttons"), list) else []
    lines = [
        f"📐 {title} · 排版与排序",
        "点击上方的按钮选择它，再调整位置、交换位置或设置是否与前一个同一行。",
        "也可以用下方预设快速按每行 1 至 6 个按钮排版。",
        "",
        "当前排版：",
    ]
    for row_number, row_text in enumerate(layout_description(buttons), start=1):
        lines.append(f"第 {row_number} 行：{html.escape(row_text)}")
    return "\n".join(lines)


def _ad_button_layout_markup(ad: dict, *, select_callback, preset_callback, back_callback: str) -> InlineKeyboardMarkup:
    buttons = ad.get("buttons") if isinstance(ad.get("buttons"), list) else []
    return layout_overview_keyboard(
        buttons,
        select_callback=select_callback,
        preset_callback=preset_callback,
        back_callback=back_callback,
    )


def _ad_button_layout_detail_markup(ad: dict, index: int, *, move_callback, row_callback, swap_callback: str, back_callback: str) -> InlineKeyboardMarkup:
    buttons = ad.get("buttons") if isinstance(ad.get("buttons"), list) else []
    return layout_detail_keyboard(
        buttons,
        index,
        move_callback=move_callback,
        row_callback=row_callback,
        swap_callback=swap_callback,
        back_callback=back_callback,
    )


def _ad_button_layout_swap_markup(ad: dict, index: int, *, swap_callback, back_callback: str) -> InlineKeyboardMarkup:
    buttons = ad.get("buttons") if isinstance(ad.get("buttons"), list) else []
    return layout_swap_keyboard(
        buttons,
        index,
        swap_callback=swap_callback,
        back_callback=back_callback,
    )


def _ad_button_detail_text(title: str, index: int, button: dict) -> str:
    emoji_id = str(button.get("icon_custom_emoji_id") or "").strip()
    return "\n".join([
        f"🔘 {title} · 按钮 #{index}",
        f"文字：{html.escape(str(button.get('text') or '未设置'))}",
        f"链接：{html.escape(str(button.get('url') or '未设置'))}",
        f"颜色：{_ad_button_style_label(button)}",
        f"会员表情：{'已设置' if emoji_id else '未设置'}",
        "",
        "会员表情会显示在按钮文字前；发送时需要机器人具备 Telegram Premium 或符合 Telegram 的按钮图标权限。",
    ])


def _ad_button_manager_keyboard(ad: dict, *, button_callback, add_callback: str, clear_callback: str, bulk_callback: str, layout_callback: str, back_callback: str) -> InlineKeyboardMarkup:
    buttons = ad.get("buttons") if isinstance(ad.get("buttons"), list) else []
    rows = []
    for index, button in enumerate(buttons, start=1):
        label = str(button.get("text") or "未命名")[:32]
        rows.append([
            InlineKeyboardButton(f"⚙️ #{index} {label}", callback_data=button_callback("open", index)),
            InlineKeyboardButton("🗑", callback_data=button_callback("delete", index)),
        ])
    if len(buttons) < MAX_AD_BUTTONS:
        rows.append([InlineKeyboardButton("➕ 添加按钮", callback_data=add_callback)])
    if buttons:
        rows.extend([
            [InlineKeyboardButton("📐 排版与排序", callback_data=layout_callback)],
            [
                InlineKeyboardButton("📋 批量覆盖", callback_data=bulk_callback),
                InlineKeyboardButton("🧹 清空全部", callback_data=clear_callback),
            ],
        ])
    rows.append([InlineKeyboardButton("⬅️ 返回广告", callback_data=back_callback)])
    return InlineKeyboardMarkup(rows)


def _ad_button_detail_keyboard(button: dict, *, field_callback, style_menu_callback: str, layout_callback: str, delete_callback: str, back_callback: str) -> InlineKeyboardMarkup:
    icon_state = "✅" if button.get("icon_custom_emoji_id") else "➕"
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("✏️ 修改文字", callback_data=field_callback("text")),
            InlineKeyboardButton("🔗 修改链接", callback_data=field_callback("url")),
        ],
        [
            InlineKeyboardButton(f"🎨 颜色：{_ad_button_style_label(button)}", callback_data=style_menu_callback),
            InlineKeyboardButton(f"{icon_state} 会员表情", callback_data=field_callback("emoji")),
        ],
        [InlineKeyboardButton("📐 排版与排序", callback_data=layout_callback)],
        [InlineKeyboardButton("🗑 删除此按钮", callback_data=delete_callback)],
        [InlineKeyboardButton("⬅️ 返回按钮列表", callback_data=back_callback)],
    ])


def _ad_button_style_keyboard(*, style_callback, back_callback: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("⚪ 默认", callback_data=style_callback("default")),
            InlineKeyboardButton("🔵 蓝色", callback_data=style_callback("primary")),
        ],
        [
            InlineKeyboardButton("🟢 绿色", callback_data=style_callback("success")),
            InlineKeyboardButton("🔴 红色", callback_data=style_callback("danger")),
        ],
        [InlineKeyboardButton("⬅️ 返回按钮", callback_data=back_callback)],
    ])


def _custom_emoji_id_from_message(message) -> str:
    for entities in (
        getattr(message, "entities", None) or [],
        getattr(message, "caption_entities", None) or [],
    ):
        for entity in entities:
            if getattr(entity, "type", None) != "custom_emoji":
                continue
            emoji_id = str(getattr(entity, "custom_emoji_id", "") or "").strip()
            if emoji_id:
                return emoji_id
    return ""


def _global_ad_button_manager_markup(ad: dict) -> InlineKeyboardMarkup:
    ad_id = ad["id"]
    return _ad_button_manager_keyboard(
        ad,
        button_callback=lambda action, index: f"{CALLBACK_PREFIX}:global_ad_button_{action}:{ad_id}:{index}",
        add_callback=f"{CALLBACK_PREFIX}:global_ad_button_add:{ad_id}",
        clear_callback=f"{CALLBACK_PREFIX}:global_ad_button_clear:{ad_id}",
        bulk_callback=f"{CALLBACK_PREFIX}:global_ad_button_bulk:{ad_id}",
        layout_callback=f"{CALLBACK_PREFIX}:global_ad_button_layout:{ad_id}",
        back_callback=f"{CALLBACK_PREFIX}:global_ad_open:{ad_id}",
    )


def _global_ad_button_detail_markup(ad: dict, index: int, button: dict) -> InlineKeyboardMarkup:
    ad_id = ad["id"]
    return _ad_button_detail_keyboard(
        button,
        field_callback=lambda field: f"{CALLBACK_PREFIX}:global_ad_button_field:{ad_id}:{index}:{field}",
        style_menu_callback=f"{CALLBACK_PREFIX}:global_ad_button_style_menu:{ad_id}:{index}",
        layout_callback=f"{CALLBACK_PREFIX}:global_ad_button_layout:{ad_id}",
        delete_callback=f"{CALLBACK_PREFIX}:global_ad_button_delete:{ad_id}:{index}",
        back_callback=f"{CALLBACK_PREFIX}:global_ad_buttons:{ad_id}",
    )


def _global_ad_button_layout_markup(ad: dict) -> InlineKeyboardMarkup:
    ad_id = ad["id"]
    return _ad_button_layout_markup(
        ad,
        select_callback=lambda index: f"{CALLBACK_PREFIX}:global_ad_button_layout_open:{ad_id}:{index}",
        preset_callback=lambda per_row: f"{CALLBACK_PREFIX}:global_ad_button_layout_preset:{ad_id}:{per_row}",
        back_callback=f"{CALLBACK_PREFIX}:global_ad_buttons:{ad_id}",
    )


def _global_ad_button_layout_detail_markup(ad: dict, index: int) -> InlineKeyboardMarkup:
    ad_id = ad["id"]
    return _ad_button_layout_detail_markup(
        ad,
        index,
        move_callback=lambda direction: f"{CALLBACK_PREFIX}:global_ad_button_layout_move:{ad_id}:{index}:{direction}",
        row_callback=lambda mode: f"{CALLBACK_PREFIX}:global_ad_button_layout_row:{ad_id}:{index}:{mode}",
        swap_callback=f"{CALLBACK_PREFIX}:global_ad_button_layout_swap_menu:{ad_id}:{index}",
        back_callback=f"{CALLBACK_PREFIX}:global_ad_button_layout:{ad_id}",
    )


def _global_ad_button_layout_swap_markup(ad: dict, index: int) -> InlineKeyboardMarkup:
    ad_id = ad["id"]
    return _ad_button_layout_swap_markup(
        ad,
        index,
        swap_callback=lambda target: f"{CALLBACK_PREFIX}:global_ad_button_layout_swap:{ad_id}:{index}:{target}",
        back_callback=f"{CALLBACK_PREFIX}:global_ad_button_layout_open:{ad_id}:{index}",
    )


def _group_ad_button_manager_markup(chat_id: str, ad: dict) -> InlineKeyboardMarkup:
    ad_id = ad["id"]
    return _ad_button_manager_keyboard(
        ad,
        button_callback=lambda action, index: f"{CALLBACK_PREFIX}:ad_multi_button_{action}:{chat_id}:{ad_id}:{index}",
        add_callback=f"{CALLBACK_PREFIX}:ad_multi_button_add:{chat_id}:{ad_id}",
        clear_callback=f"{CALLBACK_PREFIX}:ad_multi_button_clear:{chat_id}:{ad_id}",
        bulk_callback=f"{CALLBACK_PREFIX}:ad_multi_button_bulk:{chat_id}:{ad_id}",
        layout_callback=f"{CALLBACK_PREFIX}:ad_multi_button_layout:{chat_id}:{ad_id}",
        back_callback=f"{CALLBACK_PREFIX}:ad_multi_open:{chat_id}:{ad_id}",
    )


def _group_ad_button_detail_markup(chat_id: str, ad: dict, index: int, button: dict) -> InlineKeyboardMarkup:
    ad_id = ad["id"]
    return _ad_button_detail_keyboard(
        button,
        field_callback=lambda field: f"{CALLBACK_PREFIX}:ad_multi_button_field:{chat_id}:{ad_id}:{index}:{field}",
        style_menu_callback=f"{CALLBACK_PREFIX}:ad_multi_button_style_menu:{chat_id}:{ad_id}:{index}",
        layout_callback=f"{CALLBACK_PREFIX}:ad_multi_button_layout:{chat_id}:{ad_id}",
        delete_callback=f"{CALLBACK_PREFIX}:ad_multi_button_delete:{chat_id}:{ad_id}:{index}",
        back_callback=f"{CALLBACK_PREFIX}:ad_multi_ad_buttons:{chat_id}:{ad_id}",
    )


def _group_ad_button_layout_markup(chat_id: str, ad: dict) -> InlineKeyboardMarkup:
    ad_id = ad["id"]
    return _ad_button_layout_markup(
        ad,
        select_callback=lambda index: f"{CALLBACK_PREFIX}:ad_multi_button_layout_open:{chat_id}:{ad_id}:{index}",
        preset_callback=lambda per_row: f"{CALLBACK_PREFIX}:ad_multi_button_layout_preset:{chat_id}:{ad_id}:{per_row}",
        back_callback=f"{CALLBACK_PREFIX}:ad_multi_ad_buttons:{chat_id}:{ad_id}",
    )


def _group_ad_button_layout_detail_markup(chat_id: str, ad: dict, index: int) -> InlineKeyboardMarkup:
    ad_id = ad["id"]
    return _ad_button_layout_detail_markup(
        ad,
        index,
        move_callback=lambda direction: f"{CALLBACK_PREFIX}:ad_multi_button_layout_move:{chat_id}:{ad_id}:{index}:{direction}",
        row_callback=lambda mode: f"{CALLBACK_PREFIX}:ad_multi_button_layout_row:{chat_id}:{ad_id}:{index}:{mode}",
        swap_callback=f"{CALLBACK_PREFIX}:ad_multi_button_layout_swap_menu:{chat_id}:{ad_id}:{index}",
        back_callback=f"{CALLBACK_PREFIX}:ad_multi_button_layout:{chat_id}:{ad_id}",
    )


def _group_ad_button_layout_swap_markup(chat_id: str, ad: dict, index: int) -> InlineKeyboardMarkup:
    ad_id = ad["id"]
    return _ad_button_layout_swap_markup(
        ad,
        index,
        swap_callback=lambda target: f"{CALLBACK_PREFIX}:ad_multi_button_layout_swap:{chat_id}:{ad_id}:{index}:{target}",
        back_callback=f"{CALLBACK_PREFIX}:ad_multi_button_layout_open:{chat_id}:{ad_id}:{index}",
    )


def _normalize_ad_media(raw_media, legacy_cover=None) -> list[dict]:
    """Normalize the new media list and migrate the former single cover."""
    candidates = raw_media if isinstance(raw_media, list) else [legacy_cover]
    media = []
    for item in candidates[:MAX_AD_MEDIA]:
        if not isinstance(item, dict):
            continue
        media_type = str(item.get("type") or "").lower()
        file_id = str(item.get("file_id") or "").strip()
        if media_type in {"photo", "video"} and file_id:
            media.append({"type": media_type, "file_id": file_id})
    return media


def _default_group_ad(ad_id: int) -> dict:
    return {
        "id": int(ad_id),
        "name": "",
        "enabled": False,
        "mode": "interval",
        "interval_min": 120,
        "times": "",
        "text": "",
        AD_PUSH_MESSAGE_KEY: None,
         # 兼容旧版单封面；新广告可配置最多 10 张图片/视频。
        "cover": None,
        "media": [],

        # 底部按钮
        "buttons": [],
            
        "pin": False,
    }


def _normalize_group_ad(raw: dict, ad_id: int) -> dict:
    ad = _default_group_ad(ad_id)
    if isinstance(raw, dict):
        ad.update({key: raw[key] for key in ad if key in raw})
    ad["id"] = int(ad_id)
    ad["name"] = str(ad.get("name", "") or "").strip()[:64]
    ad["enabled"] = bool(ad.get("enabled", False))
    ad["mode"] = "fixed" if str(ad.get("mode", "interval")).lower() == "fixed" else "interval"
    try:
        ad["interval_min"] = max(AD_PUSH_MIN_INTERVAL, min(AD_PUSH_MAX_INTERVAL, int(ad.get("interval_min", 120))))
    except (TypeError, ValueError):
        ad["interval_min"] = 120
    ad["times"] = ",".join(_parse_ad_times(str(ad.get("times", ""))))
    ad["text"] = str(ad.get("text", "") or "")
    if not isinstance(ad.get(AD_PUSH_MESSAGE_KEY), dict):
        ad[AD_PUSH_MESSAGE_KEY] = None
    ad["pin"] = bool(ad.get("pin", False))
    
    raw_media = raw.get("media") if isinstance(raw, dict) and "media" in raw else None
    raw_cover = raw.get("cover") if isinstance(raw, dict) else ad.get("cover")
    ad["media"] = _normalize_ad_media(raw_media, raw_cover)
    # Keep a normalized single-cover mirror so existing saved configurations remain compatible.
    ad["cover"] = ad["media"][0] if ad["media"] else None

    ad["buttons"] = _normalize_ad_buttons(ad.get("buttons"))
    
    return ad


def _get_group_ads(cfg: dict) -> list[dict]:
    ads = cfg.get("ad_push_ads")
    if not isinstance(ads, list):
        legacy_configured = bool(
            cfg.get("ad_push_enabled")
            or cfg.get(AD_PUSH_MESSAGE_KEY)
            or str(cfg.get("ad_push_text", "")).strip()
            or str(cfg.get("ad_push_times", "")).strip()
        )
        ads = []
        if legacy_configured:
            ads = [_normalize_group_ad({
                "id": 1,
                "enabled": cfg.get("ad_push_enabled", False),
                "mode": cfg.get("ad_push_mode", "interval"),
                "interval_min": cfg.get("ad_push_interval_min", 120),
                "times": cfg.get("ad_push_times", ""),
                "text": cfg.get("ad_push_text", ""),
                AD_PUSH_MESSAGE_KEY: cfg.get(AD_PUSH_MESSAGE_KEY),
            }, 1)]
        cfg["ad_push_ads"] = ads

    normalized = []
    used = set()
    for index, raw_ad in enumerate(ads[:MAX_GROUP_ADS], start=1):
        if not isinstance(raw_ad, dict):
            continue
        try:
            ad_id = int(raw_ad.get("id", index))
        except (TypeError, ValueError):
            ad_id = index
        while ad_id <= 0 or ad_id in used:
            ad_id += 1
        used.add(ad_id)
        normalized.append(_normalize_group_ad(raw_ad, ad_id))
    cfg["ad_push_ads"] = normalized
    cfg["ad_push_next_id"] = max(used, default=0) + 1
    return normalized


def _find_group_ad(cfg: dict, ad_id) -> Optional[dict]:
    try:
        ad_id = int(ad_id)
    except (TypeError, ValueError):
        return None
    for ad in _get_group_ads(cfg):
        if ad.get("id") == ad_id:
            return ad
    return None


def _group_ad_ready(ad: dict) -> bool:
    return bool(isinstance(ad.get(AD_PUSH_MESSAGE_KEY), dict) or str(ad.get("text", "")).strip())


def _build_ad_push_settings_text(chat_id: str, cfg: dict) -> str:
    ads = _get_group_ads(cfg)
    lines = [
        "📢 本群广告推送",
        f"广告数量：{len(ads)} / {MAX_GROUP_ADS}",
        "",
        "每条广告可独立开关、设置间隔/定时模式，并可立即发送。",
    ]
    if not ads:
        lines.append("\n当前没有广告，请点击“➕ 新增广告”。")
    for ad in ads:
        lines.append(
            f"#{ad['id']} {ad.get('name') or '未命名'} · {'✅' if ad.get('enabled') else '🚫'} "
            f"{'定时' if ad.get('mode') == 'fixed' else '间隔'} · "
            f"{'已设置消息' if _group_ad_ready(ad) else '未设置消息'}"
        )
    return "\n".join(lines)


def _build_ad_push_settings_keyboard(chat_id: str, cfg: dict) -> InlineKeyboardMarkup:
    ads = _get_group_ads(cfg)
    rows = []
    for ad in ads:
        ad_id = ad["id"]
        rows.append([
            InlineKeyboardButton(
                f"{'✅' if ad.get('enabled') else '🚫'} #{ad_id}",
                callback_data=f"{CALLBACK_PREFIX}:ad_multi_toggle:{chat_id}:{ad_id}",
            ),
            InlineKeyboardButton(
                f"⚙️ 编辑广告 #{ad_id}",
                callback_data=f"{CALLBACK_PREFIX}:ad_multi_open:{chat_id}:{ad_id}",
            ),
        ])
    if len(ads) < MAX_GROUP_ADS:
        rows.append([InlineKeyboardButton("➕ 新增广告", callback_data=f"{CALLBACK_PREFIX}:ad_multi_add:{chat_id}")])
    rows.append([InlineKeyboardButton("⬅️ 返回群设置", callback_data=f"{CALLBACK_PREFIX}:open:{chat_id}")])
    return InlineKeyboardMarkup(rows)


def _build_group_ad_detail_text(chat_id: str, ad: dict) -> str:
    return "\n".join([
        f"📢 本群广告 #{ad['id']}",
        f"名称：{ad.get('name') or '未命名'}",
        f"媒体：{len(ad.get('media', []))} / {MAX_AD_MEDIA} 张（图片/视频）",
        f"状态：{'✅ 开启' if ad.get('enabled') else '🚫 关闭'}",
        f"模式：{'定时' if ad.get('mode') == 'fixed' else '间隔'}",
        f"间隔：每 {ad.get('interval_min')} 分钟",
        f"定时：{ad.get('times') or '未设置'}",
        f"消息：{'已设置' if _group_ad_ready(ad) else '未设置'}",
        f"置顶：{'✅ 开启' if ad.get('pin') else '🚫 关闭'}（机器人有权限时执行）",
    ])


def _build_group_ad_detail_keyboard(chat_id: str, ad: dict) -> InlineKeyboardMarkup:
    ad_id = ad["id"]
    mode = ad.get("mode", "interval")
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(
            f"{'✅' if ad.get('enabled') else '🚫'} 启用此广告",
            callback_data=f"{CALLBACK_PREFIX}:ad_multi_toggle:{chat_id}:{ad_id}",
        )],
        [
            InlineKeyboardButton("🏷 广告名称", callback_data=f"{CALLBACK_PREFIX}:ad_multi_name:{chat_id}:{ad_id}"),
            InlineKeyboardButton("📝 文案", callback_data=f"{CALLBACK_PREFIX}:ad_multi_text:{chat_id}:{ad_id}"),
        ],
        [
            InlineKeyboardButton("📎 推送消息", callback_data=f"{CALLBACK_PREFIX}:ad_multi_message:{chat_id}:{ad_id}"),
            InlineKeyboardButton(
                f"🖼 图片/视频 ({len(ad.get('media', []))}/{MAX_AD_MEDIA})",
                callback_data=f"{CALLBACK_PREFIX}:ad_multi_ad_cover:{chat_id}:{ad_id}",
            ),
            InlineKeyboardButton(
                f"🔘 底部按钮 ({len(ad.get('buttons', []))})",
                callback_data=f"{CALLBACK_PREFIX}:ad_multi_ad_buttons:{chat_id}:{ad_id}",
            ),
        ],
        [
            InlineKeyboardButton(f"{'✅' if mode == 'interval' else '⬜'} 间隔模式", callback_data=f"{CALLBACK_PREFIX}:ad_multi_mode_interval:{chat_id}:{ad_id}"),
            InlineKeyboardButton(f"{'✅' if mode == 'fixed' else '⬜'} 定时模式", callback_data=f"{CALLBACK_PREFIX}:ad_multi_mode_fixed:{chat_id}:{ad_id}"),
        ],
        [
            InlineKeyboardButton("⏱ 设置间隔", callback_data=f"{CALLBACK_PREFIX}:ad_multi_interval:{chat_id}:{ad_id}"),
            InlineKeyboardButton("🕒 设置定时", callback_data=f"{CALLBACK_PREFIX}:ad_multi_times:{chat_id}:{ad_id}"),
        ],
        [
            InlineKeyboardButton(
                f"{'✅' if ad.get('pin') else '🚫'} 发送后置顶",
                callback_data=f"{CALLBACK_PREFIX}:ad_multi_pin:{chat_id}:{ad_id}",
            ),
            InlineKeyboardButton("🚀 立即发送", callback_data=f"{CALLBACK_PREFIX}:ad_multi_send_now:{chat_id}:{ad_id}"),
        ],
        [InlineKeyboardButton("🗑 删除此广告", callback_data=f"{CALLBACK_PREFIX}:ad_multi_delete:{chat_id}:{ad_id}")],
        [InlineKeyboardButton("⬅️ 返回广告列表", callback_data=f"{CALLBACK_PREFIX}:ad_push_menu:{chat_id}")],
    ])


MAX_GLOBAL_ADS = 20


def _default_global_ad(ad_id: int) -> dict:
    return {
        "id": int(ad_id),
        "name": "",
        "enabled": False,
        "mode": "interval",
        "interval_min": 120,
        "times": "",
        "text": "",
        GLOBAL_AD_PUSH_MESSAGE_KEY: None,
        # 兼容旧版单封面；新广告可配置最多 10 张图片/视频。
        "cover": None,
        "media": [],

        # 底部按钮
        "buttons": [],
        "exclude_group_ids": [],
        "pin": False,
    }


def _default_global_ad_push_config() -> dict:
    return {"ads": [], "next_id": 1}


def _normalize_global_ad(raw: dict, ad_id: int) -> dict:
    ad = _default_global_ad(ad_id)
    if isinstance(raw, dict):
        ad.update({key: raw[key] for key in ad if key in raw})
    ad["id"] = int(ad_id)
    ad["name"] = str(ad.get("name", "") or "").strip()[:64]
    ad["enabled"] = bool(ad.get("enabled", False))
    ad["mode"] = "fixed" if str(ad.get("mode", "interval")).lower() == "fixed" else "interval"
    try:
        ad["interval_min"] = max(AD_PUSH_MIN_INTERVAL, min(AD_PUSH_MAX_INTERVAL, int(ad.get("interval_min", 120))))
    except (TypeError, ValueError):
        ad["interval_min"] = 120
    ad["times"] = ",".join(_parse_ad_times(str(ad.get("times", ""))))
    ad["text"] = str(ad.get("text", "") or "")
    if not isinstance(ad.get(GLOBAL_AD_PUSH_MESSAGE_KEY), dict):
        ad[GLOBAL_AD_PUSH_MESSAGE_KEY] = None
    ad["pin"] = bool(ad.get("pin", False))
    if not isinstance(ad.get("exclude_group_ids"), list):
        ad["exclude_group_ids"] = []
    ad["exclude_group_ids"] = list(dict.fromkeys(
        str(group_id) for group_id in ad["exclude_group_ids"] if str(group_id).strip()
    ))
    
    raw_media = raw.get("media") if isinstance(raw, dict) and "media" in raw else None
    raw_cover = raw.get("cover") if isinstance(raw, dict) else ad.get("cover")
    ad["media"] = _normalize_ad_media(raw_media, raw_cover)
    # Keep a normalized single-cover mirror so existing saved configurations remain compatible.
    ad["cover"] = ad["media"][0] if ad["media"] else None

    ad["buttons"] = _normalize_ad_buttons(ad.get("buttons"))

    return ad


def _get_global_ad_push_config() -> dict:
    raw = load_json(GLOBAL_AD_PUSH_FILE)
    raw = raw if isinstance(raw, dict) else {}
    changed = False
    ads = raw.get("ads")
    if not isinstance(ads, list):
        # Migrate the legacy one-ad configuration into the new list format.
        legacy_keys = {"enabled", "mode", "interval_min", "times", "text", GLOBAL_AD_PUSH_MESSAGE_KEY, "exclude_group_ids", "name", "cover", "media", "buttons", "pin"}
        if any(key in raw for key in legacy_keys):
            ads = [_normalize_global_ad(raw, 1)]
        else:
            ads = []
        changed = True

    normalized_ads = []
    used_ids = set()
    for index, raw_ad in enumerate(ads[:MAX_GLOBAL_ADS], start=1):
        if not isinstance(raw_ad, dict):
            changed = True
            continue
        try:
            ad_id = int(raw_ad.get("id", index))
        except (TypeError, ValueError):
            ad_id = index
        while ad_id <= 0 or ad_id in used_ids:
            ad_id += 1
        used_ids.add(ad_id)
        ad = _normalize_global_ad(raw_ad, ad_id)
        if ad != raw_ad:
            changed = True
        normalized_ads.append(ad)

    next_id = max(used_ids, default=0) + 1
    cfg = {"ads": normalized_ads, "next_id": next_id}
    if raw.get("ads") != normalized_ads or raw.get("next_id") != next_id:
        changed = True
    if changed:
        save_json(GLOBAL_AD_PUSH_FILE, cfg)
    return cfg


def _save_global_ad_push_config(cfg: dict):
    if not isinstance(cfg, dict):
        cfg = _default_global_ad_push_config()
    ads = cfg.get("ads") if isinstance(cfg.get("ads"), list) else []
    normalized = {"ads": [], "next_id": 1}
    used_ids = set()
    for index, raw_ad in enumerate(ads[:MAX_GLOBAL_ADS], start=1):
        if not isinstance(raw_ad, dict):
            continue
        try:
            ad_id = int(raw_ad.get("id", index))
        except (TypeError, ValueError):
            ad_id = index
        while ad_id <= 0 or ad_id in used_ids:
            ad_id += 1
        used_ids.add(ad_id)
        normalized["ads"].append(_normalize_global_ad(raw_ad, ad_id))
    normalized["next_id"] = max(used_ids, default=0) + 1
    save_json(GLOBAL_AD_PUSH_FILE, normalized)


def _find_global_ad(cfg: dict, ad_id) -> Optional[dict]:
    try:
        ad_id = int(ad_id)
    except (TypeError, ValueError):
        return None
    for ad in cfg.get("ads", []):
        if isinstance(ad, dict) and ad.get("id") == ad_id:
            return ad
    return None


def _global_ad_excluded_groups_text(ad: dict, groups: dict) -> str:
    excluded = [str(x) for x in ad.get("exclude_group_ids", []) if str(x).strip()]
    if not excluded:
        return "未设置"
    labels = []
    for chat_id in excluded[:5]:
        group_cfg = groups.get(chat_id, {}) if isinstance(groups, dict) else {}
        labels.append(_group_title(chat_id, group_cfg if isinstance(group_cfg, dict) else {}))
    suffix = f" 等 {len(excluded)} 个" if len(excluded) > 5 else ""
    return "、".join(labels) + suffix


def _active_global_ad_groups(groups: dict) -> list[tuple[str, dict]]:
    return [
        (str(chat_id), group_cfg)
        for chat_id, group_cfg in (groups or {}).items()
        if _bot_is_still_in_group(group_cfg)
        and bool(group_cfg.get("enabled", True))
        and bool(group_cfg.get("bot_enabled", True))
    ]


def _global_ad_payload_ready(ad: dict) -> bool:
    return bool(isinstance(ad.get(GLOBAL_AD_PUSH_MESSAGE_KEY), dict) or str(ad.get("text", "")).strip())


def _global_ad_mode_text(ad: dict) -> str:
    return "定时" if ad.get("mode") == "fixed" else "间隔"


def _build_global_ad_push_settings_text(cfg: dict, groups: dict) -> str:
    ads = cfg.get("ads", [])
    active_groups = _active_global_ad_groups(groups)
    lines = [
        "📢 全群广告推送",
        f"广告数量：{len(ads)} / {MAX_GLOBAL_ADS}",
        f"可发送群：{len(active_groups)} 个",
        "",
        "选择下方广告进行编辑；每条广告可独立开关、设置模式和排除群。",
    ]
    if not ads:
        lines.append("\n当前没有广告，请点击“➕ 新增广告”。")
    else:
        for ad in ads:
            state = "✅" if ad.get("enabled") else "🚫"
            ready = "已设置消息" if _global_ad_payload_ready(ad) else "未设置消息"
            lines.append(f"#{ad['id']} {ad.get('name') or '未命名'} · {state} {_global_ad_mode_text(ad)} · {ready}")
    return "\n".join(lines)


def _build_global_ad_push_settings_keyboard(cfg: dict) -> InlineKeyboardMarkup:
    rows = []
    for ad in cfg.get("ads", []):
        ad_id = ad.get("id")
        rows.append([
            InlineKeyboardButton(
                f"{'✅' if ad.get('enabled') else '🚫'} #{ad_id}",
                callback_data=f"{CALLBACK_PREFIX}:global_ad_toggle:{ad_id}",
            ),
            InlineKeyboardButton(
                f"⚙️ 编辑广告 #{ad_id}",
                callback_data=f"{CALLBACK_PREFIX}:global_ad_open:{ad_id}",
            ),
        ])
    if len(cfg.get("ads", [])) < MAX_GLOBAL_ADS:
        rows.append([InlineKeyboardButton("➕ 新增广告", callback_data=f"{CALLBACK_PREFIX}:global_ad_add")])
    rows.append([InlineKeyboardButton("⬅️ 返回", callback_data="start:back")])
    return InlineKeyboardMarkup(rows)


def _build_global_ad_detail_text(ad: dict, groups: dict) -> str:
    total_groups = len(_active_global_ad_groups(groups))
    excluded = len(ad.get("exclude_group_ids", []))
    message = "已设置" if _global_ad_payload_ready(ad) else "未设置"
    return "\n".join([
        f"📢 全群广告 #{ad['id']}",
        f"名称：{ad.get('name') or '未命名'}",
        f"媒体：{len(ad.get('media', []))} / {MAX_AD_MEDIA} 张（图片/视频）",
        f"状态：{'✅ 开启' if ad.get('enabled') else '🚫 关闭'}",
        f"模式：{_global_ad_mode_text(ad)}",
        f"间隔：每 {ad.get('interval_min')} 分钟",
        f"定时：{ad.get('times') or '未设置'}",
        f"消息：{message}",
        f"可发送群：{max(0, total_groups - excluded)} / {total_groups}",
        f"排除群：{html.escape(_global_ad_excluded_groups_text(ad, groups))}",
        f"置顶：{'✅ 开启' if ad.get('pin') else '🚫 关闭'}（机器人有权限时执行）",
    ])


def _build_global_ad_detail_keyboard(ad: dict) -> InlineKeyboardMarkup:
    ad_id = ad["id"]
    mode = ad.get("mode", "interval")
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(
            f"{'✅' if ad.get('enabled') else '🚫'} 启用此广告",
            callback_data=f"{CALLBACK_PREFIX}:global_ad_toggle:{ad_id}",
        )],
        [
            InlineKeyboardButton("🏷 广告名称", callback_data=f"{CALLBACK_PREFIX}:global_ad_name:{ad_id}"),
            InlineKeyboardButton("📝 文案", callback_data=f"{CALLBACK_PREFIX}:global_ad_text:{ad_id}"),
        ],
        [
            InlineKeyboardButton("📎 推送消息", callback_data=f"{CALLBACK_PREFIX}:global_ad_message:{ad_id}"),
            InlineKeyboardButton(
                f"🖼 图片/视频 ({len(ad.get('media', []))}/{MAX_AD_MEDIA})",
                callback_data=f"{CALLBACK_PREFIX}:global_ad_cover:{ad_id}",
            ),
            InlineKeyboardButton(
                f"🔘 底部按钮 ({len(ad.get('buttons', []))})",
                callback_data=f"{CALLBACK_PREFIX}:global_ad_buttons:{ad_id}",
            ),
        ],
        [
            InlineKeyboardButton(
                f"{'✅' if mode == 'interval' else '⬜'} 间隔模式",
                callback_data=f"{CALLBACK_PREFIX}:global_ad_mode_interval:{ad_id}",
            ),
            InlineKeyboardButton(
                f"{'✅' if mode == 'fixed' else '⬜'} 定时模式",
                callback_data=f"{CALLBACK_PREFIX}:global_ad_mode_fixed:{ad_id}",
            ),
        ],
        [
            InlineKeyboardButton("⏱ 设置间隔", callback_data=f"{CALLBACK_PREFIX}:global_ad_interval:{ad_id}"),
            InlineKeyboardButton("🕒 设置定时", callback_data=f"{CALLBACK_PREFIX}:global_ad_times:{ad_id}"),
        ],
        [
            InlineKeyboardButton("🚫 排除群", callback_data=f"{CALLBACK_PREFIX}:global_ad_excludes:{ad_id}"),
            InlineKeyboardButton(
                f"{'✅' if ad.get('pin') else '🚫'} 发送后置顶",
                callback_data=f"{CALLBACK_PREFIX}:global_ad_pin:{ad_id}",
            ),
        ],
        [InlineKeyboardButton("🚀 立即发送", callback_data=f"{CALLBACK_PREFIX}:global_ad_send_now:{ad_id}")],
        [InlineKeyboardButton("🗑 删除此广告", callback_data=f"{CALLBACK_PREFIX}:global_ad_delete:{ad_id}")],
        [InlineKeyboardButton("⬅️ 返回广告列表", callback_data=f"{CALLBACK_PREFIX}:global_ad_menu")],
    ])


def _build_global_ad_exclude_keyboard(ad: dict, groups: dict) -> InlineKeyboardMarkup:
    excluded = {str(item) for item in ad.get("exclude_group_ids", [])}
    rows = []
    for chat_id, group_cfg in _active_global_ad_groups(groups):
        title = _group_title(chat_id, group_cfg)[:35]
        rows.append([InlineKeyboardButton(
            f"{'🚫' if chat_id in excluded else '✅'} {title}",
            callback_data=f"{CALLBACK_PREFIX}:global_ad_exclude_toggle:{ad['id']}:{chat_id}",
        )])
    if not rows:
        rows.append([InlineKeyboardButton("当前没有可选择的群", callback_data=f"{CALLBACK_PREFIX}:global_ad_open:{ad['id']}")])
    rows.append([InlineKeyboardButton("⬅️ 返回广告", callback_data=f"{CALLBACK_PREFIX}:global_ad_open:{ad['id']}")])
    return InlineKeyboardMarkup(rows)


async def _pin_ad_message_if_enabled(context: ContextTypes.DEFAULT_TYPE, chat_id: int, sent_message, ad: dict) -> bool:
    """Pin an ad message only when the option is enabled and Bot API permits it."""
    if not bool(ad.get("pin", False)):
        return False
    message_id = getattr(sent_message, "message_id", None)
    if not message_id:
        return False
    try:
        await context.bot.pin_chat_message(
            chat_id=chat_id,
            message_id=message_id,
            disable_notification=True,
        )
        return True
    except Exception as exc:
        # Sending succeeded; pin privilege is optional, so do not fail the ad.
        print(f"⚠️ 广告置顶跳过 chat={chat_id} message={message_id}: {exc}")
        return False


async def _send_global_ad_now(
    context: ContextTypes.DEFAULT_TYPE, ad: dict, groups: dict
) -> tuple[int, int, str]:
    if not _global_ad_payload_ready(ad):
        return 0, 0, "请先设置广告文案或推送消息。"
    payload = ad.get(GLOBAL_AD_PUSH_MESSAGE_KEY)
    if not isinstance(payload, dict):
        payload = {"type": "text", "text": str(ad.get("text", "")).strip()}
    
    reply_markup = _global_ad_reply_markup(ad)
    
    excluded = {str(item) for item in ad.get("exclude_group_ids", [])}
    sent = failed = 0
    for chat_id, _group_cfg in _active_global_ad_groups(groups):
        if chat_id in excluded:
            continue
        try:
            sent_message = await send_message_payload(
                context.bot,
                chat_id=int(chat_id),
                record=ad,
                payload= payload,
                reply_markup=reply_markup,
            )
            await _pin_ad_message_if_enabled(context, int(chat_id), sent_message, ad)
            sent += 1
        except Exception as exc:
            failed += 1
            print(f"⚠️ 全群广告立即发送失败 ad={ad.get('id')} chat={chat_id}: {exc}")
    return sent, failed, ""


async def _open_global_ad_push_settings_panel(query, context: ContextTypes.DEFAULT_TYPE):
    user_id = query.from_user.id if query and query.from_user else 0
    if not _is_current_bot_owner(context, user_id):
        return await query.answer("只有机器人所有者可以设置。", show_alert=True)
    cfg = _get_global_ad_push_config()
    groups = get_group_whitelist(context)
    await query.answer()
    return await query.edit_message_text(
        _build_global_ad_push_settings_text(cfg, groups),
        reply_markup=_build_global_ad_push_settings_keyboard(cfg),
        parse_mode="HTML",
        disable_web_page_preview=True,
    )


async def _open_ad_push_settings_panel(
    query, context: ContextTypes.DEFAULT_TYPE, chat_id_str: str, user_id: int
):
    chat_id = _parse_chat_id(chat_id_str)
    if chat_id is None:
        return
    if not await _can_manage_group(context, user_id, chat_id):
        return await query.answer("你不是该群管理员，无法修改。", show_alert=True)
    if not await _is_bot_group_admin(context, chat_id):
        return await query.answer(
            "机器人不是该群管理员，无法配置此项。", show_alert=True
        )
    data = get_group_whitelist(context)
    cfg = data.get(chat_id_str, {})
    if not isinstance(cfg, dict):
        cfg = {}
    return await query.edit_message_text(
        _build_ad_push_settings_text(chat_id_str, cfg),
        reply_markup=_build_ad_push_settings_keyboard(chat_id_str, cfg),
    )


def _ad_filter_kick_limit(cfg: dict) -> int:
    try:
        limit = int((cfg or {}).get("ad_filter_kick_limit", AD_FILTER_KICK_LIMIT_DEFAULT))
    except (TypeError, ValueError):
        limit = AD_FILTER_KICK_LIMIT_DEFAULT
    return max(AD_FILTER_KICK_LIMIT_MIN, min(AD_FILTER_KICK_LIMIT_MAX, limit))


def _build_ad_filter_settings_text(chat_id: str, cfg: dict) -> str:
    enabled = bool(cfg.get("ad_filter", False))
    guest_only = bool(cfg.get("ad_filter_guest_only", False))
    delete_only = bool(cfg.get("ad_filter_delete_only", False))
    kick_enabled = bool(cfg.get("ad_filter_kick_enabled", False))
    limit = _ad_filter_kick_limit(cfg)
    scope = "仅访客机器人" if guest_only else "所有广告规则"
    handling = "仅删除消息，不累计违规" if delete_only else "删除消息"
    kick_status = "✅ 开启" if kick_enabled else "🚫 关闭"
    return "\n".join([
        "🛡 广告拦截设置",
        f"广告拦截：{_toggle_text(enabled)}",
        f"拦截范围：{scope}",
        f"处理方式：{handling}",
        f"违规踢出：{kick_status}",
        f"踢出阈值：{limit} 次（仅开启违规踢出后生效）",
        "",
        "访客机器人模式只删除访客机器人消息；仅删除消息模式不会累计违规或踢人。",
    ])


def _build_ad_filter_settings_keyboard(chat_id: str, cfg: dict) -> InlineKeyboardMarkup:
    def toggle(key: str, label: str) -> InlineKeyboardButton:
        enabled = bool(cfg.get(key, False))
        return InlineKeyboardButton(
            f"{'✅' if enabled else '🚫'} {label}",
            callback_data=f"{CALLBACK_PREFIX}:ad_filter_toggle:{chat_id}:{key}",
        )

    return InlineKeyboardMarkup([
        [
            toggle("ad_filter", "广告拦截"),
            toggle("ad_filter_guest_only", "仅拦截访客机器人"),
        ],
        [
            toggle("ad_filter_delete_only", "仅删除消息"),
            toggle("ad_filter_kick_enabled", "开启违规踢出"),
        ],
        [InlineKeyboardButton(
            f"🔢 违规 {_ad_filter_kick_limit(cfg)} 次踢出群聊",
            callback_data=f"{CALLBACK_PREFIX}:ad_filter_kick_limit:{chat_id}",
        )],
        [InlineKeyboardButton(
            "⬅️ 返回管理与安全",
            callback_data=f"{CALLBACK_PREFIX}:category:{chat_id}:moderation",
        )],
    ])


async def _open_ad_filter_settings_panel(
    query, context: ContextTypes.DEFAULT_TYPE, chat_id_str: str, user_id: int
):
    chat_id = _parse_chat_id(chat_id_str)
    if chat_id is None:
        return await query.answer("群ID无效。", show_alert=True)
    if not await _can_manage_group(context, user_id, chat_id):
        return await query.answer("你不是该群管理员，无法修改。", show_alert=True)
    if not await _is_bot_group_admin(context, chat_id):
        return await query.answer("机器人不是该群管理员，无法配置广告拦截。", show_alert=True)
    cfg = get_group_whitelist(context).get(chat_id_str, {})
    if not isinstance(cfg, dict):
        cfg = {}
    # Returning from the threshold input must cancel that pending text stage.
    context.user_data.pop("group_setting_stage", None)
    context.user_data.pop("group_setting_chat_id", None)
    await query.answer()
    return await query.edit_message_text(
        _build_ad_filter_settings_text(chat_id_str, cfg),
        reply_markup=_build_ad_filter_settings_keyboard(chat_id_str, cfg),
    )


def _build_force_subscribe_settings_text(chat_id: str, cfg: dict) -> str:
    force_on = bool(cfg.get("force_subscribe", False))
    new_only = bool(cfg.get("force_subscribe_new_only", False))
    force_channels = _get_force_channels(chat_id)
    lines = [
        "📢 强制关注设置",
        f"强制关注：{_toggle_text(force_on)}",
        f"仅新成员：{_toggle_text(new_only)}",
        f"关注频道/群组：{'、'.join(force_channels) if force_channels else '未设置'}",
    ]
    return "\n".join(lines)


def _build_force_subscribe_settings_keyboard(
    chat_id: str, cfg: dict
) -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton(
                f"{'✅' if bool(cfg.get('force_subscribe', False)) else '🚫'} 强制关注频道",
                callback_data=f"{CALLBACK_PREFIX}:toggle:{chat_id}:force_subscribe",
            ),
            InlineKeyboardButton(
                f"{'✅' if bool(cfg.get('force_subscribe_new_only', False)) else '🚫'} 强制关注仅新成员",
                callback_data=f"{CALLBACK_PREFIX}:toggle:{chat_id}:force_subscribe_new_only",
            ),
        ],
        [
            InlineKeyboardButton(
                "📢 设置关注频道",
                callback_data=f"{CALLBACK_PREFIX}:force_channel:{chat_id}",
            )
        ],
        [
            InlineKeyboardButton(
                "⬅️ 返回群设置", callback_data=f"{CALLBACK_PREFIX}:open:{chat_id}"
            )
        ],
    ]
    return InlineKeyboardMarkup(rows)


def _build_force_target_manager_keyboard(chat_id: str, targets: list[str]) -> InlineKeyboardMarkup:
    rows = []
    for index, target in enumerate(targets):
        rows.append([
            InlineKeyboardButton(
                f"🗑 移除 {target}",
                callback_data=f"{CALLBACK_PREFIX}:force_channel_remove:{chat_id}:{index}",
            )
        ])
    if len(targets) < 10:
        rows.append([
            InlineKeyboardButton(
                "➕ 添加频道/群组",
                callback_data=f"{CALLBACK_PREFIX}:force_channel_add:{chat_id}",
            )
        ])
    if targets:
        rows.append([
            InlineKeyboardButton(
                "🧹 清空全部",
                callback_data=f"{CALLBACK_PREFIX}:force_channel_clear:{chat_id}",
            )
        ])
    rows.append([
        InlineKeyboardButton(
            "⬅️ 返回强制关注设置",
            callback_data=f"{CALLBACK_PREFIX}:force_subscribe_back:{chat_id}",
        )
    ])
    return InlineKeyboardMarkup(rows)


def _force_target_manager_text(chat_id: str) -> str:
    targets = _get_force_channels(chat_id)
    text = "📢 关注频道/群组管理\n\n"
    if targets:
        text += "当前目标：\n" + "\n".join(
            f"{index + 1}. {target}" for index, target in enumerate(targets)
        )
    else:
        text += "当前未设置关注目标。"
    return text + "\n\n可单独添加或移除，不会影响其他已设置目标。"


async def _open_force_target_manager(query, context: ContextTypes.DEFAULT_TYPE, chat_id: str):
    targets = _get_force_channels(chat_id)
    return await query.edit_message_text(
        _force_target_manager_text(chat_id),
        reply_markup=_build_force_target_manager_keyboard(chat_id, targets),
    )


async def _open_force_subscribe_settings_panel(
    query, context: ContextTypes.DEFAULT_TYPE, chat_id_str: str, user_id: int
):
    chat_id = _parse_chat_id(chat_id_str)
    if chat_id is None:
        return
    if not await _can_manage_group(context, user_id, chat_id):
        return await query.answer("你不是该群管理员，无法修改。", show_alert=True)
    if not await _is_bot_group_admin(context, chat_id):
        return await query.answer(
            "机器人不是该群管理员，无法配置此项。", show_alert=True
        )
    data = get_group_whitelist(context)
    cfg = data.get(chat_id_str, {})
    if not isinstance(cfg, dict):
        cfg = {}
    return await query.edit_message_text(
        _build_force_subscribe_settings_text(chat_id_str, cfg),
        reply_markup=_build_force_subscribe_settings_keyboard(chat_id_str, cfg),
    )


def _can_manage_global_ai_reply(context: ContextTypes.DEFAULT_TYPE, user_id: int) -> bool:
    """Only the bot owner or a super admin may change an all-group switch."""
    return _is_current_bot_owner(context, user_id) or is_super_admin(user_id)


def _global_ai_reply_enabled_groups(groups: dict) -> tuple[int, int]:
    """Return (locally enabled groups, active configured groups)."""
    active_groups = [
        cfg
        for cfg in (groups or {}).values()
        if isinstance(cfg, dict)
        and bool(cfg.get("bot_in_group", False))
        and bool(cfg.get("enabled", True))
        and bool(cfg.get("bot_enabled", True))
    ]
    enabled = sum(bool(cfg.get("ai_reply_enabled", False)) for cfg in active_groups)
    return enabled, len(active_groups)


def _build_global_ai_reply_settings_text(cfg: dict, groups: dict) -> str:
    enabled = bool(cfg.get("enabled", False))
    local_enabled, active_groups = _global_ai_reply_enabled_groups(groups)
    return "\n".join([
        "🤖 AI 自动回复总开关",
        f"状态：{'✅ 已开启' if enabled else '🚫 已关闭'}",
        f"本地 AI 接话已开启群：{local_enabled} / {active_groups}",
        "",
        "运行顺序：先检查此总开关；只有总开关开启后，才会检查每个群的 AI 接话开关及其限额。",
        "关闭总开关后，所有群都不会调用 AI，也不会读取单群 AI 开关。",
    ])


def _build_global_ai_reply_settings_keyboard(cfg: dict) -> InlineKeyboardMarkup:
    enabled = bool(cfg.get("enabled", False))
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(
            f"{'✅' if enabled else '🚫'} AI 自动回复总开关",
            callback_data=f"{CALLBACK_PREFIX}:ai_reply_global_toggle",
        )],
        [InlineKeyboardButton("⬅️ 返回群配置", callback_data=f"{CALLBACK_PREFIX}:list:1")],
    ])


async def _open_global_ai_reply_settings_panel(query, context: ContextTypes.DEFAULT_TYPE):
    user_id = query.from_user.id if query and query.from_user else 0
    if not _can_manage_global_ai_reply(context, user_id):
        return await query.answer("只有机器人所有者或高级管理员可以设置 AI 总开关。", show_alert=True)
    cfg = get_global_ai_reply_config()
    await query.answer()
    return await query.edit_message_text(
        _build_global_ai_reply_settings_text(cfg, get_group_whitelist(context)),
        reply_markup=_build_global_ai_reply_settings_keyboard(cfg),
    )


def _build_group_list_keyboard(
    data: dict,
    page: int = 1,
    *,
    add_group_url: str = "",
    include_global_ad: bool = False,
    include_global_ai_reply: bool = False,
    include_presence_refresh: bool = False,
    global_ai_reply_enabled: bool = False,
) -> InlineKeyboardMarkup:
    # Filter here as well as in the permission layer.  This keeps every caller
    # (including a stale inline keyboard refresh) from displaying groups after
    # the bot has left or has been kicked from them.
    items = [
        (chat_id, cfg)
        for chat_id, cfg in sorted(
            data.items(), key=lambda item: _group_title(item[0], item[1]).lower()
        )
        if _bot_is_still_in_group(cfg)
    ]
    total = len(items)
    total_pages = max(1, (total + GROUP_LIST_PAGE_SIZE - 1) // GROUP_LIST_PAGE_SIZE)
    page = max(1, min(page, total_pages))
    start = (page - 1) * GROUP_LIST_PAGE_SIZE
    end = start + GROUP_LIST_PAGE_SIZE

    rows = []
    if include_global_ai_reply:
        rows.append([
            InlineKeyboardButton(
                f"{'✅' if global_ai_reply_enabled else '🚫'} AI 自动回复总开关",
                callback_data=f"{CALLBACK_PREFIX}:ai_reply_global_menu",
            )
        ])
    if include_presence_refresh:
        rows.append([
            InlineKeyboardButton(
                "🔄 刷新群状态",
                callback_data=f"{CALLBACK_PREFIX}:refresh_presence",
            )
        ])
    # if include_global_ad:
    #     rows.append(
    #         [
    #             InlineKeyboardButton(
    #                 "📢 全群广告推送",
    #                 callback_data=f"{CALLBACK_PREFIX}:global_ad_menu",
    #             )
    #         ]
    #     )
    for chat_id, cfg in items[start:end]:
        if not isinstance(cfg, dict):
            continue
        label = _group_title(chat_id, cfg)
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"⚙️ {label[:22]}",
                    callback_data=f"{CALLBACK_PREFIX}:open:{chat_id}",
                )
            ]
        )
    nav_row = []
    if page > 1:
        nav_row.append(
            InlineKeyboardButton(
                "⬅️ 上一页", callback_data=f"{CALLBACK_PREFIX}:list:{page - 1}"
            )
        )
    if page < total_pages:
        nav_row.append(
            InlineKeyboardButton(
                "➡️ 下一页", callback_data=f"{CALLBACK_PREFIX}:list:{page + 1}"
            )
        )
    if nav_row:
        rows.append(nav_row)
    if add_group_url:
        rows.append([InlineKeyboardButton("+ 添加群组", url=add_group_url)])
    return InlineKeyboardMarkup(rows) if rows else InlineKeyboardMarkup([])


def _group_list_text(data: dict, page: int = 1) -> str:
    total = sum(1 for _, cfg in data.items() if _bot_is_still_in_group(cfg))
    total_pages = max(1, (total + GROUP_LIST_PAGE_SIZE - 1) // GROUP_LIST_PAGE_SIZE)
    page = max(1, min(page, total_pages))
    return f"请选择要配置的群：\n第 {page}/{total_pages} 页"


def _ai_reply_style_value(cfg: dict) -> str:
    """Return the optional per-bot, per-group reply persona."""
    return str((cfg or {}).get("ai_reply_style") or "").strip()[:AI_REPLY_STYLE_MAX_LENGTH]


def _ai_reply_style_summary(style: str) -> str:
    style = _ai_reply_style_value({"ai_reply_style": style})
    return style if style else "默认自然口语"


def _ai_reply_settings_values(cfg: dict) -> tuple[bool, int, int, int, int, int, str]:
    """Return safe AI reply settings stored for one group."""
    try:
        probability = int(cfg.get("ai_reply_probability", 50))
    except (TypeError, ValueError):
        probability = 50
    try:
        max_per_hour = int(cfg.get("ai_reply_max_per_hour", 100))
    except (TypeError, ValueError):
        max_per_hour = 100
    try:
        min_interval = int(cfg.get("ai_reply_min_interval_sec", 60))
    except (TypeError, ValueError):
        min_interval = 60
    try:
        delay_min = int(cfg.get("ai_reply_delay_min_sec", DEFAULT_AI_REPLY_DELAY_MIN_SEC))
    except (TypeError, ValueError):
        delay_min = DEFAULT_AI_REPLY_DELAY_MIN_SEC
    try:
        delay_max = int(cfg.get("ai_reply_delay_max_sec", DEFAULT_AI_REPLY_DELAY_MAX_SEC))
    except (TypeError, ValueError):
        delay_max = DEFAULT_AI_REPLY_DELAY_MAX_SEC
    delay_min = max(AI_REPLY_DELAY_SEC_MIN, min(AI_REPLY_DELAY_SEC_MAX, delay_min))
    delay_max = max(AI_REPLY_DELAY_SEC_MIN, min(AI_REPLY_DELAY_SEC_MAX, delay_max))
    if delay_min > delay_max:
        delay_min, delay_max = delay_max, delay_min
    return (
        bool(cfg.get("ai_reply_enabled", False)),
        max(AI_REPLY_PROBABILITY_MIN, min(AI_REPLY_PROBABILITY_MAX, probability)),
        max(AI_REPLY_MAX_PER_HOUR_MIN, min(AI_REPLY_MAX_PER_HOUR_MAX, max_per_hour)),
        max(
            AI_REPLY_MIN_INTERVAL_SEC_MIN,
            min(AI_REPLY_MIN_INTERVAL_SEC_MAX, min_interval),
        ),
        delay_min,
        delay_max,
        _ai_reply_style_value(cfg),
    )


def _build_ai_reply_settings_text(chat_id_str: str, cfg: dict) -> str:
    enabled, probability, max_per_hour, min_interval, delay_min, delay_max, style = _ai_reply_settings_values(cfg)
    global_enabled = bool(get_global_ai_reply_config().get("enabled", False))
    return (
        "🤖 AI 接话设置\n"
        f"群ID：<code>{chat_id_str}</code>\n\n"
        f"总开关：{'✅ 已开启' if global_enabled else '🚫 已关闭'} 联系机器人管理员开启\n"
        f"本群开关：{'✅ 已开启' if enabled else '🚫 已关闭'}\n"
        f"回复概率：{probability}%\n"
        f"每小时最多回复：{max_per_hour} 次\n"
        f"两次回复最短间隔：{min_interval} 秒\n"
        f"发送等待：{delay_min}-{delay_max} 秒\n"
        f"回复风格：{html.escape(_ai_reply_style_summary(style))}\n\n"
        "每个机器人、每个群的风格和等待时间独立保存；同群多机器人请分别设置不同风格和等待区间。"
    )


def _build_ai_reply_settings_keyboard(chat_id_str: str, cfg: dict) -> InlineKeyboardMarkup:
    enabled, probability, max_per_hour, min_interval, delay_min, delay_max, style = _ai_reply_settings_values(cfg)
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    f"{'✅' if enabled else '🚫'} AI 接话开关",
                    callback_data=f"{CALLBACK_PREFIX}:ai_reply_toggle:{chat_id_str}",
                )
            ],
            [
                InlineKeyboardButton(
                    f"🎲 回复概率：{probability}%",
                    callback_data=f"{CALLBACK_PREFIX}:ai_reply_probability:{chat_id_str}",
                ),
                InlineKeyboardButton(
                    f"📊 每小时上限：{max_per_hour}",
                    callback_data=f"{CALLBACK_PREFIX}:ai_reply_hourly_limit:{chat_id_str}",
                ),
            ],
            [
                InlineKeyboardButton(
                    f"⏱ 最短间隔：{min_interval}s",
                    callback_data=f"{CALLBACK_PREFIX}:ai_reply_interval:{chat_id_str}",
                ),
                InlineKeyboardButton(
                    f"⌛ 发送等待：{delay_min}-{delay_max}s",
                    callback_data=f"{CALLBACK_PREFIX}:ai_reply_delay:{chat_id_str}",
                ),
            ],
            [
                InlineKeyboardButton(
                    "🎭 回复风格",
                    callback_data=f"{CALLBACK_PREFIX}:ai_reply_style:{chat_id_str}",
                )
            ],
            [
                InlineKeyboardButton(
                    "⬅️ 返回群配置",
                    callback_data=f"{CALLBACK_PREFIX}:ai_reply_back:{chat_id_str}",
                )
            ],
        ]
    )


async def _open_ai_reply_settings_panel(
    query, context: ContextTypes.DEFAULT_TYPE, chat_id_str: str, user_id: int
):
    chat_id = _parse_chat_id(chat_id_str)
    if chat_id is None:
        return await query.answer("群ID无效。", show_alert=True)
    if not await _can_manage_group(context, user_id, chat_id):
        return await query.answer("你不是该群管理员，无法修改。", show_alert=True)
    cfg = get_group_whitelist(context).get(chat_id_str, {})
    if not isinstance(cfg, dict):
        cfg = {}
    return await query.edit_message_text(
        _build_ai_reply_settings_text(chat_id_str, cfg),
        reply_markup=_build_ai_reply_settings_keyboard(chat_id_str, cfg),
        parse_mode="HTML",
    )


def _build_group_panel_text(
    chat_id: str, cfg: dict, *, bot_is_admin: bool = False
) -> str:
    """Build a compact overview; detailed state belongs to category pages."""
    group_name = html.escape(_group_title(chat_id, cfg))
    username = str(cfg.get("username", "") or "").strip()
    enabled_count = sum(
        1
        for key, _label in _visible_toggle_fields(bot_is_admin)
        if _toggle_value(cfg, key)
    )
    group_ads = _get_group_ads(cfg)
    enabled_ads = sum(1 for ad in group_ads if ad.get("enabled"))
    lines = [
        "⚙️ 群设置",
        f"<b>{group_name}</b>",
        f"🆔 <code>{chat_id}</code>{f' ｜ @{html.escape(username)}' if username else ''}",
        f"🤖 机器人管理员：{'✅ 是' if bot_is_admin else '🚫 否'}",
        "",
        f"当前已启用 {enabled_count} 项功能",
        f"广告推送：{enabled_ads}/{len(group_ads)} 条已开启",
        "",
        "请选择下方分类进入设置。",
    ]
    if not bot_is_admin:
        lines.append("⚠️ 需要机器人管理权限的分类与功能会被隐藏。")
    return "\n".join(lines)


def _can_leave_group(user_id: int) -> bool:
    return is_super_admin(user_id) or is_bot_owner(user_id)


def _can_refresh_group_presence(
    context: ContextTypes.DEFAULT_TYPE, user_id: int
) -> bool:
    """Only trusted operators may run an API scan across every saved group."""
    return _is_current_bot_owner(context, user_id) or is_super_admin(user_id)


GROUP_SETTING_CATEGORIES = {
    "basic": ("🧩 基础与互动", "机器人基础回复、欢迎与群内互动功能"),
    "moderation": ("🛡 管理与安全", "验证、防广告、防刷屏及入群管理"),
    "automation": ("🤖 自动化与 AI", "自动发言、定时调用与 AI 接话"),
    "games": ("🎮 游戏功能", "成语接龙、牛牛、庄园等群内游戏"),
    "points": ("🪙 积分与抽奖", "积分体系、积分规则与各类抽奖活动"),
    "content": ("📣 内容与推广", "广告推送、群广播与商业合作"),
}


def _category_toggle_button(chat_id: str, cfg: dict, key: str, label: str, category: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(
        f"{'✅' if _toggle_value(cfg, key) else '🚫'} {label}",
        callback_data=f"{CALLBACK_PREFIX}:toggle:{chat_id}:{key}:{category}",
    )


def _join_verification_method_text(cfg: dict) -> str:
    method = _join_verification_method(cfg)
    return "\n".join([
        "🛡 入群验证方式",
        "",
        f"当前方式：{JOIN_VERIFICATION_METHODS[method]}",
        "单按钮：用户点击即可完成验证。",
        "数字验证：完成 100 以内加减法四选一。",
        "表情顺序验证：按题目顺序依次点击 3 个表情。",
    ])


def _join_verification_method_keyboard(chat_id: str, cfg: dict, category: str) -> InlineKeyboardMarkup:
    current = _join_verification_method(cfg)
    rows = [
        [InlineKeyboardButton(
            f"{'✅' if method == current else '▫️'} {label}",
            callback_data=f"{CALLBACK_PREFIX}:verify_method_set:{chat_id}:{method}:{category}",
        )]
        for method, label in JOIN_VERIFICATION_METHODS.items()
    ]
    rows.append([InlineKeyboardButton(
        "⬅️ 返回管理与安全",
        callback_data=f"{CALLBACK_PREFIX}:category:{chat_id}:{category}",
    )])
    return InlineKeyboardMarkup(rows)


def _build_group_category_text(chat_id: str, cfg: dict, category: str, *, bot_is_admin: bool) -> str:
    title, description = GROUP_SETTING_CATEGORIES[category]
    lines = [title, f"群ID：<code>{chat_id}</code>", "", description]
    if category == "moderation" and not bot_is_admin:
        lines.extend(["", "⚠️ 机器人不是管理员，需管理权限的项目暂不可用。"])
    elif category == "automation":
        enabled, probability, max_per_hour, *_ = _ai_reply_settings_values(cfg)
        lines.extend([
            "",
            f"AI 接话：{'✅ 开启' if enabled else '🚫 关闭'} ｜概率 {probability}% ｜每小时最多 {max_per_hour} 次",
        ])
    elif category == "games":
        lines.extend(["", "在此管理群内游戏功能。"])
    elif category == "points":
        lines.extend([
            "",
            f"积分系统：{'✅ 开启' if bool(cfg.get('points_enabled', True)) else '🚫 关闭'}",
            "积分规则、积分抽奖与其他抽奖活动已分为独立入口。",
        ])
    elif category == "content":
        ads = _get_group_ads(cfg)
        enabled_ads = sum(1 for ad in ads if ad.get("enabled"))
        lines.extend(["", f"广告推送：{enabled_ads}/{len(ads)} 条已开启"])
    return "\n".join(lines)


def _build_group_category_keyboard(
    chat_id: str, cfg: dict, category: str, list_page: int, *, bot_is_admin: bool
) -> InlineKeyboardMarkup:
    rows = []
    if category == "basic":
        fields = [
            ("bot_enabled", "启用机器人"),
            ("custom_qa_enabled", "自定义问答"),
            ("voice_reply_enabled", "语音回复"),
            ("welcome", "入群欢迎"),
            ("silent", "隐私模式"),
            ("recommend", "群推荐"),
            ("name_change_notice", "用户名变更提示"),
        ]
        buttons = [_category_toggle_button(chat_id, cfg, key, label, category) for key, label in fields]
        rows.extend(buttons[index:index + 2] for index in range(0, len(buttons), 2))
    elif category == "moderation":
        if bot_is_admin:
            fields = [
                ("verify", "身份验证"),
                ("join_request_enabled", "处理入群申请"),
                ("invite_approval_enabled", "邀请审核"),
                ("media_private_view_enabled", "图片私聊查看"),
            ]
            buttons = [_category_toggle_button(chat_id, cfg, key, label, category) for key, label in fields]
            rows.extend(buttons[index:index + 2] for index in range(0, len(buttons), 2))
            verification_method = _join_verification_method(cfg)
            rows.append([InlineKeyboardButton(
                f"🛡 验证方式：{JOIN_VERIFICATION_METHODS[verification_method]}",
                callback_data=f"{CALLBACK_PREFIX}:verify_method:{chat_id}:{category}",
            )])
            spam_limit = int(cfg.get("spam_limit_max_per_minute", 10))
            rows.append([
                _category_toggle_button(chat_id, cfg, "spam_limit", "防刷屏限频", category),
                InlineKeyboardButton(f"➖ {max(1, spam_limit - 1)} 条/分", callback_data=f"{CALLBACK_PREFIX}:spam:{chat_id}:-1:{category}"),
                InlineKeyboardButton(f"➕ {min(200, spam_limit + 1)} 条/分", callback_data=f"{CALLBACK_PREFIX}:spam:{chat_id}:+1:{category}"),
            ])
            rows.append([InlineKeyboardButton(
                f"{'✅' if bool(cfg.get('ad_filter', False)) else '🚫'} 广告拦截设置",
                callback_data=f"{CALLBACK_PREFIX}:ad_filter_menu:{chat_id}",
            )])
            rows.append([InlineKeyboardButton("📢 强制关注设置", callback_data=f"{CALLBACK_PREFIX}:force_subscribe_menu:{chat_id}")])
            rows.append([InlineKeyboardButton("🔒 关群设置", callback_data=f"{CALLBACK_PREFIX}:group_lock_menu:{chat_id}")])
            rows.append([InlineKeyboardButton("🧹 清理冻结账号", callback_data=f"{CALLBACK_PREFIX}:clean_frozen:{chat_id}")])
    elif category == "automation":
        intervals = [
            ("online_baby_auto_enabled", "在线宝宝", "online_baby_interval", "online_baby_interval_min", ONLINE_BABY_DEFAULT_INTERVAL),
            ("teacher_auto_enabled", "老师调用", "teacher_interval", "teacher_interval_min", TEACHER_DEFAULT_INTERVAL),
        ]
        for key, label, action, interval_key, default in intervals:
            interval = int(cfg.get(interval_key, default))
            rows.append([
                _category_toggle_button(chat_id, cfg, key, label, category),
                InlineKeyboardButton(f"⏱ 间隔：{interval}m", callback_data=f"{CALLBACK_PREFIX}:{action}:{chat_id}:{category}"),
            ])
        teacher_parameter = str(cfg.get("teacher_auto_parameter") or "").strip()
        teacher_parameter_label = teacher_parameter or "全部"
        if len(teacher_parameter_label) > 20:
            teacher_parameter_label = f"{teacher_parameter_label[:19]}…"
        rows.append([InlineKeyboardButton(
            f"🏷 老师固定参数：{teacher_parameter_label}",
            callback_data=f"{CALLBACK_PREFIX}:teacher_parameter:{chat_id}:{category}",
        )])
        rows.append([InlineKeyboardButton("🤖 AI 接话设置", callback_data=f"{CALLBACK_PREFIX}:ai_reply_menu:{chat_id}")])
    elif category == "games":
        game_buttons = [
            _category_toggle_button(chat_id, cfg, key, label, category)
            for key, label in GAME_TOGGLE_FIELDS
        ]
        rows.extend(
            game_buttons[index : index + 2]
            for index in range(0, len(game_buttons), 2)
        )
    elif category == "points":
        if bot_is_admin:
            rows.extend([
                [_category_toggle_button(chat_id, cfg, "points_enabled", "积分系统", category)],
                [InlineKeyboardButton("🪙 积分规则", callback_data=f"{CALLBACK_PREFIX}:points_rules_menu:{chat_id}")],
                [InlineKeyboardButton("🎰 积分抽奖", callback_data=f"{CALLBACK_PREFIX}:lottery_menu:{chat_id}")],
                [InlineKeyboardButton("🎰 发言抽奖", callback_data=f"{CALLBACK_PREFIX}:talk_lottery_menu:{chat_id}")],
                [InlineKeyboardButton("🎉 独立活动抽奖", callback_data=f"{CALLBACK_PREFIX}:event_lottery:{chat_id}")],
                [InlineKeyboardButton("💎 积分拍卖", callback_data=f"{CALLBACK_PREFIX}:auction_menu:{chat_id}")],
            ])
    elif category == "content":
        rows.append([InlineKeyboardButton("🤝 商业合作", callback_data=f"{CALLBACK_PREFIX}:business_coop:{chat_id}")])
        if bot_is_admin:
            rows.extend([
                [InlineKeyboardButton("📣 消息广播", callback_data=f"{CALLBACK_PREFIX}:group_broadcast:{chat_id}")],
                [InlineKeyboardButton("📢 广告推送设置", callback_data=f"{CALLBACK_PREFIX}:ad_push_menu:{chat_id}")],
            ])
    rows.append([InlineKeyboardButton("⬅️ 返回群设置", callback_data=f"{CALLBACK_PREFIX}:open:{chat_id}")])
    return InlineKeyboardMarkup(rows)


def _build_group_panel_keyboard(
    chat_id: str, cfg: dict, list_page: int = 1, *, bot_is_admin: bool = False
) -> InlineKeyboardMarkup:
    # Keep the landing page intentionally short: individual settings live in
    # focused category pages instead of one long, hard-to-scan keyboard.
    rows = [
        [InlineKeyboardButton(title, callback_data=f"{CALLBACK_PREFIX}:category:{chat_id}:{key}")]
        for key, (title, _description) in GROUP_SETTING_CATEGORIES.items()
        if key not in {"moderation", "points"} or bot_is_admin
    ]
    rows.append([
        InlineKeyboardButton("⬅️ 选择其他群", callback_data=f"{CALLBACK_PREFIX}:list:{max(1, list_page)}"),
        InlineKeyboardButton("🔄 刷新", callback_data=f"{CALLBACK_PREFIX}:open:{chat_id}"),
    ])
    return InlineKeyboardMarkup(rows)


async def _open_group_category_panel(
    query, context: ContextTypes.DEFAULT_TYPE, chat_id_str: str, category: str, user_id: int
):
    if category not in GROUP_SETTING_CATEGORIES:
        return await query.answer("设置分类无效。", show_alert=True)
    chat_id = _parse_chat_id(chat_id_str)
    if chat_id is None:
        return await query.answer("群ID无效。", show_alert=True)
    if not await _can_manage_group(context, user_id, chat_id):
        return await query.answer("你不是该群管理员，无法修改。", show_alert=True)
    cfg = get_group_whitelist(context).get(chat_id_str, {})
    if not isinstance(cfg, dict):
        cfg = {}
    bot_is_admin = await _is_bot_group_admin(context, chat_id)
    if category in {"moderation", "points"} and not bot_is_admin:
        return await query.answer("机器人不是该群管理员，无法配置此分类。", show_alert=True)
    await query.answer()
    list_page = int(context.user_data.get("group_setting_list_page", 1) or 1)
    return await query.edit_message_text(
        _build_group_category_text(chat_id_str, cfg, category, bot_is_admin=bot_is_admin),
        reply_markup=_build_group_category_keyboard(chat_id_str, cfg, category, list_page, bot_is_admin=bot_is_admin),
        parse_mode="HTML",
        disable_web_page_preview=True,
    )


def _build_group_panel_keyboard_for_user(
    chat_id: str,
    cfg: dict,
    user_id: int,
    list_page: int = 1,
    *,
    bot_is_admin: bool = False,
) -> InlineKeyboardMarkup:
    rows = list(
        _build_group_panel_keyboard(
            chat_id, cfg, list_page, bot_is_admin=bot_is_admin
        ).inline_keyboard
    )
    if _can_leave_group(user_id):
        rows.append(
            [
                InlineKeyboardButton(
                    "🚪 退出群聊",
                    callback_data=f"{CALLBACK_PREFIX}:leave:{chat_id}",
                )
            ]
        )
    return InlineKeyboardMarkup(rows)


async def _can_manage_group(
    context: ContextTypes.DEFAULT_TYPE, user_id: int, chat_id: int
) -> bool:
    # Delegated group-config administrators may manage every group linked to
    # this bot. Normal users still need native Telegram administrator rights.
    if has_admin_permission(context, user_id, "group_config"):
        return True

    cache = context.application.bot_data.setdefault("group_manage_cache", {})
    cache_key = f"{user_id}:{chat_id}"
    now_ts = time.time()
    hit = cache.get(cache_key)
    if isinstance(hit, dict):
        if now_ts - float(hit.get("ts", 0)) <= MANAGE_CHECK_CACHE_TTL_SEC:
            return bool(hit.get("ok", False))

    try:
        member = await context.bot.get_chat_member(chat_id, user_id)
        ok = member.status in {"administrator", "creator"}
        cache[cache_key] = {"ok": ok, "ts": now_ts}
        return ok
    except Exception:
        cache[cache_key] = {"ok": False, "ts": now_ts}
        return False


async def _is_bot_group_admin(context: ContextTypes.DEFAULT_TYPE, chat_id: int) -> bool:
    cache = context.application.bot_data.setdefault("group_bot_admin_cache", {})
    bot_id = getattr(context.bot, "id", 0)
    cache_key = f"{bot_id}:{chat_id}"
    now_ts = time.time()
    hit = cache.get(cache_key)
    if isinstance(hit, dict):
        if now_ts - float(hit.get("ts", 0)) <= MANAGE_CHECK_CACHE_TTL_SEC:
            return bool(hit.get("ok", False))

    try:
        member = await context.bot.get_chat_member(chat_id, bot_id)
        ok = member.status in {"administrator", "creator"}
        cache[cache_key] = {"ok": ok, "ts": now_ts}
        return ok
    except Exception:
        cache[cache_key] = {"ok": False, "ts": now_ts}
        return False


def _member_status(member) -> str:
    """Return a PTB-version-independent chat-member status string."""
    status = getattr(member, "status", "")
    return str(getattr(status, "value", status)).lower()


def _is_frozen_account(user) -> bool:
    """Whether Telegram identifies a user as a deleted/frozen account.

    The Bot API has historically represented these accounts by the display name
    ``Deleted Account`` rather than a stable boolean.  Prefer a boolean if a
    library/version supplies one, and otherwise use only exact well-known
    Telegram labels to avoid kicking ordinary members by a loose name match.
    """
    if bool(getattr(user, "is_deleted", False)):
        return True
    names = (
        getattr(user, "full_name", ""),
        getattr(user, "first_name", ""),
    )
    for name in names:
        normalized = re.sub(r"\s+", " ", str(name or "")).strip().casefold()
        if normalized in FROZEN_ACCOUNT_DISPLAY_NAMES:
            return True
    return False


async def _with_flood_retry(operation, *, attempts: int = 3):
    """Retry a Bot API request after Telegram's explicit flood-control delay."""
    for attempt in range(attempts):
        try:
            return await operation()
        except RetryAfter as exc:
            if attempt + 1 >= attempts:
                raise
            delay = getattr(exc, "retry_after", 0)
            try:
                delay = delay.total_seconds()
            except AttributeError:
                delay = float(delay)
            await asyncio.sleep(max(0.0, float(delay)) + 0.25)


async def _bot_can_restrict_members(
    context: ContextTypes.DEFAULT_TYPE, chat_id: int
) -> bool:
    """Check the exact permission required to remove a normal group member."""
    try:
        member = await _with_flood_retry(
            lambda: context.bot.get_chat_member(chat_id, context.bot.id)
        )
    except Exception:
        return False
    status = _member_status(member)
    return status in {"creator", "owner"} or bool(
        getattr(member, "can_restrict_members", False)
    )


def _load_legacy_shared_group_users(chat_id: int) -> dict:
    """Load pre-isolation group-member records without applying bot path mapping.

    ``load_json`` correctly maps normal files to ``data/<bot name>/...``.  That
    behavior is exactly why the old, shared ``data/group_users`` records cannot
    be read through it after migration.  The old files are only a supplemental
    source of user IDs; every ID is still verified against Telegram before a
    removal can happen.
    """
    path = os.path.join(LEGACY_SHARED_GROUP_USER_DIR, f"{chat_id}.json")
    try:
        with open(path, "r", encoding="utf-8") as file:
            users = json.load(file)
    except (OSError, ValueError, TypeError):
        return {}
    return users if isinstance(users, dict) else {}


def _frozen_scan_user_ids(chat_id: int) -> set[int]:
    """Return unique valid IDs from current and legacy member-record stores."""
    user_ids: set[int] = set()
    for users in (load_users(chat_id), _load_legacy_shared_group_users(chat_id)):
        if not isinstance(users, dict):
            continue
        for raw_user_id in users:
            try:
                user_ids.add(int(raw_user_id))
            except (TypeError, ValueError):
                continue
    return user_ids


async def _find_frozen_group_members(
    context: ContextTypes.DEFAULT_TYPE, chat_id: int
) -> tuple[list[int], int, int]:
    """Find removable deleted accounts among members known to this deployment.

    Telegram's Bot API cannot enumerate every member of a group.  The scan uses
    both the active bot's member records and the pre-isolation shared records,
    then rechecks each ID with ``get_chat_member`` before removal.
    """
    user_ids = _frozen_scan_user_ids(chat_id)
    if not user_ids:
        return [], 0, 0

    candidates: list[int] = []
    checked = 0
    unavailable = 0
    for user_id in user_ids:
        try:
            member = await _with_flood_retry(
                lambda user_id=user_id: context.bot.get_chat_member(chat_id, user_id)
            )
        except Exception:
            unavailable += 1
            continue
        finally:
            # Keep scans friendly to Bot API rate limits for large groups.
            await asyncio.sleep(FROZEN_SCAN_REQUEST_INTERVAL_SECONDS)

        checked += 1
        status = _member_status(member)
        user = getattr(member, "user", None)
        if (
            user
            and status in {"member", "restricted"}
            and not bool(getattr(user, "is_bot", False))
            and _is_frozen_account(user)
        ):
            candidates.append(user_id)
    return candidates, checked, unavailable


def _frozen_cleanup_confirm_keyboard(chat_id_str: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    "✅ 确认移除", callback_data=f"{CALLBACK_PREFIX}:clean_frozen_confirm:{chat_id_str}"
                ),
                InlineKeyboardButton(
                    "❌ 取消", callback_data=f"{CALLBACK_PREFIX}:clean_frozen_cancel:{chat_id_str}"
                ),
            ]
        ]
    )


async def _visible_group_data_for_user(
    context: ContextTypes.DEFAULT_TYPE, user_id: int, data: dict
) -> dict:
    # 只展示机器人当前仍在群内的群，避免离群后仍出现在配置列表
    active_data = {
        chat_id: cfg
        for chat_id, cfg in data.items()
        if _bot_is_still_in_group(cfg)
    }

    if is_super_admin(user_id):
        return active_data

    checks = []
    meta = []
    for chat_id_str, cfg in active_data.items():
        chat_id = _parse_chat_id(chat_id_str)
        if chat_id is None:
            continue
        meta.append((chat_id_str, cfg))
        checks.append(_can_manage_group(context, user_id, chat_id))

    results = await asyncio.gather(*checks, return_exceptions=True)
    visible = {}
    for idx, result in enumerate(results):
        if result is True:
            chat_id_str, cfg = meta[idx]
            visible[chat_id_str] = cfg
    return visible


async def _show_group_picker(update: Update, context: ContextTypes.DEFAULT_TYPE):
    data = get_group_whitelist(context)
    user = update.effective_user
    user_id = user.id if user else 0
    data = await _visible_group_data_for_user(context, user_id, data)
    include_global_ad = has_admin_permission(context, user_id, "global_ad_config")
    include_global_ai_reply = _can_manage_global_ai_reply(context, user_id)
    include_presence_refresh = _can_refresh_group_presence(context, user_id)
    if not data and not include_global_ad and not include_global_ai_reply and not include_presence_refresh:
        return await safe_reply(update, context, "暂无可配置的群记录。")
    page = 1
    context.user_data["group_setting_list_page"] = page
    keyboard = _build_group_list_keyboard(
        data,
        page,
        include_global_ad=include_global_ad,
        include_global_ai_reply=include_global_ai_reply,
        include_presence_refresh=include_presence_refresh,
        global_ai_reply_enabled=bool(get_global_ai_reply_config().get("enabled", False)),
    )
    text = _group_list_text(data, page)
    if keyboard.inline_keyboard:
        return await safe_reply(update, context, text, reply_markup=keyboard)
    return await safe_reply(update, context, "暂无可配置的群记录。")


def _parse_chat_id(raw: str) -> Optional[int]:
    try:
        return int(raw)
    except Exception:
        return None


async def _validate_bot_broadcast_target(
    context: ContextTypes.DEFAULT_TYPE, chat_id: int
):
    """Ensure the group-setting broadcast target is a real Telegram group.

    This menu always sends through the current bot account, so a positive ID
    must never be treated as a private user target.
    """
    if chat_id >= 0:
        raise ValueError("广播目标不是群聊，请重新从群配置中选择群组。")

    chat = await context.bot.get_chat(chat_id)
    if getattr(chat, "type", "") not in {"group", "supergroup"}:
        raise ValueError("广播目标不是群聊，请重新从群配置中选择群组。")
    return chat


async def _open_group_panel(
    query, context: ContextTypes.DEFAULT_TYPE, chat_id_str: str, user_id: int
):
    chat_id = _parse_chat_id(chat_id_str)
    if chat_id is None:
        return await query.answer("群ID无效", show_alert=True)

    data = get_group_whitelist(context)
    cfg = data.get(chat_id_str, {})
    if not _bot_is_still_in_group(cfg):
        # A button can remain in a user's Telegram client after the membership
        # update arrives.  Do not let that stale button reopen a departed group.
        return await query.answer("机器人已不在该群，无法配置。", show_alert=True)

    if not await _can_manage_group(context, user_id, chat_id):
        return await query.answer("你不是该群管理员，无法修改。", show_alert=True)

    bot_is_admin = await _is_bot_group_admin(context, chat_id)

    await query.answer()
    list_page = int(context.user_data.get("group_setting_list_page", 1) or 1)
    keyboard = _build_group_panel_keyboard_for_user(
        chat_id_str, cfg, user_id, list_page=list_page, bot_is_admin=bot_is_admin
    )
    if context.user_data.get("start_panel"):
        rows = list(keyboard.inline_keyboard)
        rows.append([InlineKeyboardButton("⬅️ 返回", callback_data="start:back")])
        keyboard = InlineKeyboardMarkup(rows)
    await query.edit_message_text(
        text=_build_group_panel_text(chat_id_str, cfg, bot_is_admin=bot_is_admin),
        reply_markup=keyboard,
        parse_mode="HTML",
        disable_web_page_preview=True,
    )


@register_command("群状态")
async def group_status(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _is_group_feature_enabled(context):
        return await safe_reply(update, context, "⚠️ 当前机器人未开启群功能。")
    if not update.message or not update.effective_chat:
        return
    chat_id = str(update.effective_chat.id)
    bot_is_admin = await _is_bot_group_admin(context, int(chat_id))
    group_config = get_group_whitelist(context).get(chat_id, {})
    if not group_config.get("enabled", False):
        return await safe_reply(update, context, "⚠️ 本群尚未启用主功能。")
    await update.message.reply_text(
        _build_group_panel_text(chat_id, group_config, bot_is_admin=bot_is_admin),
        parse_mode="HTML",
        disable_web_page_preview=True,
    )


@register_command("群开关", "群配置", "群设置")
async def group_help(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _is_group_feature_enabled(context):
        return await safe_reply(update, context, "⚠️ 当前机器人未开启群功能。")
    if not update.message:
        return

    if _is_group_chat(update):
        private_url = _private_chat_url(context)
        if private_url:
            keyboard = InlineKeyboardMarkup(
                [[InlineKeyboardButton("👉 去私聊配置", url=private_url)]]
            )
            await update.message.reply_text(
                "请在私聊里配置群功能，避免群内多机器人同时响应。",
                reply_markup=keyboard,
            )
            return
        return await safe_reply(update, context, "请私聊机器人发送“群配置”。")

    user = update.effective_user
    user_id = user.id if user else 0
    data = get_group_whitelist(context)
    data = await _visible_group_data_for_user(context, user_id, data)
    include_global_ad = has_admin_permission(context, user_id, "global_ad_config")
    include_global_ai_reply = _can_manage_global_ai_reply(context, user_id)
    if not data and not include_global_ad and not include_global_ai_reply:
        add_group_url = _add_group_url(context)
        reply_markup = (
            InlineKeyboardMarkup(
                [[InlineKeyboardButton("+ 添加群组", url=add_group_url)]]
            )
            if add_group_url
            else None
        )
        return await safe_reply(
            update, context, "暂无可配置的群记录。", reply_markup=reply_markup
        )
    page = 1
    context.user_data["group_setting_list_page"] = page
    keyboard = _build_group_list_keyboard(
        data,
        page,
        add_group_url=_add_group_url(context),
        include_global_ad=include_global_ad,
        include_global_ai_reply=include_global_ai_reply,
        global_ai_reply_enabled=bool(get_global_ai_reply_config().get("enabled", False)),
    )
    if not keyboard.inline_keyboard:
        return await safe_reply(update, context, "暂无可配置的群记录。")
    await update.message.reply_text(_group_list_text(data, page), reply_markup=keyboard)


@register_command("AI总开关", "AI回复总开关", "AI自动回复总开关")
async def global_ai_reply_setting(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message:
        return
    if not update.effective_user or not _can_manage_global_ai_reply(
        context, update.effective_user.id
    ):
        return await safe_reply(update, context, "❌ 只有机器人所有者或高级管理员可以设置 AI 总开关。")
    if update.effective_chat and update.effective_chat.type != "private":
        private_url = _private_chat_url(context)
        reply_markup = (
            InlineKeyboardMarkup([[InlineKeyboardButton("👉 去私聊配置", url=private_url)]])
            if private_url
            else None
        )
        return await safe_reply(update, context, "请在私聊里配置 AI 自动回复总开关。", reply_markup=reply_markup)
    cfg = get_global_ai_reply_config()
    return await update.message.reply_text(
        _build_global_ai_reply_settings_text(cfg, get_group_whitelist(context)),
        reply_markup=_build_global_ai_reply_settings_keyboard(cfg),
    )


@register_command("全群广告推送", "所有群广告推送")
async def global_ad_push_setting(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message:
        return
    if not update.effective_user or not _is_current_bot_owner(
        context, update.effective_user.id
    ):
        return await safe_reply(update, context, "❌ 只有机器人所有者可以设置。")
    if update.effective_chat and update.effective_chat.type != "private":
        private_url = _private_chat_url(context)
        reply_markup = (
            InlineKeyboardMarkup([[InlineKeyboardButton("👉 去私聊配置", url=private_url)]])
            if private_url
            else None
        )
        return await safe_reply(
            update, context, "请在私聊里配置全群广告推送。", reply_markup=reply_markup
        )
    cfg = _get_global_ad_push_config()
    groups = get_group_whitelist(context)
    return await update.message.reply_text(
        _build_global_ad_push_settings_text(cfg, groups),
        reply_markup=_build_global_ad_push_settings_keyboard(cfg),
        parse_mode="HTML",
        disable_web_page_preview=True,
    )


async def _redirect_to_private(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _is_group_feature_enabled(context):
        return await safe_reply(update, context, "⚠️ 当前机器人未开启群功能。")
    if _is_group_chat(update):
        return await group_help(update, context)
    await safe_reply(update, context, "请发送“群配置”并通过按钮操作。")


@register_command("群静默")
async def toggle_silent(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _redirect_to_private(update, context)


@register_command("群验证")
async def toggle_verification(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _redirect_to_private(update, context)


@register_command("群欢迎")
async def toggle_welcome(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _redirect_to_private(update, context)


@register_command("群广告")
async def toggle_ad_filter(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _redirect_to_private(update, context)


@register_command("群限频")
async def toggle_spam_limit(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _redirect_to_private(update, context)


@register_command("群限频条数", "限频条数")
async def set_spam_limit_count(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _redirect_to_private(update, context)


@register_command("群庄园")
async def toggle_manor(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _redirect_to_private(update, context)


@register_command("群好友")
async def toggle_friends(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _redirect_to_private(update, context)


@register_command("群成语")
async def toggle_chengyu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _redirect_to_private(update, context)


def _parse_ad_times(raw: str) -> list[str]:
    slots = []
    for p in (raw or "").replace("，", ",").split(","):
        x = p.strip()
        if len(x) != 5 or x[2] != ":":
            continue
        hh, mm = x[:2], x[3:]
        if not (hh.isdigit() and mm.isdigit()):
            continue
        h, m = int(hh), int(mm)
        if 0 <= h <= 23 and 0 <= m <= 59:
            slots.append(f"{h:02d}:{m:02d}")
    return sorted(set(slots))


def _parse_positive_int(text: str) -> Optional[int]:
    raw = str(text or "").strip()
    if not raw.isdigit():
        return None
    value = int(raw)
    if value < 1:
        return None
    return value


def _parse_group_id_list(text: str) -> list[str]:
    ids = []
    for item in str(text or "").replace("，", ",").replace("\n", ",").split(","):
        for part in item.split():
            raw = part.strip()
            if not raw:
                continue
            parsed = _parse_chat_id(raw)
            if parsed is not None:
                ids.append(str(parsed))
    return sorted(set(ids), key=ids.index)


@register_command("群广告推送")
async def ad_push_setting(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message or not update.effective_chat:
        return
    if not _is_group_chat(update):
        return await safe_reply(update, context, "请在群里使用此命令。")

    chat_id = str(update.effective_chat.id)
    user_id = update.effective_user.id if update.effective_user else 0
    if not await _can_manage_group(context, user_id, int(chat_id)):
        return await safe_reply(update, context, "❌ 仅群管理员可配置。")

    data = get_group_whitelist(context)
    cfg = data.get(chat_id, {})
    if not isinstance(cfg, dict):
        cfg = {}

    args = context.args or []
    if not args or args[0] in {"查看", "状态"}:
        mode = str(cfg.get("ad_push_mode", "interval"))
        interval = int(cfg.get("ad_push_interval_min", 120))
        times = str(cfg.get("ad_push_times", "")).strip() or "未设置"
        text = (
            "已设置"
            if isinstance(cfg.get(AD_PUSH_MESSAGE_KEY), dict)
            or str(cfg.get("ad_push_text", "")).strip()
            else "未设置"
        )
        enabled = "✅ 开启" if bool(cfg.get("ad_push_enabled", False)) else "🚫 关闭"
        return await safe_reply(
            update,
            context,
            (
                f"📢 群广告推送：{enabled}\n"
                f"模式：{'定时' if mode == 'fixed' else '间隔'}\n"
                f"间隔：每 {interval} 分钟\n"
                f"定时：{times}\n"
                f"文案：{text}\n\n"
                "用法：\n"
                "群广告推送 开启/关闭\n"
                "群广告推送 消息（回复一条消息）\n"
                "群广告推送 间隔 60\n"
                "群广告推送 定时 09:00,12:30,21:00\n"
                "群广告推送 模式 间隔/定时\n"
                "群广告推送 清空消息"
            ),
        )

    cmd = args[0].strip().lower()
    if cmd in {"开", "开启", "on", "true", "1"}:
        cfg["ad_push_enabled"] = True
        data[chat_id] = cfg
        save_json(GROUP_LIST_FILE, data)
        return await safe_reply(update, context, "✅ 群广告推送已开启")

    if cmd in {"关", "关闭", "off", "false", "0"}:
        cfg["ad_push_enabled"] = False
        data[chat_id] = cfg
        save_json(GROUP_LIST_FILE, data)
        return await safe_reply(update, context, "❌ 群广告推送已关闭")

    if cmd in {"消息", "message"}:
        source_msg = update.message.reply_to_message if update.message else None
        if not source_msg:
            return await safe_reply(update, context, "❗ 请回复一条要推送的消息。")
        try:
            cfg[AD_PUSH_MESSAGE_KEY] = build_message_payload(source_msg)
        except Exception as e:
            return await safe_reply(update, context, f"❌ 暂不支持该消息类型：{e}")
        data[chat_id] = cfg
        save_json(GROUP_LIST_FILE, data)
        return await safe_reply(update, context, "✅ 推送消息已保存。")

    if cmd in {"清空消息", "clear"}:
        cfg[AD_PUSH_MESSAGE_KEY] = None
        cfg["ad_push_text"] = ""
        data[chat_id] = cfg
        save_json(GROUP_LIST_FILE, data)
        return await safe_reply(update, context, "✅ 推送消息已清空。")

    if cmd in {"间隔", "interval"}:
        if len(args) < 2 or not args[1].isdigit():
            return await safe_reply(
                update,
                context,
                f"❗ 请输入分钟数（{AD_PUSH_MIN_INTERVAL}-{AD_PUSH_MAX_INTERVAL}）",
            )
        interval = int(args[1])
        if interval < AD_PUSH_MIN_INTERVAL or interval > AD_PUSH_MAX_INTERVAL:
            return await safe_reply(
                update,
                context,
                f"❗ 间隔范围：{AD_PUSH_MIN_INTERVAL}-{AD_PUSH_MAX_INTERVAL} 分钟",
            )
        cfg["ad_push_mode"] = "interval"
        cfg["ad_push_interval_min"] = interval
        data[chat_id] = cfg
        save_json(GROUP_LIST_FILE, data)
        return await safe_reply(
            update, context, f"✅ 已设置广告间隔推送：每 {interval} 分钟"
        )

    if cmd in {"定时", "time"}:
        raw = " ".join(args[1:]).strip() if len(args) > 1 else ""
        slots = _parse_ad_times(raw)
        if not slots:
            return await safe_reply(
                update, context, "❗ 时间格式示例：09:00,12:30,21:00"
            )
        cfg["ad_push_mode"] = "fixed"
        cfg["ad_push_times"] = ",".join(slots)
        data[chat_id] = cfg
        save_json(GROUP_LIST_FILE, data)
        return await safe_reply(
            update, context, f"✅ 已设置广告定时推送：{','.join(slots)}"
        )

    if cmd in {"模式", "mode"}:
        if len(args) < 2:
            return await safe_reply(
                update, context, "❗ 用法：群广告推送 模式 间隔/定时"
            )
        mode_raw = args[1].strip().lower()
        if mode_raw in {"间隔", "interval"}:
            cfg["ad_push_mode"] = "interval"
        elif mode_raw in {"定时", "fixed", "time"}:
            cfg["ad_push_mode"] = "fixed"
        else:
            return await safe_reply(update, context, "❗ 模式仅支持：间隔 或 定时")
        data[chat_id] = cfg
        save_json(GROUP_LIST_FILE, data)
        return await safe_reply(update, context, f"✅ 已切换广告推送模式为：{args[1]}")

    await safe_reply(update, context, "❗ 参数错误，发送「群广告推送 查看」查看用法。")


async def group_setting_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not query or not query.data:
        return
    if not _is_group_feature_enabled(context):
        return await query.answer("当前机器人未开启群功能。", show_alert=False)

    if not update.effective_chat or update.effective_chat.type != "private":
        return await query.answer("请在私聊里操作配置。", show_alert=True)

    parts = query.data.split(":")
    if len(parts) < 2 or parts[0] != CALLBACK_PREFIX:
        return

    action = parts[1]
    user_id = update.effective_user.id
    data = get_group_whitelist(context)

    if action == "ai_reply_global_menu":
        if not _can_manage_global_ai_reply(context, user_id):
            return await query.answer("只有机器人所有者或高级管理员可以设置 AI 总开关。", show_alert=True)
        return await _open_global_ai_reply_settings_panel(query, context)

    if action == "ai_reply_global_toggle":
        if not _can_manage_global_ai_reply(context, user_id):
            return await query.answer("只有机器人所有者或高级管理员可以设置 AI 总开关。", show_alert=True)
        cfg = get_global_ai_reply_config()
        cfg["enabled"] = not bool(cfg.get("enabled", False))
        save_global_ai_reply_config(cfg)
        await query.answer("✅ AI 自动回复总开关已更新", show_alert=False)
        return await query.edit_message_text(
            _build_global_ai_reply_settings_text(cfg, data),
            reply_markup=_build_global_ai_reply_settings_keyboard(cfg),
        )

    if action.startswith("global_ad"):
        if not has_admin_permission(context, user_id, "global_ad_config"):
            return await query.answer("你没有全群广告推送权限。", show_alert=True)
        cfg = _get_global_ad_push_config()
        groups = get_group_whitelist(context)

        if action in {"global_ad_menu", "global_ad_back"}:
            context.user_data.pop("group_setting_stage", None)
            await query.answer()
            return await query.edit_message_text(
                _build_global_ad_push_settings_text(cfg, groups),
                reply_markup=_build_global_ad_push_settings_keyboard(cfg),
                parse_mode="HTML",
                disable_web_page_preview=True,
            )

        if action == "global_ad_add":
            if len(cfg.get("ads", [])) >= MAX_GLOBAL_ADS:
                return await query.answer(f"最多只能设置 {MAX_GLOBAL_ADS} 条广告。", show_alert=True)
            ad_id = int(cfg.get("next_id", 1) or 1)
            cfg.setdefault("ads", []).append(_default_global_ad(ad_id))
            cfg["next_id"] = ad_id + 1
            _save_global_ad_push_config(cfg)
            ad = _find_global_ad(cfg, ad_id)
            await query.answer("已新增广告，请继续设置内容。")
            return await query.edit_message_text(
                _build_global_ad_detail_text(ad, groups),
                reply_markup=_build_global_ad_detail_keyboard(ad),
                parse_mode="HTML",
                disable_web_page_preview=True,
            )

        try:
            ad_id = int(parts[2])
        except (IndexError, ValueError):
            return await query.answer("广告参数无效。", show_alert=True)
        ad = _find_global_ad(cfg, ad_id)
        if not ad:
            return await query.answer("广告不存在或已删除。", show_alert=True)

        if action == "global_ad_buttons" or action.startswith("global_ad_button_"):
            # Navigating within the button editor cancels any older text-entry
            # stage before opening the next panel.
            context.user_data.pop("group_setting_stage", None)

        if action == "global_ad_open":
            await query.answer()
            return await query.edit_message_text(
                _build_global_ad_detail_text(ad, groups),
                reply_markup=_build_global_ad_detail_keyboard(ad),
                parse_mode="HTML",
                disable_web_page_preview=True,
            )

        if action == "global_ad_toggle":
            ad["enabled"] = not bool(ad.get("enabled", False))
            _save_global_ad_push_config(cfg)
            await query.answer("已开启此广告" if ad["enabled"] else "已关闭此广告")
            return await query.edit_message_text(
                _build_global_ad_detail_text(ad, groups),
                reply_markup=_build_global_ad_detail_keyboard(ad),
                parse_mode="HTML",
                disable_web_page_preview=True,
            )

        if action == "global_ad_delete":
            cfg["ads"] = [item for item in cfg.get("ads", []) if item.get("id") != ad_id]
            _save_global_ad_push_config(cfg)
            await query.answer("广告已删除。")
            return await query.edit_message_text(
                _build_global_ad_push_settings_text(cfg, groups),
                reply_markup=_build_global_ad_push_settings_keyboard(cfg),
                parse_mode="HTML",
                disable_web_page_preview=True,
            )

        if action in {"global_ad_mode_interval", "global_ad_mode_fixed"}:
            ad["mode"] = "fixed" if action.endswith("fixed") else "interval"
            _save_global_ad_push_config(cfg)
            await query.answer(f"已切换为{_global_ad_mode_text(ad)}模式")
            return await query.edit_message_text(
                _build_global_ad_detail_text(ad, groups),
                reply_markup=_build_global_ad_detail_keyboard(ad),
                parse_mode="HTML",
                disable_web_page_preview=True,
            )

        if action == "global_ad_excludes":
            await query.answer()
            return await query.edit_message_text(
                f"🚫 广告 #{ad_id} 排除群设置\n\n点击群名称切换“排除/发送”。",
                reply_markup=_build_global_ad_exclude_keyboard(ad, groups),
            )

        if action == "global_ad_exclude_toggle":
            if len(parts) < 4:
                return await query.answer("群参数无效。", show_alert=True)
            chat_id = str(parts[3])
            available = {group_id for group_id, _cfg in _active_global_ad_groups(groups)}
            if chat_id not in available:
                return await query.answer("该群不在当前机器人可发送的群列表中。", show_alert=True)
            excluded = [str(item) for item in ad.get("exclude_group_ids", [])]
            if chat_id in excluded:
                excluded.remove(chat_id)
                tip = "已恢复向该群发送"
            else:
                excluded.append(chat_id)
                tip = "已排除该群"
            ad["exclude_group_ids"] = excluded
            _save_global_ad_push_config(cfg)
            await query.answer(tip)
            return await query.edit_message_reply_markup(
                reply_markup=_build_global_ad_exclude_keyboard(ad, groups)
            )

        if action == "global_ad_pin":
            ad["pin"] = not bool(ad.get("pin", False))
            _save_global_ad_push_config(cfg)
            await query.answer("已开启发送后置顶" if ad["pin"] else "已关闭发送后置顶")
            return await query.edit_message_text(
                _build_global_ad_detail_text(ad, groups),
                reply_markup=_build_global_ad_detail_keyboard(ad),
                parse_mode="HTML",
                disable_web_page_preview=True,
            )

        if action == "global_ad_send_now":
            await query.answer("正在立即发送…")
            sent, failed, reason = await _send_global_ad_now(context, ad, groups)
            if reason:
                return await query.message.reply_text(f"❌ {reason}")
            return await query.message.reply_text(
                f"🚀 广告 #{ad_id} 已立即发送：成功 {sent} 个群，失败 {failed} 个群。"
            )
        if action == "global_ad_cover":
            context.user_data["group_setting_stage"] = {
                "kind": "global_ad",
                "field": "media",
                "ad_id": ad_id,
            }
            return await query.edit_message_text(
                f"🖼 请逐张发送广告图片或视频（最多 {MAX_AD_MEDIA} 张）。\n\n"
                "发送完后请输入“完成”保存；发送“清空”可移除全部图片/视频。",
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton(
                        "⬅️ 返回广告",
                        callback_data=f"{CALLBACK_PREFIX}:global_ad_open:{ad_id}",
                    )
                ]]),
            )

        if action == "global_ad_buttons":
            await query.answer()
            return await query.edit_message_text(
                _ad_button_manager_text("全群广告底部按钮", ad),
                reply_markup=_global_ad_button_manager_markup(ad),
                parse_mode="HTML",
                disable_web_page_preview=True,
            )
        if action == "global_ad_button_add":
            buttons = ad.setdefault("buttons", [])
            if len(buttons) >= MAX_AD_BUTTONS:
                return await query.answer(f"最多只能设置 {MAX_AD_BUTTONS} 个按钮。", show_alert=True)
            buttons.append({"text": "新按钮", "url": "https://t.me/"})
            _save_global_ad_push_config(cfg)
            index = len(buttons)
            await query.answer("已添加按钮，请继续修改文字和链接。")
            return await query.edit_message_text(
                _ad_button_detail_text("全群广告底部按钮", index, buttons[-1]),
                reply_markup=_global_ad_button_detail_markup(ad, index, buttons[-1]),
                parse_mode="HTML",
                disable_web_page_preview=True,
            )
        if action == "global_ad_button_clear":
            ad["buttons"] = []
            _save_global_ad_push_config(cfg)
            await query.answer("已清空全部按钮。")
            return await query.edit_message_text(
                _ad_button_manager_text("全群广告底部按钮", ad),
                reply_markup=_global_ad_button_manager_markup(ad),
                parse_mode="HTML",
                disable_web_page_preview=True,
            )
        if action == "global_ad_button_bulk":
            context.user_data["group_setting_stage"] = {
                "kind": "global_ad", "field": "buttons", "ad_id": ad_id,
            }
            await query.answer()
            return await query.edit_message_text(
                "📋 请批量覆盖底部按钮。每行一个按钮，格式：\n"
                "<code>按钮文字 | https://链接</code>\n"
                "若要与前一个按钮同一行：<code>按钮文字 | https://链接 | 同行</code>\n\n"
                f"最多 {MAX_AD_BUTTONS} 个按钮；发送“清空”可移除全部按钮。",
                parse_mode="HTML",
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("⬅️ 返回按钮列表", callback_data=f"{CALLBACK_PREFIX}:global_ad_buttons:{ad_id}")
                ]]),
            )
        if action == "global_ad_button_layout":
            await query.answer()
            return await query.edit_message_text(
                _ad_button_layout_text("全群广告底部按钮", ad),
                reply_markup=_global_ad_button_layout_markup(ad),
                parse_mode="HTML",
                disable_web_page_preview=True,
            )
        if action == "global_ad_button_layout_preset":
            try:
                per_row = int(parts[3])
            except (IndexError, ValueError):
                return await query.answer("排版参数无效。", show_alert=True)
            if not apply_per_row_layout(ad["buttons"], per_row):
                return await query.answer("每行按钮数仅支持 1 至 8 个。", show_alert=True)
            _save_global_ad_push_config(cfg)
            await query.answer(f"已按每行 {per_row} 个按钮排版。")
            return await query.edit_message_text(
                _ad_button_layout_text("全群广告底部按钮", ad),
                reply_markup=_global_ad_button_layout_markup(ad),
                parse_mode="HTML",
                disable_web_page_preview=True,
            )
        if action in {
            "global_ad_button_layout_open",
            "global_ad_button_layout_move",
            "global_ad_button_layout_row",
            "global_ad_button_layout_swap_menu",
            "global_ad_button_layout_swap",
        }:
            try:
                button_index = int(parts[3])
            except (IndexError, ValueError):
                return await query.answer("按钮参数无效。", show_alert=True)
            button = _ad_button_at(ad, button_index)
            if not button:
                return await query.answer("按钮不存在或已删除。", show_alert=True)
            if action == "global_ad_button_layout_open":
                await query.answer()
                return await query.edit_message_text(
                    f"📐 全群广告底部按钮 · #{button_index} 排版设置",
                    reply_markup=_global_ad_button_layout_detail_markup(ad, button_index),
                )
            if action == "global_ad_button_layout_move":
                direction = parts[4] if len(parts) >= 5 else ""
                new_index = move_button(ad["buttons"], button_index, direction)
                if new_index is None:
                    return await query.answer("已经不能再移动了。", show_alert=True)
                _save_global_ad_push_config(cfg)
                await query.answer("已调整按钮顺序。")
                return await query.edit_message_text(
                    f"📐 全群广告底部按钮 · #{new_index} 排版设置",
                    reply_markup=_global_ad_button_layout_detail_markup(ad, new_index),
                )
            if action == "global_ad_button_layout_row":
                mode = parts[4] if len(parts) >= 5 else ""
                if mode not in {"same", "new"} or not set_button_row_mode(
                    ad["buttons"], button_index, same_row=mode == "same"
                ):
                    return await query.answer("无法应用该行布局（每行最多 8 个按钮）。", show_alert=True)
                _save_global_ad_push_config(cfg)
                await query.answer("已更新按钮所在行。")
                return await query.edit_message_text(
                    f"📐 全群广告底部按钮 · #{button_index} 排版设置",
                    reply_markup=_global_ad_button_layout_detail_markup(ad, button_index),
                )
            if action == "global_ad_button_layout_swap_menu":
                await query.answer()
                return await query.edit_message_text(
                    f"🔀 选择要与按钮 #{button_index} 交换的位置：",
                    reply_markup=_global_ad_button_layout_swap_markup(ad, button_index),
                )
            try:
                target_index = int(parts[4])
            except (IndexError, ValueError):
                return await query.answer("交换位置参数无效。", show_alert=True)
            if not swap_buttons(ad["buttons"], button_index, target_index):
                return await query.answer("无法交换该按钮位置。", show_alert=True)
            _save_global_ad_push_config(cfg)
            await query.answer("已交换按钮位置。")
            return await query.edit_message_text(
                _ad_button_layout_text("全群广告底部按钮", ad),
                reply_markup=_global_ad_button_layout_markup(ad),
                parse_mode="HTML",
                disable_web_page_preview=True,
            )

        if action in {"global_ad_button_open", "global_ad_button_delete", "global_ad_button_field", "global_ad_button_style_menu", "global_ad_button_style"}:
            try:
                button_index = int(parts[3])
            except (IndexError, ValueError):
                return await query.answer("按钮参数无效。", show_alert=True)
            button = _ad_button_at(ad, button_index)
            if not button:
                return await query.answer("按钮不存在或已删除。", show_alert=True)
            if action == "global_ad_button_open":
                await query.answer()
                return await query.edit_message_text(
                    _ad_button_detail_text("全群广告底部按钮", button_index, button),
                    reply_markup=_global_ad_button_detail_markup(ad, button_index, button),
                    parse_mode="HTML",
                    disable_web_page_preview=True,
                )
            if action == "global_ad_button_delete":
                ad["buttons"].pop(button_index - 1)
                _save_global_ad_push_config(cfg)
                await query.answer("已删除按钮。")
                return await query.edit_message_text(
                    _ad_button_manager_text("全群广告底部按钮", ad),
                    reply_markup=_global_ad_button_manager_markup(ad),
                    parse_mode="HTML",
                    disable_web_page_preview=True,
                )
            if action == "global_ad_button_field":
                field = parts[4] if len(parts) >= 5 else ""
                if field not in {"text", "url", "emoji"}:
                    return await query.answer("按钮设置项无效。", show_alert=True)
                context.user_data["group_setting_stage"] = {
                    "kind": "global_ad", "field": f"button_{field}",
                    "ad_id": ad_id, "button_index": button_index,
                }
                prompts = {
                    "text": "请输入新的按钮文字（最多 64 个字符）。",
                    "url": "请输入新的按钮链接，必须以 http://、https:// 或 tg:// 开头。",
                    "emoji": "请发送一个会员表情，系统会读取其中第一个表情作为按钮图标；发送“清空”可移除。",
                }
                await query.answer()
                return await query.edit_message_text(
                    prompts[field],
                    reply_markup=InlineKeyboardMarkup([[
                        InlineKeyboardButton("⬅️ 返回按钮", callback_data=f"{CALLBACK_PREFIX}:global_ad_button_open:{ad_id}:{button_index}")
                    ]]),
                )
            if action == "global_ad_button_style_menu":
                await query.answer()
                return await query.edit_message_text(
                    "🎨 请选择按钮颜色。",
                    reply_markup=_ad_button_style_keyboard(
                        style_callback=lambda style: f"{CALLBACK_PREFIX}:global_ad_button_style:{ad_id}:{button_index}:{style}",
                        back_callback=f"{CALLBACK_PREFIX}:global_ad_button_open:{ad_id}:{button_index}",
                    ),
                )
            style = parts[4] if len(parts) >= 5 else ""
            if style not in {"default", "primary", "success", "danger"}:
                return await query.answer("按钮颜色无效。", show_alert=True)
            if style == "default":
                button.pop("style", None)
            else:
                button["style"] = style
            _save_global_ad_push_config(cfg)
            await query.answer("已更新按钮颜色。")
            return await query.edit_message_text(
                _ad_button_detail_text("全群广告底部按钮", button_index, button),
                reply_markup=_global_ad_button_detail_markup(ad, button_index, button),
                parse_mode="HTML",
                disable_web_page_preview=True,
            )
        if action in {"global_ad_name", "global_ad_text", "global_ad_message", "global_ad_interval", "global_ad_times"}:
            field = action.removeprefix("global_ad_")
            context.user_data["group_setting_stage"] = {
                "kind": "global_ad",
                "field": field,
                "ad_id": ad_id,
            }
            back_markup = InlineKeyboardMarkup(
                [[InlineKeyboardButton("⬅️ 返回广告", callback_data=f"{CALLBACK_PREFIX}:global_ad_open:{ad_id}")]]
            )
            prompts = {
                "name": "请输入广告名称（最多 64 个字符）；发送“清空”可移除名称。",
                "text": "请输入广告文案；发送“清空”可移除。",
                "message": "请发送要用于全群推送的消息。支持文本、图片、视频、文件、语音等；发送“清空”可移除。",
                "interval": f"请输入广告间隔（分钟，{AD_PUSH_MIN_INTERVAL}-{AD_PUSH_MAX_INTERVAL}）。",
                "times": "请输入定时时间，如：09:00,12:30,21:00",
            }
            await query.answer()
            return await query.edit_message_text(prompts[field], reply_markup=back_markup)

        return await query.answer("未知广告操作。", show_alert=True)

    if action == "refresh_presence":
        if not _can_refresh_group_presence(context, user_id):
            return await query.answer("仅机器人所有者或高级管理员可刷新群状态。", show_alert=True)

        await query.answer("正在向 Telegram 核对群状态…")
        summary = await refresh_tracked_group_memberships(context)
        data = get_group_whitelist(context)
        visible_data = await _visible_group_data_for_user(context, user_id, data)
        page = int(context.user_data.get("group_setting_list_page", 1) or 1)
        keyboard = _build_group_list_keyboard(
            visible_data,
            page,
            add_group_url=_add_group_url(context),
            include_global_ad=has_admin_permission(context, user_id, "global_ad_config"),
            include_global_ai_reply=_can_manage_global_ai_reply(context, user_id),
            include_presence_refresh=_can_refresh_group_presence(context, user_id),
            global_ai_reply_enabled=bool(get_global_ai_reply_config().get("enabled", False)),
        )
        summary_text = (
            f"✅ 群状态已刷新：核对 {summary['checked']} 个，"
            f"仍在群 {summary['active']} 个，离群 {summary['departed']} 个，"
            f"更新 {summary['changed']} 个"
        )
        if summary["failed"]:
            summary_text += f"，失败 {summary['failed']} 个"
        return await query.edit_message_text(
            f"{summary_text}。\n\n{_group_list_text(visible_data, page)}",
            reply_markup=keyboard,
        )

    if action == "list":
        visible_data = await _visible_group_data_for_user(context, user_id, data)
        page = 1
        if len(parts) >= 3:
            try:
                page = int(parts[2])
            except Exception:
                page = 1
        context.user_data["group_setting_list_page"] = page
        await query.answer()
        keyboard = _build_group_list_keyboard(
            visible_data,
            page,
            add_group_url=_add_group_url(context),
            include_global_ad=has_admin_permission(context, user_id, "global_ad_config"),
            include_global_ai_reply=_can_manage_global_ai_reply(context, user_id),
            include_presence_refresh=_can_refresh_group_presence(context, user_id),
            global_ai_reply_enabled=bool(get_global_ai_reply_config().get("enabled", False)),
        )
        if not keyboard.inline_keyboard:
            return await query.edit_message_text("暂无可配置的群记录。")
        if context.user_data.get("start_panel"):
            rows = list(keyboard.inline_keyboard)
            rows.append([InlineKeyboardButton("⬅️ 返回", callback_data="start:back")])
            keyboard = InlineKeyboardMarkup(rows)
        return await query.edit_message_text(
            _group_list_text(visible_data, page), reply_markup=keyboard
        )

    if action == "clean_frozen" and len(parts) >= 3:
        chat_id_str = parts[2]
        chat_id = _parse_chat_id(chat_id_str)
        if chat_id is None:
            return await query.answer("群ID无效。", show_alert=True)
        if not await _can_manage_group(context, user_id, chat_id):
            return await query.answer("你不是该群管理员，无法清理。", show_alert=True)
        if not await _bot_can_restrict_members(context, chat_id):
            return await query.answer(
                "机器人缺少“封禁用户/限制成员”权限，无法移除成员。",
                show_alert=True,
            )

        await query.answer("正在扫描机器人已记录的群成员…")
        await query.edit_message_text(
            "🔎 正在扫描冻结账号，请稍候…\n\n"
            "仅扫描机器人当前及历史记录过的成员；Telegram Bot API 无法直接列出全体群成员。"
        )
        candidates, checked, unavailable = await _find_frozen_group_members(
            context, chat_id
        )
        context.user_data[FROZEN_ACCOUNT_SCAN_KEY] = {
            "chat_id": chat_id,
            "user_ids": candidates,
            "created_at": time.time(),
        }
        detail = f"已核对 {checked} 位已记录成员"
        if unavailable:
            detail += f"，{unavailable} 位无法读取或已不在群内"
        if not candidates:
            return await query.edit_message_text(
                "✅ 未发现可移除的冻结账号。\n\n"
                f"{detail}。\n"
                "识别规则：Telegram 明确标为 Deleted Account / 已注销账户的普通成员。",
                reply_markup=InlineKeyboardMarkup(
                    [[InlineKeyboardButton("⬅️ 返回群配置", callback_data=f"{CALLBACK_PREFIX}:open:{chat_id_str}")]]
                ),
            )
        return await query.edit_message_text(
            "⚠️ 发现冻结账号\n\n"
            f"{detail}，其中 {len(candidates)} 位符合冻结账号标识。\n"
            "确认后会将这些普通成员踢出群聊（封禁后立即解除封禁，不会永久拉黑）。\n\n"
            "仅会处理 Telegram 明确显示为 Deleted Account / 已注销账户的账号。",
            reply_markup=_frozen_cleanup_confirm_keyboard(chat_id_str),
        )

    if action == "clean_frozen_cancel" and len(parts) >= 3:
        chat_id_str = parts[2]
        scan = context.user_data.get(FROZEN_ACCOUNT_SCAN_KEY)
        if isinstance(scan, dict) and str(scan.get("chat_id")) == chat_id_str:
            context.user_data.pop(FROZEN_ACCOUNT_SCAN_KEY, None)
        return await _open_group_panel(query, context, chat_id_str, user_id)

    if action == "clean_frozen_confirm" and len(parts) >= 3:
        chat_id_str = parts[2]
        chat_id = _parse_chat_id(chat_id_str)
        if chat_id is None:
            return await query.answer("群ID无效。", show_alert=True)
        if not await _can_manage_group(context, user_id, chat_id):
            return await query.answer("你不是该群管理员，无法清理。", show_alert=True)
        if not await _bot_can_restrict_members(context, chat_id):
            return await query.answer(
                "机器人缺少“封禁用户/限制成员”权限，无法移除成员。",
                show_alert=True,
            )

        scan = context.user_data.get(FROZEN_ACCOUNT_SCAN_KEY)
        scan_chat_id = scan.get("chat_id") if isinstance(scan, dict) else None
        created_at = scan.get("created_at", 0) if isinstance(scan, dict) else 0
        candidate_ids = scan.get("user_ids") if isinstance(scan, dict) else None
        if (
            scan_chat_id != chat_id
            or not isinstance(candidate_ids, list)
            or time.time() - float(created_at or 0) > FROZEN_ACCOUNT_SCAN_MAX_AGE_SECONDS
        ):
            context.user_data.pop(FROZEN_ACCOUNT_SCAN_KEY, None)
            return await query.answer("扫描结果已过期，请重新扫描后再确认。", show_alert=True)

        await query.answer("正在移除冻结账号…")
        await query.edit_message_text(
            f"🧹 正在移除 {len(candidate_ids)} 个冻结账号，请稍候…"
        )
        removed = 0
        unban_failed = 0
        skipped = 0
        failed = 0
        for raw_user_id in candidate_ids:
            try:
                member = await _with_flood_retry(
                    lambda user_id=int(raw_user_id): context.bot.get_chat_member(chat_id, user_id)
                )
                status = _member_status(member)
                member_user = getattr(member, "user", None)
                if (
                    not member_user
                    or status not in {"member", "restricted"}
                    or bool(getattr(member_user, "is_bot", False))
                    or not _is_frozen_account(member_user)
                ):
                    skipped += 1
                    continue

                user_id_to_remove = int(raw_user_id)
                await _with_flood_retry(
                    lambda: context.bot.ban_chat_member(chat_id, user_id_to_remove)
                )
                removed += 1
                try:
                    await _with_flood_retry(
                        lambda: context.bot.unban_chat_member(
                            chat_id, user_id_to_remove, only_if_banned=True
                        )
                    )
                except Exception as exc:
                    # The account has still left the group.  Report this so an
                    # administrator knows that it remains banned rather than
                    # silently treating a temporary kick as a permanent ban.
                    unban_failed += 1
                    print(
                        f"清理冻结账号后解除封禁失败 chat={chat_id} user={user_id_to_remove}: {exc}"
                    )
            except Exception as exc:
                failed += 1
                print(f"清理冻结账号失败 chat={chat_id} user={raw_user_id}: {exc}")
            finally:
                await asyncio.sleep(FROZEN_SCAN_REQUEST_INTERVAL_SECONDS)

        context.user_data.pop(FROZEN_ACCOUNT_SCAN_KEY, None)
        summary = f"✅ 清理完成：已移出 {removed} 个冻结账号"
        if skipped:
            summary += f"，跳过 {skipped} 个状态已变化的账号"
        if failed:
            summary += f"，失败 {failed} 个"
        if unban_failed:
            summary += f"。其中 {unban_failed} 个已移出但解除封禁失败，仍处于封禁状态"
        return await query.edit_message_text(
            summary + "。",
            reply_markup=InlineKeyboardMarkup(
                [[InlineKeyboardButton("⬅️ 返回群配置", callback_data=f"{CALLBACK_PREFIX}:open:{chat_id_str}")]]
            ),
        )

    if (action.startswith("group_lock_") or action == "group_unlock_now") and len(parts) >= 3:
        chat_id_str = parts[2]
        chat_id = _parse_chat_id(chat_id_str)
        if chat_id is None:
            return await query.answer("群ID无效。", show_alert=True)
        if not await _can_manage_group(context, user_id, chat_id):
            return await query.answer("你不是该群管理员，无法修改。", show_alert=True)
        if not await _bot_can_restrict_group_members(context, chat_id):
            return await query.answer("机器人缺少“限制成员”管理员权限。", show_alert=True)

        cfg = data.get(chat_id_str, {})
        if not isinstance(cfg, dict):
            cfg = {}

        if action == "group_lock_menu":
            return await _open_group_lock_panel(query, context, chat_id_str, user_id)

        if action == "group_lock_toggle":
            cfg["group_lock_enabled"] = not bool(cfg.get("group_lock_enabled", False))
            if not cfg["group_lock_enabled"]:
                cfg["group_lock_schedule_enabled"] = False
            data[chat_id_str] = cfg
            save_json(GROUP_LIST_FILE, data)
            await query.answer("已开启关群功能。" if cfg["group_lock_enabled"] else "已关闭关群功能。")
            return await query.edit_message_text(
                _group_lock_settings_text(chat_id_str, cfg),
                reply_markup=_group_lock_settings_keyboard(chat_id_str, cfg),
                parse_mode="HTML",
                disable_web_page_preview=True,
            )

        if action == "group_lock_schedule_toggle":
            if not bool(cfg.get("group_lock_enabled", False)):
                cfg["group_lock_enabled"] = True
            cfg["group_lock_schedule_enabled"] = not bool(
                cfg.get("group_lock_schedule_enabled", False)
            )
            data[chat_id_str] = cfg
            save_json(GROUP_LIST_FILE, data)
            await query.answer(
                "已开启自动锁群。"
                if cfg["group_lock_schedule_enabled"]
                else "已关闭自动锁群。"
            )
            return await query.edit_message_text(
                _group_lock_settings_text(chat_id_str, cfg),
                reply_markup=_group_lock_settings_keyboard(chat_id_str, cfg),
                parse_mode="HTML",
                disable_web_page_preview=True,
            )

        if action in {"group_lock_now", "group_unlock_now"}:
            if not bool(cfg.get("group_lock_enabled", False)):
                return await query.answer("请先启用关群功能。", show_alert=True)
            locked = action == "group_lock_now"
            ok, detail = await _apply_group_lock_state(
                context, chat_id, cfg, locked=locked, announce=True
            )
            if not ok:
                return await query.answer(detail, show_alert=True)
            data[chat_id_str] = cfg
            save_json(GROUP_LIST_FILE, data)
            await query.answer(detail)
            return await query.edit_message_text(
                _group_lock_settings_text(chat_id_str, cfg),
                reply_markup=_group_lock_settings_keyboard(chat_id_str, cfg),
                parse_mode="HTML",
                disable_web_page_preview=True,
            )

        if action == "group_lock_edit" and len(parts) >= 4:
            field = parts[3]
            stage_by_field = {
                "command": "group_lock_command",
                "unlock_command": "group_unlock_command",
                "message": "group_lock_message",
                "unlock_message": "group_unlock_message",
                "schedule": "group_lock_schedule",
            }
            prompt_by_field = {
                "command": "请输入锁群命令，例如：锁群。支持输入 /锁群，保存时会自动去掉 /。",
                "unlock_command": "请输入解锁群命令，例如：解锁群。支持输入 /解锁群，保存时会自动去掉 /。",
                "message": "请输入锁群后的提示语。发送“默认”恢复默认提示。",
                "unlock_message": "请输入解锁后的提示语。发送“默认”恢复默认提示。",
                "schedule": "请输入“锁群时间 解锁时间”，例如：24:00 08:00 或 22:30,08:00。",
            }
            stage = stage_by_field.get(field)
            if not stage:
                return await query.answer("配置项无效。", show_alert=True)
            context.user_data["group_setting_stage"] = stage
            context.user_data["group_setting_chat_id"] = chat_id_str
            await query.answer()
            return await query.edit_message_text(
                prompt_by_field[field],
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(
                    "⬅️ 返回关群设置",
                    callback_data=f"{CALLBACK_PREFIX}:group_lock_menu:{chat_id_str}",
                )]]),
            )

        return await query.answer("关群操作无效。", show_alert=True)

    if action == "category" and len(parts) >= 4:
        return await _open_group_category_panel(
            query, context, parts[2], parts[3], user_id
        )

    if action == "verify_method" and len(parts) >= 4:
        chat_id_str, category = parts[2], parts[3]
        chat_id = _parse_chat_id(chat_id_str)
        if chat_id is None:
            return await query.answer("群ID无效。", show_alert=True)
        if not await _can_manage_group(context, user_id, chat_id):
            return await query.answer("你不是该群管理员，无法修改。", show_alert=True)
        if not await _is_bot_group_admin(context, chat_id):
            return await query.answer("机器人不是该群管理员，无法配置此项。", show_alert=True)
        cfg = data.get(chat_id_str, {})
        if not isinstance(cfg, dict):
            cfg = {}
        await query.answer()
        return await query.edit_message_text(
            _join_verification_method_text(cfg),
            reply_markup=_join_verification_method_keyboard(chat_id_str, cfg, category),
        )

    if action == "verify_method_set" and len(parts) >= 5:
        chat_id_str, method, category = parts[2], parts[3], parts[4]
        chat_id = _parse_chat_id(chat_id_str)
        if chat_id is None:
            return await query.answer("群ID无效。", show_alert=True)
        if method not in JOIN_VERIFICATION_METHODS:
            return await query.answer("验证方式无效。", show_alert=True)
        if not await _can_manage_group(context, user_id, chat_id):
            return await query.answer("你不是该群管理员，无法修改。", show_alert=True)
        if not await _is_bot_group_admin(context, chat_id):
            return await query.answer("机器人不是该群管理员，无法配置此项。", show_alert=True)
        cfg = data.get(chat_id_str, {})
        if not isinstance(cfg, dict):
            cfg = {}
        cfg["verify_method"] = method
        # Keep old installations and integrations which still read this field
        # consistent with the new three-way setting.
        cfg["verify_math"] = method == "numeric"
        data[chat_id_str] = cfg
        save_json(GROUP_LIST_FILE, data)
        await query.answer("已设置入群验证方式。")
        return await query.edit_message_text(
            _join_verification_method_text(cfg),
            reply_markup=_join_verification_method_keyboard(chat_id_str, cfg, category),
        )

    if action == "open" and len(parts) >= 3:
        return await _open_group_panel(query, context, parts[2], user_id)

    if action == "leave" and len(parts) >= 3:
        chat_id_str = parts[2]
        chat_id = _parse_chat_id(chat_id_str)
        if chat_id is None:
            return await query.answer("群ID无效", show_alert=True)
        if not _can_leave_group(user_id):
            return await query.answer(
                "仅高级管理员或机器人所有者可操作。", show_alert=True
            )

        cfg = data.get(chat_id_str, {})
        if not isinstance(cfg, dict):
            cfg = {}
        cfg["title"] = _group_title(chat_id_str, cfg)
        cfg["type"] = "group"
        cfg["bot_in_group"] = False
        data[chat_id_str] = cfg
        save_json(GROUP_LIST_FILE, data)

        try:
            await context.bot.leave_chat(chat_id)
            await query.answer("已退出该群", show_alert=False)
        except Exception as e:
            cfg["bot_in_group"] = True
            data[chat_id_str] = cfg
            save_json(GROUP_LIST_FILE, data)
            return await query.answer(f"退出群失败: {e}", show_alert=True)

        visible_data = await _visible_group_data_for_user(context, user_id, data)
        page = int(context.user_data.get("group_setting_list_page", 1) or 1)
        keyboard = _build_group_list_keyboard(
            visible_data,
            page,
            add_group_url=_add_group_url(context),
            include_global_ad=has_admin_permission(context, user_id, "global_ad_config"),
            include_global_ai_reply=_can_manage_global_ai_reply(context, user_id),
            include_presence_refresh=_can_refresh_group_presence(context, user_id),
            global_ai_reply_enabled=bool(get_global_ai_reply_config().get("enabled", False)),
        )
        if not keyboard.inline_keyboard:
            return await query.edit_message_text("已退出该群，暂无可配置的群记录。")
        if context.user_data.get("start_panel"):
            rows = list(keyboard.inline_keyboard)
            rows.append([InlineKeyboardButton("⬅️ 返回", callback_data="start:back")])
            keyboard = InlineKeyboardMarkup(rows)
        return await query.edit_message_text(
            f"已退出群 {html.escape(_group_title(chat_id_str, cfg))}。\n\n"
            f"{_group_list_text(visible_data, page)}",
            reply_markup=keyboard,
        )

    if action == "toggle" and len(parts) >= 4:
        chat_id_str = parts[2]
        feature_key = parts[3]
        chat_id = _parse_chat_id(chat_id_str)
        if chat_id is None:
            return
        if not await _can_manage_group(context, user_id, chat_id):
            return await query.answer("你不是该群管理员，无法修改。", show_alert=True)
        if feature_key in BOT_ADMIN_REQUIRED_FIELDS and not await _is_bot_group_admin(
            context, chat_id
        ):
            return await query.answer(
                "机器人不是该群管理员，无法配置此项。", show_alert=True
            )
        cfg = data.get(chat_id_str, {})
        if not isinstance(cfg, dict):
            cfg = {}
        if feature_key in (
            {item[0] for item in TOGGLE_FIELDS}
            | GAME_TOGGLE_KEYS
            | LOTTERY_TOGGLE_KEYS
            | {"talk_lottery_enabled"}
            | {"ad_push_enabled", "spam_limit", "force_subscribe", "force_subscribe_new_only", "media_private_view_enabled" }
            |  {"points_enabled" }
        ):
            await query.answer("处理中...", show_alert=False)
            new_value = not _toggle_value(cfg, feature_key)
            cfg[feature_key] = new_value
            if feature_key == "force_subscribe" and new_value:
                cfg["force_subscribe_set_ts"] = int(time.time())
            if feature_key == "force_subscribe_new_only" and new_value:
                cfg["force_subscribe_set_ts"] = int(time.time())
            data[chat_id_str] = cfg
            save_json(GROUP_LIST_FILE, data)
            if feature_key == "force_subscribe" and not new_value:
                await unmute_force_subscribe_chat(context, chat_id_str)
        if feature_key in LOTTERY_TOGGLE_KEYS:
            await query.answer("✅ 已更新", show_alert=False)
            destination = parts[4] if len(parts) >= 5 else ""
            if destination == "points_rules":
                return await _open_points_rules_panel(
                    query, context, chat_id_str, user_id
                )
            if destination == "points_drop":
                return await _open_points_drop_panel(
                    query, context, chat_id_str, user_id
                )
            return await _open_lottery_settings_panel(
                query, context, chat_id_str, user_id
            )
        if feature_key == "talk_lottery_enabled":
            await query.answer("✅ 已更新", show_alert=False)
            return await _open_talk_lottery_settings_panel(
                query,
                context,
                chat_id_str,
                user_id,
                _can_manage_group,
                _parse_chat_id,
            )
        if feature_key == "ad_push_enabled":
            await query.answer("✅ 已更新", show_alert=False)
            return await _open_ad_push_settings_panel(
                query, context, chat_id_str, user_id
            )
        if feature_key == "spam_limit":
            await query.answer("✅ 已更新", show_alert=False)
            category = parts[4] if len(parts) >= 5 else ""
            if category in GROUP_SETTING_CATEGORIES:
                return await _open_group_category_panel(
                    query, context, chat_id_str, category, user_id
                )
            return await _open_group_panel(query, context, chat_id_str, user_id)
        if feature_key in {"force_subscribe", "force_subscribe_new_only"}:
            await query.answer("✅ 已更新", show_alert=False)
            return await query.edit_message_text(
                _build_force_subscribe_settings_text(chat_id_str, cfg),
                reply_markup=_build_force_subscribe_settings_keyboard(
                    chat_id_str, cfg
                ),
            )
        category = parts[4] if len(parts) >= 5 else ""
        if category in GROUP_SETTING_CATEGORIES:
            return await _open_group_category_panel(
                query, context, chat_id_str, category, user_id
            )
        return await _open_group_panel(query, context, chat_id_str, user_id)

    if action == "event_lottery" and len(parts) >= 3:
        chat_id_str = parts[2]
        chat_id = _parse_chat_id(chat_id_str)
        if chat_id is None:
            return await query.answer("群ID无效。", show_alert=True)
        if not await _can_manage_group(context, user_id, chat_id):
            return await query.answer("你不是该群管理员，无法创建抽奖。", show_alert=True)
        if not await _is_bot_group_admin(context, chat_id):
            return await query.answer("机器人不是该群管理员，无法发布独立抽奖。", show_alert=True)
        return await open_lottery_creator(query, context, chat_id_str, user_id)

    if action == "auction_menu" and len(parts) >= 3:
        chat_id_str = parts[2]
        chat_id = _parse_chat_id(chat_id_str)
        if chat_id is None:
            return await query.answer("群ID无效。", show_alert=True)
        if not await _can_manage_group(context, user_id, chat_id):
            return await query.answer("你不是该群管理员，无法管理拍卖。", show_alert=True)
        if not await _is_bot_group_admin(context, chat_id):
            return await query.answer("机器人不是该群管理员，无法发布拍卖。", show_alert=True)
        return await open_auction_creator(query, context, chat_id_str, user_id)

    # Compatibility for old keyboards that still use the previous extra
    # "游戏功能设置" layer. New game toggles are shown directly in the games
    # category above.
    if action == "game_menu" and len(parts) >= 3:
        return await _open_group_category_panel(
            query, context, parts[2], "games", user_id
        )

    if action == "game_toggle" and len(parts) >= 4:
        chat_id_str, feature_key = parts[2], parts[3]
        chat_id = _parse_chat_id(chat_id_str)
        if chat_id is None:
            return await query.answer("群ID无效。", show_alert=True)
        if feature_key not in GAME_TOGGLE_KEYS:
            return await query.answer("游戏功能不存在。", show_alert=True)
        if not await _can_manage_group(context, user_id, chat_id):
            return await query.answer("你不是该群管理员，无法修改。", show_alert=True)
        cfg = data.get(chat_id_str, {})
        if not isinstance(cfg, dict):
            cfg = {}
        cfg[feature_key] = not bool(cfg.get(feature_key, False))
        data[chat_id_str] = cfg
        save_json(GROUP_LIST_FILE, data)
        await query.answer("✅ 已更新")
        return await _open_group_category_panel(
            query, context, chat_id_str, "games", user_id
        )

    if action == "game_back" and len(parts) >= 3:
        return await _open_group_category_panel(
            query, context, parts[2], "games", user_id
        )

    if action == "points_titles" and len(parts) >= 3:
        await query.answer()
        return await _open_points_title_panel(query, context, parts[2], user_id)

    if action == "points_title_toggle" and len(parts) >= 3:
        chat_id_str = parts[2]
        chat_id = _parse_chat_id(chat_id_str)
        if chat_id is None:
            return await query.answer("群ID无效。", show_alert=True)
        if not await _can_manage_group(context, user_id, chat_id):
            return await query.answer("你不是该群管理员，无法修改。", show_alert=True)
        data = get_group_whitelist(context)
        cfg = data.get(chat_id_str, {})
        if not isinstance(cfg, dict):
            cfg = {}
        cfg[POINTS_TITLES_ENABLED_KEY] = not bool(cfg.get(POINTS_TITLES_ENABLED_KEY, False))
        data[chat_id_str] = cfg
        save_json(GROUP_LIST_FILE, data)
        await query.answer("✅ 已更新")
        if cfg[POINTS_TITLES_ENABLED_KEY]:
            context.application.create_task(
                resync_known_members(context.bot, chat_id, dict(cfg)),
                name=f"points-title-sync:{chat_id}",
            )
        return await _open_points_title_panel(query, context, chat_id_str, user_id)

    if action == "points_title_add" and len(parts) >= 3:
        chat_id_str = parts[2]
        chat_id = _parse_chat_id(chat_id_str)
        if chat_id is None or not await _can_manage_group(context, user_id, chat_id):
            return await query.answer("你不是该群管理员，无法修改。", show_alert=True)
        cfg = get_group_whitelist(context).get(chat_id_str, {})
        levels = normalize_title_levels(cfg if isinstance(cfg, dict) else {})
        if len(levels) >= POINTS_TITLES_MAX_LEVELS:
            return await query.answer(f"最多设置 {POINTS_TITLES_MAX_LEVELS} 个等级。", show_alert=True)
        level_number = max((item["level"] for item in levels), default=0) + 1
        context.user_data["group_setting_stage"] = {
            "kind": "points_title_rule",
            "mode": "add",
            "chat_id": chat_id_str,
            "level": level_number,
        }
        await query.answer()
        return await query.edit_message_text(
            _points_title_input_prompt(level_number=level_number),
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("⬅️ 返回", callback_data=f"{CALLBACK_PREFIX}:points_titles:{chat_id_str}")
            ]]),
            parse_mode="HTML",
        )

    if action == "points_title_edit" and len(parts) >= 4:
        chat_id_str, level_raw = parts[2], parts[3]
        chat_id = _parse_chat_id(chat_id_str)
        level_number = _points_title_parse_level(level_raw)
        if chat_id is None or level_number is None or not await _can_manage_group(context, user_id, chat_id):
            return await query.answer("操作参数无效或你没有权限。", show_alert=True)
        cfg = get_group_whitelist(context).get(chat_id_str, {})
        level = _points_title_level_by_number(cfg if isinstance(cfg, dict) else {}, level_number)
        if not level:
            return await query.answer("该等级不存在。", show_alert=True)
        return await query.edit_message_text(
            "🏷 <b>积分头衔等级</b>\n\n"
            f"等级：{level['level']}\n"
            f"积分区间：<code>{level['min_points']} ~ {level['max_points']}</code>\n"
            f"头衔：{html.escape(level['title'])}",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("✏️ 修改", callback_data=f"{CALLBACK_PREFIX}:points_title_edit_input:{chat_id_str}:{level_number}")],
                [InlineKeyboardButton("🗑 删除", callback_data=f"{CALLBACK_PREFIX}:points_title_delete:{chat_id_str}:{level_number}")],
                [InlineKeyboardButton("⬅️ 返回", callback_data=f"{CALLBACK_PREFIX}:points_titles:{chat_id_str}")],
            ]),
            parse_mode="HTML",
        )

    if action == "points_title_edit_input" and len(parts) >= 4:
        chat_id_str, level_raw = parts[2], parts[3]
        chat_id = _parse_chat_id(chat_id_str)
        level_number = _points_title_parse_level(level_raw)
        if chat_id is None or level_number is None or not await _can_manage_group(context, user_id, chat_id):
            return await query.answer("操作参数无效或你没有权限。", show_alert=True)
        cfg = get_group_whitelist(context).get(chat_id_str, {})
        level = _points_title_level_by_number(cfg if isinstance(cfg, dict) else {}, level_number)
        if not level:
            return await query.answer("该等级不存在。", show_alert=True)
        context.user_data["group_setting_stage"] = {
            "kind": "points_title_rule",
            "mode": "edit",
            "chat_id": chat_id_str,
            "level": level_number,
        }
        await query.answer()
        return await query.edit_message_text(
            _points_title_input_prompt(level_number=level_number, existing=level),
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("⬅️ 返回", callback_data=f"{CALLBACK_PREFIX}:points_title_edit:{chat_id_str}:{level_number}")
            ]]),
            parse_mode="HTML",
        )

    if action == "points_title_delete" and len(parts) >= 4:
        chat_id_str, level_raw = parts[2], parts[3]
        chat_id = _parse_chat_id(chat_id_str)
        level_number = _points_title_parse_level(level_raw)
        if chat_id is None or level_number is None or not await _can_manage_group(context, user_id, chat_id):
            return await query.answer("操作参数无效或你没有权限。", show_alert=True)
        data = get_group_whitelist(context)
        cfg = data.get(chat_id_str, {})
        if not isinstance(cfg, dict):
            cfg = {}
        levels = normalize_title_levels(cfg)
        if not any(item["level"] == level_number for item in levels):
            return await query.answer("该等级不存在。", show_alert=True)
        cfg[POINTS_TITLES_RULES_KEY] = [item for item in levels if item["level"] != level_number]
        data[chat_id_str] = cfg
        save_json(GROUP_LIST_FILE, data)
        await query.answer("✅ 等级已删除")
        return await _open_points_title_panel(query, context, chat_id_str, user_id)

    if action == "points_title_sync" and len(parts) >= 3:
        chat_id_str = parts[2]
        chat_id = _parse_chat_id(chat_id_str)
        if chat_id is None or not await _can_manage_group(context, user_id, chat_id):
            return await query.answer("操作参数无效或你没有权限。", show_alert=True)
        cfg = get_group_whitelist(context).get(chat_id_str, {})
        if not isinstance(cfg, dict) or not bool(cfg.get(POINTS_TITLES_ENABLED_KEY, False)):
            return await query.answer("请先开启积分自定义头衔。", show_alert=True)
        context.application.create_task(
            resync_known_members(context.bot, chat_id, dict(cfg)),
            name=f"points-title-sync:{chat_id}",
        )
        return await query.answer("已开始后台同步已记录成员。", show_alert=True)

    if action == "points_export" and len(parts) >= 3:
        chat_id_str = parts[2]
        chat_id = _parse_chat_id(chat_id_str)
        if chat_id is None or not await _can_manage_group(context, user_id, chat_id):
            return await query.answer("群ID无效或你没有该群管理权限。", show_alert=True)
        users = get_all_users(chat_id_str)
        output = io.StringIO(newline="")
        writer = csv.writer(output)
        writer.writerow(["user_id", "name", "username", "points"])
        for uid, profile in users.items():
            if not isinstance(profile, dict):
                continue
            writer.writerow([uid, profile.get("name") or "", profile.get("username") or "", profile.get("points", 0)])
        payload = io.BytesIO(output.getvalue().encode("utf-8-sig"))
        payload.name = f"points_{chat_id_str}.csv"
        await query.answer("正在导出积分…")
        return await context.bot.send_document(
            chat_id=query.message.chat_id, document=payload,
            caption=f"群 {chat_id_str} 积分导出（CSV，可用于积分导入）",
        )

    if action in {"points_import_group", "points_import_csv"} and len(parts) >= 3:
        chat_id_str = parts[2]
        chat_id = _parse_chat_id(chat_id_str)
        if chat_id is None or not await _can_manage_group(context, user_id, chat_id):
            return await query.answer("群ID无效或你没有该群管理权限。", show_alert=True)
        context.user_data["group_setting_chat_id"] = chat_id_str
        if action == "points_import_group":
            context.user_data["group_setting_stage"] = "points_import_source_group_id"
            prompt = "请输入当前机器人下要读取积分的来源群 ID（从该群积分文件导入到本群；发送“取消”退出）。"
        else:
            context.user_data["group_setting_stage"] = "points_import_file"
            prompt = "请上传 CSV 积分文件，必需包含 user_id、points 列；导入到当前配置的群。"
        await query.answer()
        return await query.message.reply_text(prompt)

    if action == "points_rules_menu" and len(parts) >= 3:
        await query.answer()
        return await _open_points_rules_panel(query, context, parts[2], user_id)

    if action == "points_drop_menu" and len(parts) >= 3:
        await query.answer()
        return await _open_points_drop_panel(query, context, parts[2], user_id)

    if action in {"points_drop_probability", "points_drop_range", "points_drop_add"} and len(parts) >= 3:
        chat_id_str = parts[2]
        chat_id = _parse_chat_id(chat_id_str)
        if chat_id is None:
            return await query.answer("群ID无效。", show_alert=True)
        if not await _can_manage_group(context, user_id, chat_id):
            return await query.answer("你不是该群管理员，无法修改。", show_alert=True)
        cfg = data.get(chat_id_str, {})
        if not isinstance(cfg, dict):
            cfg = {}
        settings = get_points_drop_config(cfg)
        context.user_data["group_setting_chat_id"] = chat_id_str
        back_markup = InlineKeyboardMarkup([[
            InlineKeyboardButton(
                "⬅️ 返回积分掉落",
                callback_data=f"{CALLBACK_PREFIX}:points_drop_menu:{chat_id_str}",
            )
        ]])
        if action == "points_drop_probability":
            context.user_data["group_setting_stage"] = "points_drop_probability"
            prompt = (
                "请输入积分掉落触发概率（0-100）。\n"
                f"当前：{settings['probability']}%\n"
                "例如：15"
            )
        elif action == "points_drop_range":
            context.user_data["group_setting_stage"] = "points_drop_range"
            prompt = (
                "请输入随机积分掉落区间：最小积分 最大积分\n"
                f"当前：{settings['min_amount']} {settings['max_amount']}\n"
                f"范围：{POINTS_DROP_AMOUNT_MIN}-{POINTS_DROP_AMOUNT_MAX}\n"
                "例如：1 10"
            )
        else:
            if len(settings["fixed_drops"]) >= POINTS_DROP_FIXED_ITEMS_MAX:
                return await query.answer(
                    f"固定掉落值最多 {POINTS_DROP_FIXED_ITEMS_MAX} 个。", show_alert=True
                )
            context.user_data["group_setting_stage"] = "points_drop_add"
            prompt = (
                "请输入固定掉落值：积分 概率\n"
                f"单项积分范围：{POINTS_DROP_AMOUNT_MIN}-{POINTS_DROP_AMOUNT_MAX}，概率范围：1-100\n"
                "示例：5 30\n"
                "所有固定掉落值的概率合计必须为 100%，才会实际掉落。"
            )
        await query.answer()
        return await query.edit_message_text(prompt, reply_markup=back_markup)

    if action == "points_drop_mode" and len(parts) >= 4:
        chat_id_str, mode = parts[2], parts[3]
        chat_id = _parse_chat_id(chat_id_str)
        if chat_id is None or mode not in {"random", "fixed"}:
            return await query.answer("参数无效。", show_alert=True)
        if not await _can_manage_group(context, user_id, chat_id):
            return await query.answer("你不是该群管理员，无法修改。", show_alert=True)
        cfg = data.get(chat_id_str, {})
        if not isinstance(cfg, dict):
            cfg = {}
        cfg["points_drop_mode"] = mode
        data[chat_id_str] = cfg
        save_json(GROUP_LIST_FILE, data)
        await query.answer("✅ 已切换掉落模式")
        return await _open_points_drop_panel(query, context, chat_id_str, user_id)

    if action == "points_drop_delete" and len(parts) >= 4:
        chat_id_str, index_raw = parts[2], parts[3]
        chat_id = _parse_chat_id(chat_id_str)
        if chat_id is None:
            return await query.answer("群ID无效。", show_alert=True)
        if not await _can_manage_group(context, user_id, chat_id):
            return await query.answer("你不是该群管理员，无法修改。", show_alert=True)
        try:
            index = int(index_raw)
        except ValueError:
            return await query.answer("参数无效。", show_alert=True)
        cfg = data.get(chat_id_str, {})
        if not isinstance(cfg, dict):
            cfg = {}
        values = cfg.get("points_drop_fixed_values", [])
        if not isinstance(values, list) or not 0 <= index < len(values):
            return await query.answer("该固定掉落值不存在。", show_alert=True)
        values = list(values)
        values.pop(index)
        cfg["points_drop_fixed_values"] = values
        data[chat_id_str] = cfg
        save_json(GROUP_LIST_FILE, data)
        await query.answer("✅ 已删除")
        return await _open_points_drop_panel(query, context, chat_id_str, user_id)

    if action == "lottery_menu" and len(parts) >= 3:
        chat_id_str = parts[2]
        await query.answer()
        return await _open_lottery_settings_panel(query, context, chat_id_str, user_id)
    
    if action.startswith("talk_lottery_"):
        handled = await _handle_talk_lottery_callback(
            action,
            parts,
            query,
            context,
            user_id,
            _can_manage_group,
            _parse_chat_id,
        )
        if handled:
            return

    if action == "ad_push_menu" and len(parts) >= 3:
        chat_id_str = parts[2]
        await query.answer()
        return await _open_ad_push_settings_panel(query, context, chat_id_str, user_id)

    if action.startswith("ad_multi_"):
        if len(parts) < 3:
            return await query.answer("群参数无效。", show_alert=True)
        chat_id_str = parts[2]
        chat_id = _parse_chat_id(chat_id_str)
        if chat_id is None:
            return await query.answer("群ID无效。", show_alert=True)
        if not await _can_manage_group(context, user_id, chat_id):
            return await query.answer("你不是该群管理员，无法修改。", show_alert=True)
        if not await _is_bot_group_admin(context, chat_id):
            return await query.answer("机器人不是该群管理员，无法配置此项。", show_alert=True)
        cfg = data.get(chat_id_str, {})
        if not isinstance(cfg, dict):
            cfg = {}
        ads = _get_group_ads(cfg)

        if action == "ad_multi_add":
            if len(ads) >= MAX_GROUP_ADS:
                return await query.answer(f"最多只能设置 {MAX_GROUP_ADS} 条广告。", show_alert=True)
            ad_id = int(cfg.get("ad_push_next_id", 1) or 1)
            ads.append(_default_group_ad(ad_id))
            cfg["ad_push_ads"] = ads
            cfg["ad_push_next_id"] = ad_id + 1
            data[chat_id_str] = cfg
            save_json(GROUP_LIST_FILE, data)
            ad = _find_group_ad(cfg, ad_id)
            await query.answer("已新增广告，请继续设置内容。")
            return await query.edit_message_text(
                _build_group_ad_detail_text(chat_id_str, ad),
                reply_markup=_build_group_ad_detail_keyboard(chat_id_str, ad),
            )

        try:
            ad_id = int(parts[3])
        except (IndexError, ValueError):
            return await query.answer("广告参数无效。", show_alert=True)
        ad = _find_group_ad(cfg, ad_id)
        if not ad:
            return await query.answer("广告不存在或已删除。", show_alert=True)

        if action == "ad_multi_ad_buttons" or action.startswith("ad_multi_button_"):
            # Navigating within the button editor cancels any older text-entry
            # stage before opening the next panel.
            context.user_data.pop("group_setting_stage", None)

        if action == "ad_multi_open":
            await query.answer()
            return await query.edit_message_text(
                _build_group_ad_detail_text(chat_id_str, ad),
                reply_markup=_build_group_ad_detail_keyboard(chat_id_str, ad),
            )
        if action == "ad_multi_toggle":
            ad["enabled"] = not bool(ad.get("enabled", False))
            data[chat_id_str] = cfg
            save_json(GROUP_LIST_FILE, data)
            await query.answer("已开启此广告" if ad["enabled"] else "已关闭此广告")
            return await query.edit_message_text(
                _build_group_ad_detail_text(chat_id_str, ad),
                reply_markup=_build_group_ad_detail_keyboard(chat_id_str, ad),
            )
        if action == "ad_multi_delete":
            cfg["ad_push_ads"] = [item for item in ads if item.get("id") != ad_id]
            data[chat_id_str] = cfg
            save_json(GROUP_LIST_FILE, data)
            await query.answer("广告已删除。")
            return await query.edit_message_text(
                _build_ad_push_settings_text(chat_id_str, cfg),
                reply_markup=_build_ad_push_settings_keyboard(chat_id_str, cfg),
            )
        if action in {"ad_multi_mode_interval", "ad_multi_mode_fixed"}:
            ad["mode"] = "fixed" if action.endswith("fixed") else "interval"
            data[chat_id_str] = cfg
            save_json(GROUP_LIST_FILE, data)
            await query.answer("已切换推送模式")
            return await query.edit_message_text(
                _build_group_ad_detail_text(chat_id_str, ad),
                reply_markup=_build_group_ad_detail_keyboard(chat_id_str, ad),
            )
        if action == "ad_multi_pin":
            ad["pin"] = not bool(ad.get("pin", False))
            data[chat_id_str] = cfg
            save_json(GROUP_LIST_FILE, data)
            await query.answer("已开启发送后置顶" if ad["pin"] else "已关闭发送后置顶")
            return await query.edit_message_text(
                _build_group_ad_detail_text(chat_id_str, ad),
                reply_markup=_build_group_ad_detail_keyboard(chat_id_str, ad),
            )
        if action == "ad_multi_send_now":
            if not _group_ad_ready(ad):
                return await query.answer("请先设置广告文案或推送消息。", show_alert=True)
            payload = ad.get(AD_PUSH_MESSAGE_KEY)
            reply_markup = _global_ad_reply_markup(ad)
             
            if not isinstance(payload, dict):
                payload = {"type": "text", "text": str(ad.get("text", "")).strip()}
            try:
                sent_message = await send_message_payload(
                    context.bot,
                    chat_id=int(chat_id),
                    record=ad,
                    payload= payload,
                    reply_markup=reply_markup,
                )
                await _pin_ad_message_if_enabled(context, chat_id, sent_message, ad)
            except Exception as exc:
                return await query.answer(f"发送失败：{exc}", show_alert=True)
            return await query.answer("🚀 已立即发送。", show_alert=True)
        if action == "ad_multi_ad_cover":
            context.user_data["group_setting_stage"] = {
                "kind": "group_ad",
                "field": "media",
                "chat_id": chat_id_str,
                "ad_id": ad_id,
            }
            return await query.edit_message_text(
                f"🖼 请逐张发送广告图片或视频（最多 {MAX_AD_MEDIA} 张）。\n\n"
                "发送完后请输入“完成”保存；发送“清空”可移除全部图片/视频。",
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton(
                        "⬅️ 返回广告",
                        callback_data=f"{CALLBACK_PREFIX}:ad_multi_open:{chat_id_str}:{ad_id}",
                    )
                ]]),
            )

        if action == "ad_multi_ad_buttons":
            await query.answer()
            return await query.edit_message_text(
                _ad_button_manager_text("本群广告底部按钮", ad),
                reply_markup=_group_ad_button_manager_markup(chat_id_str, ad),
                parse_mode="HTML",
                disable_web_page_preview=True,
            )
        if action == "ad_multi_button_add":
            buttons = ad.setdefault("buttons", [])
            if len(buttons) >= MAX_AD_BUTTONS:
                return await query.answer(f"最多只能设置 {MAX_AD_BUTTONS} 个按钮。", show_alert=True)
            buttons.append({"text": "新按钮", "url": "https://t.me/"})
            data[chat_id_str] = cfg
            save_json(GROUP_LIST_FILE, data)
            index = len(buttons)
            await query.answer("已添加按钮，请继续修改文字和链接。")
            return await query.edit_message_text(
                _ad_button_detail_text("本群广告底部按钮", index, buttons[-1]),
                reply_markup=_group_ad_button_detail_markup(chat_id_str, ad, index, buttons[-1]),
                parse_mode="HTML",
                disable_web_page_preview=True,
            )
        if action == "ad_multi_button_clear":
            ad["buttons"] = []
            data[chat_id_str] = cfg
            save_json(GROUP_LIST_FILE, data)
            await query.answer("已清空全部按钮。")
            return await query.edit_message_text(
                _ad_button_manager_text("本群广告底部按钮", ad),
                reply_markup=_group_ad_button_manager_markup(chat_id_str, ad),
                parse_mode="HTML",
                disable_web_page_preview=True,
            )
        if action == "ad_multi_button_bulk":
            context.user_data["group_setting_stage"] = {
                "kind": "group_ad", "field": "buttons",
                "chat_id": chat_id_str, "ad_id": ad_id,
            }
            await query.answer()
            return await query.edit_message_text(
                "📋 请批量覆盖底部按钮。每行一个按钮，格式：\n"
                "<code>按钮文字 | https://链接</code>\n"
                "若要与前一个按钮同一行：<code>按钮文字 | https://链接 | 同行</code>\n\n"
                f"最多 {MAX_AD_BUTTONS} 个按钮；发送“清空”可移除全部按钮。",
                parse_mode="HTML",
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("⬅️ 返回按钮列表", callback_data=f"{CALLBACK_PREFIX}:ad_multi_ad_buttons:{chat_id_str}:{ad_id}")
                ]]),
            )
        if action == "ad_multi_button_layout":
            await query.answer()
            return await query.edit_message_text(
                _ad_button_layout_text("本群广告底部按钮", ad),
                reply_markup=_group_ad_button_layout_markup(chat_id_str, ad),
                parse_mode="HTML",
                disable_web_page_preview=True,
            )
        if action == "ad_multi_button_layout_preset":
            try:
                per_row = int(parts[4])
            except (IndexError, ValueError):
                return await query.answer("排版参数无效。", show_alert=True)
            if not apply_per_row_layout(ad["buttons"], per_row):
                return await query.answer("每行按钮数仅支持 1 至 8 个。", show_alert=True)
            data[chat_id_str] = cfg
            save_json(GROUP_LIST_FILE, data)
            await query.answer(f"已按每行 {per_row} 个按钮排版。")
            return await query.edit_message_text(
                _ad_button_layout_text("本群广告底部按钮", ad),
                reply_markup=_group_ad_button_layout_markup(chat_id_str, ad),
                parse_mode="HTML",
                disable_web_page_preview=True,
            )
        if action in {
            "ad_multi_button_layout_open",
            "ad_multi_button_layout_move",
            "ad_multi_button_layout_row",
            "ad_multi_button_layout_swap_menu",
            "ad_multi_button_layout_swap",
        }:
            try:
                button_index = int(parts[4])
            except (IndexError, ValueError):
                return await query.answer("按钮参数无效。", show_alert=True)
            button = _ad_button_at(ad, button_index)
            if not button:
                return await query.answer("按钮不存在或已删除。", show_alert=True)
            if action == "ad_multi_button_layout_open":
                await query.answer()
                return await query.edit_message_text(
                    f"📐 本群广告底部按钮 · #{button_index} 排版设置",
                    reply_markup=_group_ad_button_layout_detail_markup(chat_id_str, ad, button_index),
                )
            if action == "ad_multi_button_layout_move":
                direction = parts[5] if len(parts) >= 6 else ""
                new_index = move_button(ad["buttons"], button_index, direction)
                if new_index is None:
                    return await query.answer("已经不能再移动了。", show_alert=True)
                data[chat_id_str] = cfg
                save_json(GROUP_LIST_FILE, data)
                await query.answer("已调整按钮顺序。")
                return await query.edit_message_text(
                    f"📐 本群广告底部按钮 · #{new_index} 排版设置",
                    reply_markup=_group_ad_button_layout_detail_markup(chat_id_str, ad, new_index),
                )
            if action == "ad_multi_button_layout_row":
                mode = parts[5] if len(parts) >= 6 else ""
                if mode not in {"same", "new"} or not set_button_row_mode(
                    ad["buttons"], button_index, same_row=mode == "same"
                ):
                    return await query.answer("无法应用该行布局（每行最多 8 个按钮）。", show_alert=True)
                data[chat_id_str] = cfg
                save_json(GROUP_LIST_FILE, data)
                await query.answer("已更新按钮所在行。")
                return await query.edit_message_text(
                    f"📐 本群广告底部按钮 · #{button_index} 排版设置",
                    reply_markup=_group_ad_button_layout_detail_markup(chat_id_str, ad, button_index),
                )
            if action == "ad_multi_button_layout_swap_menu":
                await query.answer()
                return await query.edit_message_text(
                    f"🔀 选择要与按钮 #{button_index} 交换的位置：",
                    reply_markup=_group_ad_button_layout_swap_markup(chat_id_str, ad, button_index),
                )
            try:
                target_index = int(parts[5])
            except (IndexError, ValueError):
                return await query.answer("交换位置参数无效。", show_alert=True)
            if not swap_buttons(ad["buttons"], button_index, target_index):
                return await query.answer("无法交换该按钮位置。", show_alert=True)
            data[chat_id_str] = cfg
            save_json(GROUP_LIST_FILE, data)
            await query.answer("已交换按钮位置。")
            return await query.edit_message_text(
                _ad_button_layout_text("本群广告底部按钮", ad),
                reply_markup=_group_ad_button_layout_markup(chat_id_str, ad),
                parse_mode="HTML",
                disable_web_page_preview=True,
            )

        if action in {"ad_multi_button_open", "ad_multi_button_delete", "ad_multi_button_field", "ad_multi_button_style_menu", "ad_multi_button_style"}:
            try:
                button_index = int(parts[4])
            except (IndexError, ValueError):
                return await query.answer("按钮参数无效。", show_alert=True)
            button = _ad_button_at(ad, button_index)
            if not button:
                return await query.answer("按钮不存在或已删除。", show_alert=True)
            if action == "ad_multi_button_open":
                await query.answer()
                return await query.edit_message_text(
                    _ad_button_detail_text("本群广告底部按钮", button_index, button),
                    reply_markup=_group_ad_button_detail_markup(chat_id_str, ad, button_index, button),
                    parse_mode="HTML",
                    disable_web_page_preview=True,
                )
            if action == "ad_multi_button_delete":
                ad["buttons"].pop(button_index - 1)
                data[chat_id_str] = cfg
                save_json(GROUP_LIST_FILE, data)
                await query.answer("已删除按钮。")
                return await query.edit_message_text(
                    _ad_button_manager_text("本群广告底部按钮", ad),
                    reply_markup=_group_ad_button_manager_markup(chat_id_str, ad),
                    parse_mode="HTML",
                    disable_web_page_preview=True,
                )
            if action == "ad_multi_button_field":
                field = parts[5] if len(parts) >= 6 else ""
                if field not in {"text", "url", "emoji"}:
                    return await query.answer("按钮设置项无效。", show_alert=True)
                context.user_data["group_setting_stage"] = {
                    "kind": "group_ad", "field": f"button_{field}",
                    "chat_id": chat_id_str, "ad_id": ad_id, "button_index": button_index,
                }
                prompts = {
                    "text": "请输入新的按钮文字（最多 64 个字符）。",
                    "url": "请输入新的按钮链接，必须以 http://、https:// 或 tg:// 开头。",
                    "emoji": "请发送一个会员表情，系统会读取其中第一个表情作为按钮图标；发送“清空”可移除。",
                }
                await query.answer()
                return await query.edit_message_text(
                    prompts[field],
                    reply_markup=InlineKeyboardMarkup([[
                        InlineKeyboardButton("⬅️ 返回按钮", callback_data=f"{CALLBACK_PREFIX}:ad_multi_button_open:{chat_id_str}:{ad_id}:{button_index}")
                    ]]),
                )
            if action == "ad_multi_button_style_menu":
                await query.answer()
                return await query.edit_message_text(
                    "🎨 请选择按钮颜色。",
                    reply_markup=_ad_button_style_keyboard(
                        style_callback=lambda style: f"{CALLBACK_PREFIX}:ad_multi_button_style:{chat_id_str}:{ad_id}:{button_index}:{style}",
                        back_callback=f"{CALLBACK_PREFIX}:ad_multi_button_open:{chat_id_str}:{ad_id}:{button_index}",
                    ),
                )
            style = parts[5] if len(parts) >= 6 else ""
            if style not in {"default", "primary", "success", "danger"}:
                return await query.answer("按钮颜色无效。", show_alert=True)
            if style == "default":
                button.pop("style", None)
            else:
                button["style"] = style
            data[chat_id_str] = cfg
            save_json(GROUP_LIST_FILE, data)
            await query.answer("已更新按钮颜色。")
            return await query.edit_message_text(
                _ad_button_detail_text("本群广告底部按钮", button_index, button),
                reply_markup=_group_ad_button_detail_markup(chat_id_str, ad, button_index, button),
                parse_mode="HTML",
                disable_web_page_preview=True,
            )
            
        if action in {"ad_multi_name", "ad_multi_text", "ad_multi_message", "ad_multi_interval", "ad_multi_times" }:
            field = action.removeprefix("ad_multi_")
            context.user_data["group_setting_stage"] = {
                "kind": "group_ad",
                "field": field,
                "chat_id": chat_id_str,
                "ad_id": ad_id,
            }
            prompts = {
                "name": "请输入广告名称（最多 64 个字符）；发送“清空”可移除名称。",
                "text": "请输入广告文案；发送“清空”可移除。",
                "message": "请发送要推送的消息。支持文本、图片、视频、文件、语音等；发送“清空”可移除。",
                "interval": f"请输入广告间隔（分钟，{AD_PUSH_MIN_INTERVAL}-{AD_PUSH_MAX_INTERVAL}）。",
                "times": "请输入定时时间，如：09:00,12:30,21:00",
            }
            await query.answer()
            return await query.edit_message_text(
                prompts[field],
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("⬅️ 返回广告", callback_data=f"{CALLBACK_PREFIX}:ad_multi_open:{chat_id_str}:{ad_id}")
                ]]),
            )
        return await query.answer("未知广告操作。", show_alert=True)

    if action == "ad_filter_menu" and len(parts) >= 3:
        return await _open_ad_filter_settings_panel(query, context, parts[2], user_id)

    if action == "ad_filter_toggle" and len(parts) >= 4:
        chat_id_str, setting_key = parts[2], parts[3]
        chat_id = _parse_chat_id(chat_id_str)
        allowed_keys = {
            "ad_filter",
            "ad_filter_guest_only",
            "ad_filter_delete_only",
            "ad_filter_kick_enabled",
        }
        if chat_id is None:
            return await query.answer("群ID无效。", show_alert=True)
        if setting_key not in allowed_keys:
            return await query.answer("广告拦截设置无效。", show_alert=True)
        if not await _can_manage_group(context, user_id, chat_id):
            return await query.answer("你不是该群管理员，无法修改。", show_alert=True)
        if not await _is_bot_group_admin(context, chat_id):
            return await query.answer("机器人不是该群管理员，无法配置广告拦截。", show_alert=True)
        cfg = data.get(chat_id_str, {})
        if not isinstance(cfg, dict):
            cfg = {}
        cfg[setting_key] = not bool(cfg.get(setting_key, False))
        data[chat_id_str] = cfg
        save_json(GROUP_LIST_FILE, data)
        await query.answer("✅ 已更新")
        return await query.edit_message_text(
            _build_ad_filter_settings_text(chat_id_str, cfg),
            reply_markup=_build_ad_filter_settings_keyboard(chat_id_str, cfg),
        )

    if action == "ad_filter_kick_limit" and len(parts) >= 3:
        chat_id_str = parts[2]
        chat_id = _parse_chat_id(chat_id_str)
        if chat_id is None:
            return await query.answer("群ID无效。", show_alert=True)
        if not await _can_manage_group(context, user_id, chat_id):
            return await query.answer("你不是该群管理员，无法修改。", show_alert=True)
        if not await _is_bot_group_admin(context, chat_id):
            return await query.answer("机器人不是该群管理员，无法配置广告拦截。", show_alert=True)
        context.user_data["group_setting_stage"] = "ad_filter_kick_limit"
        context.user_data["group_setting_chat_id"] = chat_id_str
        await query.answer()
        return await query.edit_message_text(
            f"请输入广告违规多少次后踢出群聊（{AD_FILTER_KICK_LIMIT_MIN}-{AD_FILTER_KICK_LIMIT_MAX}，默认 {AD_FILTER_KICK_LIMIT_DEFAULT}）。\n\n"
            "此数值仅在“开启违规踢出”打开后生效。",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton(
                    "⬅️ 返回广告拦截设置",
                    callback_data=f"{CALLBACK_PREFIX}:ad_filter_menu:{chat_id_str}",
                )
            ]]),
        )

    if action == "force_subscribe_menu" and len(parts) >= 3:
        chat_id_str = parts[2]
        await query.answer()
        return await _open_force_subscribe_settings_panel(
            query, context, chat_id_str, user_id
        )

    if action == "online_baby_interval" and len(parts) >= 3:
        chat_id_str = parts[2]
        chat_id = _parse_chat_id(chat_id_str)
        if chat_id is None:
            return
        if not await _can_manage_group(context, user_id, chat_id):
            return await query.answer("你不是该群管理员，无法修改。", show_alert=True)
        context.user_data["group_setting_stage"] = "online_baby_interval"
        context.user_data["group_setting_chat_id"] = chat_id_str
        await query.answer()
        return await query.edit_message_text(
            f"请输入在线宝宝自动调用间隔（分钟，{ONLINE_BABY_MIN_INTERVAL}-{ONLINE_BABY_MAX_INTERVAL}）。",
            reply_markup=InlineKeyboardMarkup(
                [[InlineKeyboardButton(
                    "⬅️ 返回",
                    callback_data=f"{CALLBACK_PREFIX}:online_baby_interval_back",
                )]]
            ),
        )

    if action == "teacher_interval" and len(parts) >= 3:
        chat_id_str = parts[2]
        chat_id = _parse_chat_id(chat_id_str)
        if chat_id is None:
            return
        if not await _can_manage_group(context, user_id, chat_id):
            return await query.answer("你不是该群管理员，无法修改。", show_alert=True)
        context.user_data["group_setting_stage"] = "teacher_interval"
        context.user_data["group_setting_chat_id"] = chat_id_str
        await query.answer()
        return await query.edit_message_text(
            f"请输入老师自动调用间隔（分钟，{TEACHER_MIN_INTERVAL}-{TEACHER_MAX_INTERVAL}）。",
            reply_markup=InlineKeyboardMarkup(
                [[InlineKeyboardButton(
                    "⬅️ 返回",
                    callback_data=f"{CALLBACK_PREFIX}:teacher_interval_back",
                )]]
            ),
        )

    if action == "teacher_parameter" and len(parts) >= 3:
        chat_id_str = parts[2]
        chat_id = _parse_chat_id(chat_id_str)
        if chat_id is None:
            return
        if not await _can_manage_group(context, user_id, chat_id):
            return await query.answer("你不是该群管理员，无法修改。", show_alert=True)
        context.user_data["group_setting_stage"] = "teacher_parameter"
        context.user_data["group_setting_chat_id"] = chat_id_str
        await query.answer()
        return await query.edit_message_text(
            "请输入老师定时调用的固定参数。\n\n"
            "例如设置“成都”后，定时调用等同于发送“老师 成都”。\n"
            "发送“清空”可恢复为不带参数的“老师”。",
            reply_markup=InlineKeyboardMarkup(
                [[InlineKeyboardButton(
                    "⬅️ 返回",
                    callback_data=f"{CALLBACK_PREFIX}:teacher_parameter_back",
                )]]
            ),
        )

    if action == "ai_reply_menu" and len(parts) >= 3:
        await query.answer()
        return await _open_ai_reply_settings_panel(
            query, context, parts[2], user_id
        )

    if action == "ai_reply_toggle" and len(parts) >= 3:
        chat_id_str = parts[2]
        chat_id = _parse_chat_id(chat_id_str)
        if chat_id is None:
            return
        if not await _can_manage_group(context, user_id, chat_id):
            return await query.answer("你不是该群管理员，无法修改。", show_alert=True)
        cfg = data.get(chat_id_str, {})
        if not isinstance(cfg, dict):
            cfg = {}
        cfg["ai_reply_enabled"] = not bool(cfg.get("ai_reply_enabled", False))
        data[chat_id_str] = cfg
        save_json(GROUP_LIST_FILE, data)
        await query.answer("✅ 已更新", show_alert=False)
        return await query.edit_message_text(
            _build_ai_reply_settings_text(chat_id_str, cfg),
            reply_markup=_build_ai_reply_settings_keyboard(chat_id_str, cfg),
            parse_mode="HTML",
        )

    if action in {"ai_reply_probability", "ai_reply_hourly_limit", "ai_reply_interval", "ai_reply_delay", "ai_reply_style"} and len(parts) >= 3:
        chat_id_str = parts[2]
        chat_id = _parse_chat_id(chat_id_str)
        if chat_id is None:
            return
        if not await _can_manage_group(context, user_id, chat_id):
            return await query.answer("你不是该群管理员，无法修改。", show_alert=True)
        stage_map = {
            "ai_reply_probability": "ai_reply_probability",
            "ai_reply_hourly_limit": "ai_reply_hourly_limit",
            "ai_reply_interval": "ai_reply_interval",
            "ai_reply_delay": "ai_reply_delay",
            "ai_reply_style": "ai_reply_style",
        }
        prompt_map = {
            "ai_reply_probability": (
                f"请输入 AI 回复概率（{AI_REPLY_PROBABILITY_MIN}-{AI_REPLY_PROBABILITY_MAX}）。"
            ),
            "ai_reply_hourly_limit": (
                f"请输入每小时最多回复次数（{AI_REPLY_MAX_PER_HOUR_MIN}-{AI_REPLY_MAX_PER_HOUR_MAX}）。"
            ),
            "ai_reply_interval": (
                f"请输入两次 AI 回复最短间隔秒数（{AI_REPLY_MIN_INTERVAL_SEC_MIN}-{AI_REPLY_MIN_INTERVAL_SEC_MAX}，0 表示不设间隔）。"
            ),
            "ai_reply_delay": (
                f"请输入发送等待区间，例如 2-8（单位秒，{AI_REPLY_DELAY_SEC_MIN}-{AI_REPLY_DELAY_SEC_MAX}）。"
            ),
            "ai_reply_style": (
                "请输入该机器人在本群的回复风格，例如：温柔随意，偶尔用“哈哈”，不使用表情包。\n"
                "发送“默认”可恢复默认自然口语风格。"
            ),
        }
        context.user_data["group_setting_stage"] = stage_map[action]
        context.user_data["group_setting_chat_id"] = chat_id_str
        await query.answer()
        return await query.edit_message_text(
            prompt_map[action],
            reply_markup=InlineKeyboardMarkup(
                [[InlineKeyboardButton("⬅️ 返回 AI 接话设置", callback_data=f"{CALLBACK_PREFIX}:ai_reply_menu:{chat_id_str}")]]
            ),
        )

    if action == "ai_reply_back" and len(parts) >= 3:
        context.user_data.pop("group_setting_stage", None)
        context.user_data.pop("group_setting_chat_id", None)
        await query.answer()
        return await _open_group_panel(query, context, parts[2], user_id)

    if action == "force_channel" and len(parts) >= 3:
        chat_id_str = parts[2]
        chat_id = _parse_chat_id(chat_id_str)
        if chat_id is None:
            return
        if not await _can_manage_group(context, user_id, chat_id):
            return await query.answer("你不是该群管理员，无法修改。", show_alert=True)
        if not await _is_bot_group_admin(context, chat_id):
            return await query.answer("机器人不是该群管理员，无法配置此项。", show_alert=True)
        context.user_data["group_setting_chat_id"] = chat_id_str
        await query.answer()
        return await _open_force_target_manager(query, context, chat_id_str)

    if action == "force_channel_add" and len(parts) >= 3:
        chat_id_str = parts[2]
        chat_id = _parse_chat_id(chat_id_str)
        if chat_id is None:
            return
        if not await _can_manage_group(context, user_id, chat_id):
            return await query.answer("你不是该群管理员，无法修改。", show_alert=True)
        if len(_get_force_channels(chat_id_str)) >= 10:
            return await query.answer("最多只能设置 10 个关注目标。", show_alert=True)
        context.user_data["group_setting_stage"] = "force_channel_add"
        context.user_data["group_setting_chat_id"] = chat_id_str
        await query.answer()
        return await query.edit_message_text(
            "请输入要添加的频道/群组：\n"
            "• 公开目标：@xxx 或 t.me/xxx \n"
            "• 私有目标：发送频道/群组 ID，例如 -1001234567890\n\n"
            "添加私有目标时，机器人必须在目标中拥有创建邀请链接的管理员权限。\n"
            "只会新增这一个目标，不会覆盖已有设置。",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("⬅️ 返回目标列表", callback_data=f"{CALLBACK_PREFIX}:force_channel:{chat_id_str}")
            ]]),
        )

    if action == "force_channel_remove" and len(parts) >= 4:
        chat_id_str, index_raw = parts[2], parts[3]
        chat_id = _parse_chat_id(chat_id_str)
        if chat_id is None:
            return
        if not await _can_manage_group(context, user_id, chat_id):
            return await query.answer("你不是该群管理员，无法修改。", show_alert=True)
        try:
            index = int(index_raw)
        except ValueError:
            return await query.answer("目标参数无效。", show_alert=True)
        targets = _get_force_channels(chat_id_str)
        if index < 0 or index >= len(targets):
            return await query.answer("目标不存在或已删除。", show_alert=True)
        removed = targets.pop(index)
        _set_force_channels(chat_id_str, targets)
        _mark_force_subscribe_set_ts(chat_id_str)
        await query.answer(f"已移除 {removed}")
        return await _open_force_target_manager(query, context, chat_id_str)
    if action == "business_coop" and len(parts) >= 3:
        chat_id_str = parts[2]
        chat_id = _parse_chat_id(chat_id_str)
        if chat_id is None:
            return
        if not await _can_manage_group(context, user_id, chat_id):
            return await query.answer("你不是该群管理员，无法修改。", show_alert=True)
        context.user_data["group_setting_stage"] = "business_coop"
        context.user_data["group_setting_chat_id"] = chat_id_str
        await query.answer()
        return await query.edit_message_text(
            "请输入商业合作链接。\n支持 @username、t.me/xxx、https://xxx\n发送「清空」可移除当前设置。",
            reply_markup=InlineKeyboardMarkup(
                [
                    [
                        InlineKeyboardButton(
                            "⬅️ 返回",
                            callback_data=f"{CALLBACK_PREFIX}:business_coop_back",
                        )
                    ]
                ]
            ),
        )
    if action == "group_broadcast" and len(parts) >= 3:
        chat_id_str = parts[2]
        chat_id = _parse_chat_id(chat_id_str)
        if chat_id is None:
            return
        if not await _can_manage_group(context, user_id, chat_id):
            return await query.answer("你不是该群管理员，无法修改。", show_alert=True)
        if not await _is_bot_group_admin(context, chat_id):
            return await query.answer(
                "机器人不是该群管理员，无法使用此项。", show_alert=True
            )
        context.user_data["group_setting_stage"] = "group_broadcast"
        context.user_data["group_setting_chat_id"] = chat_id_str
        await query.answer()
        return await query.edit_message_text(
            "请输入要广播到群里的消息内容。\n"
            "该功能由当前机器人账号发送，不使用协议号。\n"
            "发送“取消”可返回。",
            reply_markup=InlineKeyboardMarkup(
                [
                    [
                        InlineKeyboardButton(
                            "⬅️ 返回",
                            callback_data=f"{CALLBACK_PREFIX}:group_broadcast_back",
                        )
                    ]
                ]
            ),
        )
    if action == "ad_message" and len(parts) >= 3:
        chat_id_str = parts[2]
        chat_id = _parse_chat_id(chat_id_str)
        if chat_id is None:
            return
        if not await _can_manage_group(context, user_id, chat_id):
            return await query.answer("你不是该群管理员，无法修改。", show_alert=True)
        if not await _is_bot_group_admin(context, chat_id):
            return await query.answer(
                "机器人不是该群管理员，无法配置此项。", show_alert=True
            )
        context.user_data["group_setting_stage"] = "ad_message"
        context.user_data["group_setting_chat_id"] = chat_id_str
        await query.answer()
        return await query.edit_message_text(
            "请发送要用于广告推送的消息。\n支持文本、图片、视频、文件、语音等常见类型。\n发送“清空”可移除当前消息。",
            reply_markup=InlineKeyboardMarkup(
                [[InlineKeyboardButton("⬅️ 返回", callback_data=f"{CALLBACK_PREFIX}:ad_back")]]
            ),
        )
    if action in {"ad_text", "ad_interval", "ad_times", "ad_mode"} and len(parts) >= 3:
        chat_id_str = parts[2]
        chat_id = _parse_chat_id(chat_id_str)
        if chat_id is None:
            return
        if not await _can_manage_group(context, user_id, chat_id):
            return await query.answer("你不是该群管理员，无法修改。", show_alert=True)
        if not await _is_bot_group_admin(context, chat_id):
            return await query.answer(
                "机器人不是该群管理员，无法配置此项。", show_alert=True
            )
        context.user_data["group_setting_chat_id"] = chat_id_str
        back_markup = InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton(
                        "⬅️ 返回", callback_data=f"{CALLBACK_PREFIX}:ad_back"
                    )
                ]
            ]
        )
        if action == "ad_text":
            context.user_data["group_setting_stage"] = "ad_text"
            await query.answer()
            return await query.edit_message_text(
                "请输入广告文案，发送「清空」可移除。",
                reply_markup=back_markup,
            )
        if action == "ad_interval":
            context.user_data["group_setting_stage"] = "ad_interval"
            await query.answer()
            return await query.edit_message_text(
                f"请输入广告推送间隔（分钟，{AD_PUSH_MIN_INTERVAL}-{AD_PUSH_MAX_INTERVAL}）。",
                reply_markup=back_markup,
            )
        if action == "ad_times":
            context.user_data["group_setting_stage"] = "ad_times"
            await query.answer()
            return await query.edit_message_text(
                "请输入定时时间，如：09:00,12:30,21:00",
                reply_markup=back_markup,
            )
        if action == "ad_mode":
            context.user_data["group_setting_stage"] = "ad_mode"
            await query.answer()
            return await query.edit_message_text(
                "请输入模式：间隔 或 定时",
                reply_markup=back_markup,
            )
    if action == "points_alias" and len(parts) >= 3:
        chat_id_str = parts[2]
        chat_id = _parse_chat_id(chat_id_str)
        if chat_id is None:
            return
        if not await _can_manage_group(context, user_id, chat_id):
            return await query.answer("你不是该群管理员，无法修改。", show_alert=True)
        cfg = data.get(chat_id_str, {})
        current_alias = str((cfg or {}).get("points_alias") or "未设置")
        context.user_data["group_setting_chat_id"] = chat_id_str
        context.user_data["group_setting_stage"] = "points_alias"
        await query.answer()
        return await query.edit_message_text(
            "请输入积分别名。用户发送该文字即可查询自己的积分。\n"
            f"当前：{html.escape(current_alias)}\n"
            "例如：比特币。发送“无”可清空别名。",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("⬅️ 返回", callback_data=f"{CALLBACK_PREFIX}:points_rules_menu:{chat_id_str}")
            ]]),
            parse_mode="HTML",
        )

    if action in {"talk_points", "checkin_points", "invite_points"} and len(parts) >= 3:
        chat_id_str = parts[2]
        chat_id = _parse_chat_id(chat_id_str)
        if chat_id is None:
            return
        if not await _can_manage_group(context, user_id, chat_id):
            return await query.answer("你不是该群管理员，无法修改。", show_alert=True)
        context.user_data["group_setting_chat_id"] = chat_id_str
        back_markup = InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton(
                        "⬅️ 返回",
                        callback_data=f"{CALLBACK_PREFIX}:points_rules_menu:{chat_id_str}",
                    )
                ]
            ]
        )
        if action == "talk_points":
            cfg = data.get(chat_id_str, {})
            rules = get_talk_points_config(cfg if isinstance(cfg, dict) else {})
            context.user_data["group_setting_stage"] = "talk_points"
            await query.answer()
            return await query.edit_message_text(
                (
                    "请输入发言积分规则：每次积分 每日上限 最小字数\n"
                    f"当前：{rules['amount']} {rules['daily_limit']} {rules['min_length']}\n"
                    f"范围：积分 {TALK_POINTS_AMOUNT_MIN}-{TALK_POINTS_AMOUNT_MAX}，"
                    f"每日上限 {TALK_POINTS_DAILY_LIMIT_MIN}-{TALK_POINTS_DAILY_LIMIT_MAX}，"
                    f"最小字数 {TALK_POINTS_MIN_LENGTH_MIN}-{TALK_POINTS_MIN_LENGTH_MAX}\n"
                    "示例：1 50 5"
                ),
                reply_markup=back_markup,
            )
        if action == "checkin_points":
            cfg = data.get(chat_id_str, {})
            rules = get_checkin_points_config(cfg if isinstance(cfg, dict) else {})
            context.user_data["group_setting_stage"] = "checkin_points"
            await query.answer()
            return await query.edit_message_text(
                (
                    "请输入每次签到获得的积分。\n"
                    f"当前：{rules['amount']} 分\n"
                    f"范围：{CHECKIN_POINTS_AMOUNT_MIN}-{CHECKIN_POINTS_AMOUNT_MAX}\n"
                    "示例：10"
                ),
                reply_markup=back_markup,
            )
        cfg = data.get(chat_id_str, {})
        rules = get_invite_points_config(cfg if isinstance(cfg, dict) else {})
        context.user_data["group_setting_stage"] = "invite_points"
        await query.answer()
        return await query.edit_message_text(
            (
                "请输入邀请积分规则：每邀请积分 每日上限\n"
                f"当前：{rules['amount']} {rules['daily_limit']}\n"
                f"范围：积分 {INVITE_POINTS_AMOUNT_MIN}-{INVITE_POINTS_AMOUNT_MAX}，"
                f"每日上限 {INVITE_POINTS_DAILY_LIMIT_MIN}-{INVITE_POINTS_DAILY_LIMIT_MAX}\n"
                "示例：5 50"
            ),
            reply_markup=back_markup,
        )
    if action == "lottery_cost" and len(parts) >= 3:
        chat_id_str = parts[2]
        chat_id = _parse_chat_id(chat_id_str)
        if chat_id is None:
            return
        if not await _can_manage_group(context, user_id, chat_id):
            return await query.answer("你不是该群管理员，无法修改。", show_alert=True)
        context.user_data["group_setting_stage"] = "lottery_cost"
        context.user_data["group_setting_chat_id"] = chat_id_str
        cfg = data.get(chat_id_str, {})
        lottery_cfg = get_points_lottery_config(cfg if isinstance(cfg, dict) else {})
        await query.answer()
        return await query.edit_message_text(
            (
                f"请输入单次抽奖需要消耗的积分。\n"
                f"当前：{lottery_cfg['cost']}\n"
                f"范围：{LOTTERY_COST_MIN}-{LOTTERY_COST_MAX}"
            ),
            reply_markup=InlineKeyboardMarkup(
                [
                    [
                        InlineKeyboardButton(
                            "⬅️ 返回",
                            callback_data=f"{CALLBACK_PREFIX}:lottery_menu:{chat_id_str}",
                        )
                    ]
                ]
            ),
        )
    if action == "lottery_display_text" and len(parts) >= 3:
        chat_id_str = parts[2]
        chat_id = _parse_chat_id(chat_id_str)
        if chat_id is None:
            return
        if not await _can_manage_group(context, user_id, chat_id):
            return await query.answer("你不是该群管理员，无法修改。", show_alert=True)
        context.user_data["group_setting_stage"] = "lottery_display_text"
        context.user_data["group_setting_chat_id"] = chat_id_str
        cfg = data.get(chat_id_str, {})
        lottery_cfg = get_points_lottery_config(cfg if isinstance(cfg, dict) else {})
        await query.answer()
        return await query.edit_message_text(
            (
                "请输入抽奖显示文案。\n"
                f"当前：{lottery_cfg['display_text']}\n"
                "发送“默认”可恢复默认文案。"
            ),
            reply_markup=InlineKeyboardMarkup(
                [
                    [
                        InlineKeyboardButton(
                            "⬅️ 返回",
                            callback_data=f"{CALLBACK_PREFIX}:lottery_prizes:{chat_id_str}",
                        )
                    ]
                ]
            ),
        )
    if action == "lottery_prizes" and len(parts) >= 3:
        chat_id_str = parts[2]
        chat_id = _parse_chat_id(chat_id_str)
        if chat_id is None:
            return
        if not await _can_manage_group(context, user_id, chat_id):
            return await query.answer("你不是该群管理员，无法修改。", show_alert=True)
        await query.answer()
        return await query.edit_message_text(
            _build_lottery_prizes_text(chat_id_str),
            reply_markup=_build_lottery_prizes_keyboard(chat_id_str),
            parse_mode="HTML",
        )
    if action == "lottery_prize_add" and len(parts) >= 3:
        chat_id_str = parts[2]
        chat_id = _parse_chat_id(chat_id_str)
        if chat_id is None:
            return
        if not await _can_manage_group(context, user_id, chat_id):
            return await query.answer("你不是该群管理员，无法修改。", show_alert=True)
        context.user_data["group_setting_stage"] = "lottery_prize_add"
        context.user_data["group_setting_chat_id"] = chat_id_str
        await query.answer()
        return await query.edit_message_text(
            "请输入奖品信息：奖品名称 | 中奖率 | 奖品数量\n示例：iPhone15 | 5 | 1",
            reply_markup=InlineKeyboardMarkup(
                [
                    [
                        InlineKeyboardButton(
                            "⬅️ 返回",
                            callback_data=f"{CALLBACK_PREFIX}:lottery_prizes:{chat_id_str}",
                        )
                    ]
                ]
            ),
        )
    if (
        action in {"lottery_prize_edit_menu", "lottery_prize_delete_menu"}
        and len(parts) >= 3
    ):
        chat_id_str = parts[2]
        chat_id = _parse_chat_id(chat_id_str)
        if chat_id is None:
            return
        if not await _can_manage_group(context, user_id, chat_id):
            return await query.answer("你不是该群管理员，无法修改。", show_alert=True)
        prizes = list_points_lottery_prizes(chat_id_str)
        if not prizes:
            return await query.answer("当前没有可操作的奖品。", show_alert=True)
        edit_mode = "edit" if action == "lottery_prize_edit_menu" else "delete"
        rows = [
            [
                InlineKeyboardButton(
                    f"{'✏️' if edit_mode == 'edit' else '🗑'} {str(prize.get('name', '未命名'))[:20]}",
                    callback_data=f"{CALLBACK_PREFIX}:lottery_prize_{edit_mode}_pick:{chat_id_str}:{prize.get('id')}",
                )
            ]
            for prize in prizes
        ]
        rows.append(
            [
                InlineKeyboardButton(
                    "⬅️ 返回",
                    callback_data=f"{CALLBACK_PREFIX}:lottery_prizes:{chat_id_str}",
                )
            ]
        )
        await query.answer()
        return await query.edit_message_text(
            f"请选择要{'修改' if edit_mode == 'edit' else '删除'}的奖品：" +_build_lottery_prizes_text(chat_id_str),
            reply_markup=InlineKeyboardMarkup(rows),
        )
    if action == "lottery_prize_edit_pick" and len(parts) >= 4:
        chat_id_str = parts[2]
        prize_id = parts[3]
        chat_id = _parse_chat_id(chat_id_str)
        if chat_id is None:
            return
        if not await _can_manage_group(context, user_id, chat_id):
            return await query.answer("你不是该群管理员，无法修改。", show_alert=True)
        prize = get_points_lottery_prize(chat_id_str, prize_id)
        if not prize:
            return await query.answer("奖品不存在。", show_alert=True)
        context.user_data["group_setting_stage"] = "lottery_prize_edit"
        context.user_data["group_setting_chat_id"] = chat_id_str
        context.user_data["group_setting_prize_id"] = prize_id
        await query.answer()
        return await query.edit_message_text(
            (
                "请输入新的奖品信息：奖品名称 | 中奖率 | 奖品数量\n"
                f"当前：{prize.get('name')} | {int(prize.get('rate', 0) or 0)} | {int(prize.get('stock', 0) or 0)}"
            ),
            reply_markup=InlineKeyboardMarkup(
                [
                    [
                        InlineKeyboardButton(
                            "⬅️ 返回",
                            callback_data=f"{CALLBACK_PREFIX}:lottery_prize_edit_menu:{chat_id_str}",
                        )
                    ]
                ]
            ),
        )
    if action == "lottery_prize_delete_pick" and len(parts) >= 4:
        chat_id_str = parts[2]
        prize_id = parts[3]
        chat_id = _parse_chat_id(chat_id_str)
        if chat_id is None:
            return
        if not await _can_manage_group(context, user_id, chat_id):
            return await query.answer("你不是该群管理员，无法修改。", show_alert=True)
        ok = delete_points_lottery_prize(chat_id_str, prize_id)
        await query.answer("✅ 已删除" if ok else "奖品不存在", show_alert=False)
        return await query.edit_message_text(
            _build_lottery_prizes_text(chat_id_str),
            reply_markup=_build_lottery_prizes_keyboard(chat_id_str),
            parse_mode="HTML",
        )
    if action == "ad_back":
        context.user_data.pop("group_setting_stage", None)
        chat_id_str = context.user_data.pop("group_setting_chat_id", None)
        await query.answer()
        if chat_id_str:
            return await _open_ad_push_settings_panel(
                query, context, chat_id_str, user_id
            )
        return
    if action == "points_back":
        context.user_data.pop("group_setting_stage", None)
        chat_id_str = context.user_data.pop("group_setting_chat_id", None)
        await query.answer()
        if chat_id_str:
            return await _open_lottery_settings_panel(
                query, context, chat_id_str, user_id
            )
        return
    if action == "lottery_back":
        context.user_data.pop("group_setting_stage", None)
        context.user_data.pop("group_setting_prize_id", None)
        chat_id_str = (
            parts[2]
            if len(parts) >= 3
            else context.user_data.pop("group_setting_chat_id", None)
        )
        await query.answer()
        if chat_id_str:
            context.user_data["group_setting_chat_id"] = chat_id_str
            return await _open_lottery_settings_panel(
                query, context, chat_id_str, user_id
            )
        return
    if action == "force_channel_clear" and len(parts) >= 3:
        chat_id_str = parts[2]
        chat_id = _parse_chat_id(chat_id_str)
        if chat_id is None:
            return
        if not await _can_manage_group(context, user_id, chat_id):
            return await query.answer("你不是该群管理员，无法修改。", show_alert=True)
        if not await _is_bot_group_admin(context, chat_id):
            return await query.answer(
                "机器人不是该群管理员，无法配置此项。", show_alert=True
            )
        _set_force_channels(chat_id_str, [])
        context.user_data.pop("group_setting_stage", None)
        context.user_data["group_setting_chat_id"] = chat_id_str
        await query.answer("✅ 已清空", show_alert=False)
        return await _open_force_target_manager(query, context, chat_id_str)
    if action == "force_subscribe_back":
        context.user_data.pop("group_setting_stage", None)
        chat_id_str = (
            parts[2] if len(parts) >= 3 else context.user_data.get("group_setting_chat_id")
        )
        if not chat_id_str:
            return await query.answer("设置已失效，请重新打开强制关注设置。", show_alert=True)
        context.user_data.pop("group_setting_chat_id", None)
        await query.answer()
        return await _open_force_subscribe_settings_panel(
            query, context, chat_id_str, user_id
        )
    if action == "business_coop_back":
        context.user_data.pop("group_setting_stage", None)
        chat_id_str = context.user_data.pop("group_setting_chat_id", None)
        await query.answer()
        if chat_id_str:
            return await _open_group_panel(query, context, chat_id_str, user_id)
        return
    if action == "group_broadcast_back":
        context.user_data.pop("group_setting_stage", None)
        chat_id_str = context.user_data.pop("group_setting_chat_id", None)
        await query.answer()
        if chat_id_str:
            return await _open_group_panel(query, context, chat_id_str, user_id)
        return

    if action == "spam" and len(parts) >= 4:
        chat_id_str = parts[2]
        delta_raw = parts[3]
        chat_id = _parse_chat_id(chat_id_str)
        if chat_id is None:
            return
        if not await _can_manage_group(context, user_id, chat_id):
            return await query.answer("你不是该群管理员，无法修改。", show_alert=True)
        if not await _is_bot_group_admin(context, chat_id):
            return await query.answer(
                "机器人不是该群管理员，无法配置此项。", show_alert=True
            )
        cfg = data.get(chat_id_str, {})
        if not isinstance(cfg, dict):
            cfg = {}
        current = int(cfg.get("spam_limit_max_per_minute", 10))
        delta = 1 if delta_raw == "+1" else -1
        cfg["spam_limit_max_per_minute"] = max(1, min(200, current + delta))
        data[chat_id_str] = cfg
        save_json(GROUP_LIST_FILE, data)
        category = parts[4] if len(parts) >= 5 else ""
        if category in GROUP_SETTING_CATEGORIES:
            return await _open_group_category_panel(
                query, context, chat_id_str, category, user_id
            )
        return await _open_group_panel(query, context, chat_id_str, user_id)

    if action in {
        "online_baby_interval_back",
        "teacher_interval_back",
        "teacher_parameter_back",
    }:
        context.user_data.pop("group_setting_stage", None)
        chat_id_str = context.user_data.pop("group_setting_chat_id", None)
        await query.answer()
        if chat_id_str:
            return await _open_group_panel(query, context, chat_id_str, user_id)
        return
    if action == "clean_point":
        chat_id_str = parts[2]
        chat_id = _parse_chat_id(chat_id_str)

        if chat_id is None:
            return

        # ✅ 权限检查
        if not await _can_manage_group(context, user_id, chat_id):
            return await query.answer(
                "你不是该群管理员，无法清空积分。", show_alert=True
            )

        # ✅ 执行清空
        success, msg = clean_point(chat_id_str)

        # ✅ 返回提示
        return await query.answer(msg, show_alert=True)


async def handle_group_setting_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message or not update.effective_chat:
        return
    if not _is_group_feature_enabled(context):
        context.user_data.pop("group_setting_stage", None)
        context.user_data.pop("group_setting_chat_id", None)
        return
    if update.effective_chat.type != "private":
        return
    stage = context.user_data.get("group_setting_stage")

    if stage == "points_import_source_group_id":
        source_id = str(update.message.text or "").strip()
        destination_id = str(context.user_data.get("group_setting_chat_id") or "")
        user = update.effective_user
        if source_id in {"取消", "返回"}:
            context.user_data.pop("group_setting_stage", None)
            context.user_data.pop("group_setting_chat_id", None)
            return await update.message.reply_text("已取消积分导入。")
        source_chat_id = _parse_chat_id(source_id)
        destination_chat_id = _parse_chat_id(destination_id)
        if not user or source_chat_id is None:
            return await update.message.reply_text("❗ 群ID无效，请重新输入，或发送“取消”。")
        if not await _can_manage_group(context, user.id, destination_chat_id):
            context.user_data.pop("group_setting_stage", None)
            return await update.message.reply_text("❌ 你没有当前目标群的管理权限，已取消导入。")
        if not group_info_exists(source_id):
            return await update.message.reply_text("❗ 当前机器人下未找到该群的积分文件，请检查群 ID。")
        source_data = load_group_info(source_id)
        source_users = source_data.get("users", {})
        entries = []
        if isinstance(source_users, dict):
            for uid, profile in source_users.items():
                if not isinstance(profile, dict):
                    continue
                try:
                    points = int(profile.get("points", 0) or 0)
                except (TypeError, ValueError):
                    continue
                if points > 0:
                    entries.append((str(uid), points, profile.get("name"), profile.get("username")))
        if not entries:
            return await update.message.reply_text("❗ 来源群文件中没有可导入的正积分记录。")
        count = _apply_points_import(destination_id, entries)
        context.user_data.pop("group_setting_stage", None)
        context.user_data.pop("group_setting_chat_id", None)
        await update.message.reply_text(f"✅ 已从群 {source_id} 导入到群 {destination_id}：{count} 名用户，积分与目标群原有积分相加；积分流水记为“积分导入”。")
        return

    if isinstance(stage, str) and stage in GROUP_LOCK_TEXT_STAGES:
        user = update.effective_user
        chat_id_str = str(context.user_data.get("group_setting_chat_id") or "")
        chat_id = _parse_chat_id(chat_id_str)
        if not user or chat_id is None or not await _can_manage_group(context, user.id, chat_id):
            context.user_data.pop("group_setting_stage", None)
            context.user_data.pop("group_setting_chat_id", None)
            await update.message.reply_text("❌ 你没有该群的关群配置权限。")
            raise ApplicationHandlerStop
        if not await _bot_can_restrict_group_members(context, chat_id):
            await update.message.reply_text("❌ 机器人缺少“限制成员”管理员权限。")
            raise ApplicationHandlerStop

        text_value = str(update.message.text or "").strip()
        if text_value in {"取消", "返回"}:
            context.user_data.pop("group_setting_stage", None)
            context.user_data.pop("group_setting_chat_id", None)
            cfg = get_group_whitelist(context).get(chat_id_str, {})
            await update.message.reply_text(
                "已取消关群配置。\n\n" + _group_lock_settings_text(
                    chat_id_str, cfg if isinstance(cfg, dict) else {}
                ),
                reply_markup=_group_lock_settings_keyboard(
                    chat_id_str, cfg if isinstance(cfg, dict) else {}
                ),
                parse_mode="HTML",
            )
            raise ApplicationHandlerStop

        data = get_group_whitelist(context)
        cfg = data.get(chat_id_str, {})
        if not isinstance(cfg, dict):
            cfg = {}

        if stage in {"group_lock_command", "group_unlock_command"}:
            command = _normalize_group_lock_command(text_value)
            if not command or len(command) > 32 or any(char.isspace() for char in command):
                await update.message.reply_text(
                    "❗ 命令不能为空、不能有空格，且最多 32 个字符。"
                )
                raise ApplicationHandlerStop
            other_key = (
                "group_unlock_command"
                if stage == "group_lock_command"
                else "group_lock_command"
            )
            other_default = (
                GROUP_UNLOCK_COMMAND_DEFAULT
                if stage == "group_lock_command"
                else GROUP_LOCK_COMMAND_DEFAULT
            )
            if command == _group_lock_value(cfg, other_key, other_default):
                await update.message.reply_text("❗ 锁群命令和解锁群命令不能相同。")
                raise ApplicationHandlerStop
            cfg[stage] = command
            saved_text = "✅ 已保存锁群命令。" if stage == "group_lock_command" else "✅ 已保存解锁群命令。"
        elif stage in {"group_lock_message", "group_unlock_message"}:
            if text_value == "默认":
                cfg[stage] = (
                    GROUP_LOCK_MESSAGE_DEFAULT
                    if stage == "group_lock_message"
                    else GROUP_UNLOCK_MESSAGE_DEFAULT
                )
            elif not text_value or len(text_value) > 1000:
                await update.message.reply_text("❗ 提示语不能为空，且最多 1000 个字符。")
                raise ApplicationHandlerStop
            else:
                cfg[stage] = text_value
            saved_text = "✅ 已保存锁群提示语。" if stage == "group_lock_message" else "✅ 已保存解锁群提示语。"
        else:  # group_lock_schedule
            schedule = _parse_group_lock_schedule(text_value)
            if not schedule:
                await update.message.reply_text(
                    "❗ 时间格式无效。请发送两个不同时间，例如：24:00 08:00 或 22:30,08:00。"
                )
                raise ApplicationHandlerStop
            cfg["group_lock_time"], cfg["group_unlock_time"] = schedule
            saved_text = "✅ 已保存自动锁群时间段。"

        data[chat_id_str] = cfg
        save_json(GROUP_LIST_FILE, data)
        context.user_data.pop("group_setting_stage", None)
        context.user_data.pop("group_setting_chat_id", None)
        await update.message.reply_text(
            saved_text + "\n\n" + _group_lock_settings_text(chat_id_str, cfg),
            reply_markup=_group_lock_settings_keyboard(chat_id_str, cfg),
            parse_mode="HTML",
            disable_web_page_preview=True,
        )
        raise ApplicationHandlerStop

    if isinstance(stage, str) and stage in {"talk_lottery_prize_add", "talk_lottery_prize_edit", "talk_lottery_trigger_rate"}:
        handled = await _handle_talk_lottery_text(
            update, context, stage, str(context.user_data.get("group_setting_chat_id") or "")
        )
        if handled:
            raise ApplicationHandlerStop

    if isinstance(stage, dict) and stage.get("kind") == "points_title_rule":
        user = update.effective_user
        chat_id_str = str(stage.get("chat_id") or "")
        chat_id = _parse_chat_id(chat_id_str)
        if not user or chat_id is None or not await _can_manage_group(context, user.id, chat_id):
            context.user_data.pop("group_setting_stage", None)
            return await update.message.reply_text("❌ 你没有该群积分头衔设置权限。")
        text_value = str(update.message.text or "").strip()
        if text_value in {"取消", "返回"}:
            context.user_data.pop("group_setting_stage", None)
            return await update.message.reply_text("已取消积分头衔等级编辑。")
        values = [item.strip() for item in re.split(r"\s*[|｜]\s*", text_value)]
        if len(values) != 3:
            return await update.message.reply_text(
                "❗ 格式错误，请按“最低积分 | 最高积分 | 头衔名称”发送。\n"
                "例如：0 | 999 | 新人"
            )
        try:
            minimum, maximum = int(values[0]), int(values[1])
        except ValueError:
            return await update.message.reply_text("❗ 积分区间必须是整数。")
        title = values[2]
        if minimum > maximum:
            return await update.message.reply_text("❗ 最低积分不能大于最高积分。")
        if not title_text_is_valid(title):
            return await update.message.reply_text(
                f"❗ 头衔不能为空、不能含 emoji，且最多 {POINTS_TITLE_MAX_LENGTH} 个字符。"
            )

        data = get_group_whitelist(context)
        cfg = data.get(chat_id_str, {})
        if not isinstance(cfg, dict):
            cfg = {}
        levels = normalize_title_levels(cfg)
        level_number = _points_title_parse_level(stage.get("level"))
        if level_number is None:
            context.user_data.pop("group_setting_stage", None)
            return await update.message.reply_text("❌ 等级数据已失效，请重新打开设置。")
        exclude_level = level_number if stage.get("mode") == "edit" else None
        if title_ranges_overlap(levels, minimum, maximum, exclude_level=exclude_level):
            return await update.message.reply_text("❗ 该积分区间与已有等级重叠，请修改后重试。")
        if any(item["title"] == title and item["level"] != exclude_level for item in levels):
            return await update.message.reply_text("❗ 头衔名称不能与其他等级重复。")

        item = {
            "level": level_number,
            "min_points": minimum,
            "max_points": maximum,
            "title": title,
        }
        if stage.get("mode") == "edit":
            if not any(existing["level"] == level_number for existing in levels):
                context.user_data.pop("group_setting_stage", None)
                return await update.message.reply_text("❌ 该等级已不存在。")
            levels = [item if existing["level"] == level_number else existing for existing in levels]
            saved_text = "✅ 积分头衔等级已修改。"
        else:
            if len(levels) >= POINTS_TITLES_MAX_LEVELS:
                return await update.message.reply_text(f"❗ 最多可设置 {POINTS_TITLES_MAX_LEVELS} 个等级。")
            levels.append(item)
            saved_text = "✅ 积分头衔等级已新增。"
        cfg[POINTS_TITLES_RULES_KEY] = sorted(levels, key=lambda value: value["level"])
        data[chat_id_str] = cfg
        save_json(GROUP_LIST_FILE, data)
        context.user_data.pop("group_setting_stage", None)
        if bool(cfg.get(POINTS_TITLES_ENABLED_KEY, False)):
            context.application.create_task(
                resync_known_members(context.bot, chat_id, dict(cfg)),
                name=f"points-title-sync:{chat_id}",
            )
        return await update.message.reply_text(
            saved_text,
            reply_markup=_points_title_rules_keyboard(chat_id_str, cfg),
        )

    if isinstance(stage, dict) and stage.get("kind") == "group_ad":
        user = update.effective_user
        chat_id_str = str(stage.get("chat_id") or "")
        chat_id = _parse_chat_id(chat_id_str)
        if not user or chat_id is None or not await _can_manage_group(context, user.id, chat_id):
            context.user_data.pop("group_setting_stage", None)
            return await update.message.reply_text("❌ 你没有该群的广告推送设置权限。")
        data = get_group_whitelist(context)
        cfg = data.get(chat_id_str, {})
        if not isinstance(cfg, dict):
            cfg = {}
        ad = _find_group_ad(cfg, stage.get("ad_id"))
        if not ad:
            context.user_data.pop("group_setting_stage", None)
            return await update.message.reply_text("❌ 该广告不存在或已删除。")
        field = str(stage.get("field") or "")
        text_value = (update.message.text or "").strip()
        if text_value in {"取消", "返回"}:
            context.user_data.pop("group_setting_stage", None)
            return await update.message.reply_text("✅ 已取消。")
        if field in {"button_text", "button_url", "button_emoji"}:
            button_index = stage.get("button_index")
            button = _ad_button_at(ad, button_index)
            if not button:
                context.user_data.pop("group_setting_stage", None)
                return await update.message.reply_text("❌ 该按钮不存在或已删除。")
            if field == "button_text":
                if not text_value or text_value in {"清空", "关闭"}:
                    return await update.message.reply_text("❗ 按钮文字不能为空。")
                button["text"] = text_value[:64]
            elif field == "button_url":
                if not text_value.startswith(("http://", "https://", "tg://")):
                    return await update.message.reply_text("❗ 链接必须以 http://、https:// 或 tg:// 开头。")
                button["url"] = text_value
            elif text_value in {"清空", "关闭", "无"}:
                button.pop("icon_custom_emoji_id", None)
            else:
                emoji_id = _custom_emoji_id_from_message(update.message)
                if not emoji_id:
                    return await update.message.reply_text("❗ 请发送一个会员表情，或发送“清空”移除图标。")
                button["icon_custom_emoji_id"] = emoji_id
            context.user_data.pop("group_setting_stage", None)
            data[chat_id_str] = cfg
            save_json(GROUP_LIST_FILE, data)
            await update.message.reply_text(
                _ad_button_detail_text("本群广告底部按钮", int(button_index), button),
                reply_markup=_group_ad_button_detail_markup(chat_id_str, ad, int(button_index), button),
                parse_mode="HTML",
                disable_web_page_preview=True,
            )
            raise ApplicationHandlerStop
        if field == "message":
            if text_value in {"清空", "关闭"}:
                ad[AD_PUSH_MESSAGE_KEY] = None
                ad["text"] = ""
            else:
                try:
                    ad[AD_PUSH_MESSAGE_KEY] = build_message_payload(update.message)
                    ad["text"] = ""
                except Exception as exc:
                    return await update.message.reply_text(f"❌ 暂不支持该消息类型：{exc}")
        elif field == "name":
            if text_value in {"清空", "关闭"}:
                ad["name"] = ""
            elif not text_value:
                return await update.message.reply_text("❗ 请输入广告名称。")
            else:
                ad["name"] = text_value[:64]
        elif field == "text":
            if not text_value:
                return await update.message.reply_text("❗ 请输入广告文案。")
            if text_value in {"清空", "关闭"}:
                ad[AD_PUSH_MESSAGE_KEY] = None
                ad["text"] = ""
            else:
                ad[AD_PUSH_MESSAGE_KEY] = build_message_payload(update.message)
                ad["text"] = ""
        elif field == "interval":
            if not text_value.isdigit():
                return await update.message.reply_text("❗ 请输入数字分钟。")
            interval = int(text_value)
            if not AD_PUSH_MIN_INTERVAL <= interval <= AD_PUSH_MAX_INTERVAL:
                return await update.message.reply_text(f"❗ 间隔范围：{AD_PUSH_MIN_INTERVAL}-{AD_PUSH_MAX_INTERVAL} 分钟")
            ad["interval_min"] = interval
            ad["mode"] = "interval"
        elif field == "times":
            slots = _parse_ad_times(text_value)
            if not slots:
                return await update.message.reply_text("❗ 时间格式示例：09:00,12:30,21:00")
            ad["times"] = ",".join(slots)
            ad["mode"] = "fixed"
        elif field == "media":
            if text_value in {"清空", "关闭"}:
                ad["media"] = []
                ad["cover"] = None
            elif text_value == "完成":
                context.user_data.pop("group_setting_stage", None)
                data[chat_id_str] = cfg
                save_json(GROUP_LIST_FILE, data)
                await update.message.reply_text(
                    _build_group_ad_detail_text(chat_id_str, ad),
                    reply_markup=_build_group_ad_detail_keyboard(chat_id_str, ad),
                )
                raise ApplicationHandlerStop
            else:
                if update.message.photo:
                    item = {"type": "photo", "file_id": update.message.photo[-1].file_id}
                elif update.message.video:
                    item = {"type": "video", "file_id": update.message.video.file_id}
                else:
                    return await update.message.reply_text(
                        "❗ 请发送图片或视频；发送“完成”保存，或发送“清空”移除全部媒体。"
                    )
                media = _normalize_ad_media(ad.get("media"), ad.get("cover"))
                if len(media) >= MAX_AD_MEDIA:
                    return await update.message.reply_text(
                        f"❗ 最多只能设置 {MAX_AD_MEDIA} 张图片/视频；请发送“完成”保存。"
                    )
                media.append(item)
                ad["media"] = media
                ad["cover"] = media[0]
                data[chat_id_str] = cfg
                save_json(GROUP_LIST_FILE, data)
                await update.message.reply_text(
                    f"✅ 已添加第 {len(media)} 张图片/视频。可继续发送，或发送“完成”保存。"
                )
                raise ApplicationHandlerStop
        elif field == "buttons":
            if text_value in {"清空", "关闭", "无"}:
                ad["buttons"] = []
            else:
                try:
                    ad["buttons"] = parse_button_lines(
                        update.message.text,
                        limit=MAX_AD_BUTTONS,
                    )
                except ValueError as exc:
                    return await update.message.reply_text(f"❗ {exc}")

            context.user_data.pop("group_setting_stage", None)
            data[chat_id_str] = cfg
            save_json(GROUP_LIST_FILE, data)

            await update.message.reply_text(
                _build_group_ad_detail_text(chat_id_str, ad),
                reply_markup=_build_group_ad_detail_keyboard(chat_id_str, ad),
            )
            raise ApplicationHandlerStop

        else:
            context.user_data.pop("group_setting_stage", None)
            return await update.message.reply_text("❌ 广告设置步骤无效。")
        context.user_data.pop("group_setting_stage", None)
        data[chat_id_str] = cfg
        save_json(GROUP_LIST_FILE, data)
        await update.message.reply_text(
            _build_group_ad_detail_text(chat_id_str, ad),
            reply_markup=_build_group_ad_detail_keyboard(chat_id_str, ad),
        )
        raise ApplicationHandlerStop

    if isinstance(stage, dict) and stage.get("kind") == "global_ad":
        user = update.effective_user
        if not user or not has_admin_permission(context, user.id, "global_ad_config"):
            context.user_data.pop("group_setting_stage", None)
            return await update.message.reply_text("❌ 你没有全群广告推送权限。")
        field = str(stage.get("field") or "")
        ad_id = stage.get("ad_id")
        cfg = _get_global_ad_push_config()
        ad = _find_global_ad(cfg, ad_id)
        if not ad:
            context.user_data.pop("group_setting_stage", None)
            return await update.message.reply_text("❌ 该广告不存在或已删除。")

        text_value = (update.message.text or "").strip()
        if text_value in {"取消", "返回"}:
            context.user_data.pop("group_setting_stage", None)
            return await update.message.reply_text("✅ 已取消。")
        if field in {"button_text", "button_url", "button_emoji"}:
            button_index = stage.get("button_index")
            button = _ad_button_at(ad, button_index)
            if not button:
                context.user_data.pop("group_setting_stage", None)
                return await update.message.reply_text("❌ 该按钮不存在或已删除。")
            if field == "button_text":
                if not text_value or text_value in {"清空", "关闭"}:
                    return await update.message.reply_text("❗ 按钮文字不能为空。")
                button["text"] = text_value[:64]
            elif field == "button_url":
                if not text_value.startswith(("http://", "https://", "tg://")):
                    return await update.message.reply_text("❗ 链接必须以 http://、https:// 或 tg:// 开头。")
                button["url"] = text_value
            elif text_value in {"清空", "关闭", "无"}:
                button.pop("icon_custom_emoji_id", None)
            else:
                emoji_id = _custom_emoji_id_from_message(update.message)
                if not emoji_id:
                    return await update.message.reply_text("❗ 请发送一个会员表情，或发送“清空”移除图标。")
                button["icon_custom_emoji_id"] = emoji_id
            context.user_data.pop("group_setting_stage", None)
            _save_global_ad_push_config(cfg)
            await update.message.reply_text(
                _ad_button_detail_text("全群广告底部按钮", int(button_index), button),
                reply_markup=_global_ad_button_detail_markup(ad, int(button_index), button),
                parse_mode="HTML",
                disable_web_page_preview=True,
            )
            raise ApplicationHandlerStop

        if field == "message":
            if text_value in {"清空", "关闭"}:
                ad[GLOBAL_AD_PUSH_MESSAGE_KEY] = None
                ad["text"] = ""
            else:
                try:
                    ad[GLOBAL_AD_PUSH_MESSAGE_KEY] = build_message_payload(update.message)
                    ad["text"] = ""
                except Exception as exc:
                    return await update.message.reply_text(f"❌ 暂不支持该消息类型：{exc}")
        elif field == "name":
            if text_value in {"清空", "关闭"}:
                ad["name"] = ""
            elif not text_value:
                return await update.message.reply_text("❗ 请输入广告名称。")
            else:
                ad["name"] = text_value[:64]
        elif field == "text":
            if not text_value:
                return await update.message.reply_text("❗ 请输入广告文案。")
            if text_value in {"清空", "关闭"}:
                ad[GLOBAL_AD_PUSH_MESSAGE_KEY] = None
                ad["text"] = ""
            else:
                ad[GLOBAL_AD_PUSH_MESSAGE_KEY] = build_message_payload(update.message)
                ad["text"] = ""
        elif field == "interval":
            if not text_value.isdigit():
                return await update.message.reply_text("❗ 请输入数字分钟。")
            interval = int(text_value)
            if not AD_PUSH_MIN_INTERVAL <= interval <= AD_PUSH_MAX_INTERVAL:
                return await update.message.reply_text(
                    f"❗ 间隔范围：{AD_PUSH_MIN_INTERVAL}-{AD_PUSH_MAX_INTERVAL} 分钟"
                )
            ad["interval_min"] = interval
            ad["mode"] = "interval"
        elif field == "times":
            slots = _parse_ad_times(text_value)
            if not slots:
                return await update.message.reply_text("❗ 时间格式示例：09:00,12:30,21:00")
            ad["times"] = ",".join(slots)
            ad["mode"] = "fixed"
        elif field == "media":
            if text_value in {"清空", "关闭"}:
                ad["media"] = []
                ad["cover"] = None
            elif text_value == "完成":
                context.user_data.pop("group_setting_stage", None)
                _save_global_ad_push_config(cfg)
                groups = get_group_whitelist(context)
                await update.message.reply_text(
                    _build_global_ad_detail_text(ad, groups),
                    reply_markup=_build_global_ad_detail_keyboard(ad),
                    parse_mode="HTML",
                    disable_web_page_preview=True,
                )
                raise ApplicationHandlerStop
            else:
                if update.message.photo:
                    item = {"type": "photo", "file_id": update.message.photo[-1].file_id}
                elif update.message.video:
                    item = {"type": "video", "file_id": update.message.video.file_id}
                else:
                    return await update.message.reply_text(
                        "❗ 请发送图片或视频；发送“完成”保存，或发送“清空”移除全部媒体。"
                    )
                media = _normalize_ad_media(ad.get("media"), ad.get("cover"))
                if len(media) >= MAX_AD_MEDIA:
                    return await update.message.reply_text(
                        f"❗ 最多只能设置 {MAX_AD_MEDIA} 张图片/视频；请发送“完成”保存。"
                    )
                media.append(item)
                ad["media"] = media
                ad["cover"] = media[0]
                _save_global_ad_push_config(cfg)
                await update.message.reply_text(
                    f"✅ 已添加第 {len(media)} 张图片/视频。可继续发送，或发送“完成”保存。"
                )
                raise ApplicationHandlerStop
        elif field == "buttons":
            if text_value in {"清空", "关闭", "无"}:
                ad["buttons"] = []
            else:
                try:
                    ad["buttons"] = parse_button_lines(
                        update.message.text,
                        limit=MAX_AD_BUTTONS,
                    )
                except ValueError as exc:
                    return await update.message.reply_text(f"❗ {exc}")

            context.user_data.pop("group_setting_stage", None)
            _save_global_ad_push_config(cfg)

            groups = get_group_whitelist(context)

            await update.message.reply_text(
                _build_global_ad_detail_text(ad, groups),
                reply_markup=_build_global_ad_detail_keyboard(ad),
                parse_mode="HTML",
                disable_web_page_preview=True,
            )
            raise ApplicationHandlerStop
        else:
            context.user_data.pop("group_setting_stage", None)
            return await update.message.reply_text("❌ 广告设置步骤无效。")

        context.user_data.pop("group_setting_stage", None)
        _save_global_ad_push_config(cfg)
        groups = get_group_whitelist(context)
        await update.message.reply_text(
            _build_global_ad_detail_text(ad, groups),
            reply_markup=_build_global_ad_detail_keyboard(ad),
            parse_mode="HTML",
            disable_web_page_preview=True,
        )
        raise ApplicationHandlerStop

    if stage not in {
        "force_channel",
        "force_channel_add",
        "online_baby_interval",
        "teacher_interval",
        "teacher_parameter",
        "ad_filter_kick_limit",
        "ai_reply_probability",
        "ai_reply_hourly_limit",
        "ai_reply_interval",
        "ai_reply_delay",
        "ai_reply_style",
        "ad_message",
        "ad_text",
        "ad_interval",
        "ad_times",
        "ad_mode",
        "business_coop",
        "group_broadcast",
        "talk_points",
        "points_alias",
        "points_drop_probability",
        "points_drop_range",
        "points_drop_add",
        "checkin_points",
        "invite_points",
        "lottery_cost",
        "lottery_display_text",
        "lottery_prize_add",
        "lottery_prize_edit",
    }:
        return

    text = (update.message.text or "").strip()
    message = update.message
    if not message:
        return

    chat_id_str = context.user_data.get("group_setting_chat_id")
    if not chat_id_str:
        context.user_data.pop("group_setting_stage", None)
        return
    data = get_group_whitelist(context)
    cfg = data.get(chat_id_str, {})
    if not isinstance(cfg, dict):
        cfg = {}

    if stage in {"force_channel", "force_channel_add"}:
        if not text:
            return await update.message.reply_text("❗ 请发送频道/群组用户名，或私有频道/群组 ID。")
        if text in {"清空", "取消", "关闭"}:
            if stage == "force_channel_add" and text == "取消":
                context.user_data.pop("group_setting_stage", None)
                context.user_data.pop("group_setting_chat_id", None)
                return await update.message.reply_text("✅ 已取消添加。")
            _set_force_channels(chat_id_str, [])
            context.user_data.pop("group_setting_stage", None)
            context.user_data.pop("group_setting_chat_id", None)
            await update.message.reply_text("✅ 已清空强制关注频道/群组设置。")
        else:
            # The add screen accepts one target, preventing accidental overwrite
            # of every existing channel/group when changing a single item.
            raw_target = text.replace("，", ",").replace("\n", ",").split(",")[0].strip().split()[0]
            parsed_targets = parse_force_subscribe_targets([raw_target])
            if not parsed_targets:
                return await update.message.reply_text(
                    "❗ 目标格式无效。请发送 @用户名、t.me/用户名，或私有频道/群组 ID。"
                )
            new_target = parsed_targets[0]
            targets = _get_force_channels(chat_id_str)
            if new_target in targets:
                return await update.message.reply_text("❗ 该关注目标已存在。")
            if len(targets) >= 10:
                return await update.message.reply_text("❗ 最多只能设置 10 个关注目标。")

            invite_link = ""
            if is_private_force_subscribe_target(new_target):
                try:
                    target_chat = await context.bot.get_chat(int(new_target))
                    if getattr(target_chat, "type", "") not in {"channel", "group", "supergroup"}:
                        return await update.message.reply_text("❗ 该 ID 不是频道或群组。")
                    invite = await context.bot.create_chat_invite_link(
                        chat_id=int(new_target),
                        name="强制关注",
                    )
                    invite_link = str(getattr(invite, "invite_link", "") or "").strip()
                    if not invite_link:
                        raise ValueError("未获得邀请链接")
                except Exception as exc:
                    return await update.message.reply_text(
                        "❗ 无法添加私有目标。请确认 ID 正确，机器人已在目标频道/群组中，"
                        "并拥有创建邀请链接的管理员权限。\n"
                        f"原因：{exc}"
                    )

            _set_force_channels(chat_id_str, targets + [new_target])
            if invite_link:
                set_force_subscribe_invite_link(chat_id_str, new_target, invite_link)
            saved_targets = _get_force_channels(chat_id_str)
            if new_target not in saved_targets:
                return await update.message.reply_text("❗ 目标无效、重复，或已达到 10 个上限。")
            _mark_force_subscribe_set_ts(chat_id_str)
            cfg["force_subscribe"] = True
            data[chat_id_str] = cfg
            save_json(GROUP_LIST_FILE, data)
            context.user_data.pop("group_setting_stage", None)
            await update.message.reply_text(
                f"✅ 已添加强制关注目标：{new_target}\n\n"
                + _force_target_manager_text(chat_id_str),
                reply_markup=_build_force_target_manager_keyboard(chat_id_str, saved_targets),
            )
            raise ApplicationHandlerStop
    elif stage == "business_coop":
        if not text:
            return await update.message.reply_text("❗ 请发送商业合作链接文本。")
        if text in {"清空", "取消", "关闭"}:
            cfg["business_coop_link"] = ""
            await update.message.reply_text("✅ 已清空商业合作链接。")
        else:
            cfg["business_coop_link"] = _normalize_business_coop_link(text)
            await update.message.reply_text(
                f"✅ 已设置商业合作链接：{cfg['business_coop_link']}"
            )
        context.user_data.pop("group_setting_stage", None)
        context.user_data.pop("group_setting_chat_id", None)
        data[chat_id_str] = cfg
        save_json(GROUP_LIST_FILE, data)
    elif stage == "group_broadcast":
        chat_id = _parse_chat_id(chat_id_str)
        if chat_id is None:
            context.user_data.pop("group_setting_stage", None)
            context.user_data.pop("group_setting_chat_id", None)
            return await update.message.reply_text("❗ 群ID无效。")
        if text in {"取消", "返回"}:
            context.user_data.pop("group_setting_stage", None)
            context.user_data.pop("group_setting_chat_id", None)
            await update.message.reply_text("✅ 已取消。")
        else:
            try:
                target_chat = await _validate_bot_broadcast_target(context, chat_id)
                payload = build_message_payload(message)
                await send_message_payload(
                    context.bot,
                    chat_id=int(chat_id),
                    record=payload,
                )
                context.user_data.pop("group_setting_stage", None)
                context.user_data.pop("group_setting_chat_id", None)
                await update.message.reply_text(
                    f"✅ 已通过机器人发送到群里：{target_chat.title or chat_id}。"
                )
            except Forbidden as exc:
                error_text = str(exc).lower()
                if "user is deactivated" in error_text:
                    message_text = (
                        "❌ 广播目标是已注销的私聊账号，不是可用群聊。"
                        "该“消息广播”由机器人账号发送，不经过协议号；"
                        "请重新进入群配置并选择正确群组。"
                    )
                else:
                    message_text = f"❌ 机器人无法向目标群发送：{exc}"
                return await update.message.reply_text(message_text)
            except Exception as exc:
                return await update.message.reply_text(f"❌ 发送失败：{exc}")
        data = get_group_whitelist(context)
        cfg = data.get(chat_id_str, {})
        if not isinstance(cfg, dict):
            cfg = {}
    else:
        data = get_group_whitelist(context)
        cfg = data.get(chat_id_str, {})
        if not isinstance(cfg, dict):
            cfg = {}

        if text in {"取消", "返回"}:
            context.user_data.pop("group_setting_stage", None)
            context.user_data.pop("group_setting_chat_id", None)
            await update.message.reply_text("✅ 已取消。")
        elif stage == "ad_message":
            if text in {"清空", "关闭"}:
                cfg[AD_PUSH_MESSAGE_KEY] = None
                cfg["ad_push_text"] = ""
                await update.message.reply_text("✅ 已清空推送消息。")
            else:
                try:
                    cfg[AD_PUSH_MESSAGE_KEY] = build_message_payload(message)
                    cfg["ad_push_text"] = ""
                    await update.message.reply_text("✅ 推送消息已保存。")
                except Exception as e:
                    return await update.message.reply_text(f"❌ 暂不支持该消息类型：{e}")
        elif stage == "ad_text":
            if not text:
                return await update.message.reply_text("❗ 请输入广告文案。")

            if text in {"清空", "关闭"}:
                cfg[AD_PUSH_MESSAGE_KEY] = None
                cfg["ad_push_text"] = ""
                await update.message.reply_text("✅ 已清空广告文案。")
            else:
                try:
                    # 保存 text + entities，包括会员表情
                    cfg[AD_PUSH_MESSAGE_KEY] = build_message_payload(message)
                    cfg["ad_push_text"] = ""
                    await update.message.reply_text("✅ 广告文案已保存，会员表情等格式也会保留。")
                except Exception as exc:
                    return await update.message.reply_text(
                        f"❌ 广告文案保存失败：{exc}"
                    )
        elif stage == "ad_interval":
            if not text:
                return await update.message.reply_text("❗ 请输入数字分钟。")
            if not text.isdigit():
                return await update.message.reply_text("❗ 请输入数字分钟。")
            interval = int(text)
            if interval < AD_PUSH_MIN_INTERVAL or interval > AD_PUSH_MAX_INTERVAL:
                return await update.message.reply_text(
                    f"❗ 间隔范围：{AD_PUSH_MIN_INTERVAL}-{AD_PUSH_MAX_INTERVAL} 分钟"
                )
            cfg["ad_push_mode"] = "interval"
            cfg["ad_push_interval_min"] = interval
            await update.message.reply_text(f"✅ 已设置广告间隔：每 {interval} 分钟")
        elif stage == "ad_times":
            if not text:
                return await update.message.reply_text(
                    "❗ 时间格式示例：09:00,12:30,21:00"
                )
            slots = _parse_ad_times(text)
            if not slots:
                return await update.message.reply_text(
                    "❗ 时间格式示例：09:00,12:30,21:00"
                )
            cfg["ad_push_mode"] = "fixed"
            cfg["ad_push_times"] = ",".join(slots)
            await update.message.reply_text(f"✅ 已设置广告定时：{','.join(slots)}")
        elif stage == "ad_mode":
            if not text:
                return await update.message.reply_text("❗ 模式仅支持：间隔 或 定时")
            if text not in {"间隔", "定时"}:
                return await update.message.reply_text("❗ 模式仅支持：间隔 或 定时")
            cfg["ad_push_mode"] = "interval" if text == "间隔" else "fixed"
            await update.message.reply_text(f"✅ 已切换广告推送模式为：{text}")
        elif stage == "online_baby_interval":
            if not text:
                return await update.message.reply_text("❗ 请输入数字分钟。")
            interval = _parse_positive_int(text)
            if interval is None:
                return await update.message.reply_text("❗ 请输入数字分钟。")
            if interval < ONLINE_BABY_MIN_INTERVAL or interval > ONLINE_BABY_MAX_INTERVAL:
                return await update.message.reply_text(
                    f"❗ 间隔范围：{ONLINE_BABY_MIN_INTERVAL}-{ONLINE_BABY_MAX_INTERVAL} 分钟"
                )
            cfg["online_baby_interval_min"] = interval
            await update.message.reply_text(
                f"✅ 已设置在线宝宝自动调用间隔：每 {interval} 分钟"
            )
        elif stage == "teacher_interval":
            if not text:
                return await update.message.reply_text("❗ 请输入数字分钟。")
            interval = _parse_positive_int(text)
            if interval is None:
                return await update.message.reply_text("❗ 请输入数字分钟。")
            if interval < TEACHER_MIN_INTERVAL or interval > TEACHER_MAX_INTERVAL:
                return await update.message.reply_text(
                    f"❗ 间隔范围：{TEACHER_MIN_INTERVAL}-{TEACHER_MAX_INTERVAL} 分钟"
                )
            cfg["teacher_interval_min"] = interval
            await update.message.reply_text(
                f"✅ 已设置老师自动调用间隔：每 {interval} 分钟"
            )
        elif stage == "teacher_parameter":
            if text in {"清空", "全部", "无"}:
                cfg["teacher_auto_parameter"] = ""
                await update.message.reply_text("✅ 老师定时调用将不带参数（等同于“老师”）。")
            elif not text:
                return await update.message.reply_text("❗ 请输入固定参数，或发送“清空”。")
            elif len(text) > TEACHER_AUTO_PARAMETER_MAX_LENGTH:
                return await update.message.reply_text(
                    f"❗ 固定参数最多 {TEACHER_AUTO_PARAMETER_MAX_LENGTH} 个字符。"
                )
            else:
                cfg["teacher_auto_parameter"] = text
                await update.message.reply_text(
                    f"✅ 已设置老师定时调用参数：{text}\n"
                    f"定时调用将等同于发送“老师 {text}”。"
                )
        elif stage == "ad_filter_kick_limit":
            limit = _parse_positive_int(text)
            if limit is None or not (
                AD_FILTER_KICK_LIMIT_MIN <= limit <= AD_FILTER_KICK_LIMIT_MAX
            ):
                return await update.message.reply_text(
                    f"❗ 请输入 {AD_FILTER_KICK_LIMIT_MIN}-{AD_FILTER_KICK_LIMIT_MAX} 的整数。"
                )
            cfg["ad_filter_kick_limit"] = limit
            await update.message.reply_text(
                f"✅ 已设置广告违规 {limit} 次后踢出群聊。\n"
                "请同时在广告拦截设置中开启“开启违规踢出”后才会生效。"
            )
        elif stage == "ai_reply_style":
            if text in {"默认", "恢复默认", "清空"}:
                cfg["ai_reply_style"] = ""
                await update.message.reply_text("✅ 已恢复默认自然口语风格。")
            elif not text:
                return await update.message.reply_text("❗ 请输入回复风格，或发送“默认”。")
            elif len(text) > AI_REPLY_STYLE_MAX_LENGTH:
                return await update.message.reply_text(
                    f"❗ 回复风格最多 {AI_REPLY_STYLE_MAX_LENGTH} 个字符。"
                )
            else:
                cfg["ai_reply_style"] = text
                await update.message.reply_text("✅ 已保存本机器人在此群的 AI 回复风格。")
        elif stage == "ai_reply_delay":
            normalized = text.replace("～", "-").replace("~", "-").replace("至", "-").replace("到", "-")
            match = re.fullmatch(r"\s*(\d+)\s*[-,， ]\s*(\d+)\s*", normalized)
            if not match:
                return await update.message.reply_text("❗ 格式示例：2-8（单位秒）。")
            delay_min, delay_max = map(int, match.groups())
            if not (
                AI_REPLY_DELAY_SEC_MIN <= delay_min <= AI_REPLY_DELAY_SEC_MAX
                and AI_REPLY_DELAY_SEC_MIN <= delay_max <= AI_REPLY_DELAY_SEC_MAX
            ):
                return await update.message.reply_text(
                    f"❗ 发送等待范围：{AI_REPLY_DELAY_SEC_MIN}-{AI_REPLY_DELAY_SEC_MAX} 秒。"
                )
            if delay_min > delay_max:
                return await update.message.reply_text("❗ 前面的最小秒数不能大于后面的最大秒数。")
            cfg["ai_reply_delay_min_sec"] = delay_min
            cfg["ai_reply_delay_max_sec"] = delay_max
            await update.message.reply_text(f"✅ 已设置 AI 发送等待：{delay_min}-{delay_max} 秒")
        elif stage in {"ai_reply_probability", "ai_reply_hourly_limit", "ai_reply_interval"}:
            if not text or not text.isdigit():
                return await update.message.reply_text("❗ 请输入有效的非负整数。")
            value = int(text)
            if stage == "ai_reply_probability":
                if not (AI_REPLY_PROBABILITY_MIN <= value <= AI_REPLY_PROBABILITY_MAX):
                    return await update.message.reply_text(
                        f"❗ 回复概率范围：{AI_REPLY_PROBABILITY_MIN}-{AI_REPLY_PROBABILITY_MAX}。"
                    )
                cfg["ai_reply_probability"] = value
                await update.message.reply_text(f"✅ 已设置 AI 回复概率：{value}%")
            elif stage == "ai_reply_hourly_limit":
                if not (AI_REPLY_MAX_PER_HOUR_MIN <= value <= AI_REPLY_MAX_PER_HOUR_MAX):
                    return await update.message.reply_text(
                        f"❗ 每小时回复上限范围：{AI_REPLY_MAX_PER_HOUR_MIN}-{AI_REPLY_MAX_PER_HOUR_MAX}。"
                    )
                cfg["ai_reply_max_per_hour"] = value
                await update.message.reply_text(f"✅ 已设置每小时最多 AI 回复：{value} 次")
            else:
                if not (
                    AI_REPLY_MIN_INTERVAL_SEC_MIN
                    <= value
                    <= AI_REPLY_MIN_INTERVAL_SEC_MAX
                ):
                    return await update.message.reply_text(
                        f"❗ 最短间隔范围：{AI_REPLY_MIN_INTERVAL_SEC_MIN}-{AI_REPLY_MIN_INTERVAL_SEC_MAX} 秒。"
                    )
                cfg["ai_reply_min_interval_sec"] = value
                await update.message.reply_text(f"✅ 已设置 AI 最短回复间隔：{value} 秒")
        elif stage == "talk_points":
            if not text:
                return await update.message.reply_text("❗ 请输入 3 个数字，例如：1 50 5")
            parts = text.replace("，", " ").split()
            if len(parts) != 3 or not all(p.isdigit() for p in parts):
                return await update.message.reply_text(
                    "❗ 请输入 3 个数字，例如：1 50 5"
                )
            amount, daily_limit, min_length = map(int, parts)
            if not (TALK_POINTS_AMOUNT_MIN <= amount <= TALK_POINTS_AMOUNT_MAX):
                return await update.message.reply_text(
                    f"❗ 每次积分范围：{TALK_POINTS_AMOUNT_MIN}-{TALK_POINTS_AMOUNT_MAX}"
                )
            if not (
                TALK_POINTS_DAILY_LIMIT_MIN
                <= daily_limit
                <= TALK_POINTS_DAILY_LIMIT_MAX
            ):
                return await update.message.reply_text(
                    f"❗ 每日上限范围：{TALK_POINTS_DAILY_LIMIT_MIN}-{TALK_POINTS_DAILY_LIMIT_MAX}"
                )
            if not (
                TALK_POINTS_MIN_LENGTH_MIN <= min_length <= TALK_POINTS_MIN_LENGTH_MAX
            ):
                return await update.message.reply_text(
                    f"❗ 最小字数范围：{TALK_POINTS_MIN_LENGTH_MIN}-{TALK_POINTS_MIN_LENGTH_MAX}"
                )
            cfg["talk_points_amount"] = amount
            cfg["talk_points_daily_limit"] = daily_limit
            cfg["talk_points_min_length"] = min_length
            await update.message.reply_text(
                f"✅ 已设置发言积分规则：每次 {amount} 分，每日上限 {daily_limit} 分，最小字数 {min_length}"
            )
        elif stage == "points_drop_probability":
            if not text or not text.isdigit():
                return await update.message.reply_text("❗ 请输入 0-100 的整数概率。")
            probability = int(text)
            if not (POINTS_DROP_PROBABILITY_MIN <= probability <= POINTS_DROP_PROBABILITY_MAX):
                return await update.message.reply_text(
                    f"❗ 掉落概率范围：{POINTS_DROP_PROBABILITY_MIN}-{POINTS_DROP_PROBABILITY_MAX}"
                )
            cfg["points_drop_probability"] = probability
            await update.message.reply_text(f"✅ 已设置积分掉落触发概率：{probability}%")
        elif stage == "points_drop_range":
            parts = text.replace("，", " ").replace("-", " ").split()
            if len(parts) != 2 or not all(part.isdigit() for part in parts):
                return await update.message.reply_text("❗ 请输入 2 个数字，例如：1 10")
            min_amount, max_amount = map(int, parts)
            if not (
                POINTS_DROP_AMOUNT_MIN <= min_amount <= POINTS_DROP_AMOUNT_MAX
                and POINTS_DROP_AMOUNT_MIN <= max_amount <= POINTS_DROP_AMOUNT_MAX
            ):
                return await update.message.reply_text(
                    f"❗ 积分范围：{POINTS_DROP_AMOUNT_MIN}-{POINTS_DROP_AMOUNT_MAX}"
                )
            if min_amount > max_amount:
                return await update.message.reply_text("❗ 最小积分不能大于最大积分。")
            cfg["points_drop_min"] = min_amount
            cfg["points_drop_max"] = max_amount
            await update.message.reply_text(
                f"✅ 已设置随机积分掉落区间：{min_amount}-{max_amount} 分"
            )
        elif stage == "points_drop_add":
            parts = text.replace("，", " ").split()
            if len(parts) != 2 or not all(part.isdigit() for part in parts):
                return await update.message.reply_text("❗ 请输入 2 个数字，例如：5 30")
            amount, probability = map(int, parts)
            if not (POINTS_DROP_AMOUNT_MIN <= amount <= POINTS_DROP_AMOUNT_MAX):
                return await update.message.reply_text(
                    f"❗ 固定掉落积分范围：{POINTS_DROP_AMOUNT_MIN}-{POINTS_DROP_AMOUNT_MAX}"
                )
            if not (1 <= probability <= POINTS_DROP_PROBABILITY_MAX):
                return await update.message.reply_text("❗ 固定掉落概率范围：1-100")
            values = cfg.get("points_drop_fixed_values", [])
            if not isinstance(values, list):
                values = []
            else:
                values = list(values)
            if len(values) >= POINTS_DROP_FIXED_ITEMS_MAX:
                return await update.message.reply_text(
                    f"❗ 固定掉落值最多 {POINTS_DROP_FIXED_ITEMS_MAX} 个。"
                )
            if sum(int(item.get("probability", 0) or 0) for item in values if isinstance(item, dict)) + probability > 100:
                return await update.message.reply_text(
                    "❗ 添加后固定掉落概率会超过 100%，请调整已有值后再添加。"
                )
            values.append({"amount": amount, "probability": probability})
            cfg["points_drop_fixed_values"] = values
            total = sum(int(item.get("probability", 0) or 0) for item in values if isinstance(item, dict))
            await update.message.reply_text(
                f"✅ 已添加固定掉落：{amount} 分，概率 {probability}%（当前合计 {total}%）"
            )
        elif stage == "points_alias":
            if text in {"无", "-", "清空"}:
                cfg["points_alias"] = ""
                await update.message.reply_text("✅ 已清空积分别名。")
            else:
                alias = text.strip()
                if not alias or len(alias) > 30 or any(char.isspace() for char in alias):
                    return await update.message.reply_text(
                        "❗ 别名不能为空、不能含空格，且不能超过 30 个字符。"
                    )
                cfg["points_alias"] = alias
                await update.message.reply_text(f"✅ 已设置积分别名：{alias}")
        elif stage == "checkin_points":
            if not text or not text.isdigit():
                return await update.message.reply_text("❗ 请输入签到获得的积分数字。")
            amount = int(text)
            if not (CHECKIN_POINTS_AMOUNT_MIN <= amount <= CHECKIN_POINTS_AMOUNT_MAX):
                return await update.message.reply_text(
                    f"❗ 签到积分范围：{CHECKIN_POINTS_AMOUNT_MIN}-{CHECKIN_POINTS_AMOUNT_MAX}"
                )
            cfg["checkin_points_amount"] = amount
            await update.message.reply_text(f"✅ 已设置签到积分：每次签到获得 {amount} 分")
        elif stage == "invite_points":
            if not text:
                return await update.message.reply_text("❗ 请输入 2 个数字，例如：5 50")
            parts = text.replace("，", " ").split()
            if len(parts) != 2 or not all(p.isdigit() for p in parts):
                return await update.message.reply_text("❗ 请输入 2 个数字，例如：5 50")
            amount, daily_limit = map(int, parts)
            if not (INVITE_POINTS_AMOUNT_MIN <= amount <= INVITE_POINTS_AMOUNT_MAX):
                return await update.message.reply_text(
                    f"❗ 每邀请积分范围：{INVITE_POINTS_AMOUNT_MIN}-{INVITE_POINTS_AMOUNT_MAX}"
                )
            if not (
                INVITE_POINTS_DAILY_LIMIT_MIN
                <= daily_limit
                <= INVITE_POINTS_DAILY_LIMIT_MAX
            ):
                return await update.message.reply_text(
                    f"❗ 每日上限范围：{INVITE_POINTS_DAILY_LIMIT_MIN}-{INVITE_POINTS_DAILY_LIMIT_MAX}"
                )
            if daily_limit < amount:
                return await update.message.reply_text(
                    "❗ 每日邀请积分上限不能小于每邀请积分，否则一次邀请也无法获得积分。"
                )
            cfg["invite_points_amount"] = amount
            cfg["invite_points_daily_limit"] = daily_limit
            await update.message.reply_text(
                f"✅ 已设置邀请积分规则：每邀请 1 人 {amount} 分，每日上限 {daily_limit} 分"
            )
        elif stage == "lottery_cost":
            if not text:
                return await update.message.reply_text("❗ 请输入数字。")
            if not text.isdigit():
                return await update.message.reply_text("❗ 请输入数字。")
            cost = int(text)
            if not (LOTTERY_COST_MIN <= cost <= LOTTERY_COST_MAX):
                return await update.message.reply_text(
                    f"❗ 抽奖积分范围：{LOTTERY_COST_MIN}-{LOTTERY_COST_MAX}"
                )
            cfg["points_lottery_cost"] = cost
            await update.message.reply_text(f"✅ 已设置单次抽奖积分：{cost}")
        elif stage == "lottery_display_text":
            if not text:
                return await update.message.reply_text("❗ 请输入抽奖显示文案。")
            if text in {"默认", "恢复默认"}:
                cfg["points_lottery_display_text"] = "奖池丰厚，祝您好运。"
                await update.message.reply_text("✅ 已恢复默认抽奖显示文案。")
            else:
                cfg["points_lottery_display_text"] = text
                await update.message.reply_text("✅ 抽奖显示文案已保存。")
        elif stage in {"lottery_prize_add", "lottery_prize_edit"}:
            parts = [p.strip() for p in text.replace("｜", "|").split("|")]
            if len(parts) != 3:
                return await update.message.reply_text(
                    "❗ 格式应为：奖品名称 | 中奖率 | 奖品数量"
                )
            name, rate_raw, stock_raw = parts
            if not name:
                return await update.message.reply_text("❗ 奖品名称不能为空。")
            if not rate_raw.isdigit() or not stock_raw.isdigit():
                return await update.message.reply_text(
                    "❗ 中奖率和奖品数量必须是数字。"
                )
            rate = int(rate_raw)
            stock = int(stock_raw)
            if stage == "lottery_prize_add":
                add_points_lottery_prize(chat_id_str, name, rate, stock)
                await update.message.reply_text(f"✅ 已添加奖品：{name}")
            else:
                prize_id = context.user_data.get("group_setting_prize_id")
                if not prize_id:
                    return await update.message.reply_text("❗ 未找到要修改的奖品。")
                ok = update_points_lottery_prize(
                    chat_id_str, prize_id, name, rate, stock
                )
                if not ok:
                    return await update.message.reply_text("❗ 修改失败，奖品不存在。")
                await update.message.reply_text(f"✅ 已修改奖品：{name}")

        context.user_data.pop("group_setting_stage", None)
        context.user_data.pop("group_setting_chat_id", None)
        context.user_data.pop("group_setting_prize_id", None)
        data[chat_id_str] = cfg
        save_json(GROUP_LIST_FILE, data)

        if stage in {"lottery_prize_add", "lottery_prize_edit"}:
            await update.message.reply_text(
                _build_lottery_prizes_text(chat_id_str),
                reply_markup=_build_lottery_prizes_keyboard(chat_id_str),
                parse_mode="HTML",
                disable_web_page_preview=True,
            )
            raise ApplicationHandlerStop

        # 保存广告推送项后回到广告推送设置，不要跳回整个群设置面板。
        if stage in {"ad_message", "ad_text", "ad_interval", "ad_times", "ad_mode"}:
            await update.message.reply_text(
                _build_ad_push_settings_text(chat_id_str, cfg),
                reply_markup=_build_ad_push_settings_keyboard(chat_id_str, cfg),
            )
            raise ApplicationHandlerStop

    list_page = int(context.user_data.get("group_setting_list_page", 1) or 1)
    user = update.effective_user
    panel_user_id = user.id if user else 0
    bot_is_admin = await _is_bot_group_admin(context, int(chat_id_str))
    keyboard = _build_group_panel_keyboard_for_user(
        chat_id_str, cfg, panel_user_id, list_page=list_page, bot_is_admin=bot_is_admin
    )
    if context.user_data.get("start_panel"):
        rows = list(keyboard.inline_keyboard)
        rows.append([InlineKeyboardButton("⬅️ 返回", callback_data="start:back")])
        keyboard = InlineKeyboardMarkup(rows)
    await update.message.reply_text(
        _build_group_panel_text(chat_id_str, cfg, bot_is_admin=bot_is_admin),
        reply_markup=keyboard,
        parse_mode="HTML",
        disable_web_page_preview=True,
    )
    raise ApplicationHandlerStop

def _global_ad_reply_markup(ad: dict):
    """Render ad buttons through the shared layout-aware button helper."""
    buttons = ad.get("buttons", []) if isinstance(ad, dict) else []
    return build_reply_markup(buttons, limit=MAX_AD_BUTTONS)


async def send_message_payload(
    bot,
    chat_id,
    record: Optional[dict] = None,
    payload: Optional[dict] = None,
    reply_markup=None,
):
    """Compatibility wrapper around the shared scheduled-ad sender."""
    if payload is None and isinstance(record, dict) and record.get("type"):
        payload, record = record, None
    return await _send_message_payload(
        bot,
        chat_id=chat_id,
        payload=payload or {},
        record=record,
        reply_markup=reply_markup,
    )


def _apply_points_import(destination_chat_id: str, entries: list) -> int:
    imported = 0
    for uid, points, name, username in entries:
        if int(points) <= 0:
            continue
        options = {"name": name} if name else {}
        if username:
            options["telegram_username"] = username
        change_points(destination_chat_id, uid, int(points), reason="积分导入", **options)
        imported += 1
    return imported


async def handle_points_import_document(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message or context.user_data.get("group_setting_stage") != "points_import_file":
        return
    user = update.effective_user
    chat_id_str = str(context.user_data.get("group_setting_chat_id") or "")
    chat_id = _parse_chat_id(chat_id_str)
    if not user or chat_id is None or not await _can_manage_group(context, user.id, chat_id):
        context.user_data.pop("group_setting_stage", None)
        return await update.message.reply_text("❌ 你没有当前目标群的管理权限，已取消导入。")
    document = update.message.document
    if not document or not str(document.file_name or "").lower().endswith(".csv"):
        return await update.message.reply_text("❗ 请上传 CSV 文件。")
    try:
        file = await context.bot.get_file(document.file_id)
        raw = bytes(await file.download_as_bytearray())
        reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig")))
        if not reader.fieldnames or not {"user_id", "points"}.issubset(set(reader.fieldnames)):
            raise ValueError("CSV 必须包含 user_id 和 points 列。")
        entries = []
        for row in reader:
            uid = str(row.get("user_id") or "").strip()
            points_text = str(row.get("points") or "").strip()
            if not re.fullmatch(r"\d+", uid) or not re.fullmatch(r"-?\d+", points_text):
                raise ValueError("存在无效的 user_id 或 points，未执行导入。")
            points = int(points_text)
            if points < 0:
                raise ValueError("积分不能为负数，未执行导入。")
            entries.append((uid, points, str(row.get("name") or "").strip(), str(row.get("username") or "").strip()))
        if not entries:
            raise ValueError("文件中没有可导入的用户记录。")
    except Exception as exc:
        return await update.message.reply_text(f"❗ 导入文件读取失败：{exc}")

    imported = _apply_points_import(chat_id_str, entries)
    context.user_data.pop("group_setting_stage", None)
    context.user_data.pop("group_setting_chat_id", None)
    await update.message.reply_text(f"✅ 积分导入完成：处理 {len(entries)} 条记录，新增积分 {imported} 人。已有积分已累加；积分流水记为“积分导入”。")


def register_group_setting_handlers(app):
    # Lock/unlock commands are handled before ordinary group command routers.
    app.add_handler(
        MessageHandler(
            filters.ChatType.GROUPS
            & filters.TEXT
            & ~filters.UpdateType.BUSINESS_MESSAGE,
            _handle_group_lock_command,
        ),
        group=-30,
    )
    if app.job_queue:
        app.job_queue.run_repeating(
            _run_group_lock_scheduler,
            interval=GROUP_LOCK_SCHEDULER_INTERVAL_SECONDS,
            first=10,
            name="group-lock-scheduler",
        )
    app.add_handler(CommandHandler("group_status", group_status))
    app.add_handler(CommandHandler("welcome", toggle_welcome))
    app.add_handler(CommandHandler("toggleverify", toggle_verification))
    app.add_handler(CommandHandler("silent", toggle_silent))
    app.add_handler(CommandHandler("_ad_filter", toggle_ad_filter))
    app.add_handler(CommandHandler("toggle_manor", toggle_manor))
    app.add_handler(CommandHandler("group", group_help))
    app.add_handler(
        CallbackQueryHandler(group_setting_callback, pattern=rf"^{CALLBACK_PREFIX}:")
    )
    app.add_handler(
        MessageHandler(
            filters.ChatType.PRIVATE & filters.Document.ALL,
            handle_points_import_document,
        ),
        group=-19,
    )
    app.add_handler(
        MessageHandler(
            filters.ChatType.PRIVATE & (~filters.COMMAND),
            handle_group_setting_text,
        ),
        # Run immediately after the global keyword-search guard, before the
        # generic private-forward handler can consume a configuration value.
        group=-19,
    )

# group_logger.py

import asyncio
import time

from telegram import Update
from telegram.error import BadRequest, Forbidden, TelegramError
from telegram.ext import ChatMemberHandler, ContextTypes
from utils import (
    INVITE_BOT_USERS_FILE,
    load_json,
    save_json,
    update_bot_admin_cache,
)

GROUPS_FILE = "data/groups.json"


def update_bot_group_presence(
    chat,
    *,
    in_group: bool,
    bot_muted: bool = False,
) -> bool:
    if not chat or chat.type not in ["group", "supergroup"]:
        return False

    groups = load_json(GROUPS_FILE) or {}
    if not isinstance(groups, dict):
        groups = {}

    chat_id_str = str(chat.id)
    cfg = groups.get(chat_id_str, {})
    if not isinstance(cfg, dict):
        cfg = {}

    changed = False
    if cfg.get("title", "") != (chat.title or ""):
        cfg["title"] = chat.title or ""
        changed = True
    if cfg.get("username", "") != (chat.username or ""):
        cfg["username"] = chat.username or ""
        changed = True
    if cfg.get("type", "") != chat.type:
        cfg["type"] = chat.type
        changed = True
    if bool(cfg.get("bot_in_group", False)) != bool(in_group):
        cfg["bot_in_group"] = bool(in_group)
        changed = True
    if bool(cfg.get("bot_muted", False)) != bool(bot_muted):
        cfg["bot_muted"] = bool(bot_muted)
        changed = True

    if changed:
        groups[chat_id_str] = cfg
        save_json(GROUPS_FILE, groups)

    return changed

async def log_group(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message:
        return

    chat = update.effective_chat
    if chat.type not in ["group", "supergroup"]:
        return

    # 安全加载
    groups = load_json(GROUPS_FILE) or {}
    chat_id_str = str(chat.id)

    title = chat.title or ""
    username = chat.username or ""

    changed = False
    if chat_id_str not in groups:
        # 新群记录
        groups[chat_id_str] = {
            "title": title,
            "username": username,
            "type": chat.type,
            "enabled": True,
            "bot_enabled": True,
            "bot_in_group": True,
            "bot_muted": False,
            "recommend": False,
            "exposure": 0,
            "recommend_last_ts": 0,
            "verify": False,
            "verify_math": False,
            # button / numeric / emoji_order. ``verify_math`` is retained for
            # old group records and migrates lazily when settings are opened.
            "verify_method": "button",
            "silent": False,
            "ad_filter": False,
            "ad_push_enabled": False,
            "ad_push_mode": "interval",
            "ad_push_interval_min": 120,
            "ad_push_text": "",
            "ad_push_times": "",
            "manor": False,
            "chengyu_game": False,
            "welcome": False,
            "voice_reply_enabled": False,
            "online_baby_auto_enabled": False,
            "online_baby_interval_min": 30,
            "ai_reply_enabled": True,
            "ai_reply_probability": 100,
            "ai_reply_max_per_hour": 1000,
            "ai_reply_min_interval_sec": 3,
            "points_lottery_enabled": False,
            "points_lottery_cost": 100,
            "points_lottery_display_text": "奖池丰厚，祝您好运。",
            "force_subscribe_new_only": False,
            "force_subscribe_set_ts": 0,
            "talk_points_enabled": False,
            "talk_points_amount": 1,
            "talk_points_daily_limit": 20,
            "talk_points_min_length": 5,
            "points_drop_enabled": False,
            "points_drop_probability": 10,
            "points_drop_mode": "random",
            "points_drop_min": 1,
            "points_drop_max": 10,
            "points_drop_fixed_values": [],
            "invite_points_enabled": False,
            "invite_username_enabled": False,
            "invite_points_amount": 100,
            "invite_points_daily_limit": 500,
        }
        changed = True
        print(f"✅ 已记录新群: {title} ({chat.id})")
    else:
        # 已有群，检查并更新信息
        group = groups[chat_id_str]

        if group.get("title", "") != title:
            group["title"] = title
            changed = True
        if group.get("username", "") != username:
            group["username"] = username
            changed = True
        # Do not infer current membership from an ordinary message. Telegram may
        # deliver a message queued before a leave/kick after the newer
        # ``my_chat_member`` update, and flipping this back to True would make a
        # departed group reappear in the configuration list. Membership is
        # maintained exclusively by track_bot_group_membership (or the manual
        # refresh action).
        if "bot_muted" not in group:
            group["bot_muted"] = False
            changed = True
        if "bot_enabled" not in group:
            group["bot_enabled"] = True
            changed = True
        if "voice_reply_enabled" not in group:
            group["voice_reply_enabled"] = False
            changed = True
        if "online_baby_auto_enabled" not in group:
            group["online_baby_auto_enabled"] = False
            changed = True
        if "online_baby_interval_min" not in group:
            group["online_baby_interval_min"] = 30
            changed = True
        if "ai_reply_enabled" not in group:
            group["ai_reply_enabled"] = False
            changed = True
        if "ai_reply_probability" not in group:
            group["ai_reply_probability"] = 100
            changed = True
        if "ai_reply_max_per_hour" not in group:
            group["ai_reply_max_per_hour"] = 1000
            changed = True
        if "ai_reply_min_interval_sec" not in group:
            group["ai_reply_min_interval_sec"] = 3
            changed = True
        if "force_subscribe_new_only" not in group:
            group["force_subscribe_new_only"] = False
            changed = True
        if "force_subscribe_set_ts" not in group:
            group["force_subscribe_set_ts"] = 0
            changed = True
        if "points_lottery_enabled" not in group:
            group["points_lottery_enabled"] = False
            changed = True
        if "points_lottery_cost" not in group:
            group["points_lottery_cost"] = 100
            changed = True
        if "points_lottery_display_text" not in group:
            group["points_lottery_display_text"] = "奖池丰厚，祝您好运。"
            changed = True
        if "talk_points_enabled" not in group:
            group["talk_points_enabled"] = False
            changed = True
        if "talk_points_amount" not in group:
            group["talk_points_amount"] = 1
            changed = True
        if "talk_points_daily_limit" not in group:
            group["talk_points_daily_limit"] = 20
            changed = True
        if "talk_points_min_length" not in group:
            group["talk_points_min_length"] = 5
            changed = True
        point_drop_defaults = {
            "points_drop_enabled": False,
            "points_drop_probability": 10,
            "points_drop_mode": "random",
            "points_drop_min": 1,
            "points_drop_max": 10,
            "points_drop_fixed_values": [],
        }
        for key, value in point_drop_defaults.items():
            if key not in group:
                # Lists must not be shared between per-group configurations.
                group[key] = list(value) if isinstance(value, list) else value
                changed = True
        if "invite_points_enabled" not in group:
            group["invite_points_enabled"] = False
            changed = True
        if "invite_points_amount" not in group:
            group["invite_points_amount"] = 100
            changed = True
        if "invite_points_daily_limit" not in group:
            group["invite_points_daily_limit"] = 500
            changed = True

        if changed:
            print(f"🔄 群信息更新: {title} ({chat.id})")

    # 保存到 JSON
    if changed:
        try:
            save_json(GROUPS_FILE, groups)
        except OSError as e:
            print(f"❌ 保存群配置失败: {e}")


def _is_bot_in_group_status(status: str) -> bool:
    return str(status).lower() in {
        "member",
        "administrator",
        "creator",
        "owner",
        "restricted",
    }


def _set_group_membership_state(cfg: dict, *, in_group: bool, bot_muted: bool) -> bool:
    """Update a stored membership state and report whether it changed."""
    changed = False
    if cfg.get("bot_in_group") is not bool(in_group):
        cfg["bot_in_group"] = bool(in_group)
        changed = True
    if cfg.get("bot_muted") is not bool(bot_muted):
        cfg["bot_muted"] = bool(bot_muted)
        changed = True
    return changed


def _bad_request_means_bot_is_absent(error: BadRequest) -> bool:
    """Return whether Telegram's BadRequest confirms the bot cannot access a chat."""
    detail = str(error).lower()
    absent_markers = (
        "chat not found",
        "member not found",
        "participant_id_invalid",
        "user not found",
        "bot was kicked",
        "bot is not a member",
    )
    return any(marker in detail for marker in absent_markers)


async def refresh_tracked_group_memberships(
    context: ContextTypes.DEFAULT_TYPE,
    *,
    request_interval: float = 0.05,
) -> dict[str, int]:
    """Reconcile stored group membership against Telegram for the current bot.

    This is an on-demand repair for historical records created while a
    ``my_chat_member`` update was missed.  We deliberately retain the group
    configuration; departed groups are marked with ``bot_in_group=false`` so
    they disappear from the picker but can retain their settings if the bot is
    invited back later.
    """
    groups = load_json(GROUPS_FILE)
    if not isinstance(groups, dict):
        groups = {}

    summary = {"checked": 0, "active": 0, "departed": 0, "changed": 0, "failed": 0}
    bot_id = getattr(context.bot, "id", None)
    if not bot_id:
        summary["failed"] = len(groups)
        return summary

    for chat_id_str, cfg in groups.items():
        if not isinstance(cfg, dict):
            continue
        try:
            chat_id = int(chat_id_str)
        except (TypeError, ValueError):
            continue
        if chat_id >= 0:
            continue

        summary["checked"] += 1
        in_group = False
        bot_muted = False
        confirmed = False
        try:
            member = await context.bot.get_chat_member(chat_id, bot_id)
            status = str(getattr(member, "status", "")).lower()
            in_group = _is_bot_in_group_status(status)
            if status == "restricted":
                bot_muted = not bool(getattr(member, "can_send_messages", False))
                # Keep the existing membership-event behaviour: a bot that
                # cannot speak is excluded from actionable group operations.
                if bot_muted:
                    in_group = False
            confirmed = True
        except Forbidden:
            # Telegram only returns Forbidden once the bot can no longer
            # access this chat, which confirms a leave/kick state.
            confirmed = True
        except BadRequest as error:
            if _bad_request_means_bot_is_absent(error):
                confirmed = True
            else:
                summary["failed"] += 1
        except TelegramError:
            summary["failed"] += 1

        if not confirmed:
            if request_interval:
                await asyncio.sleep(request_interval)
            continue

        if in_group:
            summary["active"] += 1
        else:
            summary["departed"] += 1
        if _set_group_membership_state(
            cfg, in_group=in_group, bot_muted=bot_muted
        ):
            summary["changed"] += 1

        if request_interval:
            await asyncio.sleep(request_interval)

    if summary["changed"]:
        save_json(GROUPS_FILE, groups)
    return summary


def _load_invite_bot_users() -> dict:
    data = load_json(INVITE_BOT_USERS_FILE)
    if not isinstance(data, dict):
        data = {}
    data.setdefault("rewarded_groups", {})
    data.setdefault("users", {})
    return data


def _save_invite_bot_users(data: dict):
    save_json(INVITE_BOT_USERS_FILE, data)


def _reward_inviter(chat_id: int, inviter):
    if not inviter or getattr(inviter, "is_bot", False):
        return
    data = _load_invite_bot_users()
    rewarded = data.get("rewarded_groups", {})
    users = data.get("users", {})
    chat_id_str = str(chat_id)

    # 已奖励过该群，不再重复奖励（防止拉进-踢出-再拉）
    if chat_id_str in rewarded:
        return

    user_id_str = str(inviter.id)
    user = users.get(user_id_str, {})
    user["username"] = inviter.full_name or user.get("username", "未知用户")
    try:
        user["exposure"] = int(user.get("exposure", 0)) + 50
    except Exception:
        user["exposure"] = 50
    groups = user.get("groups", [])
    if not isinstance(groups, list):
        groups = []
    if chat_id_str not in groups:
        groups.append(chat_id_str)
    user["groups"] = groups
    users[user_id_str] = user

    rewarded[chat_id_str] = {
        "user_id": inviter.id,
        "username": inviter.full_name or "未知用户",
        "ts": int(time.time()),
    }
    data["users"] = users
    data["rewarded_groups"] = rewarded
    _save_invite_bot_users(data)


async def track_bot_group_membership(
    update: Update, context: ContextTypes.DEFAULT_TYPE
):
    """监听机器人在群内状态变化，维护 groups.json 的 bot_in_group 字段。"""
    if not update.my_chat_member:
        return

    chat = update.my_chat_member.chat
    if not chat or chat.type not in ["group", "supergroup"]:
        return

    old_status = update.my_chat_member.old_chat_member.status
    new_status = update.my_chat_member.new_chat_member.status

    # my_chat_member 是机器人自身身份变化的可靠事件来源。这里直接刷新
    # 广告检测使用的管理员缓存，之后无需在每条消息里调用 Telegram API 查询。
    update_bot_admin_cache(
        context.bot.id,
        chat.id,
        str(new_status).lower() in {"administrator", "creator", "owner"},
    )

    # 状态没变化时，若已是离群状态仍同步 bot_in_group=false
    status_unchanged = old_status == new_status
    if status_unchanged and new_status not in {"left", "kicked"}:
        return

    in_group = _is_bot_in_group_status(new_status)
    was_in_group = _is_bot_in_group_status(old_status)
    # 如果被禁言（restricted 且不能发言），单独记录 bot_muted，避免业务层持续尝试发消息
    bot_muted = False
    if new_status == "restricted":
        can_send = bool(
            getattr(update.my_chat_member.new_chat_member, "can_send_messages", False)
        )
        if not can_send:
            in_group = False
            bot_muted = True
    groups = load_json(GROUPS_FILE) or {}
    if not isinstance(groups, dict):
        groups = {}
    chat_id_str = str(chat.id)
    prev_cfg = groups.get(chat_id_str, {})
    prev_type = prev_cfg.get("type", "") if isinstance(prev_cfg, dict) else ""

    inviter = None
    
    if in_group and not was_in_group and chat.type == "supergroup":
        inviter = getattr(update.my_chat_member, "from_user", None)
        _reward_inviter(chat.id, inviter)
    elif in_group and chat.type == "supergroup" and prev_type != "supergroup":
        # 普通群升级成超级群时也奖励（仅一次，内部有去重）
        inviter = getattr(update.my_chat_member, "from_user", None)
        _reward_inviter(chat.id, inviter)

    changed = update_bot_group_presence(chat, in_group=in_group, bot_muted=bot_muted)
    if changed:
        print(f"🤖 机器人群状态变更: {chat.title}({chat.id}) -> bot_in_group={in_group}")
    
        # # 功能测试 非机器人所有者拉群推出   
    # if not inviter: 
    #     return; 


    # inviter_id = inviter.id

    # # 当前机器人的主人
    # owner_id = int(
    #     context.application.bot_data.get("owner_id", 0)
    # )
    
    # # bot_username = getattr(context.bot, "username", "")
    # if inviter_id == owner_id:
    #     return

    # # ==================================================
    # # 非主人邀请 → 自动退出
    # # ==================================================
    # try:
    #     await context.bot.send_message(
    #     chat_id=chat.id,
    #     text="👋🏻 您好，很抱歉，但这个机器人只能由群组管理员添加到群组中。",
    # )

    #     await context.bot.leave_chat(chat.id)
    # except Exception as e:
    #     print(
    #         "❌ 自动退出群失败 | chat_id=%s | error=%s",
    #         chat.id,
    #         e,
    #     )


def register_group_logger_handlers(app):
    app.add_handler(
        ChatMemberHandler(
            track_bot_group_membership, chat_member_types=ChatMemberHandler.MY_CHAT_MEMBER
        )
    )

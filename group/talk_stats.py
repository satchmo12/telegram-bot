# talk_stats.py
import os
import re
import time
from html import escape
from collections import deque
from typing import Optional
from typing import Optional

from telegram import ChatPermissions, Update
from telegram.ext import MessageHandler, CommandHandler, ContextTypes, filters, CallbackQueryHandler
from datetime import datetime, timedelta
import calendar
from command_router import register_command
from tool.pagination_helper import generic_pagination_callback, send_paginated_list
from utils import bot_now, get_bot_path, get_group_whitelist, is_admin, is_bot_admin, load_json, save_json, safe_reply
from group.points_rules import award_points_drop, award_talk_points

# Version 1 stored every group in one growing JSON file. Version 2 keeps one
# JSON file per group so recording a message only reads/writes that group.
LEGACY_DATA_FILE = "data/talk_count.json"
DATA_DIR = "data/talk_count"
MIGRATION_FILE = f"{DATA_DIR}/_migration.json"
STORAGE_VERSION = 2
FREQ_SHORT_WINDOW_SECONDS = 10
FREQ_LONG_WINDOW_SECONDS = 60
DEFAULT_MAX_MSG_PER_MINUTE = 10  # 默认每分钟最多 10 条
AUTO_MUTE_SECONDS = 60    # 超阈值后自动禁言 60 秒
TALK_SAVE_INTERVAL_SECONDS = 60
TALK_SAVE_DIRTY_LIMIT = 200
SEEN_CLEANUP_INTERVAL_SECONDS = 10
FREQ_CACHE_CLEANUP_INTERVAL_SECONDS = 600

# 全局缓存，用于回调分页使用
CHAT_TALK_COUNTS = {}  # 结构: { chat_id: { mode: [(name, user_id, count), ...] } }
USER_FREQ_CACHE = {}  # key: f"{chat_id}:{user_id}" -> deque[timestamp]
SPAM_WARN_CACHE = {}  # key: f"{chat_id}:{user_id}" -> last_warn_ts
SPAM_MUTE_UNTIL = {}  # key: f"{chat_id}:{user_id}" -> ts
SEEN_MESSAGES = {}  # key: f"{chat_id}:{message_id}" -> ts
TALK_SAVE_DIRTY_COUNT = {}  # chat_id -> number of unsaved updates
TALK_LAST_SAVE_TS = {}  # chat_id -> last persisted timestamp
MIGRATION_CHECKED_PATHS = set()
SEEN_LAST_CLEANUP_TS = 0.0
FREQ_CACHE_LAST_CLEANUP_TS = 0.0


def _is_chat_silent(context: ContextTypes.DEFAULT_TYPE, chat_id: str) -> bool:
    cfg = get_group_whitelist(context).get(str(chat_id), {})
    return bool(cfg.get("silent", False))


def _leaderboard_user_link(
    name: str,
    username: Optional[str],
    *,
    silent: bool,
) -> str:
    """Format a name as a non-mention profile link when possible."""

    safe_name = escape(name or "未知用户")

    if silent or not username:
        return safe_name

    safe_username = escape(username.lstrip("@"), quote=True)

    return f'<a href="https://t.me/{safe_username}">{safe_name}</a>'


def _get_user_freq_queue(chat_id: str, user_id: str) -> deque:
    key = f"{chat_id}:{user_id}"
    q = USER_FREQ_CACHE.get(key)
    if q is None:
        q = deque()
        USER_FREQ_CACHE[key] = q
    return q


def _cleanup_queue(q: deque, now_ts: float):
    cutoff = now_ts - FREQ_LONG_WINDOW_SECONDS
    while q and q[0] < cutoff:
        q.popleft()


def _count_in_window(q: deque, now_ts: float, window_seconds: int) -> int:
    cutoff = now_ts - window_seconds
    return sum(1 for t in q if t >= cutoff)


def _mark_message_seen(chat_id: str, message_id: int, now_ts: float) -> bool:
    global SEEN_LAST_CLEANUP_TS
    key = f"{chat_id}:{message_id}"
    if key in SEEN_MESSAGES:
        return False
    SEEN_MESSAGES[key] = now_ts

    if now_ts - SEEN_LAST_CLEANUP_TS < SEEN_CLEANUP_INTERVAL_SECONDS:
        return True

    # 控制内存：定时清理 120 秒前的消息，避免每条消息都全表扫描
    expire = now_ts - 120
    stale_keys = [k for k, ts in SEEN_MESSAGES.items() if ts < expire]
    for k in stale_keys:
        SEEN_MESSAGES.pop(k, None)
    SEEN_LAST_CLEANUP_TS = now_ts
    return True


def _cleanup_freq_cache(now_ts: float):
    global FREQ_CACHE_LAST_CLEANUP_TS
    if now_ts - FREQ_CACHE_LAST_CLEANUP_TS < FREQ_CACHE_CLEANUP_INTERVAL_SECONDS:
        return
    stale_keys = []
    for key, q in USER_FREQ_CACHE.items():
        _cleanup_queue(q, now_ts)
        if not q:
            stale_keys.append(key)
    for key in stale_keys:
        USER_FREQ_CACHE.pop(key, None)
        SPAM_WARN_CACHE.pop(key, None)
        SPAM_MUTE_UNTIL.pop(key, None)
    FREQ_CACHE_LAST_CLEANUP_TS = now_ts

def _talk_file(chat_id: str) -> str:
    """Return the isolated JSON path for one Telegram group."""
    try:
        safe_chat_id = str(int(chat_id))
    except (TypeError, ValueError):
        raise ValueError(f"无效群 ID：{chat_id!r}")
    return f"{DATA_DIR}/{safe_chat_id}.json"


def _migration_path(context: ContextTypes.DEFAULT_TYPE) -> str:
    return get_bot_path(context, MIGRATION_FILE)


def _migrate_legacy_talk_data(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Move legacy all-group talk data into per-group files once.

    The old file is deleted *only after* all group files have been written and
    the migration marker is persisted. This prevents the 9MB+ aggregate file
    from being read and rewritten for every group message after upgrade.
    """
    marker_path = _migration_path(context)
    if marker_path in MIGRATION_CHECKED_PATHS:
        return

    marker = load_json(marker_path)
    if isinstance(marker, dict) and marker.get("storage_version") == STORAGE_VERSION:
        MIGRATION_CHECKED_PATHS.add(marker_path)
        return

    legacy_path = get_bot_path(context, LEGACY_DATA_FILE)
    if not os.path.exists(legacy_path):
        save_json(marker_path, {"storage_version": STORAGE_VERSION, "migrated_groups": 0})
        MIGRATION_CHECKED_PATHS.add(marker_path)
        return

    legacy_data = load_json(legacy_path)
    if not isinstance(legacy_data, dict):
        print(f"⚠️ 发言统计旧文件格式无效，未迁移：{legacy_path}")
        return

    migrated_groups = 0
    for chat_id, group_data in legacy_data.items():
        if not isinstance(group_data, dict):
            continue
        try:
            group_path = get_bot_path(context, _talk_file(str(chat_id)))
        except ValueError:
            continue
        # Migration runs before the new writer begins using this file. If a
        # previous interrupted migration already produced it, preserve that
        # file rather than overwrite it with stale data.
        existing = load_json(group_path)
        if not isinstance(existing, dict) or not existing:
            save_json(group_path, group_data)
        migrated_groups += 1

    # The user explicitly wants the oversized aggregate replaced by split
    # files. Remove it only after all individual files were successfully saved.
    try:
        os.remove(legacy_path)
    except OSError as exc:
        print(f"⚠️ 发言统计已分群保存，但无法删除旧文件 {legacy_path}: {exc}")

    save_json(marker_path, {
        "storage_version": STORAGE_VERSION,
        "migrated_groups": migrated_groups,
        "migrated_at": int(time.time()),
    })
    MIGRATION_CHECKED_PATHS.add(marker_path)
    print(f"✅ 发言统计已迁移为分群文件：{migrated_groups} 个群")


# 加载单个群的数据
def load_talk_data(context: ContextTypes.DEFAULT_TYPE, chat_id: str) -> dict:
    _migrate_legacy_talk_data(context)
    data = load_json(get_bot_path(context, _talk_file(chat_id)))
    return data if isinstance(data, dict) else {}


# 保存单个群的数据
def save_talk_data(context: ContextTypes.DEFAULT_TYPE, chat_id: str, data: dict) -> None:
    save_json(get_bot_path(context, _talk_file(chat_id)), data)


def maybe_save_talk_data(
    context: ContextTypes.DEFAULT_TYPE, chat_id: str, data: dict, now_ts: float
) -> None:
    dirty_count = int(TALK_SAVE_DIRTY_COUNT.get(chat_id, 0)) + 1
    last_save_ts = float(TALK_LAST_SAVE_TS.get(chat_id, 0.0))
    TALK_SAVE_DIRTY_COUNT[chat_id] = dirty_count
    if (
        dirty_count < TALK_SAVE_DIRTY_LIMIT
        and now_ts - last_save_ts < TALK_SAVE_INTERVAL_SECONDS
    ):
        return
    save_talk_data(context, chat_id, data)
    TALK_SAVE_DIRTY_COUNT[chat_id] = 0
    TALK_LAST_SAVE_TS[chat_id] = now_ts


# 消息计数
async def count_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message or update.effective_chat.type == "private":
        return
    if not update.effective_user or update.effective_user.is_bot:
        return

    now = bot_now(context)
    now_ts = time.time()
    _cleanup_freq_cache(now_ts)
    chat_id = str(update.effective_chat.id)
    user = update.effective_user
    user_id = str(user.id)
    if update.message.message_id and not _mark_message_seen(
        chat_id, update.message.message_id, now_ts
    ):
        return
    date_key = now.strftime("%Y-%m-%d")
    month_key = now.strftime("%Y-%m")
    group_config = get_group_whitelist(context).get(chat_id, {})

    data = load_talk_data(context, chat_id)
    # print(f"📊 记录发言：{chat_id} - {user.full_name}")
    if user_id not in data:
        data[user_id] = {
            "name": user.full_name,
            "username": user.username,
            "daily": {},
            "monthly": {},
        }

    user_data = data[user_id]
    user_data["name"] = user.full_name  # 更新最新名字
    user_data["username"] = user.username  # 更新最新用户名

    # 增加每日计数
    user_data["daily"][date_key] = user_data["daily"].get(date_key, 0) + 1
    
    # 保留最近 31 天记录
    if len(user_data["daily"]) > 31:
        # 按日期升序排序，取最后 31 个
        sorted_keys = sorted(user_data["daily"].keys())
        keep_keys = sorted_keys[-31:]
        user_data["daily"] = {k: user_data["daily"][k] for k in keep_keys}
    
    
    # 增加每月计数
    user_data["monthly"][month_key] = user_data["monthly"].get(month_key, 0) + 1
    

    maybe_save_talk_data(context, chat_id, data, now_ts)

    if update.message.text:
        try:
            award_talk_points(
                chat_id,
                user_id,
                update.message.text,
                group_config,
                name=user.full_name,
                username=user.username,
            )
        except Exception as e:
            print(f"⚠️ 发言积分发放失败: chat={chat_id} user={user_id}, {e}")
        try:
            dropped_points = award_points_drop(
                chat_id,
                user_id,
                update.message.text,
                group_config,
                name=user.full_name,
                username=user.username,
            )
            # Only reply for an actual drop. Replying to the triggering message
            # clearly tells the recipient where the newly awarded points came from.
            if dropped_points > 0:
                await safe_reply(
                    update,
                    context,
                    f"🎁 积分掉落！你获得了 {dropped_points} 积分。",
                    bot_reply=True,
                )
        except Exception as e:
            print(f"⚠️ 积分掉落发放失败: chat={chat_id} user={user_id}, {e}")

    # ===== 实时频率统计（用于防刷屏）=====
    q = _get_user_freq_queue(chat_id, user_id)
    q.append(now_ts)
    _cleanup_queue(q, now_ts)

    per_minute_count = _count_in_window(q, now_ts, FREQ_LONG_WINDOW_SECONDS)
    group_config = group_config if isinstance(group_config, dict) else {}
    spam_limit_enabled = bool(group_config.get("spam_limit", False))
    if not spam_limit_enabled:
        return
    try:
        max_msg_per_minute = int(
            group_config.get("spam_limit_max_per_minute", DEFAULT_MAX_MSG_PER_MINUTE)
        )
    except Exception:
        max_msg_per_minute = DEFAULT_MAX_MSG_PER_MINUTE
    if max_msg_per_minute < 1:
        max_msg_per_minute = DEFAULT_MAX_MSG_PER_MINUTE

    spam_key = f"{chat_id}:{user_id}"
    muted_until = SPAM_MUTE_UNTIL.get(spam_key, 0.0)
    if now_ts <= muted_until:
        return

    # 超过每分钟阈值（第 11 条触发）
    if per_minute_count > max_msg_per_minute:
        if await is_admin(update, context):
            return
        if update.effective_chat.type != "supergroup":
            return
        if not await is_bot_admin(update, context):
            return
        try:
            until_date = update.message.date + timedelta(seconds=AUTO_MUTE_SECONDS)
            await context.bot.restrict_chat_member(
                update.effective_chat.id,
                int(user_id),
                ChatPermissions(can_send_messages=False),
                until_date=until_date,
            )
            SPAM_MUTE_UNTIL[spam_key] = now_ts + AUTO_MUTE_SECONDS
            await safe_reply(
                update,
                context,
                (
                    f"🚫 {user.full_name} 1分钟内发言超过 {max_msg_per_minute} 条，"
                    f"已禁言 {AUTO_MUTE_SECONDS} 秒。"
                ),
            )
        except Exception:
            return
    
# @register_command("发言排行", "发言统计")
# async def talk_top(update: Update, context: ContextTypes.DEFAULT_TYPE):
#     args = context.args
#     now = bot_now(context)
#     today = now.strftime("%Y-%m-%d")
#     this_month = now.strftime("%Y-%m")
#     yesterday = (now - timedelta(days=1)).strftime("%Y-%m-%d")

#     # 默认统计今天
#     mode = "today"

#     if args:
#         if args[0] in ["月", "month"]:
#             mode = "month"
#         elif args[0] in ["昨日", "yesterday"]:
#             mode = "yesterday"
#         elif args[0] in ["周", "week"]:
#             mode = "week"

#     chat_id = str(update.effective_chat.id)
#     data = load_talk_data()

#     if chat_id not in data:
#         output = "暂无发言记录。"
#         if update.message:
#             await update.message.reply_text(output)
#         else:
#             await context.bot.send_message(
#                 chat_id=update.effective_chat.id, text=output
#             )
#         return

#     counts = []
#     for user_id, user_data in data.items():
#         name = user_data["name"]
#         count = 0

#         if mode == "today":
#             count = user_data["daily"].get(today, 0)
#         elif mode == "yesterday":
#             count = user_data["daily"].get(yesterday, 0)
#         elif mode == "month":
#             count = user_data["monthly"].get(this_month, 0)
#         elif mode == "week":
#             # 获取本周周一的日期
#             start_of_week = now - timedelta(days=now.weekday())
#             for i in range((now - start_of_week).days + 1):
#                 day_str = (start_of_week + timedelta(days=i)).strftime("%Y-%m-%d")
#                 count += user_data["daily"].get(day_str, 0)

#         if count > 0:
#             counts.append((name, user_id, count))

#     if not counts:
#         output = "暂无发言记录。"
#         if update.message:
#             await update.message.reply_text(output)
#         else:
#             await context.bot.send_message(
#                 chat_id=update.effective_chat.id, text=output
#             )
#         return

#     counts.sort(key=lambda x: x[2], reverse=True)

#     if mode == "today":
#         title = "📅 今日发言排行榜："
#     elif mode == "yesterday":
#         title = "📅 昨日发言排行榜："
#     elif mode == "week":
#         title = "📅 本周发言排行榜："
#     else:
#         title = "📅 本月发言排行榜："

#     msg = [title]
#     for i, (name, user_id, count) in enumerate(counts[:10], 1):
#         mention = mention_html(user_id, name or "未知用户")
#         msg.append(f"{i}. {mention}：{count} 条")

#     output = "\n".join(msg)
#     if update.message:
#         await safe_reply(update, context, output, True)
#     else:
#         await context.bot.send_message(chat_id=update.effective_chat.id, text=output)


# ====== 发言排行榜命令 ======
@register_command("发言排行", "发言统计")
async def talk_top(update: Update, context: ContextTypes.DEFAULT_TYPE):
    args = context.args
    now = bot_now(context)
    today = now.strftime("%Y-%m-%d")
    this_month = now.strftime("%Y-%m")
    yesterday = (now - timedelta(days=1)).strftime("%Y-%m-%d")

    mode = "today"
    if args:
        if args[0] in ["月", "month"]:
            mode = "month"
        elif args[0] in ["昨日", "yesterday"]:
            mode = "yesterday"
        elif args[0] in ["周", "week"]:
            mode = "week"

    chat_id = str(update.effective_chat.id)
    is_silent = _is_chat_silent(context, chat_id)
    data = load_talk_data(context, chat_id)

    if not data:
        output = "暂无发言记录。"
        if update.message:
            await update.message.reply_text(output)
        else:
            await context.bot.send_message(chat_id=update.effective_chat.id, text=output)
        return

    week_days = None
    if mode == "week":
        start_of_week = now - timedelta(days=now.weekday())
        week_days = [
            (start_of_week + timedelta(days=i)).strftime("%Y-%m-%d")
            for i in range(now.weekday() + 1)
        ]

    counts = []
    for user_id, user_data in data.items():
        name = user_data.get("name") or "未知用户"
        username = user_data.get("username")

        if mode == "today":
            count = user_data.get("daily", {}).get(today, 0)
        elif mode == "yesterday":
            count = user_data.get("daily", {}).get(yesterday, 0)
        elif mode == "month":
            count = user_data.get("monthly", {}).get(this_month, 0)
        else:  # mode == "week"
            daily = user_data.get("daily", {})
            count = sum(daily.get(day, 0) for day in week_days)

        if count > 0:
            # Keep this tuple order identical in the callback below.
            counts.append((name, username, user_id, count))

    if not counts:
        output = "暂无发言记录。"
        if update.message:
            await update.message.reply_text(output)
        else:
            await context.bot.send_message(chat_id=update.effective_chat.id, text=output)
        return

    counts.sort(key=lambda item: item[3], reverse=True)
    active_users = len(counts)  # 当前时间段活跃人数
    total_messages = sum(item[3] for item in counts)  # 当前时间段总发言数
    
    CHAT_TALK_COUNTS.setdefault(chat_id, {})[mode] = counts

    title_map = {
        "today": "📅 今日发言排行榜",
        "yesterday": "📅 昨日发言排行榜",
        "week": "📅 本周发言排行榜",
        "month": "📅 本月发言排行榜",
    }
    title = title_map.get(mode, "📅 发言排行榜")
    title += (
    f"\n🔥 活跃人数：{active_users}"
    f"\n💬 总发言数：{total_messages}"
)  
    items = []
    for i, (name, username, _user_id, count) in enumerate(counts, 1):
        user_link = _leaderboard_user_link(name, username, silent=is_silent)
        items.append(f"{i}. {user_link} - {count} 条")

    await send_paginated_list(
        update,
        context,
        items,
        page=1,
        prefix=f"talktop_{mode}",
        title=title,
    )


# ====== 分页回调处理 ======
async def talk_top_pagination_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    match = re.match(r"^talktop_(\w+)_(\d+)$", query.data)
    if not match:
        return

    mode, page = match.groups()
    page = int(page)
    chat_id = str(update.effective_chat.id)
    is_silent = _is_chat_silent(context, chat_id)
    counts = CHAT_TALK_COUNTS.get(chat_id, {}).get(mode, [])
    active_users = len(counts)  # 当前时间段活跃人数
    total_messages = sum(item[3] for item in counts)  # 当前时间段总发言数
    
    if not counts:
        await query.message.edit_text("暂无发言记录。")
        return

    items = []
    for i, (name, username, _user_id, count) in enumerate(counts, 1):
        user_link = _leaderboard_user_link(name, username, silent=is_silent)
        items.append(f"{i}. {user_link} - {count} 条")

    title_map = {
        "today": "📅 今日发言排行榜",
        "yesterday": "📅 昨日发言排行榜",
        "week": "📅 本周发言排行榜",
        "month": "📅 本月发言排行榜",
    }
    title = title_map.get(mode, "📅 发言排行榜")
    title += (
        f"\n🔥 活跃人数：{active_users}"
        f"\n💬 总发言数：{total_messages}"
    )  
    await send_paginated_list(
        update, context, items, page=page, prefix=f"talktop_{mode}", title=title
    )


@register_command("发言频率", "频率")
async def talk_frequency(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.effective_chat or update.effective_chat.type == "private":
        return

    target_user = (
        update.message.reply_to_message.from_user
        if update.message and update.message.reply_to_message
        else update.effective_user
    )
    if not target_user:
        return

    now_ts = time.time()
    chat_id = str(update.effective_chat.id)
    user_id = str(target_user.id)
    q = _get_user_freq_queue(chat_id, user_id)
    _cleanup_queue(q, now_ts)

    count_10s = _count_in_window(q, now_ts, FREQ_SHORT_WINDOW_SECONDS)
    count_60s = _count_in_window(q, now_ts, FREQ_LONG_WINDOW_SECONDS)
    per_min = count_60s

    await safe_reply(
        update,
        context,
        (
            f"📈 发言频率 - {target_user.full_name}\n"
            f"最近 {FREQ_SHORT_WINDOW_SECONDS} 秒：{count_10s} 条\n"
            f"最近 {FREQ_LONG_WINDOW_SECONDS} 秒：{count_60s} 条\n"
            f"当前频率：约 {per_min} 条/分钟"
        ),
    )


# 注册
def register_talk_handlers(app):
    # 发言积分/积分掉落不能依赖统一的 message_router（group=999）。
    # ``my_bot.on_text`` 等通用文本处理器也在默认 group=0；PTB 在同一个
    # handler group 中只执行第一个匹配项，导致 count_message 被跳过，发言
    # 统计及积分掉落都不会执行。为它使用独立且靠前的 group，确保普通群消息
    # 一定会经过积分规则；统一路由中的第二次调用会被消息去重安全跳过。
    app.add_handler(
        MessageHandler(
            filters.ChatType.GROUPS & filters.TEXT & (~filters.COMMAND),
            count_message,
        ),
        group=-17,
    )
    app.add_handler(CommandHandler("talktop", talk_top))
    app.add_handler(CommandHandler("talkfreq", talk_frequency))
     # 财富排行榜分页回调
    app.add_handler(
        CallbackQueryHandler(
            talk_top_pagination_callback,
            pattern=r"^talktop_"          # 只匹配 talk_top 相关分页按钮
        )
    )
    

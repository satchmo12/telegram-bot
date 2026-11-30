"""Relay-channel delivery for managed Telegram bots.

Anyone can send a private non-command message to an enabled bot. The bot copies
it to the configured relay channel and returns a deep link. Opening that link
causes the bot to copy the stored channel message into the visitor's private
chat, so the original content is never embedded in the URL.
"""
from __future__ import annotations

import json
import logging
import secrets
from typing import Optional

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.error import TelegramError
from telegram.ext import ApplicationHandlerStop, CommandHandler, ContextTypes, MessageHandler, filters

from utils import get_bot_path, get_group_whitelist

logger = logging.getLogger(__name__)

RELAY_LINKS_FILE = "data/relay_channel_links.json"
RELAY_START_PREFIX = "relay_"
RELAY_MEDIA_GROUP_BUFFER_KEY = "relay_media_group_buffer"
RELAY_MEDIA_GROUP_WAIT_SECONDS = 1.0


def _relay_enabled(context: ContextTypes.DEFAULT_TYPE) -> bool:
    return bool(context.application.bot_data.get("relay_channel_enabled", False))


def _relay_channel_id(context: ContextTypes.DEFAULT_TYPE) -> Optional[int]:
    try:
        return int(context.application.bot_data.get("relay_channel_id"))
    except (TypeError, ValueError):
        return None


def _load_links(context: ContextTypes.DEFAULT_TYPE) -> dict:
    path = get_bot_path(context, RELAY_LINKS_FILE)
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _save_links(context: ContextTypes.DEFAULT_TYPE, data: dict) -> None:
    path = get_bot_path(context, RELAY_LINKS_FILE)
    import os

    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2)


async def _bot_username(context: ContextTypes.DEFAULT_TYPE) -> str:
    username = str(getattr(context.bot, "username", "") or "").strip().lstrip("@")
    if username:
        return username
    try:
        me = await context.bot.get_me()
    except TelegramError:
        return ""
    return str(getattr(me, "username", "") or "").strip().lstrip("@")


async def _reply_with_relay_link(source, url: str) -> None:
    """Reply to the original message (or first album item) with its share link."""
    # Keep the original user-facing return format for both single messages and albums.
    await source.reply_text(
        f"将下方链接分享给用户 " + url,
        # Explicitly quote the original message in private chats as well.
        reply_to_message_id=source.message_id,
        allow_sending_without_reply=True,
        disable_web_page_preview=True,
    )


async def _archive_relay_message_ids(
    context: ContextTypes.DEFAULT_TYPE, source, message_ids: list[int]
) -> tuple[str, str]:
    """Copy source messages to the relay channel and return ``(url, error)``."""
    channel_id = _relay_channel_id(context)
    if channel_id is None:
        return "", "⚠️ 中转频道尚未设置，请先在本机器人的主面板中设置频道。"

    username = await _bot_username(context)
    if not username:
        return "", "⚠️ 机器人尚未设置用户名，无法生成可分享链接。"

    message_ids = sorted({int(message_id) for message_id in message_ids})
    try:
        if len(message_ids) == 1:
            copied = await context.bot.copy_message(
                chat_id=channel_id,
                from_chat_id=source.chat_id,
                message_id=message_ids[0],
            )
            relay_message_ids = [int(copied.message_id)]
        else:
            # copy_messages preserves Telegram's media-group relationship, so
            # the recipient receives the original album rather than separate
            # individual photos/videos.
            copied = await context.bot.copy_messages(
                chat_id=channel_id,
                from_chat_id=source.chat_id,
                message_ids=message_ids,
            )
            relay_message_ids = [int(item.message_id) for item in copied]
            if not relay_message_ids:
                raise TelegramError("copy_messages returned no message IDs")
    except TelegramError as exc:
        logger.warning("Relay copy failed for channel %s: %s", channel_id, exc)
        return "", "⚠️ 发送到中转频道失败。请确认机器人已加入该频道并拥有发布消息权限。"

    token = secrets.token_urlsafe(12).rstrip("=")
    links = _load_links(context)
    links[token] = {
        "channel_id": channel_id,
        # Keep the old singular key for compatibility with already created links.
        "message_id": relay_message_ids[0],
        "message_ids": relay_message_ids,
    }
    _save_links(context, links)
    return f"https://t.me/{username}?start={RELAY_START_PREFIX}{token}", ""


async def _relay_message_ids(context: ContextTypes.DEFAULT_TYPE, source, message_ids: list[int]) -> None:
    """Archive one message or one album and reply once with a share link."""
    url, error = await _archive_relay_message_ids(context, source, message_ids)
    if error:
        await source.reply_text(error)
        return
    await _reply_with_relay_link(source, url)


def _group_media_private_view_enabled(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    chat = update.effective_chat
    if not chat or chat.type not in {"group", "supergroup"}:
        return False
    config = get_group_whitelist(context).get(str(chat.id), {})
    return isinstance(config, dict) and bool(config.get("media_private_view_enabled", False))


async def _can_delete_group_messages(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """Check deletion permission before archiving a message that must be hidden."""
    chat = update.effective_chat
    if not chat:
        return False
    try:
        member = await context.bot.get_chat_member(chat.id, context.bot.id)
    except TelegramError:
        return False
    status = str(getattr(getattr(member, "status", ""), "value", getattr(member, "status", ""))).lower()
    return status in {"creator", "owner"} or bool(
        getattr(member, "can_delete_messages", False)
    )


def _is_linked_channel_message(message) -> bool:
    """Do not replace posts automatically mirrored from a bound channel."""
    if bool(getattr(message, "is_automatic_forward", False)):
        return True
    sender_chat = getattr(message, "sender_chat", None)
    sender_chat_type = str(
        getattr(getattr(sender_chat, "type", ""), "value", getattr(sender_chat, "type", ""))
    ).lower()
    return sender_chat_type == "channel"


async def relay_group_media_to_private(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Replace opted-in group photos/videos with a private-view relay link."""
    message = update.message
    sender = update.effective_user
    if (
        not message
        or not sender
        or getattr(sender, "is_bot", False)
        or _is_linked_channel_message(message)
    ):
        return
    if not (getattr(message, "photo", None) or getattr(message, "video", None)):
        return
    if not _relay_enabled(context) or not _group_media_private_view_enabled(update, context):
        return
    if not await _can_delete_group_messages(update, context):
        logger.warning(
            "Group private-media view skipped: missing delete permission in chat %s",
            getattr(update.effective_chat, "id", None),
        )
        return

    url, error = await _archive_relay_message_ids(
        context, message, [message.message_id]
    )
    if error:
        logger.warning("Group private-media view relay failed: %s", error)
        return

    try:
        await context.bot.delete_message(
            chat_id=message.chat_id,
            message_id=message.message_id,
        )
    except TelegramError as exc:
        logger.warning("Group private-media view could not delete source message: %s", exc)
        return

    media_label = "图片" if getattr(message, "photo", None) else "视频"
    sender_name = str(getattr(sender, "full_name", "") or "未知用户").strip()
    sender_username = str(getattr(sender, "username", "") or "").strip()
    sender_info = (
        f"{sender_name}（@{sender_username}）"
        if sender_username
        else sender_name
    )
    await context.bot.send_message(
        chat_id=message.chat_id,
        text=f"🔒 {sender_info} 发送的{media_label}仅支持私聊查看：{url}",
        disable_web_page_preview=True,
    )
    raise ApplicationHandlerStop


async def _flush_relay_media_group(context: ContextTypes.DEFAULT_TYPE) -> None:
    job_data = context.job.data if context.job else {}
    key = str((job_data or {}).get("key") or "")
    revision = int((job_data or {}).get("revision") or 0)
    buffers = context.application.bot_data.get(RELAY_MEDIA_GROUP_BUFFER_KEY, {})
    entry = buffers.get(key) if isinstance(buffers, dict) else None
    if not isinstance(entry, dict) or int(entry.get("revision") or 0) != revision:
        return
    buffers.pop(key, None)

    source = entry.get("source")
    message_ids = entry.get("message_ids") or []
    if not source or not message_ids:
        return
    try:
        await _relay_message_ids(context, source, message_ids)
    except Exception:
        logger.exception("Relay media-group processing failed")
        await source.reply_text("⚠️ 媒体组发送失败，请稍后重试。")


async def _queue_relay_media_group(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    source = update.message
    if not source or not getattr(source, "media_group_id", None):
        return
    sender_id = getattr(getattr(update, "effective_user", None), "id", 0)
    key = f"{source.chat_id}:{sender_id}:{source.media_group_id}"
    buffers = context.application.bot_data.setdefault(RELAY_MEDIA_GROUP_BUFFER_KEY, {})
    entry = buffers.setdefault(
        key,
        {"source": source, "message_ids": [], "revision": 0},
    )
    if source.message_id not in entry["message_ids"]:
        entry["message_ids"].append(source.message_id)
    entry["message_ids"].sort()
    entry["revision"] = int(entry.get("revision") or 0) + 1

    context.job_queue.run_once(
        _flush_relay_media_group,
        when=RELAY_MEDIA_GROUP_WAIT_SECONDS,
        data={"key": key, "revision": entry["revision"]},
        name=f"relay-media-group:{key}",
        chat_id=source.chat_id,
        user_id=sender_id or None,
    )


async def relay_forwarded_content(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Archive private non-command content and return one share link."""
    # The channel setup / ID lookup prompt must take precedence even when
    # relay delivery is already enabled.  Its primary handler runs in group
    # -25; this is a defensive fallback for handler-order edge cases.
    stage = (context.user_data or {}).get("multi_bot_stage")
    if isinstance(stage, dict) and stage.get("stage") in {
        "relay_await_channel",
        "relay_await_channel_id",
    }:
        from multi_bot_manager import handle_relay_channel_setup_input

        await handle_relay_channel_setup_input(update, context)
        return

    if not _relay_enabled(context):
        return
    if not update.effective_chat or update.effective_chat.type != "private":
        return
    if not update.message or not update.effective_user:
        return

    if getattr(update.message, "media_group_id", None):
        await _queue_relay_media_group(update, context)
        raise ApplicationHandlerStop

    await _relay_message_ids(context, update.message, [update.message.message_id])
    raise ApplicationHandlerStop


async def handle_relay_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Deliver the archived channel message to a user who opened a relay link."""
    if not update.message or not update.effective_user or not context.args:
        return
    parameter = str(context.args[0] or "")
    if not parameter.startswith(RELAY_START_PREFIX):
        return
    if not _relay_enabled(context):
        await update.message.reply_text("⚠️ 中转频道功能当前已关闭。")
        raise ApplicationHandlerStop

    token = parameter[len(RELAY_START_PREFIX) :]
    link = _load_links(context).get(token)
    if not isinstance(link, dict):
        await update.message.reply_text("⚠️ 该链接无效或已失效。")
        raise ApplicationHandlerStop

    try:
        channel_id = int(link["channel_id"])
        raw_message_ids = link.get("message_ids") or [link["message_id"]]
        message_ids = [int(message_id) for message_id in raw_message_ids]
        if len(message_ids) == 1:
            await context.bot.copy_message(
                chat_id=update.effective_user.id,
                from_chat_id=channel_id,
                message_id=message_ids[0],
                protect_content=True
            )
        else:
            # Deliver the saved media group as a single album to the user.
            await context.bot.copy_messages(
                chat_id=update.effective_user.id,
                from_chat_id=channel_id,
                message_ids=message_ids,
                protect_content=True
            )
    except (KeyError, TypeError, ValueError, TelegramError):
        logger.exception("Unable to deliver relay link %s", token)
        await update.message.reply_text("⚠️ 消息暂时无法发送，可能已被删除。")
        raise ApplicationHandlerStop

    raise ApplicationHandlerStop


def register_relay_channel_handlers(app) -> None:
    # Run before normal group processors so protected media is removed before
    # it reaches generic group handlers.
    app.add_handler(
        MessageHandler(
            filters.ChatType.GROUPS & (filters.PHOTO | filters.VIDEO),
            relay_group_media_to_private,
        ),
        group=-25,
    )
    # Run before the normal private-message router, which would otherwise
    # consume the same private message.
    app.add_handler(
        MessageHandler(filters.ChatType.PRIVATE & ~filters.COMMAND, relay_forwarded_content),
        group=-20,
    )
    # Registered before bot.py's fallback /start handler (group 50).
    app.add_handler(CommandHandler("start", handle_relay_start), group=49)

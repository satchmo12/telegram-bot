"""All-channel advertisement delivery and channel membership tracking."""
from __future__ import annotations

import asyncio
import hashlib
import html
import time
from typing import Optional

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import ApplicationHandlerStop, CallbackQueryHandler, ChatMemberHandler, CommandHandler, ContextTypes, MessageHandler, filters

from admin_permissions import has_admin_permission
from command_router import register_command
from forward.message_forward import build_message_payload, send_message_payload
from inline_button_settings import (
    MAX_INLINE_BUTTONS,
    apply_per_row_layout,
    build_reply_markup,
    button_at,
    button_detail_keyboard,
    button_detail_text,
    button_field_prompt,
    button_manager_keyboard,
    button_manager_text,
    button_style_keyboard,
    custom_emoji_id_from_message,
    layout_description,
    layout_detail_keyboard,
    layout_overview_keyboard,
    layout_swap_keyboard,
    move_button,
    new_url_button,
    normalize_buttons,
    parse_button_lines,
    set_button_row_mode,
    swap_buttons,
)
from utils import bot_now, get_runtime_bot_name, load_json, refresh_json_cache_if_changed, save_json, safe_reply


CALLBACK_PREFIX = "chad"
CHANNEL_LIST_FILE = "data/channels.json"
CHANNEL_AD_PUSH_FILE = "data/global_channel_ad_push.json"
MESSAGE_KEY = "global_channel_ad_push_message"
MIN_INTERVAL = 5
MAX_INTERVAL = 1440
CHANNEL_LIST_PAGE_SIZE = 20
MAX_AD_MEDIA = 10
MAX_AD_BUTTONS = MAX_INLINE_BUTTONS

_last_sent_at: dict[str, float] = {}
_last_sent_slot: dict[str, str] = {}


def _can_manage(context: ContextTypes.DEFAULT_TYPE, user_id: int) -> bool:
    return bool(user_id and has_admin_permission(context, user_id, "global_ad_config"))


def _active_status(status) -> bool:
    return str(status or "").lower() in {"member", "administrator", "creator", "owner", "restricted"}


def _load_channels() -> dict:
    data = load_json(CHANNEL_LIST_FILE)
    return data if isinstance(data, dict) else {}


def _parse_times(value: str) -> list[str]:
    times = []
    for part in str(value or "").replace("，", ",").split(","):
        item = part.strip()
        if len(item) != 5 or item[2] != ":" or not (item[:2] + item[3:]).isdigit():
            continue
        hour, minute = int(item[:2]), int(item[3:])
        if 0 <= hour <= 23 and 0 <= minute <= 59:
            times.append(f"{hour:02d}:{minute:02d}")
    return sorted(set(times))


def _default_ad(ad_id: int) -> dict:
    return {
        "id": ad_id,
        "name": "",
        "enabled": False,
        "mode": "interval",
        "interval_min": 120,
        "times": "",
        "text": "",
        MESSAGE_KEY: None,
        "cover": None,
        "media": [],
        "buttons": [],
        "exclude_channel_ids": [],
        # An empty list retains the original all-channel behaviour. A
        # non-empty list makes this an advertisement for only those channels.
        "target_channel_ids": [],
        "pin": False,
    }


def _normalize_ad(raw: dict, ad_id: int) -> dict:
    ad = _default_ad(ad_id)
    if isinstance(raw, dict):
        ad.update({key: raw[key] for key in ad if key in raw})
    ad["id"] = ad_id
    ad["name"] = str(ad.get("name") or "").strip()[:64]
    ad["enabled"] = bool(ad.get("enabled"))
    ad["mode"] = "fixed" if str(ad.get("mode")).lower() == "fixed" else "interval"
    try:
        ad["interval_min"] = max(MIN_INTERVAL, min(MAX_INTERVAL, int(ad.get("interval_min", 120))))
    except (TypeError, ValueError):
        ad["interval_min"] = 120
    ad["times"] = ",".join(_parse_times(ad.get("times", "")))
    ad["text"] = str(ad.get("text") or "")
    ad[MESSAGE_KEY] = ad[MESSAGE_KEY] if isinstance(ad.get(MESSAGE_KEY), dict) else None
    raw_media = raw.get("media") if isinstance(raw, dict) else None
    raw_cover = raw.get("cover") if isinstance(raw, dict) else None
    ad["media"] = _normalize_media(raw_media, raw_cover)
    ad["cover"] = ad["media"][0] if ad["media"] else None
    ad["buttons"] = normalize_buttons(ad.get("buttons"), limit=MAX_AD_BUTTONS)
    ad["exclude_channel_ids"] = list(dict.fromkeys(
        str(item) for item in (ad.get("exclude_channel_ids") or []) if str(item).strip()
    ))
    ad["target_channel_ids"] = list(dict.fromkeys(
        str(item) for item in (ad.get("target_channel_ids") or []) if str(item).strip()
    ))
    ad["pin"] = bool(ad.get("pin"))
    return ad


def _normalize_media(raw_media, raw_cover=None) -> list[dict]:
    """Keep only media that ``send_message_payload`` can safely send."""
    source = raw_media if isinstance(raw_media, list) else []
    if not source and isinstance(raw_cover, dict):
        source = [raw_cover]
    items = []
    for item in source[:MAX_AD_MEDIA]:
        if not isinstance(item, dict):
            continue
        media_type = str(item.get("type") or "").lower()
        file_id = str(item.get("file_id") or "").strip()
        if media_type in {"photo", "video"} and file_id:
            items.append({"type": media_type, "file_id": file_id})
    return items


def _load_config() -> dict:
    raw = load_json(CHANNEL_AD_PUSH_FILE)
    raw = raw if isinstance(raw, dict) else {}
    ads = raw.get("ads") if isinstance(raw.get("ads"), list) else []
    normalized, used = [], set()
    for index, item in enumerate(ads, 1):
        if not isinstance(item, dict):
            continue
        try:
            ad_id = int(item.get("id", index))
        except (TypeError, ValueError):
            ad_id = index
        while ad_id <= 0 or ad_id in used:
            ad_id += 1
        used.add(ad_id)
        normalized.append(_normalize_ad(item, ad_id))
    cfg = {"ads": normalized, "next_id": max(used, default=0) + 1}
    if raw != cfg:
        save_json(CHANNEL_AD_PUSH_FILE, cfg)
    return cfg


def _save_config(cfg: dict) -> None:
    ads = cfg.get("ads") if isinstance(cfg, dict) and isinstance(cfg.get("ads"), list) else []
    normalized, used = [], set()
    for index, item in enumerate(ads, 1):
        if not isinstance(item, dict):
            continue
        try:
            ad_id = int(item.get("id", index))
        except (TypeError, ValueError):
            ad_id = index
        while ad_id <= 0 or ad_id in used:
            ad_id += 1
        used.add(ad_id)
        normalized.append(_normalize_ad(item, ad_id))
    save_json(CHANNEL_AD_PUSH_FILE, {"ads": normalized, "next_id": max(used, default=0) + 1})


def _find_ad(cfg: dict, ad_id) -> Optional[dict]:
    try:
        ad_id = int(ad_id)
    except (TypeError, ValueError):
        return None
    return next((ad for ad in cfg.get("ads", []) if ad.get("id") == ad_id), None)


def _active_channels(channels: dict) -> list[tuple[str, dict]]:
    return [(str(chat_id), info) for chat_id, info in channels.items() if isinstance(info, dict)]


def _channel_name(chat_id: str, info: dict) -> str:
    return str(info.get("title") or info.get("username") or chat_id)


def _can_post_in_channel(member) -> bool:
    """Whether the bot currently has the permission required to send ads."""
    status = str(getattr(member, "status", "") or "").lower()
    if status in {"creator", "owner"}:
        return True
    return status == "administrator" and bool(
        getattr(member, "can_post_messages", False)
    )


async def _manageable_channels(
    context: ContextTypes.DEFAULT_TYPE, channels: dict
) -> list[tuple[str, dict]]:
    """Return recorded channels where this bot can currently post messages."""
    bot_id = getattr(context.bot, "id", None)
    if not bot_id:
        return []

    async def _check(chat_id: str, info: dict):
        try:
            member = await context.bot.get_chat_member(int(chat_id), bot_id)
        except Exception as exc:
            # A stale membership record or a channel that no longer grants the
            # bot access must never appear as configurable.
            print(f"⚠️ 无法检查频道广告权限 channel={chat_id}: {exc}")
            return None
        return (chat_id, info) if _can_post_in_channel(member) else None

    checks = [_check(chat_id, info) for chat_id, info in _active_channels(channels)]
    checked = await asyncio.gather(*checks) if checks else []
    return sorted(
        (item for item in checked if item is not None),
        key=lambda item: _channel_name(*item).lower(),
    )


def _delivery_channels(ad: dict, channels: dict) -> list[tuple[str, dict]]:
    """Resolve the channels an ad is configured to target."""
    target_ids = set(ad.get("target_channel_ids") or [])
    if target_ids:
        return [item for item in _active_channels(channels) if item[0] in target_ids]
    excluded = set(ad.get("exclude_channel_ids") or [])
    return [item for item in _active_channels(channels) if item[0] not in excluded]


def _channel_ads(cfg: dict, channel_id: str) -> list[dict]:
    """Return explicitly configured ads for one channel."""
    return [
        ad for ad in cfg.get("ads", [])
        if str(channel_id) in set(ad.get("target_channel_ids") or [])
    ]


def _channel_ad_menu_text(channel_id: str, info: dict, cfg: dict) -> str:
    ads = _channel_ads(cfg, channel_id)
    lines = [f"📣 {_channel_name(channel_id, info)}", "", f"本频道广告：{len(ads)} 条"]
    for ad in ads:
        lines.append(
            f"#{ad['id']} {ad.get('name') or '未命名'} · "
            f"{'✅ 已启用' if ad.get('enabled') else '🚫 已关闭'}"
        )
    if not ads:
        lines.append("\n尚未设置广告，点击下方按钮新增。")
    return "\n".join(lines)


def _channel_ad_menu_markup(channel_id: str, cfg: dict) -> InlineKeyboardMarkup:
    rows = []
    for ad in _channel_ads(cfg, channel_id):
        rows.append([
            InlineKeyboardButton(
                f"{'✅' if ad.get('enabled') else '🚫'} 编辑 #{ad['id']}",
                callback_data=f"{CALLBACK_PREFIX}:channel_open:{channel_id}:{ad['id']}",
            )
        ])
    rows.append([
        InlineKeyboardButton("➕ 新增本频道广告", callback_data=f"{CALLBACK_PREFIX}:channel_add:{channel_id}")
    ])
    rows.append([
        InlineKeyboardButton("⬅️ 返回频道列表", callback_data=f"{CALLBACK_PREFIX}:channel_menu:1")
    ])
    return InlineKeyboardMarkup(rows)


def _channel_selector_text(total: int, page: int, total_pages: int) -> str:
    return "\n".join([
        "📣 频道广告设置",
        "仅展示机器人当前拥有发帖权限的频道。",
        f"可设置频道：{total} 个 · 第 {page}/{total_pages} 页",
    ])


def _channel_selector_markup(items: list[tuple[str, dict]], page: int = 1) -> InlineKeyboardMarkup:
    total = len(items)
    total_pages = max(1, (total + CHANNEL_LIST_PAGE_SIZE - 1) // CHANNEL_LIST_PAGE_SIZE)
    page = max(1, min(page, total_pages))
    start = (page - 1) * CHANNEL_LIST_PAGE_SIZE
    rows = [
        [
            InlineKeyboardButton(
                f"📣 {_channel_name(channel_id, info)[:58]}",
                callback_data=f"{CALLBACK_PREFIX}:channel:{channel_id}",
            )
        ]
        for channel_id, info in items[start:start + CHANNEL_LIST_PAGE_SIZE]
    ]
    if not rows:
        rows.append([InlineKeyboardButton("暂无可设置频道", callback_data=f"{CALLBACK_PREFIX}:menu")])
    nav = []
    if page > 1:
        nav.append(InlineKeyboardButton("⬅️ 上一页", callback_data=f"{CALLBACK_PREFIX}:channel_menu:{page - 1}"))
    if page < total_pages:
        nav.append(InlineKeyboardButton("➡️ 下一页", callback_data=f"{CALLBACK_PREFIX}:channel_menu:{page + 1}"))
    if nav:
        rows.append(nav)
    rows.append([InlineKeyboardButton("⬅️ 返回", callback_data="start:back")])
    return InlineKeyboardMarkup(rows)


def _channel_list_text(channels: dict, page: int = 1) -> str:
    items = sorted(_active_channels(channels), key=lambda item: _channel_name(*item).lower())
    total = len(items)
    total_pages = max(1, (total + CHANNEL_LIST_PAGE_SIZE - 1) // CHANNEL_LIST_PAGE_SIZE)
    page = max(1, min(page, total_pages))
    start = (page - 1) * CHANNEL_LIST_PAGE_SIZE
    lines = [f"📋 已加入频道（{total} 个）", f"第 {page}/{total_pages} 页", ""]
    if not items:
        lines.append("当前没有频道记录。机器人新加入频道时会自动记录；已加入的旧频道可点击“补录频道”。")
    for channel_id, info in items[start:start + CHANNEL_LIST_PAGE_SIZE]:
        username = str(info.get("username") or "").strip()
        suffix = f" · @{username}" if username else ""
        lines.append(f"• {_channel_name(channel_id, info)}{suffix}\n  <code>{channel_id}</code>")
    return "\n".join(lines)


def _channel_list_markup(channels: dict, page: int = 1) -> InlineKeyboardMarkup:
    total = len(_active_channels(channels))
    total_pages = max(1, (total + CHANNEL_LIST_PAGE_SIZE - 1) // CHANNEL_LIST_PAGE_SIZE)
    page = max(1, min(page, total_pages))
    rows = []
    nav = []
    if page > 1:
        nav.append(InlineKeyboardButton("⬅️ 上一页", callback_data=f"{CALLBACK_PREFIX}:channels:{page - 1}"))
    if page < total_pages:
        nav.append(InlineKeyboardButton("➡️ 下一页", callback_data=f"{CALLBACK_PREFIX}:channels:{page + 1}"))
    if nav:
        rows.append(nav)
    rows.append([InlineKeyboardButton("➕ 补录频道", callback_data=f"{CALLBACK_PREFIX}:record_channel")])
    rows.append([InlineKeyboardButton("⬅️ 返回广告列表", callback_data=f"{CALLBACK_PREFIX}:menu")])
    return InlineKeyboardMarkup(rows)


def _payload(ad: dict) -> Optional[dict]:
    payload = ad.get(MESSAGE_KEY)
    if isinstance(payload, dict):
        return payload
    text = str(ad.get("text") or "").strip()
    return {"type": "text", "text": text} if text else None


def _detail_text(ad: dict, channels: dict) -> str:
    total = len(_active_channels(channels))
    target_ids = list(ad.get("target_channel_ids") or [])
    delivery_total = len(_delivery_channels(ad, channels))
    if target_ids:
        target_label = f"指定频道 {delivery_total} / {len(target_ids)} 个"
    else:
        target_label = f"全部频道（已排除 {len(ad.get('exclude_channel_ids', []))} 个）"
    return "\n".join([
        f"📣 全频道广告 #{ad['id']}",
        f"名称：{ad.get('name') or '未命名'}",
        f"媒体：{len(ad.get('media', []))} / {MAX_AD_MEDIA} 张（图片/视频）",
        f"状态：{'✅ 开启' if ad.get('enabled') else '🚫 关闭'}",
        f"模式：{'定时' if ad.get('mode') == 'fixed' else '间隔'}",
        f"间隔：每 {ad.get('interval_min')} 分钟",
        f"定时：{ad.get('times') or '未设置'}",
        f"消息：{'已设置' if _payload(ad) else '未设置'}",
        f"投放范围：{target_label}",
        f"可发送频道：{delivery_total} / {total}",
        f"置顶：{'✅ 开启' if ad.get('pin') else '🚫 关闭'}（机器人有权限时执行）",
    ])


def _menu_text(cfg: dict, channels: dict) -> str:
    lines = ["📣 全频道广告推送", f"广告数量：{len(cfg.get('ads', []))}（不限）", f"可发送频道：{len(_active_channels(channels))} 个", "", "频道由机器人加入时自动记录；退出或被移除后自动删除。"]
    for ad in cfg.get("ads", []):
        lines.append(f"#{ad['id']} {ad.get('name') or '未命名'} · {'✅' if ad.get('enabled') else '🚫'} {'定时' if ad.get('mode') == 'fixed' else '间隔'} · {'已设置消息' if _payload(ad) else '未设置消息'}")
    if not cfg.get("ads"):
        lines.append("\n当前没有广告，请点击“➕ 新增广告”。")
    return "\n".join(lines)


def _menu_markup(cfg: dict) -> InlineKeyboardMarkup:
    rows = []
    for ad in cfg.get("ads", []):
        ad_id = ad["id"]
        rows.append([InlineKeyboardButton(f"{'✅' if ad.get('enabled') else '🚫'} #{ad_id}", callback_data=f"{CALLBACK_PREFIX}:toggle:{ad_id}"), InlineKeyboardButton(f"⚙️ 编辑广告 #{ad_id}", callback_data=f"{CALLBACK_PREFIX}:open:{ad_id}")])
    rows.append([InlineKeyboardButton("➕ 新增广告", callback_data=f"{CALLBACK_PREFIX}:add")])
    rows.append([InlineKeyboardButton("📋 已加入频道", callback_data=f"{CALLBACK_PREFIX}:channels:1")])
    rows.append([InlineKeyboardButton("⬅️ 返回", callback_data="start:back")])
    return InlineKeyboardMarkup(rows)


def _detail_markup(ad: dict) -> InlineKeyboardMarkup:
    ad_id = ad["id"]
    interval = ad.get("mode") == "interval"
    targets = list(ad.get("target_channel_ids") or [])
    back_callback = (
        f"{CALLBACK_PREFIX}:channel:{targets[0]}"
        if len(targets) == 1
        else f"{CALLBACK_PREFIX}:menu"
    )
    back_label = "⬅️ 返回频道广告" if len(targets) == 1 else "⬅️ 返回广告列表"
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(f"{'✅' if ad.get('enabled') else '🚫'} 启用此广告", callback_data=f"{CALLBACK_PREFIX}:toggle:{ad_id}")],
        [InlineKeyboardButton("🏷 广告名称", callback_data=f"{CALLBACK_PREFIX}:name:{ad_id}"), InlineKeyboardButton("📝 文案", callback_data=f"{CALLBACK_PREFIX}:text:{ad_id}")],
        [
            InlineKeyboardButton("📎 推送消息", callback_data=f"{CALLBACK_PREFIX}:message:{ad_id}"),
            InlineKeyboardButton(f"🖼 图片/视频 ({len(ad.get('media', []))}/{MAX_AD_MEDIA})", callback_data=f"{CALLBACK_PREFIX}:media:{ad_id}"),
            InlineKeyboardButton(f"🔘 底部按钮 ({len(ad.get('buttons', []))})", callback_data=f"{CALLBACK_PREFIX}:buttons:{ad_id}"),
        ],
        [InlineKeyboardButton(f"{'✅' if interval else '⬜'} 间隔模式", callback_data=f"{CALLBACK_PREFIX}:mode_interval:{ad_id}"), InlineKeyboardButton(f"{'✅' if not interval else '⬜'} 定时模式", callback_data=f"{CALLBACK_PREFIX}:mode_fixed:{ad_id}")],
        [InlineKeyboardButton("⏱ 设置间隔", callback_data=f"{CALLBACK_PREFIX}:interval:{ad_id}"), InlineKeyboardButton("🕒 设置定时", callback_data=f"{CALLBACK_PREFIX}:times:{ad_id}")],
        [InlineKeyboardButton("🚫 排除频道", callback_data=f"{CALLBACK_PREFIX}:excludes:{ad_id}")],
        [InlineKeyboardButton(f"{'✅' if ad.get('pin') else '🚫'} 发送后置顶", callback_data=f"{CALLBACK_PREFIX}:pin:{ad_id}"), InlineKeyboardButton("👁 预览广告", callback_data=f"{CALLBACK_PREFIX}:preview:{ad_id}")],
        [InlineKeyboardButton("🚀 立即发送", callback_data=f"{CALLBACK_PREFIX}:send:{ad_id}")],
        [InlineKeyboardButton("🗑 删除此广告", callback_data=f"{CALLBACK_PREFIX}:delete:{ad_id}")],
        [InlineKeyboardButton(back_label, callback_data=back_callback)],
    ])


def _button_title() -> str:
    return "全频道广告底部按钮"


def _button_manager_markup(ad: dict) -> InlineKeyboardMarkup:
    ad_id = ad["id"]
    return button_manager_keyboard(
        ad.get("buttons", []),
        button_callback=lambda action, index: f"{CALLBACK_PREFIX}:button_{action}:{ad_id}:{index}",
        add_callback=f"{CALLBACK_PREFIX}:button_add:{ad_id}",
        clear_callback=f"{CALLBACK_PREFIX}:button_clear:{ad_id}",
        bulk_callback=f"{CALLBACK_PREFIX}:button_bulk:{ad_id}",
        layout_callback=f"{CALLBACK_PREFIX}:button_layout:{ad_id}",
        back_callback=f"{CALLBACK_PREFIX}:open:{ad_id}",
        back_label="⬅️ 返回广告",
        limit=MAX_AD_BUTTONS,
    )


def _button_detail_markup(ad: dict, index: int, button: dict) -> InlineKeyboardMarkup:
    ad_id = ad["id"]
    return button_detail_keyboard(
        button,
        field_callback=lambda field: f"{CALLBACK_PREFIX}:button_field:{ad_id}:{index}:{field}",
        style_menu_callback=f"{CALLBACK_PREFIX}:button_style_menu:{ad_id}:{index}",
        layout_callback=f"{CALLBACK_PREFIX}:button_layout:{ad_id}",
        delete_callback=f"{CALLBACK_PREFIX}:button_delete:{ad_id}:{index}",
        back_callback=f"{CALLBACK_PREFIX}:buttons:{ad_id}",
    )


def _button_layout_text(ad: dict) -> str:
    lines = [f"📐 {_button_title()} · 排版与排序", "", "当前排版："]
    lines.extend(
        f"第 {index} 行：{html.escape(text)}"
        for index, text in enumerate(layout_description(ad.get("buttons", [])), 1)
    )
    return "\n".join(lines)


def _button_layout_markup(ad: dict) -> InlineKeyboardMarkup:
    ad_id = ad["id"]
    return layout_overview_keyboard(
        ad.get("buttons", []),
        select_callback=lambda index: f"{CALLBACK_PREFIX}:button_layout_open:{ad_id}:{index}",
        preset_callback=lambda per_row: f"{CALLBACK_PREFIX}:button_layout_preset:{ad_id}:{per_row}",
        back_callback=f"{CALLBACK_PREFIX}:buttons:{ad_id}",
    )


def _button_layout_detail_markup(ad: dict, index: int) -> InlineKeyboardMarkup:
    ad_id = ad["id"]
    return layout_detail_keyboard(
        ad.get("buttons", []),
        index,
        move_callback=lambda direction: f"{CALLBACK_PREFIX}:button_layout_move:{ad_id}:{index}:{direction}",
        row_callback=lambda mode: f"{CALLBACK_PREFIX}:button_layout_row:{ad_id}:{index}:{mode}",
        swap_callback=f"{CALLBACK_PREFIX}:button_layout_swap_menu:{ad_id}:{index}",
        back_callback=f"{CALLBACK_PREFIX}:button_layout:{ad_id}",
    )


def _button_layout_swap_markup(ad: dict, index: int) -> InlineKeyboardMarkup:
    ad_id = ad["id"]
    return layout_swap_keyboard(
        ad.get("buttons", []),
        index,
        swap_callback=lambda target: f"{CALLBACK_PREFIX}:button_layout_swap:{ad_id}:{index}:{target}",
        back_callback=f"{CALLBACK_PREFIX}:button_layout_open:{ad_id}:{index}",
    )


def _reply_markup(ad: dict):
    return build_reply_markup(ad.get("buttons", []), limit=MAX_AD_BUTTONS)


def _exclude_markup(ad: dict, channels: dict) -> InlineKeyboardMarkup:
    excluded = set(ad.get("exclude_channel_ids") or [])
    rows = [[InlineKeyboardButton(f"{'🚫' if channel_id in excluded else '✅'} {_channel_name(channel_id, info)[:40]}", callback_data=f"{CALLBACK_PREFIX}:exclude_toggle:{ad['id']}:{channel_id}")] for channel_id, info in _active_channels(channels)]
    if not rows:
        rows.append([InlineKeyboardButton("当前没有可选择的频道", callback_data=f"{CALLBACK_PREFIX}:open:{ad['id']}")])
    rows.append([InlineKeyboardButton("⬅️ 返回广告", callback_data=f"{CALLBACK_PREFIX}:open:{ad['id']}")])
    return InlineKeyboardMarkup(rows)


async def _pin_if_requested(context: ContextTypes.DEFAULT_TYPE, chat_id: int, message, ad: dict) -> None:
    if not ad.get("pin") or not getattr(message, "message_id", None):
        return
    try:
        await context.bot.pin_chat_message(chat_id, message.message_id, disable_notification=True)
    except Exception as exc:
        print(f"⚠️ 频道广告置顶跳过 channel={chat_id}: {exc}")


async def _send_now(context: ContextTypes.DEFAULT_TYPE, ad: dict, channels: dict) -> tuple[int, int, str]:
    payload = _payload(ad)
    if not payload:
        return 0, 0, "请先设置广告文案或推送消息。"
    sent = failed = 0
    for chat_id, _ in _delivery_channels(ad, channels):
        try:
            message = await send_message_payload(
                context.bot,
                int(chat_id),
                payload,
                record=ad,
                reply_markup=_reply_markup(ad),
            )
            await _pin_if_requested(context, int(chat_id), message, ad)
            sent += 1
        except Exception as exc:
            failed += 1
            print(f"⚠️ 全频道广告发送失败 ad={ad.get('id')} channel={chat_id}: {exc}")
    return sent, failed, ""


async def track_bot_channel_membership(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Record an entered channel; remove it immediately after a leave/kick."""
    change = getattr(update, "my_chat_member", None)
    chat = getattr(change, "chat", None)
    if not chat or str(getattr(chat, "type", "")).lower() != "channel":
        return
    status = getattr(getattr(change, "new_chat_member", None), "status", "")
    channels = _load_channels()
    chat_id = str(chat.id)
    if _active_status(status):
        channels[chat_id] = {
            "title": getattr(chat, "title", "") or "",
            "username": getattr(chat, "username", "") or "",
            "type": "channel",
            "joined_at": int(time.time()),
        }
        save_json(CHANNEL_LIST_FILE, channels)
        print(f"📣 已记录机器人频道: {chat.title} ({chat.id})")
    elif chat_id in channels:
        channels.pop(chat_id, None)
        save_json(CHANNEL_LIST_FILE, channels)
        print(f"📣 已移除退出频道: {chat.title} ({chat.id})")


async def channel_ad_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not query or not query.data or not update.effective_user:
        return
    if not _can_manage(context, update.effective_user.id):
        return await query.answer("你没有全频道广告推送权限。", show_alert=True)
    if not update.effective_chat or update.effective_chat.type != "private":
        return await query.answer("请在私聊中配置。", show_alert=True)
    parts = query.data.split(":")
    action = parts[1] if len(parts) > 1 else ""
    cfg, channels = _load_config(), _load_channels()
    if action == "menu":
        context.user_data.pop("channel_ad_stage", None)
        await query.answer()
        return await query.edit_message_text(_menu_text(cfg, channels), reply_markup=_menu_markup(cfg))
    if action == "channel_menu":
        try:
            page = int(parts[2])
        except (IndexError, ValueError):
            page = 1
        context.user_data.pop("channel_ad_stage", None)
        manageable = await _manageable_channels(context, channels)
        total_pages = max(1, (len(manageable) + CHANNEL_LIST_PAGE_SIZE - 1) // CHANNEL_LIST_PAGE_SIZE)
        page = max(1, min(page, total_pages))
        await query.answer()
        return await query.edit_message_text(
            _channel_selector_text(len(manageable), page, total_pages),
            reply_markup=_channel_selector_markup(manageable, page),
        )
    if action == "channel":
        try:
            channel_id = str(int(parts[2]))
        except (IndexError, ValueError):
            return await query.answer("频道参数无效。", show_alert=True)
        manageable = dict(await _manageable_channels(context, channels))
        info = manageable.get(channel_id)
        if not info:
            return await query.answer("机器人目前没有该频道的发帖权限。", show_alert=True)
        context.user_data.pop("channel_ad_stage", None)
        await query.answer()
        return await query.edit_message_text(
            _channel_ad_menu_text(channel_id, info, cfg),
            reply_markup=_channel_ad_menu_markup(channel_id, cfg),
        )
    if action == "channel_add":
        try:
            channel_id = str(int(parts[2]))
        except (IndexError, ValueError):
            return await query.answer("频道参数无效。", show_alert=True)
        manageable = dict(await _manageable_channels(context, channels))
        if channel_id not in manageable:
            return await query.answer("机器人目前没有该频道的发帖权限。", show_alert=True)
        ad_id = int(cfg.get("next_id", 1))
        ad = _default_ad(ad_id)
        ad["target_channel_ids"] = [channel_id]
        cfg["ads"].append(ad)
        _save_config(cfg)
        ad = _find_ad(_load_config(), ad_id)
        await query.answer("已新增本频道广告，请继续设置内容。")
        return await query.edit_message_text(_detail_text(ad, channels), reply_markup=_detail_markup(ad))
    if action == "channel_open":
        try:
            channel_id, ad_id = str(int(parts[2])), int(parts[3])
        except (IndexError, ValueError):
            return await query.answer("广告参数无效。", show_alert=True)
        manageable = dict(await _manageable_channels(context, channels))
        if channel_id not in manageable:
            return await query.answer("机器人目前没有该频道的发帖权限。", show_alert=True)
        ad = _find_ad(cfg, ad_id)
        if not ad or channel_id not in set(ad.get("target_channel_ids") or []):
            return await query.answer("该频道广告不存在或已删除。", show_alert=True)
        await query.answer()
        return await query.edit_message_text(_detail_text(ad, channels), reply_markup=_detail_markup(ad))
    if action == "channels":
        try:
            page = int(parts[2])
        except (IndexError, ValueError):
            page = 1
        context.user_data.pop("channel_ad_stage", None)
        await query.answer()
        return await query.edit_message_text(
            _channel_list_text(channels, page),
            reply_markup=_channel_list_markup(channels, page),
            parse_mode="HTML",
        )
    if action == "record_channel":
        context.user_data["channel_ad_stage"] = {"kind": "record_channel"}
        await query.answer()
        return await query.edit_message_text(
            "请转发一条频道消息给我，或发送频道 ID（例如 <code>-1001234567890</code>）。\n\n"
            "机器人必须已经加入该频道；验证通过后会加入频道列表。",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("⬅️ 返回频道列表", callback_data=f"{CALLBACK_PREFIX}:channels:1")
            ]]),
        )
    if action == "add":
        ad_id = int(cfg.get("next_id", 1))
        cfg["ads"].append(_default_ad(ad_id))
        _save_config(cfg)
        ad = _find_ad(_load_config(), ad_id)
        await query.answer("已新增广告，请继续设置内容。")
        return await query.edit_message_text(_detail_text(ad, channels), reply_markup=_detail_markup(ad))
    try:
        ad_id = int(parts[2])
    except (IndexError, ValueError):
        return await query.answer("广告参数无效。", show_alert=True)
    ad = _find_ad(cfg, ad_id)
    if not ad:
        return await query.answer("广告不存在或已删除。", show_alert=True)
    if action == "buttons":
        context.user_data.pop("channel_ad_stage", None)
        await query.answer()
        return await query.edit_message_text(
            button_manager_text(_button_title(), ad.get("buttons", []), limit=MAX_AD_BUTTONS),
            reply_markup=_button_manager_markup(ad),
            parse_mode="HTML",
        )
    if action == "button_add":
        buttons = ad.setdefault("buttons", [])
        if len(buttons) >= MAX_AD_BUTTONS:
            return await query.answer(f"最多只能设置 {MAX_AD_BUTTONS} 个按钮。", show_alert=True)
        buttons.append(new_url_button())
        _save_config(cfg)
        index = len(buttons)
        await query.answer("已添加按钮，请继续修改文字和链接。")
        return await query.edit_message_text(
            button_detail_text(_button_title(), index, buttons[-1]),
            reply_markup=_button_detail_markup(ad, index, buttons[-1]),
            parse_mode="HTML",
        )
    if action == "button_clear":
        ad["buttons"] = []
        _save_config(cfg)
        await query.answer("已清空全部按钮。")
        return await query.edit_message_text(
            button_manager_text(_button_title(), ad.get("buttons", []), limit=MAX_AD_BUTTONS),
            reply_markup=_button_manager_markup(ad),
            parse_mode="HTML",
        )
    if action == "button_bulk":
        context.user_data["channel_ad_stage"] = {"field": "buttons", "ad_id": ad_id}
        await query.answer()
        return await query.edit_message_text(
            "请每行发送一个按钮，格式：<code>按钮文字 | https://example.com</code>。\n"
            "发送“清空”可移除所有按钮。",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("⬅️ 返回按钮列表", callback_data=f"{CALLBACK_PREFIX}:buttons:{ad_id}")
            ]]),
        )
    if action == "button_layout":
        await query.answer()
        return await query.edit_message_text(
            _button_layout_text(ad), reply_markup=_button_layout_markup(ad), parse_mode="HTML"
        )
    if action.startswith("button_layout_"):
        if action == "button_layout_preset":
            try:
                per_row = int(parts[3])
            except (IndexError, ValueError):
                return await query.answer("排版参数无效。", show_alert=True)
            if not apply_per_row_layout(ad["buttons"], per_row):
                return await query.answer("无法应用该排版。", show_alert=True)
            _save_config(cfg)
            await query.answer("已应用按钮排版。")
            return await query.edit_message_text(
                _button_layout_text(ad), reply_markup=_button_layout_markup(ad), parse_mode="HTML"
            )
        try:
            button_index = int(parts[3])
        except (IndexError, ValueError):
            return await query.answer("按钮参数无效。", show_alert=True)
        button = button_at(ad.get("buttons", []), button_index)
        if not button:
            return await query.answer("按钮不存在或已删除。", show_alert=True)
        if action == "button_layout_open":
            await query.answer()
            return await query.edit_message_text(
                f"📐 {_button_title()} · #{button_index} 排版设置",
                reply_markup=_button_layout_detail_markup(ad, button_index),
            )
        if action == "button_layout_move":
            direction = parts[4] if len(parts) >= 5 else ""
            new_index = move_button(ad["buttons"], button_index, direction)
            if not new_index:
                return await query.answer("无法移动该按钮。", show_alert=True)
            _save_config(cfg)
            await query.answer("已移动按钮。")
            return await query.edit_message_text(
                f"📐 {_button_title()} · #{new_index} 排版设置",
                reply_markup=_button_layout_detail_markup(ad, new_index),
            )
        if action == "button_layout_row":
            mode = parts[4] if len(parts) >= 5 else ""
            if mode not in {"same", "new"} or not set_button_row_mode(
                ad["buttons"], button_index, same_row=mode == "same"
            ):
                return await query.answer("无法应用该行布局。", show_alert=True)
            _save_config(cfg)
            await query.answer("已更新按钮所在行。")
            return await query.edit_message_text(
                f"📐 {_button_title()} · #{button_index} 排版设置",
                reply_markup=_button_layout_detail_markup(ad, button_index),
            )
        if action == "button_layout_swap_menu":
            await query.answer()
            return await query.edit_message_text(
                f"🔀 选择要与按钮 #{button_index} 交换的位置：",
                reply_markup=_button_layout_swap_markup(ad, button_index),
            )
        try:
            target_index = int(parts[4])
        except (IndexError, ValueError):
            return await query.answer("交换位置参数无效。", show_alert=True)
        if not swap_buttons(ad["buttons"], button_index, target_index):
            return await query.answer("无法交换该按钮位置。", show_alert=True)
        _save_config(cfg)
        await query.answer("已交换按钮位置。")
        return await query.edit_message_text(
            _button_layout_text(ad), reply_markup=_button_layout_markup(ad), parse_mode="HTML"
        )
    if action in {"button_open", "button_delete", "button_field", "button_style_menu", "button_style"}:
        try:
            button_index = int(parts[3])
        except (IndexError, ValueError):
            return await query.answer("按钮参数无效。", show_alert=True)
        button = button_at(ad.get("buttons", []), button_index)
        if not button:
            return await query.answer("按钮不存在或已删除。", show_alert=True)
        if action == "button_open":
            await query.answer()
            return await query.edit_message_text(
                button_detail_text(_button_title(), button_index, button),
                reply_markup=_button_detail_markup(ad, button_index, button),
                parse_mode="HTML",
            )
        if action == "button_delete":
            ad["buttons"].pop(button_index - 1)
            _save_config(cfg)
            await query.answer("已删除按钮。")
            return await query.edit_message_text(
                button_manager_text(_button_title(), ad.get("buttons", []), limit=MAX_AD_BUTTONS),
                reply_markup=_button_manager_markup(ad),
                parse_mode="HTML",
            )
        if action == "button_field":
            field = parts[4] if len(parts) >= 5 else ""
            if field not in {"text", "url", "emoji"}:
                return await query.answer("按钮设置项无效。", show_alert=True)
            context.user_data["channel_ad_stage"] = {
                "field": f"button_{field}", "ad_id": ad_id, "button_index": button_index,
            }
            await query.answer()
            return await query.edit_message_text(
                button_field_prompt(field),
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("⬅️ 返回按钮", callback_data=f"{CALLBACK_PREFIX}:button_open:{ad_id}:{button_index}")
                ]]),
            )
        if action == "button_style_menu":
            await query.answer()
            return await query.edit_message_text(
                "🎨 请选择按钮颜色。",
                reply_markup=button_style_keyboard(
                    style_callback=lambda style: f"{CALLBACK_PREFIX}:button_style:{ad_id}:{button_index}:{style}",
                    back_callback=f"{CALLBACK_PREFIX}:button_open:{ad_id}:{button_index}",
                ),
            )
        style = parts[4] if len(parts) >= 5 else ""
        if style not in {"default", "primary", "success", "danger"}:
            return await query.answer("按钮颜色无效。", show_alert=True)
        if style == "default":
            button.pop("style", None)
        else:
            button["style"] = style
        _save_config(cfg)
        await query.answer("已更新按钮颜色。")
        return await query.edit_message_text(
            button_detail_text(_button_title(), button_index, button),
            reply_markup=_button_detail_markup(ad, button_index, button),
            parse_mode="HTML",
        )
    if action == "open":
        await query.answer()
        return await query.edit_message_text(_detail_text(ad, channels), reply_markup=_detail_markup(ad))
    if action == "toggle":
        ad["enabled"] = not ad["enabled"]
        _save_config(cfg)
        await query.answer("已开启此广告" if ad["enabled"] else "已关闭此广告")
        return await query.edit_message_text(_detail_text(ad, channels), reply_markup=_detail_markup(ad))
    if action == "delete":
        cfg["ads"] = [item for item in cfg["ads"] if item.get("id") != ad_id]
        _save_config(cfg)
        await query.answer("广告已删除。")
        cfg = _load_config()
        return await query.edit_message_text(_menu_text(cfg, channels), reply_markup=_menu_markup(cfg))
    if action in {"mode_interval", "mode_fixed"}:
        ad["mode"] = "fixed" if action.endswith("fixed") else "interval"
        _save_config(cfg)
        await query.answer("已切换推送模式")
        return await query.edit_message_text(_detail_text(ad, channels), reply_markup=_detail_markup(ad))
    if action == "pin":
        ad["pin"] = not ad["pin"]
        _save_config(cfg)
        await query.answer("已更新置顶设置")
        return await query.edit_message_text(_detail_text(ad, channels), reply_markup=_detail_markup(ad))
    if action == "send":
        await query.answer("正在立即发送…")
        sent, failed, error = await _send_now(context, ad, channels)
        return await query.message.reply_text(f"❌ {error}" if error else f"🚀 广告 #{ad_id} 已立即发送：成功 {sent} 个频道，失败 {failed} 个频道。")
    if action == "preview":
        payload = _payload(ad)
        if not payload:
            return await query.answer("请先设置广告文案或推送消息。", show_alert=True)
        await query.answer("正在发送预览…")
        try:
            await send_message_payload(
                context.bot,
                update.effective_user.id,
                payload,
                record=ad,
                reply_markup=_reply_markup(ad),
            )
        except Exception as exc:
            return await query.message.reply_text(f"❌ 预览发送失败：{exc}")
        return await query.message.reply_text("👁 已将广告预览发送给你。")
    if action == "media":
        context.user_data["channel_ad_stage"] = {"field": "media", "ad_id": ad_id}
        await query.answer()
        return await query.edit_message_text(
            f"🖼 请逐张发送广告图片或视频（最多 {MAX_AD_MEDIA} 张）。\n\n"
            "发送完后请输入“完成”保存；发送“清空”可移除全部图片/视频。",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("⬅️ 返回广告", callback_data=f"{CALLBACK_PREFIX}:open:{ad_id}")
            ]]),
        )
    if action == "excludes":
        await query.answer()
        return await query.edit_message_text(f"🚫 广告 #{ad_id} 排除频道设置\n\n点击频道名称切换“排除/发送”。", reply_markup=_exclude_markup(ad, channels))
    if action == "exclude_toggle":
        try:
            channel_id = str(parts[3])
        except IndexError:
            return await query.answer("频道参数无效。", show_alert=True)
        if channel_id not in channels:
            return await query.answer("该频道已不在机器人记录中。", show_alert=True)
        excluded = ad["exclude_channel_ids"]
        if channel_id in excluded:
            excluded.remove(channel_id)
            tip = "已恢复向该频道发送"
        else:
            excluded.append(channel_id)
            tip = "已排除该频道"
        _save_config(cfg)
        await query.answer(tip)
        return await query.edit_message_reply_markup(reply_markup=_exclude_markup(ad, channels))
    if action in {"name", "text", "message", "interval", "times"}:
        context.user_data["channel_ad_stage"] = {"field": action, "ad_id": ad_id}
        prompts = {
            "name": "请输入广告名称（最多 64 个字符）；发送“清空”可移除名称。",
            "text": "请输入广告文案；发送“清空”可移除。",
            "message": "请发送要用于全频道推送的消息。支持文本、图片、视频、文件、语音等；发送“清空”可移除。",
            "interval": f"请输入广告间隔（分钟，{MIN_INTERVAL}-{MAX_INTERVAL}）。",
            "times": "请输入定时时间，如：09:00,12:30,21:00",
        }
        await query.answer()
        return await query.edit_message_text(prompts[action], reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ 返回广告", callback_data=f"{CALLBACK_PREFIX}:open:{ad_id}")]]))
    return await query.answer("未知广告操作。", show_alert=True)


async def channel_ad_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    stage = context.user_data.get("channel_ad_stage")
    message, user = update.message, update.effective_user
    if not isinstance(stage, dict) or not message or not user:
        return
    if not _can_manage(context, user.id):
        context.user_data.pop("channel_ad_stage", None)
        return await message.reply_text("❌ 你没有全频道广告推送权限。")
    if stage.get("kind") == "record_channel":
        raw_id = ""
        origin = getattr(message, "forward_origin", None)
        origin_chat = getattr(origin, "chat", None) if origin else None
        legacy_chat = getattr(message, "forward_from_chat", None)
        source_chat = origin_chat or legacy_chat
        if source_chat:
            raw_id = str(getattr(source_chat, "id", "") or "")
        if not raw_id:
            raw_id = (message.text or "").strip()
        try:
            channel_id = int(raw_id)
        except (TypeError, ValueError):
            return await message.reply_text("❗ 请转发频道消息，或发送正确的频道 ID。")
        try:
            chat = await context.bot.get_chat(channel_id)
            member = await context.bot.get_chat_member(channel_id, context.bot.id)
        except Exception as exc:
            return await message.reply_text(f"❗ 无法验证该频道：{str(exc)[:160]}。请确认机器人已加入频道。")
        if str(getattr(chat, "type", "")).lower() != "channel" or not _active_status(getattr(member, "status", "")):
            return await message.reply_text("❗ 该 ID 不是机器人已加入的频道。")
        channels = _load_channels()
        channels[str(channel_id)] = {
            "title": getattr(chat, "title", "") or "",
            "username": getattr(chat, "username", "") or "",
            "type": "channel",
            "joined_at": int(time.time()),
        }
        save_json(CHANNEL_LIST_FILE, channels)
        context.user_data.pop("channel_ad_stage", None)
        await message.reply_text(
            f"✅ 已补录频道：{_channel_name(str(channel_id), channels[str(channel_id)])}",
            reply_markup=_channel_list_markup(channels),
        )
        raise ApplicationHandlerStop
    cfg, channels = _load_config(), _load_channels()
    ad = _find_ad(cfg, stage.get("ad_id"))
    if not ad:
        context.user_data.pop("channel_ad_stage", None)
        return await message.reply_text("❌ 该广告不存在或已删除。")
    field, value = str(stage.get("field") or ""), (message.text or "").strip()
    if field in {"button_text", "button_url", "button_emoji"}:
        button_index = stage.get("button_index")
        button = button_at(ad.get("buttons", []), button_index)
        if not button:
            context.user_data.pop("channel_ad_stage", None)
            return await message.reply_text("❌ 该按钮不存在或已删除。")
        if field == "button_text":
            if not value or value in {"清空", "关闭"}:
                return await message.reply_text("❗ 按钮文字不能为空。")
            button["text"] = value[:64]
        elif field == "button_url":
            if not value.startswith(("http://", "https://", "tg://", "t.me/")):
                return await message.reply_text("❗ 链接必须以 http://、https://、tg:// 或 t.me/ 开头。")
            button["url"] = value
        elif value in {"清空", "关闭", "无"}:
            button.pop("icon_custom_emoji_id", None)
        else:
            emoji_id = custom_emoji_id_from_message(message)
            if not emoji_id:
                return await message.reply_text("❗ 请发送一个会员表情，或发送“清空”移除图标。")
            button["icon_custom_emoji_id"] = emoji_id
        context.user_data.pop("channel_ad_stage", None)
        _save_config(cfg)
        await message.reply_text(
            button_detail_text(_button_title(), int(button_index), button),
            reply_markup=_button_detail_markup(ad, int(button_index), button),
            parse_mode="HTML",
        )
        raise ApplicationHandlerStop
    if field == "media":
        if value in {"清空", "关闭"}:
            ad["media"], ad["cover"] = [], None
        elif value == "完成":
            context.user_data.pop("channel_ad_stage", None)
            _save_config(cfg)
            await message.reply_text(_detail_text(ad, channels), reply_markup=_detail_markup(ad))
            raise ApplicationHandlerStop
        else:
            if message.photo:
                item = {"type": "photo", "file_id": message.photo[-1].file_id}
            elif message.video:
                item = {"type": "video", "file_id": message.video.file_id}
            else:
                return await message.reply_text(
                    "❗ 请发送图片或视频；发送“完成”保存，或发送“清空”移除全部媒体。"
                )
            media = _normalize_media(ad.get("media"), ad.get("cover"))
            if len(media) >= MAX_AD_MEDIA:
                return await message.reply_text(
                    f"❗ 最多只能设置 {MAX_AD_MEDIA} 张图片/视频；请发送“完成”保存。"
                )
            media.append(item)
            ad["media"] = media
            ad["cover"] = media[0]
            _save_config(cfg)
            await message.reply_text(f"✅ 已添加第 {len(media)} 张图片/视频。可继续发送，或发送“完成”保存。")
            raise ApplicationHandlerStop
    elif field == "buttons":
        if value in {"清空", "关闭", "无"}:
            ad["buttons"] = []
        else:
            try:
                ad["buttons"] = parse_button_lines(message.text, limit=MAX_AD_BUTTONS)
            except ValueError as exc:
                return await message.reply_text(f"❗ {exc}")
        context.user_data.pop("channel_ad_stage", None)
        _save_config(cfg)
        await message.reply_text(
            button_manager_text(_button_title(), ad.get("buttons", []), limit=MAX_AD_BUTTONS),
            reply_markup=_button_manager_markup(ad),
            parse_mode="HTML",
        )
        raise ApplicationHandlerStop
    elif field == "name":
        ad["name"] = "" if value in {"清空", "关闭"} else value[:64]
    elif field == "text":
        if value in {"清空", "关闭"}:
            ad["text"], ad[MESSAGE_KEY] = "", None
        else:
            ad["text"] = value
            try:
                ad[MESSAGE_KEY] = build_message_payload(message)
            except Exception as exc:
                return await message.reply_text(f"❌ 广告文案保存失败：{exc}")
    elif field == "message":
        if value in {"清空", "关闭"}:
            ad[MESSAGE_KEY], ad["text"] = None, ""
        else:
            try:
                ad[MESSAGE_KEY] = build_message_payload(message)
                ad["text"] = ""
            except Exception as exc:
                return await message.reply_text(f"❌ 暂不支持该消息类型：{exc}")
    elif field == "interval":
        try:
            interval = int(value)
        except ValueError:
            return await message.reply_text("❗ 请输入分钟数。")
        if not MIN_INTERVAL <= interval <= MAX_INTERVAL:
            return await message.reply_text(f"❗ 间隔范围：{MIN_INTERVAL}-{MAX_INTERVAL} 分钟。")
        ad["mode"], ad["interval_min"] = "interval", interval
    elif field == "times":
        slots = _parse_times(value)
        if not slots:
            return await message.reply_text("❗ 时间格式示例：09:00,12:30,21:00")
        ad["mode"], ad["times"] = "fixed", ",".join(slots)
    else:
        context.user_data.pop("channel_ad_stage", None)
        return
    context.user_data.pop("channel_ad_stage", None)
    _save_config(cfg)
    await message.reply_text(_detail_text(ad, channels), reply_markup=_detail_markup(ad))
    # Other private-message configuration handlers are registered afterwards.
    # Stop here so the same input cannot be consumed or overwrite this stage.
    raise ApplicationHandlerStop


@register_command("全频道广告推送", "所有频道广告推送")
async def channel_ad_setting(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message or not update.effective_user:
        return
    if not _can_manage(context, update.effective_user.id):
        return await safe_reply(update, context, "❌ 你没有全频道广告推送权限。")
    if update.effective_chat and update.effective_chat.type != "private":
        return await safe_reply(update, context, "请在私聊中配置全频道广告推送。")
    cfg, channels = _load_config(), _load_channels()
    return await update.message.reply_text(_menu_text(cfg, channels), reply_markup=_menu_markup(cfg))


@register_command("频道列表", "已加入频道")
async def channel_list_setting(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message or not update.effective_user:
        return
    if not _can_manage(context, update.effective_user.id):
        return await safe_reply(update, context, "❌ 你没有频道列表查看权限。")
    if update.effective_chat and update.effective_chat.type != "private":
        return await safe_reply(update, context, "请在私聊中查看已加入频道。")
    channels = _load_channels()
    return await update.message.reply_text(
        _channel_list_text(channels),
        reply_markup=_channel_list_markup(channels),
        parse_mode="HTML",
    )


async def scheduled_channel_ad_push(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Deliver due all-channel ads. Called by the existing shared ad scheduler."""
    refresh_json_cache_if_changed(CHANNEL_LIST_FILE)
    refresh_json_cache_if_changed(CHANNEL_AD_PUSH_FILE)
    cfg, channels = _load_config(), _load_channels()
    now_ts, current_hm = time.time(), bot_now(context).strftime("%H:%M")
    runtime_bot = get_runtime_bot_name() or str(getattr(context.bot, "id", "bot"))
    for index, ad in enumerate(cfg.get("ads", []), 1):
        if not ad.get("enabled") or not _payload(ad):
            continue
        ad_id = ad.get("id", index)
        key = f"{runtime_bot}:channel_ad:{ad_id}"
        if ad.get("mode") == "fixed":
            if current_hm not in _parse_times(ad.get("times", "")):
                continue
            slot = f"{bot_now(context).strftime('%Y-%m-%d')} {current_hm}"
            if _last_sent_slot.get(key) == slot:
                continue
        else:
            interval = int(ad.get("interval_min", 120))
            interval = max(MIN_INTERVAL, min(MAX_INTERVAL, interval))
            offset = int.from_bytes(hashlib.sha256(key.encode()).digest()[:8], "big") % interval
            if int(now_ts // 60) % interval != offset or now_ts - _last_sent_at.get(key, 0) < interval * 60:
                continue
            slot = ""
        sent, _failed, error = await _send_now(context, ad, channels)
        if error:
            continue
        if ad.get("mode") == "fixed":
            _last_sent_slot[key] = slot
        else:
            _last_sent_at[key] = now_ts
        if sent:
            print(f"✅ 全频道广告已发送 ad={ad_id} 至 {sent} 个频道")


def register_channel_ad_push_handlers(app) -> None:
    # Register membership tracking even when other channel functions are disabled:
    # a later enable can immediately use the channels already joined by the bot.
    app.add_handler(ChatMemberHandler(track_bot_channel_membership, ChatMemberHandler.MY_CHAT_MEMBER), group=-10)
    app.add_handler(CallbackQueryHandler(channel_ad_callback, pattern=rf"^{CALLBACK_PREFIX}:"))
    app.add_handler(CommandHandler("channel_ad_push", channel_ad_setting))
    # Run before both group-setting input (-26) and the relay archiver (-20).
    # The latter archives and stops ordinary private messages when enabled.
    app.add_handler(MessageHandler(filters.ChatType.PRIVATE & ~filters.COMMAND & ~filters.UpdateType.BUSINESS_MESSAGE, channel_ad_text), group=-27)

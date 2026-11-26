import random
import time
import uuid
from typing import Optional

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.error import BadRequest
from telegram.ext import CallbackQueryHandler, CommandHandler, ContextTypes

from command_router import register_command
from info.economy import change_balance, change_points, get_balance, get_points
from utils import (
    GROUP_LIST_FILE,
    RED_PACKET_FILE,
    group_allowed,
    load_json,
    safe_reply,
    save_json,
)

SYSTEM_EXPIRE = 300  # 系统红包：5 分钟
USER_EXPIRE = 3600  # 用户红包：1 小时
DETAIL_PAGE_SIZE = 10


def get_all_packets():
    data = load_json(RED_PACKET_FILE)
    return data if isinstance(data, dict) else {}


def save_all_packets(data):
    save_json(RED_PACKET_FILE, data)


def get_group_list():
    data = load_json(GROUP_LIST_FILE)
    return data if isinstance(data, dict) else {}


def _packet_id(packet: dict) -> str:
    """Give old saved packets an ID too, so they remain readable after upgrade."""
    packet.setdefault("id", uuid.uuid4().hex[:12])
    return packet["id"]


def _is_points_packet(packet: dict) -> bool:
    # Previously created packets had no currency field and are retained as coins
    # so their remaining balance is refunded to the correct legacy account.
    return packet.get("currency") == "points"


def _packet_expired(packet: dict, now: float) -> bool:
    timeout = SYSTEM_EXPIRE if packet.get("type") == "system" else USER_EXPIRE
    return now - float(packet.get("time", 0)) > timeout


def _refund_packet(chat_id, packet: dict):
    amount = int(packet.get("remain_amount", 0) or 0)
    sender = str(packet.get("sender", "0"))
    if amount <= 0 or packet.get("type") == "system":
        return
    if _is_points_packet(packet):
        change_points(chat_id, sender, amount, reason="红包过期退回")
    else:
        # Compatibility for red packets created before this change.
        change_balance(chat_id, sender, amount)


def cleanup_expired_packets(chat_id):
    """Remove completed/expired packets and refund any remaining user amount."""
    data = get_all_packets()
    now = time.time()
    remaining_packets = []
    changed = False
    for packet in data.get(str(chat_id), []):
        _packet_id(packet)
        remain = int(packet.get("remain", 0) or 0)
        if remain <= 0 or int(packet.get("remain_amount", 0) or 0) <= 0:
            changed = True
            continue
        if _packet_expired(packet, now):
            _refund_packet(chat_id, packet)
            changed = True
            continue
        remaining_packets.append(packet)
    if changed:
        data[str(chat_id)] = remaining_packets
        save_all_packets(data)
    return data


def _find_packet(data: dict, chat_id, packet_id: str):
    for packet in data.get(str(chat_id), []):
        if _packet_id(packet) == packet_id:
            return packet
    return None


def _grab_entries(packet: dict) -> list[dict]:
    """Normalize old {user_id: amount} records and new detailed grab records."""
    entries = []
    for user_id, raw in (packet.get("grabs") or {}).items():
        if isinstance(raw, dict):
            amount = int(raw.get("amount", 0) or 0)
            name = str(raw.get("name") or user_id)
            timestamp = int(raw.get("time", 0) or 0)
        else:
            amount = int(raw or 0)
            name = str(user_id)
            timestamp = 0
        entries.append({"user_id": str(user_id), "name": name, "amount": amount, "time": timestamp})
    return sorted(entries, key=lambda item: item["time"])


def _packet_summary(packet: dict, page: int = 1) -> str:
    count = int(packet.get("count", packet.get("remain", 0)) or 0)
    entries = _grab_entries(packet)
    grabbed = len(entries)
    points = int(packet.get("total", 0) or 0)
    sender_name = str(packet.get("sender_name") or "用户")
    status = "已领完" if int(packet.get("remain", 0) or 0) <= 0 else "领取中"
    target = packet.get("target_name")
    target_line = f"\n专属对象：{target}" if target else ""
    lines = [
        f"🧧 {sender_name} 发了一个积分红包\n"
        f"总额：{points} 积分 · 共 {count} 份\n"
        f"已领取：{grabbed}/{count} · 剩余：{int(packet.get('remain', 0) or 0)} 份\n"
        f"状态：{status}{target_line}"
    ]
    if entries:
        total_pages = max(1, (grabbed + DETAIL_PAGE_SIZE - 1) // DETAIL_PAGE_SIZE)
        page = min(max(page, 1), total_pages)
        start = (page - 1) * DETAIL_PAGE_SIZE
        lines.extend(["", f"📋 已领取 · 第 {page}/{total_pages} 页 · 共 {grabbed} 人"])
        for index, item in enumerate(entries[start : start + DETAIL_PAGE_SIZE], start=start + 1):
            lines.append(f"{index}. {item['name']}：{item['amount']} 积分")
    return "\n".join(lines)


def _packet_keyboard(packet: dict, *, page: int = 1):
    packet_id = _packet_id(packet)
    grabbed = len(_grab_entries(packet))
    rows = []
    total_pages = max(1, (grabbed + DETAIL_PAGE_SIZE - 1) // DETAIL_PAGE_SIZE)
    page = min(max(page, 1), total_pages)
    if int(packet.get("remain", 0) or 0) > 0:
        rows.append([InlineKeyboardButton("🧧 抢红包", callback_data=f"rp:g:{packet_id}")])
    nav = []
    if page > 1:
        nav.append(InlineKeyboardButton("⬅️ 上一页", callback_data=f"rp:p:{packet_id}:{page - 1}"))
    if page < total_pages:
        nav.append(InlineKeyboardButton("➡️ 下一页", callback_data=f"rp:p:{packet_id}:{page + 1}"))
    if nav:
        rows.append(nav)
    return InlineKeyboardMarkup(rows)


async def _send_packet_panel(update: Update, packet: dict):
    message = await update.effective_message.reply_text(
        _packet_summary(packet), reply_markup=_packet_keyboard(packet)
    )
    packet["message_id"] = message.message_id


async def _refresh_packet_panel(context: ContextTypes.DEFAULT_TYPE, chat_id, packet: dict):
    message_id = packet.get("message_id")
    if not message_id:
        return
    try:
        await context.bot.edit_message_text(
            chat_id=int(chat_id),
            message_id=int(message_id),
            text=_packet_summary(packet),
            reply_markup=_packet_keyboard(packet),
        )
    except BadRequest as exc:
        # "Message is not modified" is expected when two near-simultaneous
        # callbacks produce the same view; other errors should not undo points.
        if "not modified" not in str(exc).lower():
            return


def _can_grab(packet: dict, user_id: str) -> bool:
    if int(packet.get("remain", 0) or 0) <= 0:
        return False
    if user_id in (packet.get("grabs") or {}):
        return False
    if packet.get("type") == "private" and user_id not in packet.get("targets", []):
        return False
    if packet.get("type") == "one_to_one" and user_id != str(packet.get("target")):
        return False
    return True


def _take_packet(chat_id, packet: dict, user_id: str, user_name: str, username: Optional[str]):
    if not _can_grab(packet, user_id):
        return None
    remain = int(packet["remain"])
    remain_amount = int(packet["remain_amount"])
    amount = remain_amount if remain == 1 else random.randint(1, remain_amount - (remain - 1))
    packet["remain"] = remain - 1
    packet["remain_amount"] = remain_amount - amount
    packet.setdefault("grabs", {})[user_id] = {"amount": amount, "name": user_name, "time": int(time.time())}
    if _is_points_packet(packet):
        change_points(chat_id, user_id, amount, reason="领取红包", name=user_name, telegram_username=username)
    else:
        change_balance(chat_id, user_id, amount)
    return amount


async def _grab_by_packet_id(update: Update, context: ContextTypes.DEFAULT_TYPE, packet_id: str):
    chat_id = str(update.effective_chat.id)
    user = update.effective_user
    if not user:
        return None, "领取用户信息无效。"
    data = cleanup_expired_packets(chat_id)
    packet = _find_packet(data, chat_id, packet_id)
    if not packet:
        return None, "红包已过期或已领完。"
    amount = _take_packet(chat_id, packet, str(user.id), user.first_name or "用户", user.username)
    if amount is None:
        return packet, "该红包不可领取，可能已领过、已领完或不是你的专属红包。"
    save_all_packets(data)
    await _refresh_packet_panel(context, chat_id, packet)
    return packet, f"🎉 抢到 {amount} 积分！"


@group_allowed
@register_command("抢红包")
async def grab_packet(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = str(update.effective_chat.id)
    data = cleanup_expired_packets(chat_id)
    user_id = str(update.effective_user.id)
    packet = next((item for item in data.get(chat_id, []) if _can_grab(item, user_id)), None)
    if not packet:
        return await safe_reply(update, context, "🎁 当前没有适合你领取的积分红包。")
    _packet, result = await _grab_by_packet_id(update, context, _packet_id(packet))
    await safe_reply(update, context, result)


async def red_packet_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not query or not query.data or not query.message:
        return
    parts = query.data.split(":")
    if len(parts) < 3 or parts[0] != "rp":
        return
    action, packet_id = parts[1], parts[2]
    chat_id = str(query.message.chat.id)

    if action == "g":
        packet, result = await _grab_by_packet_id(update, context, packet_id)
        await query.answer(result, show_alert=packet is None)
        return

    data = cleanup_expired_packets(chat_id)
    packet = _find_packet(data, chat_id, packet_id)
    if not packet:
        return await query.answer("红包已过期或已领完。", show_alert=True)
    if action == "p":
        try:
            page = int(parts[3])
        except (IndexError, ValueError):
            page = 1
        entries = _grab_entries(packet)
        max_page = max(1, (len(entries) + DETAIL_PAGE_SIZE - 1) // DETAIL_PAGE_SIZE)
        page = min(max(page, 1), max_page)
        text, markup = _packet_summary(packet, page), _packet_keyboard(packet, page=page)
    else:
        return
    await query.answer()
    try:
        await query.edit_message_text(text, reply_markup=markup)
    except BadRequest as exc:
        if "not modified" not in str(exc).lower():
            raise


def _new_packet(packet_type: str, sender_id: str, sender_name: str, amount: int, count: int, **extra):
    return {
        "id": uuid.uuid4().hex[:12],
        "currency": "points",
        "type": packet_type,
        "sender": sender_id,
        "sender_name": sender_name,
        "total": amount,
        "count": count,
        "remain_amount": amount,
        "remain": count,
        "time": time.time(),
        "grabs": {},
        **extra,
    }


@group_allowed
@register_command("发红包")
async def send_packet(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = str(update.effective_chat.id)
    user = update.effective_user
    args = context.args
    if len(args) < 2 or not args[0].isdigit() or not args[1].isdigit():
        return await safe_reply(update, context, "用法：发红包 积分 个数")
    amount, count = int(args[0]), int(args[1])
    if amount < count or count <= 0:
        return await safe_reply(update, context, "❌ 积分必须不少于份数，且份数必须大于 0。")
    if get_points(chat_id, user.id) < amount:
        return await safe_reply(update, context, "❌ 你的积分不足以发这个红包。")

    change_points(chat_id, user.id, -amount, reason="发红包", name=user.first_name, telegram_username=user.username)
    packet = _new_packet("user", str(user.id), user.first_name or "用户", amount, count)
    data = get_all_packets()
    data.setdefault(chat_id, []).append(packet)
    await _send_packet_panel(update, packet)
    save_all_packets(data)


@group_allowed
@register_command("专属红包")
async def send_one_packet(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = str(update.effective_chat.id)
    sender = update.effective_user
    args = context.args
    if len(args) < 1 or not args[0].isdigit() or int(args[0]) <= 0:
        return await safe_reply(update, context, "用法：专属红包 积分（回复目标用户）")
    target = update.effective_message.reply_to_message.from_user if update.effective_message.reply_to_message else None
    if not target:
        return await safe_reply(update, context, "❌ 请回复目标用户的消息后发送专属红包。")
    if target.id == sender.id:
        return await safe_reply(update, context, "❌ 不能给自己发专属红包。")
    amount = int(args[0])
    if get_points(chat_id, sender.id) < amount:
        return await safe_reply(update, context, "❌ 你的积分不足。")

    change_points(chat_id, sender.id, -amount, reason="发专属红包", name=sender.first_name, telegram_username=sender.username)
    packet = _new_packet(
        "one_to_one", str(sender.id), sender.first_name or "用户", amount, 1,
        target=str(target.id), target_name=target.first_name or "用户",
    )
    data = get_all_packets()
    data.setdefault(chat_id, []).append(packet)
    await _send_packet_panel(update, packet)
    save_all_packets(data)


async def send_system_packet(context: ContextTypes.DEFAULT_TYPE):
    for chat_id in list(get_group_list().keys()):
        try:
            packet = _new_packet("system", "0", "系统", 300, 5)
            data = get_all_packets()
            data.setdefault(str(chat_id), []).append(packet)
            message = await context.bot.send_message(
                chat_id=int(chat_id), text=_packet_summary(packet), reply_markup=_packet_keyboard(packet)
            )
            packet["message_id"] = message.message_id
            save_all_packets(data)
            cleanup_expired_packets(chat_id)
        except Exception as exc:
            print(f"❌ 发红包到群 {chat_id} 失败: {exc}")


def register_red_packet_handlers(app):
    # Chinese commands are routed by command_router; retain these English aliases.
    app.add_handler(CommandHandler("grab", grab_packet))
    app.add_handler(CommandHandler("sendpacket", send_packet))
    app.add_handler(CommandHandler("send1packet", send_one_packet))
    app.add_handler(CallbackQueryHandler(red_packet_callback, pattern=r"^rp:(?:g|p):[0-9a-f]+(?::\d+)?$"))

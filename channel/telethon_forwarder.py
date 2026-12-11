import asyncio
import hashlib
import json
import os
import sqlite3
from types import SimpleNamespace
from typing import Dict, List, Any, Optional, TYPE_CHECKING
import re
import time
import warnings
import difflib

warnings.filterwarnings(
    "ignore",
    message="Using async sessions support is an experimental feature",
    category=UserWarning,
)

from utils import (
    load_json,
    is_super_admin,
    save_json,
    set_runtime_bot_name,
    get_runtime_bot_name,
    get_sessions_dir_by_bot,
    is_shared_session_name,
)
from channel.access_control import is_channel_subscription_required
from channel.channel_forwarder import _is_active_subscription
from channel.telethon_login import _get_api_creds
from channel.telethon_ai_reply import get_enabled_sessions, handle_protocol_group_message
from channel.protocol_submission import (
    bind_protocol_history_request_sender,
    is_protocol_history_request_active,
    set_protocol_submission_senders,
)

try:
    from telethon import TelegramClient, events
    from telethon.errors import FloodWaitError
    from telethon.tl.functions.messages import (
        GetInlineBotResultsRequest,
        SendInlineBotResultRequest,
    )
    from telethon.tl.types import (
        MessageEntityBlockquote,
        MessageEntitySpoiler,
        MessageEntityCustomEmoji,
        MessageEntityUrl,
        MessageEntityTextUrl,
    )
    try:
        from telethon.extensions import html as telethon_html
    except Exception:
        telethon_html = None
except Exception:  # pragma: no cover - 运行时缺依赖
    TelegramClient = None
    events = None
    FloodWaitError = None
    GetInlineBotResultsRequest = None
    SendInlineBotResultRequest = None
    MessageEntityBlockquote = None
    MessageEntitySpoiler = None
    MessageEntityCustomEmoji = None
    MessageEntityUrl = None
    telethon_html = None
    MessageEntityTextUrl = None

if TYPE_CHECKING:
    from telethon import TelegramClient as TelethonClient


SESSION_CLIENTS_BY_BOT: Dict[str, Dict[str, "TelethonClient"]] = {}
SESSION_RULES_BY_BOT: Dict[str, Dict[str, List[dict]]] = {}
# Opening one SQLite-backed Telethon session twice concurrently raises
# ``database is locked``. Keep a per-bot/per-session startup lock.
CLIENT_INIT_LOCKS: Dict[tuple[str, str], asyncio.Lock] = {}
FORWARD_TASKS: Dict[str, asyncio.Task] = {}
REFRESH_EVENTS: Dict[str, asyncio.Event] = {}
DEBUG_FORWARD = False
FLOOD_RETRY_MAX_ATTEMPTS = 5
# Give the Bot API a moment to process /protocol_submit before its source
# post arrives.  The bot also keeps a permit queue, which handles bursts where
# updates still overlap.
SUBMISSION_ARM_DELAY_SECONDS = 0.8
# A channel can deliver a large media album in several update batches. Wait
# briefly, then reload recent messages for the same grouped_id before forwarding
# so the submission bot receives the complete album rather than the first batch.
ALBUM_SETTLE_DELAY_SECONDS = 3.0
ALBUM_RECENT_MESSAGE_LIMIT = 20
# Telethon's Album event can be missed while catching up after reconnecting.
# NewMessage uses a longer trailing debounce as a complete-album fallback.
ALBUM_FALLBACK_DELAY_SECONDS = 5.0
ALBUM_DEDUP_TTL_SECONDS = 5 * 60
_FLOOD_WAIT_RE = re.compile(r"(?:retry in|wait of)\s+(\d+)\s+seconds?", re.IGNORECASE)


def get_active_session_client(bot_name: str, session_name: str):
    """Return a running protocol client for read-only management operations.

    The login panel uses this to list dialogs without opening a second
    Telethon/SQLite session for the same account.
    """
    client = SESSION_CLIENTS_BY_BOT.get(str(bot_name or ""), {}).get(str(session_name))
    if client is None:
        return None
    try:
        connected = client.is_connected()
    except Exception:
        return None
    return client if connected else None


HISTORY_REQUESTS_FILE = "data/history_forward_requests.json"
HISTORY_STATE_FILE = "data/history_forward_state.json"
PUBLISH_CONFIG_FILE = "config_data/publish_config.json"
FORWARD_USER_CONFIG_FILE = "config_data/forward_config_users_telethon.json"

LINK_RE = re.compile(r"(?i)(https?://[^\s)\]}>]+|t\.me/[^\s)\]}>]+|www\.[^\s)\]}>]+)")


def _entity_urls(entities) -> list:
    urls = []
    for ent in entities or []:
        if MessageEntityTextUrl and isinstance(ent, MessageEntityTextUrl):
            url = getattr(ent, "url", None)
            if isinstance(url, str) and url:
                urls.append(url)
        elif getattr(ent, "url", None):
            url = getattr(ent, "url", None)
            if isinstance(url, str) and url:
                urls.append(url)
    return urls


def _has_link(text: str, entities=None) -> bool:
    for url in _entity_urls(entities):
        if url:
            return True
    if not text:
        return False
    if LINK_RE.search(text):
        return True
    return False


def _is_channel_id(value) -> bool:
    """Whether a configured history endpoint is a channel/supergroup ID."""
    return bool(re.fullmatch(r"-100\d+", str(value or "").strip()))


def _should_skip_by_links(rule: dict, text: str, entities=None) -> bool:
    if rule.get("skip_links"):
        return _has_link(text or "", entities)
    return False


def _join_with_suffix(text: str, suffix: str) -> str:
    base = text or ""
    extra = suffix or ""
    if not extra:
        return base
    if not base:
        return extra.strip("\n")
    # Preserve original formatting inside base; only trim trailing newlines in base
    # and leading newlines in suffix, then join with a single blank line.
    base = re.sub(r"\n+\Z", "", base)
    extra = re.sub(r"\A\n+", "", extra)
    return f"{base}\n\n{extra}"


def _is_subscripted_generics_error(err: Exception) -> bool:
    return "Subscripted generics cannot be used with class and instance checks" in str(err)


def _normalize_entities(entities):
    if not entities:
        return None
    if isinstance(entities, list):
        return entities
    try:
        return list(entities)
    except Exception:
        return None


def _has_text_url_entities(entities) -> bool:
    """Whether the payload contains named/inline hyperlink entities.

    A ``MessageEntityTextUrl`` is different from a visible URL: its text is a
    label and the actual destination exists only in the entity.  If an older
    Telethon sender path falls back to plain text, that destination is lost.
    """
    return bool(
        MessageEntityTextUrl
        and any(
            isinstance(entity, MessageEntityTextUrl)
            for entity in (entities or [])
        )
    )


def _html_with_inline_links(text: str, entities) -> Optional[str]:
    """Serialize named links to Telegram HTML for reliable clone delivery."""
    normalized = _normalize_entities(entities)
    if not text or not normalized or not _has_text_url_entities(normalized):
        return None
    if telethon_html is None:
        return None
    try:
        payload = telethon_html.unparse(text, normalized)
        return payload or None
    except Exception as exc:
        if DEBUG_FORWARD:
            print(f"⚠️ 文字超链接转 HTML 失败，改用原实体发送: {exc}")
        return None


async def _send_message_safe(client, target_id, text: str, *, entities=None, file=None):
    normalized = _normalize_entities(entities)
    try:
        html_payload = _html_with_inline_links(text, normalized)
        if html_payload:
            return await client.send_message(
                target_id, html_payload, file=file, parse_mode="html"
            )
        if normalized:
            return await client.send_message(
                target_id, text, file=file, formatting_entities=normalized
            )
        return await client.send_message(target_id, text, file=file)
    except TypeError as e:
        if normalized and _is_subscripted_generics_error(e):
            return await client.send_message(target_id, text, file=file)
        raise


async def _send_file_safe(client, target_id, files, *, caption: str = "", entities=None):
    normalized = _normalize_entities(entities)
    try:
        html_caption = _html_with_inline_links(caption, normalized)
        if html_caption:
            return await client.send_file(
                target_id, files, caption=html_caption, parse_mode="html"
            )
        if normalized:
            return await client.send_file(
                target_id, files, caption=caption, formatting_entities=normalized
            )
        return await client.send_file(target_id, files, caption=caption)
    except TypeError as e:
        if normalized and _is_subscripted_generics_error(e):
            return await client.send_file(target_id, files, caption=caption)
        raise


def _has_custom_emoji_entities(entities) -> bool:
    return bool(
        MessageEntityCustomEmoji
        and any(isinstance(entity, MessageEntityCustomEmoji) for entity in entities or [])
    )


async def _send_album_with_caption(client, target_id, files, *, caption: str = "", entities=None):
    """Clone album captions without changing their text or link targets.

    Some Telethon versions lose ``MessageEntityCustomEmoji`` when an album is
    sent with ``formatting_entities``.  For captions that contain a premium
    emoji only, serialize the *same* text/entities to Telethon HTML; this
    retains the custom-emoji document ID while preserving TextUrl targets.
    All other album captions use their source entities directly.
    """
    normalized = _normalize_entities(entities)
    if (
        caption
        and normalized
        and telethon_html
        and (
            _has_custom_emoji_entities(normalized)
            or _has_text_url_entities(normalized)
        )
    ):
        try:
            html_caption = telethon_html.unparse(caption, normalized)
            if html_caption:
                return await client.send_file(
                    target_id,
                    files,
                    caption=html_caption,
                    parse_mode="html",
                )
        except Exception as exc:
            # Preserve the source entities directly if HTML serialization is
            # unavailable for an uncommon entity combination.
            if DEBUG_FORWARD:
                print(f"⚠️ 相册会员表情保留失败，改用原实体发送: {exc}")
    return await _send_file_safe(
        client, target_id, files, caption=caption or "", entities=normalized
    )


async def _send_text_split(client, target_id, text: str, *, entities=None, limit: int = 4096):
    payload = text or ""
    if len(payload) <= limit:
        return [await _send_message_safe(client, target_id, payload, entities=entities)]
    first = payload[:limit]
    rest = payload[limit:]
    return [
        await _send_message_safe(client, target_id, first, entities=entities),
        await _send_message_safe(client, target_id, rest),
    ]


def _telethon_flood_wait_seconds(exc: Exception):
    """Extract a Telethon flood-wait duration, including older error text."""
    if FloodWaitError is not None and isinstance(exc, FloodWaitError):
        try:
            return max(0.0, float(getattr(exc, "seconds", 0)))
        except (TypeError, ValueError):
            return 0.0
    matched = _FLOOD_WAIT_RE.search(str(exc))
    return float(matched.group(1)) if matched else None


async def _retry_telethon_flood(operation, *, action: str):
    """Retry a rejected Telethon send after Telegram's required flood wait."""
    for attempt in range(1, FLOOD_RETRY_MAX_ATTEMPTS + 1):
        try:
            return await operation()
        except Exception as exc:
            wait_seconds = _telethon_flood_wait_seconds(exc)
            if wait_seconds is None or attempt >= FLOOD_RETRY_MAX_ATTEMPTS:
                raise
            print(
                f"Telegram 限流，{action} 将在 {wait_seconds:g} 秒后重试 "
                f"({attempt}/{FLOOD_RETRY_MAX_ATTEMPTS - 1})"
            )
            await asyncio.sleep(wait_seconds + 0.25)


def _album_event_is_outgoing(event, messages) -> bool:
    """Read outgoing status for both NewMessage and Telethon Album events."""
    event_out = getattr(event, "out", None)
    if event_out is not None:
        return bool(event_out)
    return any(bool(getattr(message, "out", False)) for message in (messages or []))


async def _complete_album_messages(client, chat_id, grouped_id, messages) -> list:
    """Merge delivered messages with a fresh server read of one media album.

    Telethon's Album event can be emitted before every item of a large album has
    reached the local update stream. Reading the latest messages after a short
    settling delay gives us all items that Telegram has already committed.
    """
    by_id = {}
    for message in messages or []:
        try:
            message_id = int(getattr(message, "id", 0) or 0)
        except (TypeError, ValueError):
            continue
        if message_id:
            by_id[message_id] = message
    try:
        recent = await client.get_messages(chat_id, limit=ALBUM_RECENT_MESSAGE_LIMIT)
    except Exception as exc:
        print(f"⚠️ 补全频道相册失败 chat={chat_id} grouped_id={grouped_id}: {exc}")
        recent = []
    for message in recent or []:
        if getattr(message, "grouped_id", None) != grouped_id:
            continue
        try:
            message_id = int(getattr(message, "id", 0) or 0)
        except (TypeError, ValueError):
            continue
        if message_id:
            by_id[message_id] = message
    return [by_id[message_id] for message_id in sorted(by_id)]


def _submission_bot_username(rule: dict) -> str:
    """Return the current bot username injected into an active rule."""
    if not bool(rule.get("submit_to_bot", False)):
        return ""
    return str(rule.get("_submission_bot_username", "") or "").strip().lstrip("@")


async def _forward_to_submission_bot(
    client,
    bot_username: str,
    messages,
    *,
    history_request_id: str = "",
):
    """Forward original source messages to the bot after arming auto 投稿.

    ``forward_messages`` is deliberate here. Re-sending text/media would lose
    Telegram's channel-forward origin, preventing the bot's format-output
    rules from identifying the source channel.
    """
    target = f"@{bot_username.lstrip('@')}"
    command = "/protocol_submit"
    if history_request_id:
        command = f"{command} {history_request_id}"
    await _retry_telethon_flood(
        lambda: client.send_message(target, command),
        action="发送自动投稿指令",
    )
    # Telegram preserves order within the private chat, but Bot API handlers
    # can run concurrently.  Leave enough time for the arming command to be
    # observed before the forwarded source post is delivered.
    await asyncio.sleep(SUBMISSION_ARM_DELAY_SECONDS)
    return await _retry_telethon_flood(
        lambda: client.forward_messages(target, messages),
        action="转发自动投稿内容",
    )


def _load_session_owners() -> dict:
    data = load_json("data/telethon_session_owners.json")
    return data if isinstance(data, dict) else {}


def _can_use_rule(user_id: str, username: str) -> bool:
    if not user_id:
        return False
    # The channel-access switch controls both UI access and runtime forwarding.
    # When subscription is disabled, an owner-configured rule must not be
    # silently filtered out by the protocol forwarder.
    if not is_channel_subscription_required():
        return True
    if is_super_admin(user_id):
        return True
    return _is_active_subscription(user_id, username)


def _is_owner_for_session(owners: dict, session_name: str, user_id: str, username: str) -> bool:
    # ``main`` is a shared protocol session. It has no normal owner record,
    # so only a super administrator may use it in a forwarding rule.
    if is_shared_session_name(session_name):
        return is_super_admin(user_id)
    sessions = owners.get("sessions", {}) if isinstance(owners, dict) else {}
    record = sessions.get(session_name)
    if not isinstance(record, dict):
        return False
    owner_id = str(record.get("owner_id", "") or "")
    owner_username = str(record.get("owner_username", "") or "").lstrip("@").lower()
    return bool((owner_id and owner_id == str(user_id)) or (username and owner_username == username))


def _match_filter(message, filter_type: str) -> bool:
    ftype = (filter_type or "all").lower()
    if ftype == "all":
        return True
    has_gif = bool(getattr(message, "animation", None)) or (
        getattr(message, "document", None)
        and getattr(message.document, "mime_type", "") == "image/gif"
    )
    if ftype == "text":
        return not (getattr(message, "photo", None) or getattr(message, "video", None) or has_gif)
    if ftype == "photo":
        return bool(getattr(message, "photo", None) or has_gif)
    if ftype == "video":
        return bool(getattr(message, "video", None) or has_gif)
    return True


def _clear_links(text: str) -> str:
    if not text:
        return text
    t = text
    t = re.sub(r"(?i)https?://\S+", "", t)
    t = re.sub(r"(?i)t\.me/\S+", "", t)
    t = re.sub(r"(?i)www\.\S+", "", t)
    t = re.sub(r"@[\w_]{3,}", "", t)
    # 压缩多余空白
    t = re.sub(r"\n{3,}", "\n\n", t)
    t = re.sub(r"[ \t]{2,}", " ", t)
    return t.strip()


def _is_link_entity(entity) -> bool:
    """Whether an entity itself makes otherwise plain text clickable.

    Named links (``MessageEntityTextUrl``) are the important case here: their
    destination is not present in the message text, so removing visible URLs
    alone leaves the label as a working hyperlink.
    """
    if MessageEntityUrl and isinstance(entity, MessageEntityUrl):
        return True
    if MessageEntityTextUrl and isinstance(entity, MessageEntityTextUrl):
        return True
    # Do not depend on optional Telethon entity imports for these two
    # Telegram-specific clickable mention types.
    return entity.__class__.__name__ in {
        "MessageEntityMention",
        "MessageEntityMentionName",
    }


def _remove_link_entities(entities) -> List[Any]:
    """Preserve formatting while removing every clickable-link entity."""
    return [entity for entity in (entities or []) if not _is_link_entity(entity)]


def _apply_replace(text: str, pairs: List[dict]) -> str:
    if not text or not pairs:
        return text
    out = text
    for p in pairs:
        if not isinstance(p, dict):
            continue
        src = str(p.get("from", "") or "")
        dst = str(p.get("to", "") or "")
        if not src:
            continue
        out = out.replace(src, dst)
    return out


def _apply_cut(text: str, cut_rule) -> str:
    if not text or not cut_rule:
        return text
    if isinstance(cut_rule, str):
        rules = [cut_rule]
    else:
        rules = [r for r in (cut_rule or []) if r]
    out = text
    for rule in rules:
        if not rule:
            continue
        if "|" in rule:
            start, end = rule.split("|", 1)
        else:
            start, end = "", rule
        if start:
            idx = out.find(start)
            if idx >= 0:
                out = out[idx + len(start) :]
        if end:
            idx = out.find(end)
            if idx >= 0:
                out = out[:idx]
    return out


def _clone_entity(ent, offset: int, length: int):
    try:
        data = dict(getattr(ent, "__dict__", {}) or {})
        data.pop("offset", None)
        data.pop("length", None)
        if MessageEntityBlockquote and isinstance(ent, MessageEntityBlockquote):
            data.setdefault("collapsed", bool(getattr(ent, "collapsed", False)))
        return ent.__class__(offset=offset, length=length, **data)
    except Exception:
        try:
            if MessageEntityBlockquote and isinstance(ent, MessageEntityBlockquote):
                return ent.__class__(
                    offset=offset, length=length, collapsed=bool(getattr(ent, "collapsed", False))
                )
            return ent.__class__(offset=offset, length=length)
        except Exception:
            return None


def _apply_cut_with_entities(text: str, entities, cut_rule) -> tuple[str, List[Any]]:
    if not text or not cut_rule:
        return text, list(entities or [])
    if isinstance(cut_rule, str):
        rules = [cut_rule]
    else:
        rules = [r for r in (cut_rule or []) if r]
    out_text = text
    out_entities = list(entities or [])
    for rule in rules:
        if not rule:
            continue
        if "|" in rule:
            start, end = rule.split("|", 1)
        else:
            start, end = "", rule
        start_idx = 0
        end_idx = len(out_text)
        if start:
            idx = out_text.find(start)
            if idx >= 0:
                start_idx = idx + len(start)
        if end:
            idx = out_text.find(end, start_idx)
            if idx >= 0:
                end_idx = idx
        if start_idx == 0 and end_idx == len(out_text):
            continue
        new_text = out_text[start_idx:end_idx]
        new_entities = []
        for ent in out_entities:
            ent_start = getattr(ent, "offset", 0)
            ent_len = getattr(ent, "length", 0)
            ent_end = ent_start + ent_len
            # overlap with slice [start_idx, end_idx)
            overlap_start = max(ent_start, start_idx)
            overlap_end = min(ent_end, end_idx)
            if overlap_start >= overlap_end:
                continue
            new_offset = overlap_start - start_idx
            new_length = overlap_end - overlap_start
            cloned = _clone_entity(ent, new_offset, new_length)
            if cloned is not None:
                new_entities.append(cloned)
        out_text = new_text
        out_entities = new_entities
    return out_text, out_entities


def _process_text(text: str, rule: dict) -> str:
    if text is None:
        return text
    t = text
    include_words = rule.get("include_words") or []
    block_words = rule.get("block_words") or []
    if include_words:
        if not any(w and w in t for w in include_words):
            return ""
    if block_words:
        if any(w and w in t for w in block_words):
            if DEBUG_FORWARD:
                hit = next((w for w in block_words if w and w in t), "")
                rname = str(rule.get("name", "") or "")
                print(f"⛔ 跳过: 命中屏蔽词 {hit} (rule={rname})")
            return ""
    t = _apply_replace(t, rule.get("replace_words") or [])
    t = _apply_cut(t, rule.get("cut_words", ""))
    if rule.get("clear_links"):
        t = _clear_links(t)
    suffix = str(rule.get("suffix", "") or "")
    if suffix:
        t = _join_with_suffix(t, suffix)
    if t == "" and not include_words and not block_words and not rule.get("clear_links") and not rule.get("cut_words") and not rule.get("replace_words") and not suffix:
        return None
    return t


def _process_text_with_entities(text: str, rule: dict, entities) -> tuple[str, List[Any]]:
    if text is None:
        return text, []
    t = text
    original_entities = list(entities or [])
    include_words = rule.get("include_words") or []
    block_words = rule.get("block_words") or []
    if include_words:
        if not any(w and w in t for w in include_words):
            return "", []
    if block_words:
        if any(w and w in t for w in block_words):
            if DEBUG_FORWARD:
                hit = next((w for w in block_words if w and w in t), "")
                rname = str(rule.get("name", "") or "")
                print(f"⛔ 跳过: 命中屏蔽词 {hit} (rule={rname})")
            return "", []
    if rule.get("replace_words") or rule.get("clear_links"):
        processed = _process_text(t, rule)
        if processed is None:
            return None, []
        # A text-link label has no URL in ``text``.  Its text can therefore be
        # unchanged after clear-links processing, but its entity must still be
        # removed or Telegram will keep the label clickable.
        if processed == t:
            new_entities = list(entities or [])
        else:
            new_entities = _remap_entities_by_diff(t, processed, entities)
        if rule.get("clear_links"):
            new_entities = _remove_link_entities(new_entities)
        if processed is not None:
            processed, new_entities = _truncate_with_entities(
                processed, new_entities, max_len=len(processed)
            )
        return processed, new_entities
    if rule.get("cut_words"):
        t, entities = _apply_cut_with_entities(t, entities, rule.get("cut_words", ""))
    suffix = str(rule.get("suffix", "") or "")
    if suffix:
        t = _join_with_suffix(t, suffix)
    if t == text and original_entities:
        return t, original_entities
    if t == "" and not include_words and not block_words and not rule.get("cut_words") and not suffix:
        return None, []
    return t, list(entities or [])


def _needs_processing(rule: dict) -> bool:
    return any(
        [
            rule.get("include_words"),
            rule.get("block_words"),
            rule.get("replace_words"),
            rule.get("cut_words"),
            rule.get("clear_links"),
            rule.get("suffix"),
        ]
    )


def _get_message_text(msg) -> str:
    if msg is None:
        return ""
    for attr in ("message", "raw_text", "text"):
        val = getattr(msg, attr, None)
        if isinstance(val, str) and val != "":
            return val
    return ""


def _has_fold_entities(entities) -> bool:
    if not entities:
        return False
    for ent in entities:
        if MessageEntityBlockquote and isinstance(ent, MessageEntityBlockquote):
            return True
        if MessageEntitySpoiler and isinstance(ent, MessageEntitySpoiler):
            return True
    return False


def _format_entities(entities) -> str:
    if not entities:
        return "[]"
    out = []
    for ent in entities:
        try:
            etype = ent.__class__.__name__
            off = int(getattr(ent, "offset", 0))
            length = int(getattr(ent, "length", 0))
            extra = ""
            if etype == "MessageEntityBlockquote":
                extra = f", collapsed={bool(getattr(ent, 'collapsed', False))}"
            out.append(f"{etype}(offset={off}, length={length}{extra})")
        except Exception:
            out.append(repr(ent))
    return "[" + ", ".join(out) + "]"


def _debug_print_fold_compare(kind: str, raw_text: str, raw_entities, processed_text: str, processed_entities):
    if not DEBUG_FORWARD:
        return
    print("🔎 折叠块对比开始")
    print(f"类型: {kind}")
    print(f"原内容: {raw_text!r}")
    print(f"原格式: {_format_entities(raw_entities)}")
    print(f"转发内容: {processed_text!r}")
    print(f"转发格式: {_format_entities(processed_entities)}")
    print("🔎 折叠块对比结束")


def _build_offset_map_by_diff(old_text: str, new_text: str) -> List[Any]:
    if old_text is None or new_text is None:
        return []
    mapping = [None] * len(old_text)
    matcher = difflib.SequenceMatcher(None, old_text, new_text, autojunk=False)
    for tag, a1, a2, b1, b2 in matcher.get_opcodes():
        if tag == "equal":
            for i in range(a2 - a1):
                mapping[a1 + i] = b1 + i
        elif tag == "replace":
            overlap = min(a2 - a1, b2 - b1)
            for i in range(overlap):
                mapping[a1 + i] = b1 + i
        # delete/insert -> no direct mapping for removed/added chars
    return mapping


def _remap_entities_by_diff(old_text: str, new_text: str, entities) -> List[Any]:
    if not entities:
        return []
    mapping = _build_offset_map_by_diff(old_text or "", new_text or "")
    if not mapping:
        return []
    new_entities = []
    new_len = len(new_text or "")
    for ent in entities:
        try:
            start = int(getattr(ent, "offset", 0))
            length = int(getattr(ent, "length", 0))
        except Exception:
            continue
        if length <= 0:
            continue
        if start < 0:
            start = 0
        end = start + length
        if end > len(mapping):
            end = len(mapping)
        if start >= end:
            continue
        mapped = [m for m in mapping[start:end] if m is not None]
        if not mapped:
            continue
        new_start = min(mapped)
        new_end = max(mapped) + 1
        if new_start < 0:
            new_start = 0
        if new_end > new_len:
            new_end = new_len
        new_length = new_end - new_start
        if new_length <= 0:
            continue
        cloned = _clone_entity(ent, new_start, new_length)
        if cloned is not None:
            new_entities.append(cloned)
    try:
        new_entities.sort(key=lambda e: int(getattr(e, "offset", 0)))
    except Exception:
        pass
    return new_entities


def _has_url(text: str, entities) -> bool:
    if entities:
        for ent in entities:
            if MessageEntityUrl and isinstance(ent, MessageEntityUrl):
                return True
            if MessageEntityTextUrl and isinstance(ent, MessageEntityTextUrl):
                return True
    if text:
        return bool(re.search(r"https?://\S+|t\.me/\S+", text, flags=re.I))
    return False


def _merge_ranges(ranges: List[tuple]) -> List[tuple]:
    if not ranges:
        return []
    ranges = sorted(ranges, key=lambda r: r[0])
    merged = [ranges[0]]
    for start, end in ranges[1:]:
        last_start, last_end = merged[-1]
        if start <= last_end:
            merged[-1] = (last_start, max(last_end, end))
        else:
            merged.append((start, end))
    return merged


def _get_protected_ranges(entities) -> List[tuple]:
    ranges = []
    if not entities:
        return ranges
    for ent in entities:
        if MessageEntityBlockquote and isinstance(ent, MessageEntityBlockquote):
            ranges.append((int(ent.offset), int(ent.offset + ent.length)))
        if MessageEntitySpoiler and isinstance(ent, MessageEntitySpoiler):
            ranges.append((int(ent.offset), int(ent.offset + ent.length)))
    return _merge_ranges(ranges)


def _strip_ranges(text: str, ranges: List[tuple]) -> str:
    if not ranges:
        return text
    out = []
    last = 0
    for start, end in ranges:
        out.append(text[last:start])
        last = end
    out.append(text[last:])
    return "".join(out)


def _process_text_preserve_folds(text: str, rule: dict, entities) -> tuple[str, List[Any]]:
    if text is None:
        return text, []
    original_text = text
    cut_rule = rule.get("cut_words", "")
    did_cut = False
    if cut_rule:
        text, entities = _apply_cut_with_entities(text, entities, cut_rule)
        original_text = text
        did_cut = True
    protected = _get_protected_ranges(entities)
    check_text = _strip_ranges(text, protected)
    include_words = rule.get("include_words") or []
    block_words = rule.get("block_words") or []
    if include_words:
        if not any(w and w in check_text for w in include_words):
            return "", []
    if block_words:
        if any(w and w in check_text for w in block_words):
            return "", []

    new_parts = []
    cursor = 0
    for start, end in protected:
        # unprotected
        if cursor < start:
            seg = text[cursor:start]
            seg = _apply_replace(seg, rule.get("replace_words") or [])
            if not did_cut:
                seg = _apply_cut(seg, cut_rule)
            if rule.get("clear_links"):
                seg = _clear_links(seg)
            new_parts.append(seg)
        # Protected (fold/spoiler) text still needs link removal. Otherwise a
        # URL inside a quote/spoiler survives the rule and Telegram recreates
        # it as a clickable URL on delivery.
        protected_text = text[start:end]
        protected_text = _apply_replace(protected_text, rule.get("replace_words") or [])
        if not did_cut:
            protected_text = _apply_cut(protected_text, cut_rule)
        if rule.get("clear_links"):
            protected_text = _clear_links(protected_text)
        new_parts.append(protected_text)
        cursor = end
    # tail
    if cursor < len(text):
        seg = text[cursor:]
        seg = _apply_replace(seg, rule.get("replace_words") or [])
        if not did_cut:
            seg = _apply_cut(seg, cut_rule)
        if rule.get("clear_links"):
            seg = _clear_links(seg)
        new_parts.append(seg)
    t = "".join(new_parts)
    suffix = str(rule.get("suffix", "") or "")
    if suffix:
        t = _join_with_suffix(t, suffix)
    if t == "" and not include_words and not block_words and not rule.get("clear_links") and not rule.get("cut_words") and not rule.get("replace_words") and not suffix:
        return None, []
    new_entities = _remap_entities_by_diff(original_text, t, entities)
    if rule.get("clear_links"):
        new_entities = _remove_link_entities(new_entities)
    if t is not None:
        t, new_entities = _truncate_with_entities(t, new_entities, max_len=len(t))
    return t, new_entities


def _truncate_with_entities(text: str, entities, max_len: int = 1024) -> tuple[str, List[Any]]:
    if text is None:
        return text, entities or []
    if len(text) <= max_len:
        return text, entities or []
    t = text[:max_len]
    new_entities = []
    if entities:
        for ent in entities:
            try:
                off = int(ent.offset)
                length = int(ent.length)
            except Exception:
                continue
            if off >= max_len:
                continue
            if off + length > max_len:
                length = max_len - off
            # rebuild entity with truncated length
            try:
                if isinstance(ent, MessageEntityBlockquote):
                    new_entities.append(
                        ent.__class__(
                            offset=off,
                            length=length,
                            collapsed=bool(getattr(ent, "collapsed", False)),
                        )
                    )
                else:
                    new_entities.append(ent.__class__(offset=off, length=length))
            except Exception:
                pass
    return t, new_entities


def _parse_speed(value: str) -> float:
    if not value:
        return 0.5
    v = str(value).strip().lower()
    try:
        if v.endswith("ms"):
            return max(0.05, float(v[:-2]) / 1000.0)
        return max(0.05, float(v))
    except Exception:
        return 0.5


def _load_history_state() -> dict:
    data = load_json(HISTORY_STATE_FILE)
    if not isinstance(data, dict):
        data = {}
    data.setdefault("keys", {})
    data.setdefault("message_maps", {})
    return data


def _save_history_state(data: dict):
    save_json(HISTORY_STATE_FILE, data)


def _recent_ids_for_key(state: dict, key: str) -> List[int]:
    keys = state.get("keys", {})
    record = keys.get(key, {})
    ids = record.get("recent_ids", [])
    return ids if isinstance(ids, list) else []


def _append_recent_id(state: dict, key: str, msg_id: int, max_keep: int = 500):
    keys = state.setdefault("keys", {})
    record = keys.setdefault(key, {})
    ids = record.get("recent_ids", [])
    if not isinstance(ids, list):
        ids = []
    ids.append(int(msg_id))
    if len(ids) > max_keep:
        ids = ids[-max_keep:]
    record["recent_ids"] = ids
    keys[key] = record


def _get_history_max_id(state: dict, key: str) -> int:
    keys = state.get("keys", {})
    record = keys.get(key, {})
    try:
        return int(record.get("history_max_id", 0))
    except Exception:
        return 0


def _set_history_max_id(state: dict, key: str, msg_id: int):
    keys = state.setdefault("keys", {})
    record = keys.setdefault(key, {})
    try:
        current = int(record.get("history_max_id", 0))
    except Exception:
        current = 0
    if int(msg_id) > current:
        record["history_max_id"] = int(msg_id)
    keys[key] = record


def _history_daily_limit(rule: dict) -> int:
    try:
        return max(0, int((rule or {}).get("history_daily_limit", 0) or 0))
    except (TypeError, ValueError):
        return 0


def _history_daily_sent_count(state: dict, key: str) -> int:
    today = time.strftime("%Y-%m-%d", time.localtime())
    counters = state.setdefault("history_daily_counts", {})
    record = counters.get(key)
    if not isinstance(record, dict) or record.get("date") != today:
        record = {"date": today, "count": 0}
        counters[key] = record
    try:
        return max(0, int(record.get("count", 0) or 0))
    except (TypeError, ValueError):
        record["count"] = 0
        return 0


def _increment_history_daily_sent_count(state: dict, key: str) -> int:
    count = _history_daily_sent_count(state, key) + 1
    state["history_daily_counts"][key]["count"] = count
    return count


def _switch_completed_history_rule_to_listen(req: dict) -> None:
    """Turn a completed historical rule into live listening when requested."""
    if not bool((req or {}).get("auto_listen_on_complete", True)):
        return
    user_id = str((req or {}).get("user_id", "") or "")
    try:
        rule_index = int((req or {}).get("rule_index", -1))
    except (TypeError, ValueError):
        return
    if not user_id or rule_index < 0:
        return
    data = load_json(FORWARD_USER_CONFIG_FILE)
    users = data.get("users", {}) if isinstance(data, dict) else {}
    user_config = users.get(user_id) if isinstance(users, dict) else None
    rules = user_config.get("forward_rules") if isinstance(user_config, dict) else None
    if not isinstance(rules, list) or rule_index >= len(rules):
        return
    rule = rules[rule_index]
    if not isinstance(rule, dict) or str(rule.get("mode", "listen") or "listen").lower() == "listen":
        return
    rule["mode"] = "listen"
    save_json(FORWARD_USER_CONFIG_FILE, data)


def _rule_message_map_key(session_name: str, source_id, target_id, rule: dict) -> str:
    """Build a stable mapping key for one source/target/rule combination."""
    try:
        payload = json.dumps(rule or {}, ensure_ascii=False, sort_keys=True, default=str)
    except Exception:
        payload = repr(rule)
    digest = hashlib.sha1(payload.encode("utf-8")).hexdigest()[:16]
    return f"{session_name}:{source_id}:{target_id}:{digest}"


def _sent_message_ids(result, *, first_only: bool = False) -> list[int]:
    """Extract destination message IDs from Telethon send return values."""
    if result is None:
        return []
    values = result if isinstance(result, (list, tuple)) else [result]
    message_ids = []
    for value in values:
        try:
            message_id = int(getattr(value, "id", value))
        except (TypeError, ValueError):
            continue
        if message_id > 0 and message_id not in message_ids:
            message_ids.append(message_id)
    return message_ids[:1] if first_only else message_ids


def _record_message_mapping(
    state: dict,
    mapping_key: str,
    source_message_id: int,
    sent_result,
    *,
    first_only: bool = False,
    max_keep: int = 2000,
) -> None:
    """Remember the destination post(s) needed to sync a later source edit."""
    target_ids = _sent_message_ids(sent_result, first_only=first_only)
    if not target_ids:
        return
    maps = state.setdefault("message_maps", {})
    record = maps.setdefault(mapping_key, {})
    messages = record.setdefault("messages", {})
    source_key = str(int(source_message_id))
    current = messages.get(source_key, [])
    if not isinstance(current, list):
        current = []
    current = [int(item) for item in current if str(item).lstrip("-").isdigit()]
    for target_id in target_ids:
        if target_id not in current:
            current.append(target_id)
    messages[source_key] = current[-10:]
    # Dict insertion order lets us trim old source mappings cheaply.
    while len(messages) > max_keep:
        messages.pop(next(iter(messages)))
    record["messages"] = messages
    maps[mapping_key] = record


def _mapped_target_message_ids(state: dict, mapping_key: str, source_message_id: int) -> list[int]:
    record = (state.get("message_maps", {}) or {}).get(mapping_key, {})
    messages = record.get("messages", {}) if isinstance(record, dict) else {}
    target_ids = messages.get(str(int(source_message_id)), []) if isinstance(messages, dict) else []
    result = []
    for value in target_ids if isinstance(target_ids, list) else []:
        try:
            message_id = int(value)
        except (TypeError, ValueError):
            continue
        if message_id > 0 and message_id not in result:
            result.append(message_id)
    return result


async def _edit_message_safe(client, target_id, message_id: int, text: str, *, entities=None):
    """Edit a copied text or media caption while preserving entities when possible."""
    normalized = _normalize_entities(entities)
    try:
        html_payload = _html_with_inline_links(text, normalized)
        if html_payload:
            return await client.edit_message(
                target_id,
                message_id,
                html_payload,
                parse_mode="html",
                link_preview=False,
            )
        if normalized:
            return await client.edit_message(
                target_id,
                message_id,
                text or "",
                formatting_entities=normalized,
            )
        return await client.edit_message(target_id, message_id, text or "")
    except TypeError as exc:
        if normalized and _is_subscripted_generics_error(exc):
            return await client.edit_message(target_id, message_id, text or "")
        raise


def _render_rule_text(message, rule: dict):
    """Return the edited text/caption as it should appear under one rule.

    ``None`` means the edit should not be synced: it no longer matches the
    rule, or processing removed it. Existing target posts are intentionally
    left untouched rather than deleted automatically.
    """
    raw_text = _get_message_text(message)
    if not _match_filter(message, rule.get("filter", "all")):
        return None
    if _has_fold_entities(message.entities):
        processed_text, processed_entities = _process_text_preserve_folds(
            raw_text, rule, message.entities
        )
    elif message.entities:
        processed_text, processed_entities = _process_text_with_entities(
            raw_text, rule, message.entities
        )
    else:
        processed_text = _process_text(raw_text, rule)
        processed_entities = None

    if rule.get("skip_links") and _has_link(processed_text or "", processed_entities):
        return None
    if processed_text == "":
        if not getattr(message, "media", None) or raw_text:
            return None
    if processed_text is None:
        if not getattr(message, "media", None):
            return None
        processed_text = ""

    if _needs_processing(rule):
        return processed_text or "", processed_entities
    return raw_text or "", getattr(message, "entities", None)


FORWARD_USER_CONFIG_FILE = "config_data/forward_config_users_telethon.json"


def _collect_rules() -> Dict[str, List[dict]]:
    owners = _load_session_owners()
    user_config = load_json(FORWARD_USER_CONFIG_FILE)
    if not isinstance(user_config, dict):
        return {}
    users = user_config.get("users", {})
    if not isinstance(users, dict):
        return {}

    result: Dict[str, List[dict]] = {}
    for user_id, ucfg in users.items():
        if not isinstance(ucfg, dict):
            continue
        rules = ucfg.get("forward_rules")
        if not isinstance(rules, list):
            continue
        username = str(ucfg.get("username", "") or "").lstrip("@").lower()
        if not _can_use_rule(str(user_id), username):
            continue
        for rule in rules:
            if not isinstance(rule, dict):
                continue
            if not bool(rule.get("enabled", True)):
                continue
            if str(rule.get("mode", "listen") or "listen").lower() != "listen":
                continue
            session_name = str(rule.get("session_name", "") or "").strip()
            if not session_name:
                continue
            if is_shared_session_name(session_name) and not is_super_admin(user_id):
                continue
            if not _is_owner_for_session(owners, session_name, str(user_id), username):
                continue
            result.setdefault(session_name, []).append(rule)
    return result


async def _ensure_client(
    bot_name: str,
    session_name: str,
    api_id: int,
    api_hash: str,
    *,
    allow_shared_session: bool = False,
):
    """Return one connected client without concurrent SQLite session opens."""
    key = (str(bot_name or ""), str(session_name or ""))
    lock = CLIENT_INIT_LOCKS.setdefault(key, asyncio.Lock())
    async with lock:
        for attempt in range(3):
            try:
                return await _ensure_client_unlocked(
                    bot_name,
                    session_name,
                    api_id,
                    api_hash,
                    allow_shared_session=allow_shared_session,
                )
            except sqlite3.OperationalError as exc:
                if "locked" not in str(exc).lower() or attempt >= 2:
                    raise
                delay = 0.5 * (attempt + 1)
                print(
                    f"⚠️ 协议号 session 正被占用，{delay:.1f} 秒后重试 "
                    f"session={session_name}"
                )
                await asyncio.sleep(delay)


async def _ensure_client_unlocked(
    bot_name: str,
    session_name: str,
    api_id: int,
    api_hash: str,
    *,
    allow_shared_session: bool = False,
):
    per_bot_clients = SESSION_CLIENTS_BY_BOT.setdefault(bot_name, {})
    client = per_bot_clients.get(session_name)
    if client:
        return client
    # The shared ``main`` session remains unavailable to forwarding rules,
    # but it may explicitly opt into protocol AI replies.  It is only allowed
    # here when _refresh_sessions found an enabled AI group for it.
    if is_shared_session_name(session_name) and not allow_shared_session:
        return None
    base = get_sessions_dir_by_bot(bot_name, session_name)
    os.makedirs(base, exist_ok=True)
    session_path = os.path.join(base, session_name)
    client = TelegramClient(session_path, api_id, api_hash)
    await client.connect()
    if not await client.is_user_authorized():
        await client.disconnect()
        return None
    if DEBUG_FORWARD:
        print(f"✅ 协议号监听已启动: {session_name}")

    # ``events.Album`` is convenient but can be missed while Telegram is
    # catching up updates.  Buffer the regular NewMessage updates as a
    # fallback.  The same key is claimed by the Album handler below, so a
    # healthy Album event and this fallback can never forward an album twice.
    pending_albums: Dict[tuple, dict] = {}
    handled_albums: Dict[tuple, float] = {}

    def _album_key(chat_id, grouped_id):
        return (int(chat_id), int(grouped_id))

    def _claim_album(chat_id, grouped_id) -> bool:
        now = asyncio.get_running_loop().time()
        for key, handled_at in list(handled_albums.items()):
            if now - handled_at > ALBUM_DEDUP_TTL_SECONDS:
                handled_albums.pop(key, None)
        key = _album_key(chat_id, grouped_id)
        if key in handled_albums:
            return False
        handled_albums[key] = now
        return True

    def _queue_album_fallback(event, message, chat_id) -> None:
        grouped_id = getattr(message, "grouped_id", None)
        if not grouped_id:
            return
        key = _album_key(chat_id, grouped_id)
        entry = pending_albums.setdefault(
            key,
            {"messages": {}, "out": False, "revision": 0},
        )
        entry["messages"][int(message.id)] = message
        entry["out"] = bool(entry["out"] or getattr(event, "out", False) or getattr(message, "out", False))
        entry["revision"] = int(entry["revision"]) + 1
        revision = entry["revision"]

        async def _flush_fallback() -> None:
            await asyncio.sleep(ALBUM_FALLBACK_DELAY_SECONDS)
            current = pending_albums.get(key)
            if not current or int(current.get("revision", 0)) != revision:
                return
            pending_albums.pop(key, None)
            messages = [current["messages"][message_id] for message_id in sorted(current["messages"])]
            # Use the canonical album handler, including all filters and the
            # deduplication claim, instead of duplicating its forwarding logic.
            await _on_album(
                SimpleNamespace(
                    is_channel=True,
                    is_group=False,
                    chat_id=chat_id,
                    messages=messages,
                    out=bool(current.get("out", False)),
                ),
                already_settled=True,
            )

        asyncio.create_task(
            _flush_fallback(),
            name=f"telethon-album-fallback:{session_name}:{chat_id}:{grouped_id}",
        )

    @client.on(events.NewMessage)
    async def _on_message(event):
        if not getattr(event, "is_channel", False) or getattr(event, "is_group", False):
            return
        rules = SESSION_RULES_BY_BOT.get(bot_name, {}).get(session_name, [])
        if not rules:
            return
        chat_id = getattr(event, "chat_id", None)
        if chat_id is None:
            return
        message = event.message
        if getattr(message, "grouped_id", None):
            _queue_album_fallback(event, message, chat_id)
            # The normal Album callback processes the complete group; the
            # fallback above covers the rare case in which it never arrives.
            return
        if DEBUG_FORWARD:
            print(f"📥 监听到频道消息: session={session_name} source={chat_id}")
        state = _load_history_state()
        state_changed = False
        for rule in rules:
            sources = set(rule.get("sources", []) or [])
            if sources and int(chat_id) not in sources:
                if DEBUG_FORWARD:
                    print("⛔ 跳过: 不在来源频道")
                continue
            print(
                "📥 命中频道监听规则: "
                f"session={session_name} source={chat_id} message={getattr(message, 'id', '?')} "
                f"out={bool(getattr(event, 'out', False))}"
            )
            if getattr(event, "out", False) and not bool(rule.get("listen_outgoing", True)):
                if DEBUG_FORWARD:
                    print("⛔ 跳过: 未开启监听自己发帖")
                continue
            if not _match_filter(message, rule.get("filter", "all")):
                if DEBUG_FORWARD:
                    print("⛔ 跳过: 类型过滤不匹配")
                continue
            targets = rule.get("targets", []) or []
            raw_text = _get_message_text(message)
            if _has_fold_entities(message.entities):
                processed_text, processed_entities = _process_text_preserve_folds(
                    raw_text, rule, message.entities
                )
                _debug_print_fold_compare(
                    "单条",
                    raw_text,
                    message.entities,
                    processed_text,
                    processed_entities,
                )
            else:
                if message.entities:
                    processed_text, processed_entities = _process_text_with_entities(
                        raw_text, rule, message.entities
                    )
                else:
                    processed_text = _process_text(raw_text, rule)
                    processed_entities = None
            if rule.get("skip_links") and _has_link(
                processed_text or "", processed_entities
            ):
                if DEBUG_FORWARD:
                    print("⛔ 跳过: 含链接或屏蔽域名")
                continue
            if processed_text == "":
                # If there's media but no text, still forward the media-only message.
                if not message.media or raw_text:
                    if DEBUG_FORWARD:
                        print("⛔ 跳过: 过滤后文本为空")
                    continue
            if processed_text is None:
                if not message.media:
                    if DEBUG_FORWARD:
                        print("⛔ 跳过: 无文本且无媒体")
                    continue
                processed_text = ""
            submission_bot = _submission_bot_username(rule)
            if submission_bot:
                try:
                    await _forward_to_submission_bot(client, submission_bot, message)
                    print(
                        f"✅ 已转发至投稿机器人: session={session_name} "
                        f"source={chat_id} message={getattr(message, 'id', '?')} -> @{submission_bot}"
                    )
                except Exception as e:
                    print(f"⚠️ 协议号投稿转发失败: {e} (来源: {chat_id} → @{submission_bot})")
                # 投稿机器人负责后续格式化和发布；不能再同时按 targets
                # 直接克隆，否则一条源消息会发布两遍。
                targets = []

            apply_processing = _needs_processing(rule)
            for target_id in targets:
                key = f"{session_name}:{chat_id}:{target_id}"
                mapping_key = _rule_message_map_key(session_name, chat_id, target_id, rule)
                try:
                    if message.media:
                        if apply_processing:
                            if processed_text and len(processed_text) > 1024:
                                # 方案1/3：单条文本（若文本里有链接，Telegram 会出预览）
                                sent_result = await _send_message_safe(
                                    client,
                                    target_id,
                                    processed_text,
                                    entities=processed_entities,
                                )
                            else:
                                sent_result = await _send_message_safe(
                                    client,
                                    target_id,
                                    processed_text or "",
                                    file=message.media,
                                    entities=processed_entities,
                                )
                        else:
                            if raw_text and len(raw_text) > 1024:
                                sent_result = await _send_message_safe(
                                    client,
                                    target_id,
                                    raw_text,
                                    entities=message.entities,
                                )
                            else:
                                sent_result = await _send_message_safe(
                                    client,
                                    target_id,
                                    raw_text,
                                    file=message.media,
                                    entities=message.entities,
                                )
                    else:
                        if apply_processing:
                            sent_result = await _send_message_safe(
                                client,
                                target_id,
                                processed_text,
                                entities=processed_entities,
                            )
                        else:
                            sent_result = await _send_message_safe(
                                client,
                                target_id,
                                raw_text,
                                entities=message.entities,
                            )
                    _record_message_mapping(
                        state,
                        mapping_key,
                        int(message.id),
                        sent_result,
                    )
                    _append_recent_id(state, key, int(message.id))
                    _set_history_max_id(state, key, int(message.id))
                    state_changed = True
                    if DEBUG_FORWARD:
                        print(f"✅ 已转发: session={session_name} {chat_id} -> {target_id}")
                except Exception as e:
                    # 优先保留格式：caption 超长时不拆分，直接失败
                    print(f"⚠️ 协议号转发失败: {e} (来源: {chat_id} → 目标: {target_id})")
        if state_changed:
            _save_history_state(state)

    @client.on(events.MessageEdited)
    async def _on_message_edited(event):
        """Synchronize text/caption edits for posts forwarded after this release.

        Source-to-target IDs are recorded at initial forwarding time. Posts sent
        before that have no mapping and are deliberately ignored rather than
        risking an edit to the wrong destination message.
        """
        if getattr(event, "out", False):
            return
        if not getattr(event, "is_channel", False) or getattr(event, "is_group", False):
            return
        message = getattr(event, "message", None)
        chat_id = getattr(event, "chat_id", None)
        if not message or chat_id is None or not getattr(message, "id", None):
            return
        rules = SESSION_RULES_BY_BOT.get(bot_name, {}).get(session_name, [])
        if not rules:
            return

        state = _load_history_state()
        for rule in rules:
            sources = set(rule.get("sources", []) or [])
            if sources and int(chat_id) not in sources:
                continue
            for target_id in rule.get("targets", []) or []:
                mapping_key = _rule_message_map_key(session_name, chat_id, target_id, rule)
                target_message_ids = _mapped_target_message_ids(
                    state, mapping_key, int(message.id)
                )
                if not target_message_ids:
                    continue

                rendered = _render_rule_text(message, rule)
                if rendered is None:
                    if DEBUG_FORWARD:
                        print(
                            f"⛔ 编辑未同步：编辑内容不再满足规则 "
                            f"(session={session_name} source={chat_id} message={message.id})"
                        )
                    continue
                text, entities = rendered
                for target_message_id in target_message_ids:
                    try:
                        await _edit_message_safe(
                            client,
                            target_id,
                            target_message_id,
                            text,
                            entities=entities,
                        )
                        if DEBUG_FORWARD:
                            print(
                                f"✏️ 已同步频道编辑: session={session_name} "
                                f"{chat_id}/{message.id} -> {target_id}/{target_message_id}"
                            )
                    except Exception as exc:
                        # Telethon variants use both “message is not modified”
                        # and “content of the message was not modified” for an
                        # idempotent edit.  Neither indicates a sync failure.
                        if "not modified" not in str(exc).lower():
                            print(
                                f"⚠️ 同步频道编辑失败: {exc} "
                                f"(来源: {chat_id}/{message.id} → 目标: {target_id}/{target_message_id})"
                            )


    @client.on(events.Album)
    async def _on_album(event, *, already_settled: bool = False):
        if not getattr(event, "is_channel", False) or getattr(event, "is_group", False):
            return
        rules = SESSION_RULES_BY_BOT.get(bot_name, {}).get(session_name, [])
        if not rules:
            return
        chat_id = getattr(event, "chat_id", None)
        if chat_id is None:
            return
        messages = event.messages or []
        if not messages:
            return
        grouped_id = getattr(event, "grouped_id", None) or getattr(messages[0], "grouped_id", None)
        if grouped_id:
            if not already_settled:
                await asyncio.sleep(ALBUM_SETTLE_DELAY_SECONDS)
            messages = await _complete_album_messages(client, chat_id, grouped_id, messages)
            if not messages or not _claim_album(chat_id, grouped_id):
                return
        if DEBUG_FORWARD:
            print(f"📥 监听到频道消息: session={session_name} source={chat_id} (相册)")

        caption_msg = None
        for m in messages:
            if m.message:
                caption_msg = m
                break
        if caption_msg is None:
            caption_msg = messages[0]
        raw_caption = _get_message_text(caption_msg)
        files = [m.media for m in messages if m.media]

        album_outgoing = _album_event_is_outgoing(event, messages)
        state = _load_history_state()
        state_changed = False
        for rule in rules:
            sources = set(rule.get("sources", []) or [])
            if sources and int(chat_id) not in sources:
                if DEBUG_FORWARD:
                    print("⛔ 跳过(相册): 不在来源频道")
                continue
            print(
                "📥 命中频道监听规则（相册）: "
                f"session={session_name} source={chat_id} messages={len(messages)} "
                f"out={album_outgoing}"
            )
            if album_outgoing and not bool(rule.get("listen_outgoing", True)):
                if DEBUG_FORWARD:
                    print("⛔ 跳过(相册): 未开启监听自己发帖")
                continue
            if not _match_filter(caption_msg, rule.get("filter", "all")):
                if DEBUG_FORWARD:
                    print("⛔ 跳过(相册): 类型过滤不匹配")
                continue
            targets = rule.get("targets", []) or []
            if _has_fold_entities(caption_msg.entities):
                processed_caption, processed_caption_entities = _process_text_preserve_folds(
                    raw_caption, rule, caption_msg.entities
                )
                _debug_print_fold_compare(
                    "相册",
                    raw_caption,
                    caption_msg.entities,
                    processed_caption,
                    processed_caption_entities,
                )
            else:
                if caption_msg.entities:
                    processed_caption, processed_caption_entities = _process_text_with_entities(
                        raw_caption, rule, caption_msg.entities
                    )
                else:
                    processed_caption = _process_text(raw_caption, rule)
                    processed_caption_entities = None
            if rule.get("skip_links") and _has_link(
                processed_caption or "", processed_caption_entities
            ):
                if DEBUG_FORWARD:
                    print("⛔ 跳过(相册): 含链接或屏蔽域名")
                continue
            if processed_caption == "":
                # If there's media but no caption, still forward the album.
                if not files or raw_caption:
                    if DEBUG_FORWARD:
                        print("⛔ 跳过(相册): 过滤后文本为空")
                    continue
            submission_bot = _submission_bot_username(rule)
            if submission_bot:
                try:
                    await _forward_to_submission_bot(client, submission_bot, messages)
                    print(
                        f"✅ 已转发相册至投稿机器人: session={session_name} "
                        f"source={chat_id} -> @{submission_bot}"
                    )
                except Exception as e:
                    print(f"⚠️ 协议号相册投稿失败: {e} (来源: {chat_id} → @{submission_bot})")
                # Same route ownership as a single post: the submission bot
                # publishes the album, so do not clone it to targets again.
                targets = []

            apply_processing = _needs_processing(rule)
            if not files:
                if DEBUG_FORWARD:
                    print("⛔ 跳过(相册): 无媒体文件")
                continue
            for target_id in targets:
                key = f"{session_name}:{chat_id}:{target_id}"
                mapping_key = _rule_message_map_key(session_name, chat_id, target_id, rule)
                try:
                    if apply_processing:
                        if processed_caption and len(processed_caption) > 1024:
                            sent_result = await _send_message_safe(
                                client,
                                target_id,
                                processed_caption,
                                entities=processed_caption_entities,
                            )
                        else:
                            sent_result = await _send_album_with_caption(
                                client,
                                target_id,
                                files,
                                caption=processed_caption or "",
                                entities=processed_caption_entities,
                            )
                    else:
                        if raw_caption and len(raw_caption) > 1024:
                            sent_result = await _send_message_safe(
                                client,
                                target_id,
                                raw_caption,
                                entities=caption_msg.entities,
                            )
                        else:
                            sent_result = await _send_album_with_caption(
                                client,
                                target_id,
                                files,
                                caption=raw_caption,
                                entities=caption_msg.entities,
                            )
                    # Telegram stores an album caption on its first target item.
                    _record_message_mapping(
                        state,
                        mapping_key,
                        int(caption_msg.id),
                        sent_result,
                        first_only=True,
                    )
                    _append_recent_id(state, key, int(caption_msg.id))
                    _set_history_max_id(state, key, int(caption_msg.id))
                    state_changed = True
                    if DEBUG_FORWARD:
                        print(f"✅ 已转发: session={session_name} {chat_id} -> {target_id}")
                except Exception as e:
                    # 优先保留格式：caption 超长时不拆分，直接失败
                    print(f"⚠️ 协议号转发失败: {e} (来源: {chat_id} → 目标: {target_id})")
        if state_changed:
            _save_history_state(state)

    @client.on(events.NewMessage)
    async def _on_group_ai_reply(event):
        # Configuration is checked again by the handler so turning a group off
        # takes effect immediately; this listener exists only for sessions with
        # at least one enabled group.
        await handle_protocol_group_message(bot_name, session_name, client, event)

    # @client.on(events.NewMessage)
    # async def _on_group_inline(event):

    
        # if getattr(event, "out", False):
        #     return

        # # 只监听群
        # if not getattr(event, "is_group", False):
        #     return

        # # 消息内容
        # text = (getattr(event, "raw_text", None) or "").strip()

        # # 必须包含空格
        # if " " not in text:
        #     return

        # # 拆分：@bot query
        # parts = text.split(" ", 1)
        # if len(parts) < 2:
        #     return

        # # 第一部分必须是 @ 开头
        # if not parts[0].startswith("@"):
        #     return

        # # 机器人用户名
        # bot_username = parts[0][1:].strip()
        # if not bot_username:
        #     return

        # # query 内容
        # query = parts[1].strip()
        # if not query:
        #     return

        # chat_id = getattr(event, "chat_id", None)
        # if chat_id is None:
        #     return

        # print(
        #     f"🤖 群 inline 请求: session={session_name} chat_id={chat_id} bot=@{bot_username} query={query}",
        #     flush=True,
        # )

        # try:
        #     peer = await client.get_input_entity(chat_id)
        #     bot = await client.get_input_entity(bot_username)

        #     results = await client(
        #         GetInlineBotResultsRequest(
        #             bot=bot,
        #             peer=peer,
        #             query=query,
        #             offset="",
        #         )
        #     )
        #     if not getattr(results, "results", None):
        #         if DEBUG_FORWARD:
        #             print(f"没有 inline 结果: bot=@{bot_username} query={query}")
        #         return

        #     await client(
        #         SendInlineBotResultRequest(
        #             peer=peer,
        #             query_id=results.query_id,
        #             id=results.results[0].id,
        #         )
        #     )
        #     print(
        #         f"✅ 群 inline 发送成功: session={session_name} chat_id={chat_id} bot=@{bot_username}",
        #         flush=True,
        #     )
        # except Exception as e:
        #     print(f"⚠️ 群 inline 发送失败: {e} (session={session_name} chat_id={chat_id})")

    per_bot_clients[session_name] = client
    return client


def _publish_profiles_for_backup_transport() -> list[dict]:
    """Return channel-specific publish profiles used by backup mirroring.

    The root publish config is only the publication-channel registry. Backup
    settings are saved in ``publish_profiles/<target id>.json`` after an
    administrator opens a channel profile in the bot.
    """
    root = load_json(PUBLISH_CONFIG_FILE)
    if not isinstance(root, dict):
        return []
    targets = root.get("submission_targets")
    if not isinstance(targets, list):
        return [root]

    profiles = []
    for target in targets:
        if not isinstance(target, dict):
            continue
        try:
            profile_id = int(target.get("id"))
        except (TypeError, ValueError):
            continue
        profile = load_json(
            os.path.join("config_data", "publish_profiles", f"{profile_id}.json")
        )
        if isinstance(profile, dict) and profile:
            profiles.append(profile)
    # Old single-channel configurations may not have a profile file yet.
    return profiles or [root]


def _backup_transport_sessions() -> set[str]:
    """Return protocol accounts needed for every profile's backup transport."""
    sessions = set()
    for config in _publish_profiles_for_backup_transport():
        if not bool(config.get("backup_channel_use_telethon", False)):
            continue
        forward_session = str(
            config.get("backup_channel_forward_session")
            or config.get("backup_channel_session")
            or ""
        ).strip()
        listen_session = str(
            config.get("backup_channel_listen_session")
            or forward_session
            or ""
        ).strip()
        sessions.update(name for name in (listen_session, forward_session) if name)
    return sessions


def _discussion_mapping_session() -> str:
    """Return the default profile's protocol account for discussion mapping."""
    for config in _publish_profiles_for_backup_transport():
        if not bool(config.get("comment_forward_enabled", False)):
            continue
        return str(
            config.get("discussion_mapping_session")
            or config.get("backup_channel_session")
            or "main"
        ).strip()
    return ""


async def _refresh_sessions(app):
    bot_name = app.bot_data.get("name", "") or ""
    set_runtime_bot_name(bot_name)
    api_id, api_hash = _get_api_creds()
    if not api_id or not api_hash:
        set_protocol_submission_senders({})
        return
    rules_by_session = _collect_rules()
    bot_username = str(getattr(app.bot, "username", "") or "").strip().lstrip("@")
    # Only the active bot itself can receive its protocol-account submissions.
    # Keep this runtime-only value out of the persisted forwarding rule.
    if bot_username:
        rules_by_session = {
            session_name: [
                {
                    **rule,
                    **(
                        {"_submission_bot_username": bot_username}
                        if bool(rule.get("submit_to_bot", False))
                        else {}
                    ),
                }
                for rule in rules
            ]
            for session_name, rules in rules_by_session.items()
        }
    if DEBUG_FORWARD:
        if rules_by_session:
            summary = {k: len(v) for k, v in rules_by_session.items()}
            print(f"🧭 协议号规则刷新[{bot_name}]: {summary}")
        else:
            print(f"⚠️ 协议号规则为空[{bot_name}]")
    SESSION_RULES_BY_BOT[bot_name] = rules_by_session

    ai_sessions = get_enabled_sessions(bot_name)
    discussion_session = _discussion_mapping_session()
    active_sessions = set(rules_by_session.keys()) | ai_sessions | _backup_transport_sessions()
    if discussion_session:
        active_sessions.add(discussion_session)
    for session_name in active_sessions:
        was_running = session_name in SESSION_CLIENTS_BY_BOT.get(bot_name, {})
        client = await _ensure_client(
            bot_name,
            session_name,
            api_id,
            api_hash,
            # A shared main session can appear in forwarding rules only after
            # _collect_rules has verified that its rule belongs to a super admin.
            allow_shared_session=(
                session_name in ai_sessions or is_shared_session_name(session_name)
            ),
        )
        if client and session_name in ai_sessions and not was_running:
            print(f"✅ 协议号 AI 群消息监听已启动: session={session_name}")

    # Refresh the allow-list used by /protocol_submit. It is derived only
    # from running sessions that have an enabled submission destination.
    submission_senders = {}
    for session_name, rules in rules_by_session.items():
        if not any(_submission_bot_username(rule) for rule in rules):
            continue
        client = SESSION_CLIENTS_BY_BOT.get(bot_name, {}).get(session_name)
        if client is None:
            continue
        try:
            account = await client.get_me()
            account_id = getattr(account, "id", None)
            if account_id:
                entry = submission_senders.setdefault(int(account_id), {"sessions": []})
                entry["sessions"].append(session_name)
        except Exception as exc:
            print(f"⚠️ 无法识别投稿协议号 session={session_name}: {exc}")
    set_protocol_submission_senders(submission_senders)

    # 清理不再需要的 session
    per_bot_clients = SESSION_CLIENTS_BY_BOT.setdefault(bot_name, {})
    for session_name in list(per_bot_clients.keys()):
        if session_name in active_sessions:
            continue
        client = per_bot_clients.pop(session_name, None)
        if client:
            try:
                await client.disconnect()
            except Exception:
                pass


def _history_request_is_active(request_id: str) -> bool:
    """Whether a queued history job has not been cancelled from the panel."""
    if not request_id:
        # Requests created before request IDs existed retain the old behavior.
        return True
    return is_protocol_history_request_active(request_id)


def _history_message_matches_submission(message, rule: dict) -> bool:
    """Apply routing filters without mutating the native forwarded post."""
    if not _match_filter(message, rule.get("filter", "all")):
        return False
    raw_text = _get_message_text(message)
    entities = getattr(message, "entities", None)
    if _should_skip_by_links(rule, raw_text, entities):
        return False
    processed = _process_text(raw_text, rule)
    if processed is None:
        return False
    if processed == "" and not getattr(message, "media", None):
        return False
    return True


async def _forward_history_to_submission_bot(
    client,
    *,
    session_name: str,
    source_id: int,
    rule: dict,
    state: dict,
    request_id: str = "",
) -> None:
    """Forward one configured history interval as native posts to this bot."""
    bot_username = _submission_bot_username(rule)
    if not bot_username:
        return

    start_id = rule.get("start_id")
    end_id = rule.get("end_id")
    min_id = int(start_id) - 1 if start_id else None
    max_id = int(end_id) + 1 if end_id else None
    key = f"{session_name}:{source_id}:submission:{bot_username}"
    previous_max_id = _get_history_max_id(state, key)
    # An explicitly selected start ID represents a deliberate range request.
    # Do not let an earlier run's high-water mark suppress a lower/new range.
    # Recent IDs still prevent accidental duplicates within the same range.
    effective_min_id = min_id if start_id else max(min_id or 0, previous_max_id or 0)
    recent_ids = set(_recent_ids_for_key(state, key))
    speed = max(_parse_speed(rule.get("speed", "")), 1.5)

    async def _send_one(message_or_messages, representative) -> bool:
        if not _history_request_is_active(request_id):
            return False
        if not _history_message_matches_submission(representative, rule):
            return True
        try:
            await _forward_to_submission_bot(
                client,
                bot_username,
                message_or_messages,
                history_request_id=request_id,
            )
            ids = message_or_messages if isinstance(message_or_messages, list) else [message_or_messages]
            max_message_id = max(int(item.id) for item in ids)
            for item in ids:
                message_id = int(item.id)
                _append_recent_id(state, key, message_id)
                recent_ids.add(message_id)
            _set_history_max_id(state, key, max_message_id)
            await asyncio.sleep(speed)
            return True
        except Exception as exc:
            print(
                f"⚠️ 历史投稿转发失败: {exc} "
                f"(来源: {source_id} → @{bot_username})"
            )
        return True

    grouped_messages = []
    grouped_id = None
    async for message in client.iter_messages(
        source_id,
        min_id=effective_min_id,
        max_id=max_id,
        reverse=True,
    ):
        if not _history_request_is_active(request_id):
            return
        current_group_id = getattr(message, "grouped_id", None)
        if current_group_id:
            if grouped_id is None:
                grouped_id = current_group_id
            if current_group_id != grouped_id:
                if grouped_messages:
                    representative = next((item for item in grouped_messages if _get_message_text(item)), grouped_messages[0])
                    if not all(int(item.id) in recent_ids for item in grouped_messages):
                        if not await _send_one(grouped_messages, representative):
                            return
                grouped_messages = []
                grouped_id = current_group_id
            grouped_messages.append(message)
            continue

        if grouped_messages:
            representative = next((item for item in grouped_messages if _get_message_text(item)), grouped_messages[0])
            if not all(int(item.id) in recent_ids for item in grouped_messages):
                if not await _send_one(grouped_messages, representative):
                    return
            grouped_messages = []
            grouped_id = None

        if int(message.id) in recent_ids:
            continue
        if not await _send_one(message, message):
            return

    if grouped_messages:
        representative = next((item for item in grouped_messages if _get_message_text(item)), grouped_messages[0])
        if not all(int(item.id) in recent_ids for item in grouped_messages):
            await _send_one(grouped_messages, representative)


async def _process_history_requests():
    requests = load_json(HISTORY_REQUESTS_FILE)
    if not isinstance(requests, list) or not requests:
        return
    state = _load_history_state()
    remaining = []
    for req in requests:
        try:
            rule = req.get("rule", {}) if isinstance(req, dict) else {}
            request_id = str(req.get("request_id", "") or "") if isinstance(req, dict) else ""
            session_name = str(rule.get("session_name", "") or "").strip()
            if not session_name:
                continue
            requester_id = str(req.get("user_id", "") or "") if isinstance(req, dict) else ""
            if is_shared_session_name(session_name) and not is_super_admin(requester_id):
                print("⚠️ 已跳过非超级管理员使用 main 协议号的历史转发请求")
                continue
            api_id, api_hash = _get_api_creds()
            if not api_id or not api_hash:
                continue
            bot_name = get_runtime_bot_name() or ""
            client = await _ensure_client(
                bot_name,
                session_name,
                api_id,
                api_hash,
                allow_shared_session=is_shared_session_name(session_name),
            )
            if not client:
                continue
            sources = rule.get("sources", []) or []
            targets = rule.get("targets", []) or []
            submission_bot = _submission_bot_username(rule)
            if not sources or (not targets and not submission_bot):
                continue
            source_id = sources[0]
            if not _is_channel_id(source_id):
                print(
                    "⚠️ 已取消无效历史转发任务：监听频道 ID 必须以 -100 开头，"
                    f"当前为 {source_id!r}。请重新选择频道后再创建任务。"
                )
                continue
            invalid_target = next((target for target in targets if not _is_channel_id(target)), None)
            if invalid_target is not None:
                print(
                    "⚠️ 已取消无效历史转发任务：目标频道 ID 必须以 -100 开头，"
                    f"当前为 {invalid_target!r}。请重新选择目标频道后再创建任务。"
                )
                continue
            source_id = int(source_id)
            targets = [int(target) for target in targets]
            if submission_bot and request_id:
                try:
                    account = await client.get_me()
                    bind_protocol_history_request_sender(
                        request_id, getattr(account, "id", None)
                    )
                except Exception as exc:
                    print(f"⚠️ 无法绑定历史投稿协议号 session={session_name}: {exc}")
            if submission_bot:
                await _forward_history_to_submission_bot(
                    client,
                    session_name=session_name,
                    source_id=source_id,
                    rule=rule,
                    state=state,
                    request_id=request_id,
                )
                # Historical submission forwarding reaches the final publish
                # channel through the bot. Skipping the direct target loop
                # prevents every source post from being cloned a second time.
                targets = []
            start_id = rule.get("start_id")
            end_id = rule.get("end_id")
            min_id = int(start_id) - 1 if start_id else None
            max_id = int(end_id) + 1 if end_id else None
            speed = _parse_speed(rule.get("speed", ""))
            daily_limit = _history_daily_limit(rule)
            # Older queued tasks did not carry this marker. Treat them as a
            # newly requested explicit range once, rather than letting a
            # stale global listener cursor discard them.
            reset_history_cursor = bool(req.get("reset_history_cursor", True))
            raw_cursors = req.get("history_cursors")
            history_cursors = raw_cursors if isinstance(raw_cursors, dict) else {}
            quota_reached = False

            # print(f"🚀 开始历史转发: session={session_name} source={source_id} targets={targets}")
            for target_id in targets:
                if quota_reached:
                    break
                key = f"{session_name}:{source_id}:{target_id}"
                mapping_key = _rule_message_map_key(session_name, source_id, target_id, rule)
                history_max_id = _get_history_max_id(state, key)
                try:
                    target_cursor = max(
                        0,
                        int(
                            history_cursors.get(
                                str(target_id),
                                # Compatibility with a task retained by the
                                # first daily-limit implementation.
                                req.get("history_cursor", 0),
                            )
                            or 0
                        ),
                    )
                except (TypeError, ValueError):
                    target_cursor = 0
                # The first execution of a manually selected range ignores an
                # older cursor. Subsequent daily batches resume from the
                # cursor saved for this target while the request was running.
                effective_min_id = (
                    max(min_id or 0, target_cursor)
                    if target_cursor
                    else (
                        min_id
                        if reset_history_cursor and start_id
                        else max(min_id or 0, history_max_id or 0)
                    )
                )
                daily_sent = _history_daily_sent_count(state, key)
                if daily_limit and daily_sent >= daily_limit:
                    quota_reached = True
                    break

                recent_ids = set(_recent_ids_for_key(state, key))
                # Historical cloning follows the same rule as live cloning:
                # do not rebuild text/entities unless a text option is set.
                apply_processing = _needs_processing(rule)
                current_gid = None
                current_group = []

                async def _flush_group(group_msgs):
                    nonlocal daily_sent, quota_reached
                    if not group_msgs or quota_reached:
                        return
                    # 若整组都已发送，直接跳过
                    if all(int(m.id) in recent_ids for m in group_msgs):
                        return
                    caption_msg = None
                    for m in group_msgs:
                        if m.message:
                            caption_msg = m
                            break
                    if caption_msg is None:
                        caption_msg = group_msgs[0]
                    raw_caption = caption_msg.message or ""
                    if _should_skip_by_links(rule, raw_caption, caption_msg.entities):
                        return
                    if apply_processing:
                        if _has_fold_entities(caption_msg.entities):
                            processed_caption, processed_caption_entities = _process_text_preserve_folds(
                                raw_caption, rule, caption_msg.entities
                            )
                        elif caption_msg.entities:
                            processed_caption, processed_caption_entities = _process_text_with_entities(
                                raw_caption, rule, caption_msg.entities
                            )
                        else:
                            processed_caption = _process_text(raw_caption, rule)
                            processed_caption_entities = None
                    else:
                        # A plain channel clone must send exactly the source
                        # caption and entities. Do not remap or repair URLs.
                        processed_caption = raw_caption if raw_caption else None
                        processed_caption_entities = caption_msg.entities
                    if processed_caption == "":
                        return
                    files = [m.media for m in group_msgs if m.media]
                    if not files:
                        return
                    try:
                        if processed_caption is None:
                            processed_caption = ""
                        if processed_caption and len(processed_caption) > 1024:
                            sent_result = await _send_message_safe(
                                client,
                                target_id,
                                processed_caption,
                                entities=processed_caption_entities,
                            )
                        else:
                            sent_result = await _send_album_with_caption(
                                client,
                                target_id,
                                files,
                                caption=processed_caption or "",
                                entities=processed_caption_entities,
                            )
                        _record_message_mapping(
                            state,
                            mapping_key,
                            int(caption_msg.id),
                            sent_result,
                            first_only=True,
                        )
                        max_id = max(int(m.id) for m in group_msgs)
                        for m in group_msgs:
                            mid = int(m.id)
                            _append_recent_id(state, key, mid)
                            recent_ids.add(mid)
                        _set_history_max_id(state, key, max_id)
                        history_cursors[str(target_id)] = max(
                            target_cursor, max_id
                        )
                        req["history_cursors"] = history_cursors
                        daily_sent = _increment_history_daily_sent_count(state, key)
                        if daily_limit and daily_sent >= daily_limit:
                            quota_reached = True
                        await asyncio.sleep(speed)
                    except Exception as e:
                        print(f"⚠️ 历史转发失败: {e} (来源: {source_id} → 目标: {target_id})")

                async for message in client.iter_messages(
                    source_id, min_id=effective_min_id, max_id=max_id, reverse=True
                ):
                    if quota_reached or not _history_request_is_active(request_id):
                        break
                    gid = getattr(message, "grouped_id", None)
                    if gid:
                        if current_gid is None:
                            current_gid = gid
                        if gid != current_gid:
                            await _flush_group(current_group)
                            current_group = []
                            current_gid = gid
                        current_group.append(message)
                        continue

                    # 非相册消息，先把上一组相册发掉
                    if current_group:
                        await _flush_group(current_group)
                        current_group = []
                        current_gid = None

                    if int(message.id) in recent_ids:
                        continue
                    raw_text = message.message or ""
                    if _should_skip_by_links(rule, raw_text, message.entities):
                        continue
                    if apply_processing:
                        if message.entities:
                            processed_text, processed_entities = _process_text_with_entities(
                                raw_text, rule, message.entities
                            )
                        else:
                            processed_text = _process_text(raw_text, rule)
                            processed_entities = None
                    else:
                        # Keep the exact text and entities for a clone rule
                        # with no text-processing options configured.
                        processed_text = raw_text if raw_text else None
                        processed_entities = message.entities
                    if processed_text == "":
                        continue
                    if processed_text is None:
                        if not message.media:
                            continue
                        processed_text = ""
                    try:
                        if message.media:
                            if processed_text and len(processed_text) > 1024:
                                text_results = await _send_text_split(
                                    client,
                                    target_id,
                                    processed_text,
                                    entities=processed_entities,
                                    limit=4096,
                                )
                                media_result = await _send_message_safe(
                                    client, target_id, "", file=message.media
                                )
                                sent_result = [*text_results, media_result]
                            else:
                                sent_result = await _send_message_safe(
                                    client,
                                    target_id,
                                    processed_text or "",
                                    file=message.media,
                                    entities=processed_entities,
                                )
                        else:
                            sent_result = await _send_text_split(
                                client,
                                target_id,
                                processed_text or "",
                                entities=processed_entities,
                                limit=4096,
                            )
                        _record_message_mapping(
                            state,
                            mapping_key,
                            int(message.id),
                            sent_result,
                        )
                        _append_recent_id(state, key, int(message.id))
                        recent_ids.add(int(message.id))
                        _set_history_max_id(state, key, int(message.id))
                        history_cursors[str(target_id)] = max(
                            target_cursor, int(message.id)
                        )
                        target_cursor = history_cursors[str(target_id)]
                        req["history_cursors"] = history_cursors
                        daily_sent = _increment_history_daily_sent_count(state, key)
                        if daily_limit and daily_sent >= daily_limit:
                            quota_reached = True
                        await asyncio.sleep(speed)
                    except Exception as e:
                        print(f"⚠️ 历史转发失败: {e} (来源: {source_id} → 目标: {target_id})")

                if current_group and not quota_reached:
                    await _flush_group(current_group)
            # The request starts from its explicit range only once. Retained
            # requests (daily quota reached) resume from the recorded cursor.
            req["reset_history_cursor"] = False
            if quota_reached:
                remaining.append(req)
            else:
                _switch_completed_history_rule_to_listen(req)
            # print(f"✅ 历史转发完成: session={session_name} source={source_id}")
        except Exception as e:
            print(f"⚠️ 历史转发异常: {e}")
            remaining.append(req)
    _save_history_state(state)
    save_json(HISTORY_REQUESTS_FILE, remaining)


def request_telethon_refresh(bot_name: str) -> None:
    """Wake a running protocol-account loop after its settings change."""
    event = REFRESH_EVENTS.get(str(bot_name or ""))
    if event is not None:
        event.set()


async def telethon_forwarder_loop(app):
    if TelegramClient is None or events is None:
        print("❗ Telethon 未安装，协议号自动转发未启动。")
        return
    bot_name = str(app.bot_data.get("name", "") or "")
    refresh_event = REFRESH_EVENTS.setdefault(bot_name, asyncio.Event())
    try:
        while True:
            try:
                await _refresh_sessions(app)
                await _process_history_requests()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                print(f"⚠️ 协议号自动转发刷新失败: {e}")
            try:
                await asyncio.wait_for(refresh_event.wait(), timeout=30)
            except asyncio.TimeoutError:
                pass
            finally:
                refresh_event.clear()
    except asyncio.CancelledError:
        # The caller awaits this task during application shutdown, ensuring
        # Telethon's sender/receiver loops are not left pending on event-loop close.
        raise


async def stop_telethon_forwarder(app) -> None:
    """Cancel a bot's forward loop and gracefully disconnect all Telethon clients."""
    # The job queue has a periodic start guard. Mark shutdown before cancelling
    # so it cannot create a replacement Telethon loop while clients are being
    # disconnected.
    app.bot_data["telethon_forwarder_stopping"] = True
    bot_name = str(app.bot_data.get("name", "") or "")
    task = FORWARD_TASKS.pop(bot_name, None)
    if task and task is not asyncio.current_task() and not task.done():
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            print(f"⚠️ 协议号转发任务关闭异常 bot={bot_name}: {exc}")

    clients = SESSION_CLIENTS_BY_BOT.pop(bot_name, {})

    async def _disconnect_client(client):
        try:
            await client.disconnect()
            # ``disconnect`` normally awaits this itself, but waiting for the
            # public completion future closes sender/receiver loops reliably
            # across Telethon versions before asyncio tears down the app loop.
            disconnected = getattr(client, "disconnected", None)
            if disconnected is not None:
                await asyncio.wait_for(asyncio.shield(disconnected), timeout=10)
        except asyncio.TimeoutError:
            print(f"⚠️ 协议号断开超时 bot={bot_name}")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            print(f"⚠️ 协议号断开连接失败 bot={bot_name}: {exc}")

    if clients:
        await asyncio.gather(
            *(_disconnect_client(client) for client in clients.values()),
            return_exceptions=True,
        )

    SESSION_RULES_BY_BOT.pop(bot_name, None)
    for key in list(CLIENT_INIT_LOCKS):
        if key[0] == bot_name:
            CLIENT_INIT_LOCKS.pop(key, None)
    refresh_event = REFRESH_EVENTS.pop(bot_name, None)
    if refresh_event is not None:
        refresh_event.set()
    app.bot_data["telethon_forwarder_started"] = False


async def start_telethon_forwarder_job(context):
    """Start (or recover) the singleton Telethon forwarding task for one bot."""
    app = context.application
    if app.bot_data.get("telethon_forwarder_stopping"):
        return
    bot_name = str(app.bot_data.get("name", "") or "")
    current = FORWARD_TASKS.get(bot_name)
    if current is not None and not current.done():
        app.bot_data["telethon_forwarder_started"] = True
        return
    if current is not None:
        FORWARD_TASKS.pop(bot_name, None)
    # A previously crashed/cancelled task must not leave the boolean guard set,
    # otherwise history-forward requests remain queued forever.
    app.bot_data["telethon_forwarder_started"] = True
    task = asyncio.create_task(
        telethon_forwarder_loop(app), name=f"telethon-forwarder:{bot_name}"
    )
    FORWARD_TASKS[bot_name] = task

    def _forwarder_finished(done_task):
        if FORWARD_TASKS.get(bot_name) is done_task:
            FORWARD_TASKS.pop(bot_name, None)
            app.bot_data["telethon_forwarder_started"] = False
        if done_task.cancelled():
            return
        try:
            exc = done_task.exception()
        except asyncio.CancelledError:
            return
        if exc is not None:
            print(f"⚠️ 协议号转发任务异常退出 bot={bot_name}: {exc}")

    task.add_done_callback(_forwarder_finished)

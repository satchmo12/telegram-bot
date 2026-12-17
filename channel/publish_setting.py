# -*- coding: utf-8 -*-
from datetime import datetime, timedelta
import asyncio
import copy
import json
from types import SimpleNamespace
import html
from typing import TYPE_CHECKING, Optional
from urllib.parse import quote
import os
import random
import re
import time
import uuid
from pypinyin import lazy_pinyin
from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputMediaPhoto,
    InputMediaVideo,
    MessageEntity,
    Update,
)
from telegram.ext import ApplicationHandlerStop, CallbackQueryHandler, CommandHandler, ContextTypes, MessageHandler, TypeHandler, filters
from telegram.error import BadRequest, Forbidden, RetryAfter, TelegramError

from datetime import datetime, timedelta, timezone
import io

from telethon.tl.types import (
    MessageMediaPhoto,
    MessageMediaDocument,
    MessageMediaWebPage,
)

from command_router import register_command

BJ_TZ = timezone(timedelta(hours=8))
from channel.channel_config import USER_MESSAGE_FILE
from channel.protocol_submission import (
    is_protocol_history_request_active,
    is_protocol_history_request_sender,
    is_protocol_submission_sender,
)
from utils import (
    BOT_USER_FILE,
    bot_datetime_from_timestamp,
    _can_manage,
    is_shared_session_name,
    is_super_admin,
    get_runtime_bot_name,
    load_json,
    refresh_json_cache_if_changed,
    safe_reply,
    save_json,
)
from admin_permissions import get_delegated_admin_ids, has_admin_permission
from info.economy import change_points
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
    normalize_buttons,
    new_url_button,
    set_button_row_mode,
    swap_buttons,
    is_valid_url,
)

if TYPE_CHECKING:
    # The roster implementation is imported near the end of this module,
    # after the shared publication helpers have been defined.  These imports
    # make its public helpers visible to static analyzers without importing it
    # prematurely and creating a publish_setting <-> publish_roster cycle.
    from channel.publish_roster import (
        _collection_display_category_labels,
        _collection_display_channel_label,
        _collection_display_channel_mode,
        _collection_display_command_text,
        _collection_display_labels,
        _filter_collection_display_posts,
        _load_collection_display_posts,
        _store_teacher_filter_result,
        _teacher_list_filtered_payload,
    )

PUBLISH_CONFIG_FILE = "config_data/publish_config.json"
ANON_CHAT_FILE = "data/anon_chat.json"
USER_MESSAGE_FILE = "data/user_message_file.json"
BOTTLE_HISTORY_FILE = "data/bottle_history.json"
PENDING_SUBMISSIONS_FILE = "data/pending_submissions.json"
ORIGINAL_PUBLISH_INFO_FILE = "data/publish_original_info.json"

CALLBACK_PREFIX = "publish"
BUTTON_TEXT_MAX_LENGTH = 64
MAX_PUBLISH_BUTTONS = MAX_INLINE_BUTTONS
BUTTON_CONFIG_KEYS = frozenset({"buttons", "comment_buttons", "checkin_buttons"})
CHECKIN_BUTTON_INPUT_KEY = "publish_checkin_button_input"
PENDING_PROOF_KEY = "publish_pending_proof_id"
REJECT_REASON_KEY = "publish_reject_reason"
COMMENT_TARGET_KEY = "publish_comment_target"
COMMENT_MAP_FILE = "data/publish_comment_map.json"
KEYWORD_MAP_FILE = "data/publish_keyword_map.json"
COMMENT_REPORTS_FILE = "data/comment_reports.json"
QUEUED_PUBLICATIONS_FILE = "data/publish_queued_publications.json"
POST_MIGRATION_STATE_FILE = "data/publish_post_migrations.json"
BACKUP_POST_MAP_FILE = "data/publish_backup_post_map.json"
CHECKIN_POSTS_FILE = "data/publish_checkin_posts.json"
HISTORY_FORWARD_STATE_FILE = "data/history_forward_state.json"
USER_MARK_FILE = "data/user_marks.json"
KEYWORD_INPUT_KEY = "publish_keyword_search"
KEYWORD_RESULTS_KEY = "publish_keyword_results"
KEYWORD_RESULTS_PAGE_KEY = "publish_keyword_results_page"
KEYWORD_POST_RESULTS_KEY = "publish_keyword_post_results"
KEYWORD_POST_RESULTS_PAGE_KEY = "publish_keyword_post_results_page"
KEYWORD_POST_SEARCH_INPUT_KEY = "publish_keyword_post_search"
# Keep Telegram result keyboards compact.  Result lists are kept in user_data
# and paged rather than being silently truncated to fit a single keyboard.
KEYWORD_SEARCH_PAGE_SIZE = 8
# Group keyword replies can match a large number of collected posts. Keep the
# group response compact and let members browse ten results at a time.
GROUP_KEYWORD_REPLY_PAGE_SIZE = 10
GROUP_KEYWORD_REPLY_CACHE_TTL_SEC = 600
GROUP_KEYWORD_REPLY_CACHE_MAX_ENTRIES = 100
_GROUP_KEYWORD_REPLY_CACHE: dict[str, dict] = {}
# A broad group-keyword match can contain hundreds of posts from one channel.
# Keep the channel's public/private link prefix in app-local runtime state so
# rendering those results does not make one ``getChat`` API request per post.
CHANNEL_LINK_CACHE_KEY = "publish_channel_link_prefix_cache"
CHANNEL_LINK_CACHE_TTL_SEC = 600
# Discussion-parent recovery may involve protocol requests.  Do not make a
# broad keyword search wait on every historical result before showing it.
KEYWORD_DISCUSSION_MAPPING_RECOVERY_LIMIT = 20
KEYWORD_LABEL_INPUT_KEY = "publish_keyword_label_input"
GROUP_KEYWORD_REPLY_STAGE_KEY = "publish_group_keyword_reply_stage"
REPORT_PAGE_SIZE = 6
MAX_COMMENT_REPORTS = 10000000
REPORT_USERNAME_MIGRATION_KEY = "publish_report_username_migration"
REPORT_COMMENT_EDIT_KEY = "publish_report_comment_edit"
# Keep a durable tombstone for comments manually removed from a report.
# The approved-submission queue is also used to recover report history, so
# simply removing an item from ``comments`` would make it reappear on the
# next visit to the same report deep link.
REPORT_DELETED_COMMENT_IDENTITIES_KEY = "deleted_comment_identities"
TEMPLATE_DRAFT_KEY = "publish_template_draft"
TEMPLATE_FLOW_KEY = "publish_template_flow"
USER_MARK_SETTING_KEY = "publish_user_mark_setting"
USER_MARK_SELECTION_KEY = "publish_user_mark_selection"
USER_MARK_COMMAND = "帅哥"
# Stable ID returned by Telegram in ``Message.users_shared`` after a user is
# picked from the bottom-keyboard system selector.
USER_MARK_REQUEST_ID = 902315
PROTOCOL_AUTO_SUBMISSION_KEY = "publish_protocol_auto_submission"
# A protocol account sends ``/protocol_submit`` immediately before each native
# channel forward.  Bot updates can be processed concurrently, so more than
# one command may arrive before its corresponding forwarded post.  Keep a
# short-lived FIFO of permits rather than a single boolean; otherwise the
# first post consumes the flag and the remaining already-armed posts are
# treated as ordinary submissions.
PROTOCOL_AUTO_SUBMISSION_TTL_SECONDS = 120
PROTOCOL_AUTO_SUBMISSION_MAX_PENDING = 20
SUBMISSION_TARGETS_KEY = "submission_targets"
SUBMISSION_TARGET_NEXT_ID_KEY = "submission_target_next_id"
SUBMISSION_TARGET_SELECTION_KEY = "selected_submission_target_id"
SUBMISSION_TARGET_INPUT_KEY = "submission_target_input"
MAX_SUBMISSION_TARGETS = 20
PUBLISH_PROFILE_DIR = "config_data/publish_profiles"
PUBLISH_SETTINGS_PROFILE_KEY = "publish_settings_profile_id"
PUBLISH_PROFILE_META_KEY = "_publish_profile_id"
MASTER_BOT_NAME = str(os.getenv("MASTER_BOT_NAME", "")).strip()
COLLECTION_DISPLAY_SETTING_KEY = "publish_collection_display_setting_field"
TEMPLATE_KEY_PATTERN = re.compile(r"\{([\w\-一-鿿]+)\}")
# Report links may be embedded in a channel post by a formatter. Keep their
# historical start parameter working even when the contact field later changes.
_REPORT_START_PARAMETER_RE = re.compile(
    r"(?:https?://)?t\.me/[^?\s/]+\?start=report_([A-Za-z0-9_]{1,64})",
    re.IGNORECASE,
)

# Telegram asks the client to retry after a precise delay when a bot exceeds a
# sending/copying rate limit. Retrying the original request is safe because a
# ``RetryAfter`` response means Telegram rejected it before publishing it.
FLOOD_RETRY_MAX_ATTEMPTS = 5
_FLOOD_RETRY_SECONDS_RE = re.compile(
    r"(?:retry in|wait of)\s+(\d+)\s+seconds?", re.IGNORECASE
)


def _retry_after_seconds(exc: RetryAfter) -> float:
    value = getattr(exc, "retry_after", 0)
    try:
        seconds = value.total_seconds()
    except AttributeError:
        seconds = float(value)
    return max(0.0, float(seconds))


def _flood_wait_seconds_from_exception(exc: Exception):
    """Read a retry delay from both PTB RetryAfter and raw Telegram errors."""
    if isinstance(exc, RetryAfter):
        return _retry_after_seconds(exc)
    matched = _FLOOD_RETRY_SECONDS_RE.search(str(exc))
    return float(matched.group(1)) if matched else None


async def _retry_flood_control(operation, *, action: str):
    """Run one Bot API operation, waiting and retrying Telegram flood limits."""
    for attempt in range(1, FLOOD_RETRY_MAX_ATTEMPTS + 1):
        try:
            return await operation()
        except Exception as exc:
            wait_seconds = _flood_wait_seconds_from_exception(exc)
            if wait_seconds is None or attempt >= FLOOD_RETRY_MAX_ATTEMPTS:
                raise
            print(
                f"Telegram 限流，{action} 将在 {wait_seconds:g} 秒后重试 "
                f"({attempt}/{FLOOD_RETRY_MAX_ATTEMPTS - 1})"
            )
            # A small buffer avoids retrying exactly on Telegram's boundary.
            await asyncio.sleep(wait_seconds + 0.25)


# Telegram delivers every item in a photo/video album as an individual update.
# Normal 投稿 albums keep a long quiet-period debounce for clone/upload
# compatibility.  Proof albums are already saved server-side and need only a
# short wait before they are forwarded to reviewers.
MEDIA_GROUP_BUFFER_KEY = "publish_pending_media_groups"
MEDIA_GROUP_WAIT_SECONDS = 30.0
PROOF_MEDIA_GROUP_WAIT_SECONDS = 3.0
PUBLISH_SOURCE_DEDUP_KEY = "publish_source_dedup"
PUBLISH_SOURCE_DEDUP_TTL_SECONDS = 600
BOT_RULE_POST_GUARD_KEY = "bot_publish_rule_post_guard"
BOT_RULE_POST_GUARD_TTL_SECONDS = 3600
# Posts published by the 投稿 flow already add their own write-report action.
# Keep their later channel_post update from adding it a second time when the
# direct-channel feature below is enabled.
CHANNEL_POST_WRITE_REPORT_SKIP_KEY = "channel_post_write_report_skip"

# A manually published main-channel album is delivered in the same way: one
# ``channel_post`` update per item.  Delay its backup copy until all items have
# arrived, then use copy_messages/send_album so Telegram preserves the album.
#
# Some larger albums deliver a later channel_post a few seconds after the
# earlier ones.  The timer is reset for every item, so this is a quiet-period
# delay after the main channel finishes delivering the album—not a delay per
# item.  Keep it long enough to avoid copying a partial album as two posts.
MAIN_CHANNEL_MEDIA_GROUP_BACKUP_BUFFER_KEY = "publish_main_channel_media_group_backups"
MAIN_CHANNEL_MEDIA_GROUP_BACKUP_WAIT_SECONDS = 30.0
# A channel post may arrive directly and through its linked discussion group
# nearly simultaneously.  This transient guard prevents both update paths from
# creating duplicate backup copies before the persistent mapping is written.
BACKUP_MIRROR_INFLIGHT_KEY = "publish_backup_mirror_inflight"
# Every route that can observe a newly published channel post (the approval
# flow, channel_post, and a linked-discussion forward) may request the same
# backup at nearly the same time.  The persistent source→backup mapping is
# written only after Telegram accepts the copy, so the short-lived inflight
# set alone cannot make a second caller see that first pending copy.  Keep one
# app-local lock around the check-and-copy transaction to make the mapping an
# effective deduplication barrier.
BACKUP_MIRROR_LOCK_KEY = "publish_backup_mirror_lock"
# Keep protocol-account backup delivery reliable without falling back to the
# Bot API, which can degrade premium/custom emoji. These are retry attempts in
# addition to the original send.
BACKUP_MIRROR_RETRY_KEY = "publish_backup_mirror_retries"
BACKUP_MIRROR_RETRY_MAX_ATTEMPTS = 3
BACKUP_MIRROR_RETRY_DELAY_SECONDS = 10.0

# =========================
# 多投稿频道（规则）
# =========================

def _submission_targets(config: dict) -> list[dict]:
    """Return valid named publication targets in stable ID order."""
    raw_targets = config.get(SUBMISSION_TARGETS_KEY, []) if isinstance(config, dict) else []
    if not isinstance(raw_targets, list):
        return []
    targets = []
    used_ids = set()
    for index, raw in enumerate(raw_targets, start=1):
        if not isinstance(raw, dict):
            continue
        channel_id = _as_int(raw.get("channel_id"))
        if channel_id is None:
            continue
        try:
            target_id = int(raw.get("id", index))
        except (TypeError, ValueError):
            target_id = index
        while target_id in used_ids or target_id <= 0:
            target_id += 1
        used_ids.add(target_id)
        targets.append({
            "id": target_id,
            "name": str(raw.get("name") or f"频道 {target_id}").strip()[:50] or f"频道 {target_id}",
            "channel_id": channel_id,
            "enabled": bool(raw.get("enabled", True)),
        })
    return targets[:MAX_SUBMISSION_TARGETS]


def _find_submission_target(config: dict, target_id) -> Optional[dict]:
    try:
        target_id = int(target_id)
    except (TypeError, ValueError):
        return None
    return next((target for target in _submission_targets(config) if target["id"] == target_id), None)


def _selected_submission_target(config: dict, context: ContextTypes.DEFAULT_TYPE) -> Optional[dict]:
    """Resolve the target selected in the current administrator's session."""
    target = _find_submission_target(config, (context.user_data or {}).get(SUBMISSION_TARGET_SELECTION_KEY))
    return target if target and target.get("enabled", False) else None


def _is_submission_administrator(context: ContextTypes.DEFAULT_TYPE, user_id: int) -> bool:
    return bool(
        user_id
        and (
            user_id == _owner_id(context)
            or is_super_admin(user_id)
            or has_admin_permission(context, user_id, "submission_config")
        )
    )


# =========================
# 配置读写
# =========================

def load_publish_registry():
    # Config files are often edited directly in the management workspace.
    # Invalidate the five-minute JSON cache so keyword_extract_labels takes
    # effect on the very next publish or edit event.
    refresh_json_cache_if_changed(PUBLISH_CONFIG_FILE)
    default = {
        "channel_id": None,
        # Apply a simple field whitelist after an administrator submits through
        # the bot, before the message is copied to this channel.
        "bot_publish_rule_enabled": False,
        "bot_publish_rule_fields": [],
        # Optional mirror for every main-channel post. It is never used for
        # keyword indexing/search, which always stays on channel_id.
        "backup_channel_id": None,
        # A second mirror target. It shares the backup transport/session
        # settings with the first target so one bot can mirror to both.
        "backup_channel_2_id": None,
        # Default mirror transport is the Bot API; optionally use a selected
        # protocol account when the backup channel requires that identity.
        "backup_channel_use_telethon": False,
        # Compatibility alias for the forwarding protocol account.
        "backup_channel_session": "",
        "backup_channel_listen_session": "",
        "backup_channel_forward_session": "",
        # Source-main → backup mapping. It preserves the pairing after later
        # channel switches, so a channel_post always uses its own backup.
        "backup_channel_routes": {},
        # When the owner switches to a cloned replacement channel, remember
        # the old/new pair so historical report migration needs no old ID input.
        "pending_history_post_migration": None,
        "channel_change_history": [],
        "review_enabled": False,
        # Reward approved comments in the configured group economy.
        # Points are stored in the configured group economy, not the channel.
        "submission_reward_enabled": False,
        "submission_reward_anonymous_points": 0,
        "submission_reward_real_points": 0,
        "submission_reward_group_id": None,
        "submission_reward_group_title": "",
        "daily_limit": 0,
        "ads_enabled": False,
        "ads": [],
        "buttons": [],
        # Buttons used only for comments mirrored to the forwarding channel.
        "comment_buttons": [],
        # Buttons shown below the online check-in roster in group chats.
        "checkin_buttons": [],
        # Keep existing bots' public buttons visible until an owner changes
        # this setting in 投稿配置.
        "bottom_buttons_enabled": True,
        # Require an extra proof message before a non-owner submission is sent
        # to the reviewer. It only serves as review evidence and is never posted.
        "proof_required": False,
        # When enabled, reviewer must type a rejection reason for the submitter.
        "reject_reason_required": False,
        # Comments are submitted through review and mirrored to forward_channel_id.
        "comment_forward_enabled": False,
        "forward_channel_id": None,
        
        "bottom_comment_buttons_enabled": False,
        
        # Generate a public Telegram deep link for comments under admin posts.
        "report_link_enabled": False,
        # Add the direct “写报告” action to posts sent directly in the main
        # channel (rather than through the 投稿 flow).
        "channel_post_write_report_enabled": False,
        # Structured template publishing for administrators.
        "template_publish_enabled": False,
        "publish_templates": [],
        # Labels such as 艺名 / 联系方式 used to extract routing keywords.
        # A special label ``#`` indexes every #keyword up to whitespace.
        "keyword_extract_labels": [],
        # Group lookup: input label (e.g. 艺名) -> response label (e.g. 联系方式).
        "keyword_group_reply_enabled": False,
        "keyword_group_reply_rules": [],
        # Channel whose indexed posts are used by all keyword searches.
        # This is independent from the optional main/backup/all display mode.
        "keyword_search_channel": "main",
        # Private “查找收录” result source: main / backup / all.
        "keyword_post_search_display_mode": "main",
        # When enabled from 机器人设置, every ordinary private text message is
        # treated as a collected-post lookup instead of a bidirectional chat.
        "input_search_enabled": False,
        # Internal state used to restore the former private-forward setting
        # when input search is switched off again.
        "input_search_restore_private_forward": False,
        # Channel-post check-in / online roster settings.
        "checkin_enabled": False,
        # Channel whose collected posts can be used for check-in and online lists.
        "checkin_channel": "main",
        "checkin_duration_hours": 8,
        "checkin_user_label": "联系",
        "checkin_display_label": "艺名",
        # Online roster grouping is displayed as: primary -> secondary -> users.
        "checkin_group_label": "",
        "checkin_subgroup_label": "",
        "checkin_command_text": "打卡",
        "checkin_cancel_command_text": "取消打卡",
        "checkin_online_command_text": "在线宝宝",
        "checkin_online_text": "在线宝宝",
        # React to messages from currently checked-in roster members.
        "checkin_auto_reaction_enabled": False,
        # Empty means use the default thumbs-up reaction.
        "checkin_auto_reaction_emoji": "",
        # Per-bot roster built from collected channel posts.
        "collection_display_enabled": False,
        "collection_display_command_text": "老师",
        "collection_display_text": "收录老师",
        "collection_display_label": "艺名",
        # Roster links normally open the main channel; a bot may explicitly
        # show the continuously mirrored backup channel instead.
        "collection_display_channel": "main",
        "collection_display_group_label": "",
        "collection_display_subgroup_label": "",
        # Reply to a user's group message with the fixed command “标记” to
        # query and optionally add configured user-mark labels.
        "user_mark_enabled": False,
        "user_mark_report_chat_id": None,
        "user_mark_labels": [],
        # Preserve the existing behavior: one 投稿 action can send multiple posts.
        "continuous_submission_enabled": True,
        # Visibility of normal start-panel buttons controlled by the owner.
        "custom_menu_buttons": {
            "channel_clone": True,
            "telethon_manage": True,
            "bot_channel_config": True,
            "group_config": True,
            "global_ad_config": True,
            "keyword_post_search": True,
        },
        "submission_enabled": False,
        # Named destinations used when administrators publish. All existing
        # settings remain shared; selecting a target changes only the channel
        # that the unchanged publication flow sends to.
        SUBMISSION_TARGETS_KEY: [],
        SUBMISSION_TARGET_NEXT_ID_KEY: 1,
        "random_view_enabled": False,
    }

    data = load_json(PUBLISH_CONFIG_FILE)
    if not isinstance(data, dict) or not data:
        data = default.copy()
        save_json(PUBLISH_CONFIG_FILE, data)
        return data

    had_submission_targets = SUBMISSION_TARGETS_KEY in data
    changed = False
    for key, value in default.items():
        if key not in data:
            data[key] = value.copy() if isinstance(value, (list, dict)) else value
            changed = True
        elif isinstance(value, dict) and isinstance(data.get(key), dict):
            # Nested maps (such as custom-menu button visibility) gain new
            # defaults over time. Preserve the owner's existing choices while
            # adding only newly introduced keys.
            for nested_key, nested_value in value.items():
                if nested_key not in data[key]:
                    data[key][nested_key] = nested_value
                    changed = True
    # Migrate the former single main channel into the first named target.
    # An explicitly empty target list remains valid, so an owner can keep the
    # legacy main channel as the only automatic/default destination.
    normalized_targets = _submission_targets(data)
    if not had_submission_targets:
        legacy_channel_id = _as_int(data.get("channel_id"))
        if legacy_channel_id is not None:
            normalized_targets = [{
                "id": 1,
                "name": "默认频道",
                "channel_id": legacy_channel_id,
                "enabled": True,
            }]
        data[SUBMISSION_TARGETS_KEY] = normalized_targets
        data[SUBMISSION_TARGET_NEXT_ID_KEY] = max(
            [target["id"] for target in normalized_targets] or [0]
        ) + 1
        changed = True
    elif data.get(SUBMISSION_TARGETS_KEY) != normalized_targets:
        data[SUBMISSION_TARGETS_KEY] = normalized_targets
        changed = True
    try:
        next_target_id = max(1, int(data.get(SUBMISSION_TARGET_NEXT_ID_KEY, 1) or 1))
    except (TypeError, ValueError):
        next_target_id = 1
    used_target_ids = [target["id"] for target in normalized_targets]
    if next_target_id <= max(used_target_ids or [0]):
        data[SUBMISSION_TARGET_NEXT_ID_KEY] = max(used_target_ids or [0]) + 1
        changed = True

    normalized_labels = _keyword_labels(data)
    if data.get("keyword_extract_labels") != normalized_labels:
        data["keyword_extract_labels"] = normalized_labels
        changed = True
    if changed:
        save_json(PUBLISH_CONFIG_FILE, data)

    return data


def _publish_profile_path(profile_id: int) -> str:
    return os.path.join(PUBLISH_PROFILE_DIR, f"{int(profile_id)}.json")


def _new_publish_profile(root: dict, channel_id: int) -> dict:
    """Create isolated defaults for a newly added publication channel.

    A new target may share ordinary posting settings with the root profile, but
    it must never inherit another channel's mirror/backup destination.
    """
    # New channels inherit the latest default profile, not stale fields from
    # the registry file. The registry only owns destination metadata.
    profile = copy.deepcopy(load_default_publish_profile(root))
    # Destination registry belongs to the root file, never to a profile.
    profile.pop(SUBMISSION_TARGETS_KEY, None)
    profile.pop(SUBMISSION_TARGET_NEXT_ID_KEY, None)
    profile["channel_id"] = int(channel_id)
    profile["backup_channel_id"] = None
    profile["backup_channel_2_id"] = None
    profile["backup_channel_routes"] = {}
    profile["backup_channel_use_telethon"] = False
    profile["backup_channel_session"] = ""
    profile["backup_channel_listen_session"] = ""
    profile["backup_channel_forward_session"] = ""
    return profile


def load_publish_profile(profile_id: int) -> dict:
    """Load an independent settings profile for one configured publish channel."""
    root = load_publish_registry()
    target = _find_submission_target(root, profile_id)
    if not target:
        return root
    path = _publish_profile_path(target["id"])
    profile = load_json(path)
    if not isinstance(profile, dict) or not profile:
        # The migrated legacy/default target preserves its existing mirror.
        # Every separately added target starts without a backup, so changing
        # its main channel can never silently mirror into another profile.
        is_legacy_default = (
            target.get("name") == "默认频道"
            and _as_int(target.get("channel_id")) == _as_int(root.get("channel_id"))
        )
        profile = (
            copy.deepcopy(root)
            if is_legacy_default
            else _new_publish_profile(root, target["channel_id"])
        )
        profile.pop(SUBMISSION_TARGETS_KEY, None)
        profile.pop(SUBMISSION_TARGET_NEXT_ID_KEY, None)
    profile["channel_id"] = target["channel_id"]
    profile[PUBLISH_PROFILE_META_KEY] = target["id"]
    return profile


def load_publish_config_for_channel(channel_id, root_config: Optional[dict] = None):
    """Load the saved profile for one configured publish channel.

    ``publish_config.json`` is the root registry for the list of publication
    channels. Channel-specific settings, however, live in
    ``publish_profiles/<target id>.json``. Direct channel updates must resolve
    through that registry; otherwise they keep using stale legacy settings in
    the root file after an administrator edits the default channel.
    """
    channel_id = _as_int(channel_id)
    if channel_id is None:
        return None
    root = root_config if isinstance(root_config, dict) else load_publish_registry()
    target = next(
        (
            item
            for item in _submission_targets(root)
            if _as_int(item.get("channel_id")) == channel_id
        ),
        None,
    )
    if not target:
        return None
    return load_publish_profile(target["id"])


def load_default_publish_profile(root_config: Optional[dict] = None) -> dict:
    """Load the profile used by global commands such as ``老师``.

    Group commands have no source publish-channel ID, so use the configured
    target named ``默认频道``. This keeps their roster, labels, and channel links
    aligned with ``publish_profiles/1.json`` instead of legacy root settings.
    """
    root = root_config if isinstance(root_config, dict) else load_publish_registry()
    targets = _submission_targets(root)
    target = next((item for item in targets if item["name"] == "默认频道"), None)
    if target is None:
        target = next((item for item in targets if item.get("enabled", False)), None)
    if target is None and targets:
        target = targets[0]
    return load_publish_profile(target["id"]) if target else root


def load_publish_config() -> dict:
    """Load effective settings from the current default channel profile.

    ``publish_config.json`` deliberately remains only as the lightweight
    channel/profile registry. All bot behavior reads the latest configuration
    saved in ``publish_profiles/<target id>.json``.
    """
    return load_default_publish_profile()


def save_publish_config(data):
    profile_id = data.get(PUBLISH_PROFILE_META_KEY) if isinstance(data, dict) else None
    if profile_id is not None:
        try:
            profile_id = int(profile_id)
        except (TypeError, ValueError):
            profile_id = None
    if profile_id is not None:
        payload = copy.deepcopy(data)
        payload.pop(PUBLISH_PROFILE_META_KEY, None)
        payload.pop(SUBMISSION_TARGETS_KEY, None)
        payload.pop(SUBMISSION_TARGET_NEXT_ID_KEY, None)
        os.makedirs(PUBLISH_PROFILE_DIR, exist_ok=True)
        save_json(_publish_profile_path(profile_id), payload)
        return
    save_json(PUBLISH_CONFIG_FILE, data)


BACKUP_CHANNEL_ROUTES_KEY = "backup_channel_routes"


def _backup_channel_routes(config: dict) -> dict[str, int]:
    """Read persisted main→backup pairs, discarding malformed entries."""
    raw_routes = (config or {}).get(BACKUP_CHANNEL_ROUTES_KEY)
    if not isinstance(raw_routes, dict):
        return {}
    routes: dict[str, int] = {}
    for raw_main, raw_backup in raw_routes.items():
        main_channel_id = _as_int(raw_main)
        backup_channel_id = _as_int(raw_backup)
        if (
            main_channel_id is not None
            and backup_channel_id is not None
            and main_channel_id != backup_channel_id
        ):
            routes[str(main_channel_id)] = backup_channel_id
    return routes


def _set_backup_channel_route(config: dict, main_channel_id, backup_channel_id) -> None:
    """Persist the backup paired with one source/main channel."""
    main_channel_id = _as_int(main_channel_id)
    backup_channel_id = _as_int(backup_channel_id)
    if (
        main_channel_id is None
        or backup_channel_id is None
        or main_channel_id == backup_channel_id
    ):
        return
    routes = _backup_channel_routes(config)
    routes[str(main_channel_id)] = backup_channel_id
    config[BACKUP_CHANNEL_ROUTES_KEY] = routes


def _remove_backup_channel_route(config: dict, main_channel_id) -> None:
    main_channel_id = _as_int(main_channel_id)
    if main_channel_id is None:
        return
    routes = _backup_channel_routes(config)
    if str(main_channel_id) in routes:
        routes.pop(str(main_channel_id), None)
        config[BACKUP_CHANNEL_ROUTES_KEY] = routes


def _change_main_channel_without_inheriting_backup(
    config: dict, old_channel_id, new_channel_id
) -> None:
    """Switch the active main channel without carrying over its backup.

    Keep the old main→backup route only for historical post/edit recovery. The
    newly selected main channel intentionally starts with no backup until its
    owner sets one in that channel's own settings.
    """
    old_channel_id = _as_int(old_channel_id)
    new_channel_id = _as_int(new_channel_id)
    if new_channel_id is None:
        return
    if old_channel_id == new_channel_id:
        config["channel_id"] = new_channel_id
        return

    _set_backup_channel_route(
        config, old_channel_id, _as_int(config.get("backup_channel_id"))
    )
    config["channel_id"] = new_channel_id
    config["backup_channel_id"] = None
    config["backup_channel_2_id"] = None
    _remove_backup_channel_route(config, new_channel_id)
    config["backup_channel_use_telethon"] = False
    config["backup_channel_session"] = ""
    config["backup_channel_listen_session"] = ""
    config["backup_channel_forward_session"] = ""


def _backup_channel_id(config: dict, main_channel_id=None):
    """Return the backup paired with the supplied source/main channel.

    Historical or multi-stage channel switches can leave several main channels
    in local indexes. Resolve an exact persisted pair first; only the active
    main channel may fall back to ``backup_channel_id``. This prevents a post
    from one old main channel being copied to an unrelated newer backup.
    """
    config = config or {}
    active_main = _as_int(config.get("channel_id"))
    main = _as_int(main_channel_id if main_channel_id is not None else active_main)
    if main is None:
        return None
    mapped_backup = _as_int(_backup_channel_routes(config).get(str(main)))
    if mapped_backup is not None and mapped_backup != main:
        return mapped_backup
    if main != active_main:
        return None
    backup = _as_int(config.get("backup_channel_id"))
    if backup is None or backup == main:
        return None
    return backup


def _backup_channel_2_id(config: dict, main_channel_id=None):
    """Return the optional second active mirror target for a main channel."""
    config = config or {}
    active_main = _as_int(config.get("channel_id"))
    main = _as_int(main_channel_id if main_channel_id is not None else active_main)
    if main is None or main != active_main:
        return None
    backup = _as_int(config.get("backup_channel_2_id"))
    if backup is None or backup == main or backup == _backup_channel_id(config, main):
        return None
    return backup


def _backup_channel_ids(config: dict, main_channel_id=None) -> list[int]:
    """Return every configured mirror target, preserving their UI order."""
    values = [
        _backup_channel_id(config, main_channel_id),
        _backup_channel_2_id(config, main_channel_id),
    ]
    return list(dict.fromkeys(value for value in values if value is not None))


def _load_backup_post_map() -> dict:
    data = load_json(BACKUP_POST_MAP_FILE)
    if not isinstance(data, dict):
        data = {}
    mappings = data.get("mappings")
    if not isinstance(mappings, dict):
        mappings = {}
    data["mappings"] = mappings
    return data


def _save_backup_post_map(data: dict) -> None:
    mappings = data.get("mappings", {}) if isinstance(data, dict) else {}
    if isinstance(mappings, dict) and len(mappings) > 10000:
        oldest = sorted(
            mappings.items(),
            key=lambda item: int((item[1] or {}).get("created_at", 0) or 0),
        )[: len(mappings) - 10000]
        for key, _ in oldest:
            mappings.pop(key, None)
    save_json(BACKUP_POST_MAP_FILE, data)


def _record_backup_post_mapping(
    main_channel_id: int,
    main_message_id: int,
    backup_channel_id: int,
    backup_message_id: int,
    *,
    transport: str = "",
) -> None:
    _record_backup_post_mappings(
        main_channel_id,
        backup_channel_id,
        [(main_message_id, backup_message_id)],
        transport=transport,
    )


def _record_backup_post_mappings(
    main_channel_id: int,
    backup_channel_id: int,
    message_pairs: list[tuple[int, int]],
    *,
    transport: str = "",
) -> None:
    """Persist all source→backup pairs from one copy operation together."""
    data = _load_backup_post_map()
    created_at = int(time.time())
    normalized_transport = transport if transport in {"bot", "telethon"} else ""
    for main_message_id, backup_message_id in message_pairs:
        target_mapping = {
            "backup_channel_id": int(backup_channel_id),
            "backup_message_id": int(backup_message_id),
            "created_at": created_at,
        }
        if normalized_transport:
            target_mapping["transport"] = normalized_transport
        key = _comment_map_key(main_channel_id, main_message_id)
        existing = data["mappings"].get(key)
        mapping = dict(existing) if isinstance(existing, dict) else {}
        mirrors = mapping.get("mirrors")
        mirrors = dict(mirrors) if isinstance(mirrors, dict) else {}
        mirrors[str(int(backup_channel_id))] = target_mapping
        mapping["mirrors"] = mirrors
        # Preserve the first mirror in legacy fields so existing search,
        # discussion and promotion code remains backward compatible.
        if _as_int(mapping.get("backup_channel_id")) is None:
            mapping.update(target_mapping)
        data["mappings"][key] = mapping
    _save_backup_post_map(data)


def _backup_post_mapping(
    main_channel_id: int, main_message_id: int, backup_channel_id: Optional[int] = None
) -> dict:
    mapping = _load_backup_post_map().get("mappings", {}).get(
        _comment_map_key(main_channel_id, main_message_id)
    )
    if not isinstance(mapping, dict):
        return {}
    target = _as_int(backup_channel_id)
    if target is None:
        return mapping
    mirrors = mapping.get("mirrors")
    item = mirrors.get(str(target)) if isinstance(mirrors, dict) else None
    if isinstance(item, dict):
        return item
    # Records created before a second backup channel existed use only the
    # legacy top-level fields.
    return mapping if _as_int(mapping.get("backup_channel_id")) == target else {}


def _remove_backup_post_mappings(
    main_channel_id: int,
    message_ids: list[int],
    backup_channel_id: Optional[int] = None,
) -> None:
    """Drop unusable source→backup links before creating replacement copies."""
    data = _load_backup_post_map()
    mappings = data["mappings"]
    changed = False
    for message_id in message_ids:
        key = _comment_map_key(main_channel_id, message_id)
        mapping = mappings.get(key)
        if not isinstance(mapping, dict):
            continue
        target = _as_int(backup_channel_id)
        if target is None:
            mappings.pop(key, None)
            changed = True
            continue
        mirrors = mapping.get("mirrors")
        if isinstance(mirrors, dict) and str(target) in mirrors:
            mirrors = dict(mirrors)
            mirrors.pop(str(target), None)
            mapping["mirrors"] = mirrors
            changed = True
        if _as_int(mapping.get("backup_channel_id")) == target:
            remaining = next((item for item in (mapping.get("mirrors") or {}).values() if isinstance(item, dict)), None)
            if isinstance(remaining, dict):
                mapping.update(remaining)
            else:
                mappings.pop(key, None)
                changed = True
    if changed:
        _save_backup_post_map(data)


def _copied_message_ids(copied) -> list[int]:
    """Extract every target ID returned by Bot API or Telethon album sends."""
    values = copied if isinstance(copied, (list, tuple)) else [copied]
    result = []
    for value in values:
        message_id = _as_int(
            getattr(value, "message_id", None) or getattr(value, "id", None)
        )
        if message_id is not None:
            result.append(message_id)
    return result


async def _discard_partial_backup_copy(
    context: ContextTypes.DEFAULT_TYPE,
    config: dict,
    backup_channel_id: int,
    backup_message_ids: list[int],
    *,
    transport: str,
) -> None:
    """Remove only messages returned by a failed, incomplete copy attempt."""
    message_ids = [message_id for message_id in backup_message_ids if message_id > 0]
    if not message_ids:
        return
    try:
        if transport == "telethon":
            client = await _get_backup_telethon_client(context, config, role="forward")
            target = await _resolve_backup_telethon_target(client, backup_channel_id)
            await client.delete_messages(target, message_ids)
        else:
            for message_id in message_ids:
                await context.bot.delete_message(
                    chat_id=backup_channel_id,
                    message_id=message_id,
                )
        print(
            "已清理备用频道不完整相册残片 "
            f"backup={backup_channel_id} messages={message_ids} transport={transport}"
        )
    except Exception as exc:
        # Do not hide the original delivery failure if Telegram refuses a
        # cleanup. The retry below can still restore the complete album.
        print(
            "清理备用频道不完整相册残片失败 "
            f"backup={backup_channel_id} messages={message_ids}: {exc}"
        )


def _infer_legacy_album_backup_mapping(
    main_channel_id: int,
    main_message_id: int,
    backup_channel_id: int,
) -> dict:
    """Recover old one-entry album mappings without creating a stray new post.

    Earlier versions stored only the first image of an album. Album message IDs
    are consecutive in both channels, so a nearby stored first item can safely
    provide the corresponding backup ID for the remaining (at most 10) items.
    """
    mappings = _load_backup_post_map().get("mappings", {})
    best = None
    for key, item in mappings.items():
        if not isinstance(item, dict):
            continue
        if _as_int(item.get("backup_channel_id")) != backup_channel_id:
            continue
        try:
            source_channel, source_message = (int(part) for part in str(key).split(":", 1))
        except (TypeError, ValueError):
            continue
        if source_channel != main_channel_id:
            continue
        distance = main_message_id - source_message
        if not 1 <= distance <= 9:
            continue
        target_message = _as_int(item.get("backup_message_id"))
        if target_message is None:
            continue
        candidate = {
            "backup_channel_id": backup_channel_id,
            "backup_message_id": target_message + distance,
        }
        if best is None or distance < best[0]:
            best = (distance, candidate)
    return best[1] if best else {}


async def _backup_repair_source_message_ids(
    context: ContextTypes.DEFAULT_TYPE,
    config: dict,
    main_channel_id: int,
    main_message_id: int,
    source_message,
) -> list[int]:
    """Find every item in an edited source album for a safe full re-mirror.

    A missing mapping must never be guessed from nearby message IDs: channels
    may contain manual posts between album messages.  When possible, read the
    source album's actual grouped IDs through the configured listener account.
    """
    media_group_id = str(getattr(source_message, "media_group_id", None) or "")
    if not media_group_id:
        return [main_message_id]
    try:
        client = await _get_backup_telethon_client(context, config, role="listen")
        nearby_ids = range(max(1, main_message_id - 9), main_message_id + 10)
        messages = await client.get_messages(main_channel_id, ids=list(nearby_ids))
        values = messages if isinstance(messages, (list, tuple)) else [messages]
        album_ids = sorted({
            int(message.id)
            for message in values
            if message is not None
            and str(getattr(message, "grouped_id", None) or "") == media_group_id
            and getattr(message, "id", None) is not None
        })
        if album_ids:
            return album_ids
    except Exception as exc:
        print(
            "备用频道相册补发无法读取完整主频道相册，改为补发当前消息 "
            f"main={main_channel_id}/{main_message_id}: {exc}"
        )
    return [main_message_id]


def _edited_message_media(source_message):
    """Return Bot API media for an edited photo/video message, if applicable."""
    caption = getattr(source_message, "caption", None) or ""
    caption_entities = getattr(source_message, "caption_entities", None)
    photos = getattr(source_message, "photo", None) or []
    if photos:
        return InputMediaPhoto(
            media=photos[-1].file_id,
            caption=caption,
            caption_entities=caption_entities,
        )
    video = getattr(source_message, "video", None)
    if video:
        return InputMediaVideo(
            media=video.file_id,
            caption=caption,
            caption_entities=caption_entities,
        )
    return None


def _backup_channel_use_telethon(config: dict) -> bool:
    return bool((config or {}).get("backup_channel_use_telethon", False))


def _backup_channel_forward_session(config: dict) -> str:
    """Protocol account that posts the copy into the backup channel."""
    return str(
        (config or {}).get("backup_channel_forward_session")
        or (config or {}).get("backup_channel_session")
        or ""
    ).strip()


def _backup_channel_listen_session(config: dict) -> str:
    """Protocol account used to read the primary channel post."""
    return str(
        (config or {}).get("backup_channel_listen_session")
        or _backup_channel_forward_session(config)
        or ""
    ).strip()


def _backup_transport_label(config: dict) -> str:
    if not _backup_channel_use_telethon(config):
        return "🤖 机器人"
    listen_session = _backup_channel_listen_session(config)
    forward_session = _backup_channel_forward_session(config)
    if not forward_session:
        return "📱 协议号：未选择"
    if listen_session == forward_session:
        return f"📱 协议号：{forward_session}"
    return f"📱 监听 {listen_session} → 转发 {forward_session}"


async def _get_backup_telethon_client(
    context: ContextTypes.DEFAULT_TYPE,
    config: dict,
    *,
    role: str,
):
    if role not in {"listen", "forward"}:
        raise RuntimeError("备用频道协议号角色无效")
    session_name = (
        _backup_channel_listen_session(config)
        if role == "listen"
        else _backup_channel_forward_session(config)
    )
    if not session_name:
        raise RuntimeError(f"备用频道{('监听' if role == 'listen' else '转发')}协议号未选择")
    try:
        from channel.telethon_forwarder import SESSION_CLIENTS_BY_BOT, request_telethon_refresh
    except Exception as exc:
        raise RuntimeError(f"无法加载协议号组件：{exc}") from exc
    bot_name = str(context.application.bot_data.get("name", "") or "")
    client = SESSION_CLIENTS_BY_BOT.get(bot_name, {}).get(session_name)
    if client is None:
        # Do not open a second Telethon client against the same SQLite session.
        # The central forwarder owns those clients and will start this session
        # after a refresh request.
        request_telethon_refresh(bot_name)
        raise RuntimeError(
            f"协议号 {session_name} 尚未就绪，已请求协议号转发器刷新，请稍后重试"
        )
    return client


async def _resolve_backup_telethon_target(client, channel_id: int):
    """Resolve a backup channel using the selected protocol account's cache.

    A raw ``-100…`` channel ID has no access hash. Telethon can only send to it
    after that protocol account has seen the channel as a dialog, so refresh
    the dialog list before producing an actionable configuration error.
    """
    try:
        return await client.get_input_entity(int(channel_id))
    except Exception as initial_exc:
        try:
            from telethon.utils import get_peer_id
        except Exception:
            get_peer_id = None
        async for dialog in client.iter_dialogs():
            entity = getattr(dialog, "entity", None)
            dialog_id = _as_int(getattr(dialog, "id", None))
            peer_id = None
            if get_peer_id and entity is not None:
                try:
                    peer_id = _as_int(get_peer_id(entity))
                except Exception:
                    pass
            # ``entity.id`` is only a bare peer ID, which is not globally
            # unique across Telegram peer types. Matching a Bot API ``-100…``
            # channel ID against it can select an unrelated user or group,
            # successfully send there, and then persist that message ID as a
            # false backup-channel mapping. Prefer Telethon's marked peer ID
            # (or the dialog's marked ID) for an exact channel match.
            raw_id = str(channel_id)
            expected_peer_id = int(channel_id)
            if peer_id == expected_peer_id or dialog_id == expected_peer_id:
                return getattr(dialog, "input_entity", None) or await client.get_input_entity(entity)
            # A legacy caller may supply a positive bare channel ID. Accept it
            # only for a channel-shaped entity; never use this relaxed match
            # for the normal Bot API ``-100…`` form.
            if not raw_id.startswith("-100"):
                bare_id = abs(expected_peer_id)
                is_channel = bool(
                    getattr(entity, "broadcast", False)
                    or getattr(entity, "megagroup", False)
                )
                if is_channel and _as_int(getattr(entity, "id", None)) == bare_id:
                    return getattr(dialog, "input_entity", None) or await client.get_input_entity(entity)
        raise RuntimeError(
            f"协议号无法识别备用频道 {channel_id}。请确认所选转发协议号已加入该频道，"
            "并用该账号打开过频道/刷新一次协议号频道列表后重试。"
        ) from initial_exc


async def _mirror_main_post_via_telethon(
    context: ContextTypes.DEFAULT_TYPE,
    config: dict,
    main_channel_id: int,
    main_message_id: int,
    backup_channel_id: int,
    *,
    main_message_ids: Optional[list[int]] = None,
):
    """Copy a post or full media album through protocol accounts without a forward source."""
    listen_client = await _get_backup_telethon_client(context, config, role="listen")
    forward_client = await _get_backup_telethon_client(context, config, role="forward")
    forward_target = await _resolve_backup_telethon_target(forward_client, backup_channel_id)
    try:
        from channel.telethon_forwarder import _send_album_with_caption, _send_message_safe
    except Exception as exc:
        raise RuntimeError(f"无法加载协议号发送工具：{exc}") from exc

    source_ids = main_message_ids or [main_message_id]
    source_ids = [
        message_id
        for message_id in (_as_int(value) for value in source_ids)
        if message_id is not None
    ]
    if not source_ids:
        raise RuntimeError("主频道同步缺少消息 ID")

    if len(source_ids) == 1:
        source_messages = [
            await listen_client.get_messages(main_channel_id, ids=source_ids[0])
        ]
    else:
        source_messages = list(
            await listen_client.get_messages(main_channel_id, ids=source_ids)
        )
    source_messages = [message for message in source_messages if message is not None]
    if not source_messages:
        raise RuntimeError("监听协议号未找到主频道原消息")

    # Some valid channel posts have neither reusable text nor downloadable
    # media through Telethon (for example a special/unsupported post or a
    # webpage-only shell). Sending such a payload raises “message cannot be
    # empty”, and Bot API copy can reject the same type. Forward the original
    # message as a compatibility fallback; it preserves the post instead of
    # silently dropping the backup, though Telegram may show a forward label.
    if all(
        not (getattr(message, "message", None) or "").strip()
        and getattr(message, "media", None) is None
        for message in source_messages
    ):
        return await forward_client.forward_messages(forward_target, source_messages)

    # A Telegram album stores its caption on one item (usually the first). Use
    # that message as the caption source and send every media item together.
    # 相册处理：保留原有逻辑
    if len(source_messages) > 1:
        caption_message = next(
            (message for message in source_messages if getattr(message, "message", None)),
            source_messages[0],
        )
        files = [getattr(message, "media", None) for message in source_messages]
        # 过滤非文件类型的网页预览
        files = [media for media in files if media is not None and not isinstance(media, MessageMediaWebPage)]
        if files:
            return await _send_album_with_caption(
                forward_client,
                forward_target,
                files,
                caption=getattr(caption_message, "message", None) or "",
                entities=getattr(caption_message, "entities", None),
            )

    source_message = source_messages[0]
    text = getattr(source_message, "message", None) or ""
    entities = getattr(source_message, "entities", None)
    media = getattr(source_message, "media", None)
    
        # 网页预览不是文件，不能传给 send_file
    if isinstance(media, MessageMediaWebPage):
        media = None
        
    # send_message/send_file is a true copy: unlike forward_messages it does
    # not display “转发自 …” in the backup channel.
    return await _send_message_safe(
        forward_client,
        forward_target,
        text,
        entities=entities,
        file=media,
    )


async def _edit_backup_post_via_telethon(
    context: ContextTypes.DEFAULT_TYPE,
    config: dict,
    backup_channel_id: int,
    backup_message_id: int,
    source_message,
) -> None:


    client = await _get_backup_telethon_client(
        context,
        config,
        role="forward",
    )
    target = await _resolve_backup_telethon_target(client, backup_channel_id)

    text = (
        getattr(source_message, "text", None)
        or getattr(source_message, "caption", None)
        or ""
    )

    html_text = (
        getattr(source_message, "text_html", None)
        or getattr(source_message, "caption_html", None)
    )

    parse_mode = "html" if html_text is not None else None
    edit_text = html_text if html_text is not None else text

    media = getattr(source_message, "media", None)
    media_bytes = None
    file_name = "edited_media"

    # When this function is called by the PTB channel-post handler,
    # ``source_message`` is a Bot API Message rather than a Telethon Message.
    # Bot API Messages expose photo/video file IDs, not ``.media``.  Download
    # that file through the bot first, then give Telethon bytes to replace the
    # backup media.  Without this branch, captioned first album items only had
    # their text edited and their image was never replaced.
    if isinstance(media, (MessageMediaPhoto, MessageMediaDocument)):
        media_bytes = await client.download_media(source_message, file=bytes)
        file = getattr(source_message, "file", None)
        file_name = getattr(file, "name", None) or file_name
    elif not isinstance(media, MessageMediaWebPage):
        photos = getattr(source_message, "photo", None) or []
        attachment = photos[-1] if photos else getattr(source_message, "video", None)
        if attachment is not None:
            source_file = await context.bot.get_file(attachment.file_id)
            media_bytes = bytes(await source_file.download_as_bytearray())
            file_name = (
                getattr(attachment, "file_name", None)
                or ("edited_photo.jpg" if photos else "edited_video.mp4")
            )

    # 图片或视频发生变化时，下载新媒体并替换备用频道内容
    if media_bytes:
        media_file = io.BytesIO(media_bytes)
        media_file.name = file_name

        await client.edit_message(
            target,
            backup_message_id,
            edit_text,
            file=media_file,
            parse_mode=parse_mode,
        )
        return

    # 纯文字或网页链接：只修改文字
    await client.edit_message(
        target,
        backup_message_id,
        edit_text,
        parse_mode=parse_mode,
    )


def _schedule_backup_mirror_retry(
    context: ContextTypes.DEFAULT_TYPE,
    main_channel_id: int,
    backup_channel_id: int,
    source_message_ids: list[int],
    *,
    attempt: int,
) -> None:
    """Queue one deduplicated protocol-only retry for a backup mirror."""
    if attempt > BACKUP_MIRROR_RETRY_MAX_ATTEMPTS:
        return
    key = f"{main_channel_id}:{backup_channel_id}:{','.join(map(str, source_message_ids))}"
    retries = context.application.bot_data.setdefault(BACKUP_MIRROR_RETRY_KEY, {})
    if not isinstance(retries, dict):
        retries = {}
        context.application.bot_data[BACKUP_MIRROR_RETRY_KEY] = retries
    if key in retries:
        return
    retries[key] = attempt
    delay = BACKUP_MIRROR_RETRY_DELAY_SECONDS * attempt
    context.job_queue.run_once(
        _retry_backup_mirror,
        when=delay,
        data={
            "key": key,
            "attempt": attempt,
            "main_channel_id": int(main_channel_id),
            "backup_channel_id": int(backup_channel_id),
            "source_message_ids": list(source_message_ids),
        },
        name=f"publish-backup-mirror-retry:{key}:{attempt}",
    )
    print(
        "备用频道协议号同步将自动重试 "
        f"main={main_channel_id}/{source_message_ids[0]} backup={backup_channel_id} "
        f"attempt={attempt}/{BACKUP_MIRROR_RETRY_MAX_ATTEMPTS} delay={delay:g}s"
    )


async def _retry_backup_mirror(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Retry a failed protocol-account backup send using the original IDs."""
    data = context.job.data if context.job else {}
    if not isinstance(data, dict):
        return
    key = str(data.get("key") or "")
    retries = context.application.bot_data.get(BACKUP_MIRROR_RETRY_KEY, {})
    if isinstance(retries, dict):
        retries.pop(key, None)
    main_channel_id = _as_int(data.get("main_channel_id"))
    backup_channel_id = _as_int(data.get("backup_channel_id"))
    source_message_ids = [
        message_id
        for message_id in (_as_int(value) for value in data.get("source_message_ids", []))
        if message_id is not None
    ]
    attempt = int(data.get("attempt") or 0)
    if main_channel_id is None or backup_channel_id is None or not source_message_ids:
        return
    config = load_publish_config_for_channel(main_channel_id)
    if (
        config is None
        or not _backup_channel_use_telethon(config)
        or backup_channel_id not in _backup_channel_ids(config, main_channel_id)
    ):
        return
    await _mirror_main_post_to_backup(
        context,
        config,
        main_channel_id,
        source_message_ids[0],
        backup_channel_id=backup_channel_id,
        main_message_ids=source_message_ids,
        _retry_attempt=attempt,
    )


async def _mirror_main_post_to_backup_once(
    context: ContextTypes.DEFAULT_TYPE,
    config: dict,
    main_channel_id: int,
    main_message_id: int,
    *,
    backup_channel_id: Optional[int] = None,
    main_message_ids: Optional[list[int]] = None,
    _retry_attempt: int = 0,
):
    """Perform one checked copy while the caller owns the backup-mirror lock.

    A backup failure must not roll back the successfully published primary post.
    Keyword/report routing remains bound to the primary channel only.
    """
    backup_channel_id = _as_int(backup_channel_id) if backup_channel_id is not None else _backup_channel_id(config, main_channel_id)
    if backup_channel_id is None:
        return None
    source_message_ids = main_message_ids or [main_message_id]
    source_message_ids = [
        message_id
        for message_id in (_as_int(value) for value in source_message_ids)
        if message_id is not None
    ]
    if not source_message_ids:
        print("备用频道同步跳过：主频道消息 ID 无效")
        return None

    existing_backup_ids = []
    for source_message_id in source_message_ids:
        mapping = _backup_post_mapping(main_channel_id, source_message_id, backup_channel_id)
        backup_message_id = _as_int(mapping.get("backup_message_id"))
        if (
            _as_int(mapping.get("backup_channel_id")) == backup_channel_id
            and backup_message_id is not None
        ):
            existing_backup_ids.append(backup_message_id)
    if len(existing_backup_ids) == len(source_message_ids):
        return SimpleNamespace(
            message_id=existing_backup_ids[0],
            message_ids=existing_backup_ids,
        )
    if existing_backup_ids:
        # Do not guess an album's missing source→target pairing. Re-copying a
        # partial group would duplicate the existing backup messages.
        print(
            "备用频道同步跳过：检测到不完整的相册镜像映射 "
            f"main={main_channel_id}/{main_message_id}"
        )
        return None

    inflight = context.application.bot_data.setdefault(
        BACKUP_MIRROR_INFLIGHT_KEY, set()
    )
    if not isinstance(inflight, set):
        inflight = set()
        context.application.bot_data[BACKUP_MIRROR_INFLIGHT_KEY] = inflight
    mirror_key = (int(main_channel_id), tuple(source_message_ids), int(backup_channel_id))
    if mirror_key in inflight:
        return None
    inflight.add(mirror_key)
    try:
        copied = None
        copied_via_telethon = False
        if _backup_channel_use_telethon(config):
            try:
                copied = await _mirror_main_post_via_telethon(
                    context,
                    config,
                    main_channel_id,
                    main_message_id,
                    backup_channel_id,
                    main_message_ids=source_message_ids,
                )
                copied_via_telethon = copied is not None
            except Exception as exc:
                # A selected protocol account is the authoritative transport:
                # falling back to the Bot API can lose premium/custom emoji
                # and leaves a backup post owned by a different sender. Do
                # not create a mapping unless the configured sender succeeds.
                print(
                    "备用频道协议号同步失败，已跳过机器人兜底以保留会员表情 "
                    f"main={main_channel_id}/{main_message_id} backup={backup_channel_id}: {exc}"
                )
                _schedule_backup_mirror_retry(
                    context,
                    int(main_channel_id),
                    int(backup_channel_id),
                    source_message_ids,
                    attempt=_retry_attempt + 1,
                )
                return None

        if copied is None and len(source_message_ids) == 1:
            copied = await _retry_flood_control(
                lambda: context.bot.copy_message(
                    chat_id=backup_channel_id,
                    from_chat_id=main_channel_id,
                    message_id=source_message_ids[0],
                ),
                action="同步主频道到备用频道",
            )
        elif copied is None:
            copied = await _retry_flood_control(
                lambda: context.bot.copy_messages(
                    chat_id=backup_channel_id,
                    from_chat_id=main_channel_id,
                    message_ids=source_message_ids,
                ),
                action="同步主频道相册到备用频道",
            )
        copied_items = list(copied) if isinstance(copied, (list, tuple)) else [copied]
        backup_message_ids = _copied_message_ids(copied_items)
        if not backup_message_ids:
            raise RuntimeError("备用频道同步没有返回消息 ID")

        # ``copy_messages`` / Telethon album send returns one ID per item in
        # source order. Persist every pair, not only the first album image.
        # Never guess a partial pairing: a wrong mapping would make a later
        # edit replace an unrelated backup post.
        if len(source_message_ids) != len(backup_message_ids):
            # Telegram can occasionally accept only part of an album. Those
            # returned IDs are known to belong to this exact attempt, so clean
            # them up before retrying the whole album. Leaving them behind was
            # the cause of duplicate, image-missing backup posts.
            await _discard_partial_backup_copy(
                context,
                config,
                backup_channel_id,
                backup_message_ids,
                transport="telethon" if copied_via_telethon else "bot",
            )
            detail = (
                "主、备用频道复制消息数量不一致，已清理残片并准备重试 "
                f"source={len(source_message_ids)} backup={len(backup_message_ids)}"
            )
            print(
                f"{detail} main={main_channel_id}/{main_message_id} "
                f"target={backup_channel_id}"
            )
            if copied_via_telethon:
                _schedule_backup_mirror_retry(
                    context,
                    int(main_channel_id),
                    int(backup_channel_id),
                    source_message_ids,
                    attempt=_retry_attempt + 1,
                )
            return None
        _record_backup_post_mappings(
            main_channel_id,
            backup_channel_id,
            list(zip(source_message_ids, backup_message_ids)),
            transport="telethon" if copied_via_telethon else "bot",
        )
        return copied_items[0] if copied_items else None
    except Exception as exc:
        print(
            "备用频道同步失败 "
            f"main={main_channel_id}/{main_message_id} backup={backup_channel_id}: {exc}"
        )
        return None
    finally:
        inflight.discard(mirror_key)


async def _mirror_main_post_to_backup(
    context: ContextTypes.DEFAULT_TYPE,
    config: dict,
    main_channel_id: int,
    main_message_id: int,
    *,
    backup_channel_id: Optional[int] = None,
    main_message_ids: Optional[list[int]] = None,
    _retry_attempt: int = 0,
):
    """Copy a main post once per backup channel, despite concurrent updates.

    One publication can be seen by several handlers at once.  Serialize the
    map lookup and delivery for this bot: after the first handler saves the
    source→backup mapping, every later handler re-checks it and returns
    without making another Telegram post.
    """
    bot_data = context.application.bot_data
    lock = bot_data.get(BACKUP_MIRROR_LOCK_KEY)
    if lock is None:
        lock = asyncio.Lock()
        bot_data[BACKUP_MIRROR_LOCK_KEY] = lock

    async with lock:
        return await _mirror_main_post_to_backup_once(
            context,
            config,
            main_channel_id,
            main_message_id,
            backup_channel_id=backup_channel_id,
            main_message_ids=main_message_ids,
            _retry_attempt=_retry_attempt,
        )


async def _mirror_main_post_to_backups(
    context: ContextTypes.DEFAULT_TYPE,
    config: dict,
    main_channel_id: int,
    main_message_id: int,
    *,
    main_message_ids: Optional[list[int]] = None,
) -> bool:
    """Mirror a source post to every configured backup channel."""
    targets = _backup_channel_ids(config, main_channel_id)
    if not targets:
        return False
    results = []
    for backup_channel_id in targets:
        result = await _mirror_main_post_to_backup(
            context,
            config,
            main_channel_id,
            main_message_id,
            backup_channel_id=backup_channel_id,
            main_message_ids=main_message_ids,
        )
        results.append(result is not None)
    return any(results)


async def _flush_main_channel_media_group_backup(context: ContextTypes.DEFAULT_TYPE):
    """Mirror a complete manually published main-channel media album."""
    job_data = context.job.data if context.job else {}
    key = str((job_data or {}).get("key") or "")
    revision = int((job_data or {}).get("revision") or 0)
    buffers = context.application.bot_data.get(
        MAIN_CHANNEL_MEDIA_GROUP_BACKUP_BUFFER_KEY, {}
    )
    entry = buffers.get(key) if isinstance(buffers, dict) else None
    if not isinstance(entry, dict) or int(entry.get("revision") or 0) != revision:
        return

    buffers.pop(key, None)
    main_channel_id = _as_int(entry.get("main_channel_id"))
    message_ids = sorted(
        {
            message_id
            for message_id in (_as_int(value) for value in entry.get("message_ids", []))
            if message_id is not None
        }
    )
    if main_channel_id is None or not message_ids:
        return

    # Reload the profile for this channel so a just-changed backup target is
    # respected. The root file is only the profile registry.
    config = load_publish_config_for_channel(main_channel_id)
    if config is None:
        return
    source_message = entry.get("source_message")
    if (
        bool(config.get("channel_post_write_report_enabled", False))
        and bool(config.get("comment_forward_enabled", False))
        and source_message is not None
    ):
        await _append_comment_submission_link_to_original_post(
            context, source_message, main_channel_id, message_ids[0]
        )
    await _mirror_main_post_to_backups(
        context,
        config,
        main_channel_id,
        message_ids[0],
        main_message_ids=message_ids,
    )


async def _queue_main_channel_media_group_backup(
    context: ContextTypes.DEFAULT_TYPE,
    msg,
    *,
    main_channel_id=None,
    main_message_id=None,
    source_message=None,
) -> None:
    """Collect a main-channel album before mirroring it to the backup.

    Most albums reach us as ``channel_post`` updates, but some bot/channel
    combinations only expose the linked-discussion automatic forwards.  The
    latter carry the source channel/message IDs separately, so callers can
    supply those IDs here while sharing the same album debounce.
    """
    main_channel_id = _as_int(
        main_channel_id
        if main_channel_id is not None
        else getattr(getattr(msg, "chat", None), "id", None)
    )
    message_id = _as_int(
        main_message_id
        if main_message_id is not None
        else getattr(msg, "message_id", None)
    )
    media_group_id = str(getattr(msg, "media_group_id", None) or "")
    if main_channel_id is None or message_id is None or not media_group_id:
        return

    key = f"{main_channel_id}:{media_group_id}"
    buffers = context.application.bot_data.setdefault(
        MAIN_CHANNEL_MEDIA_GROUP_BACKUP_BUFFER_KEY, {}
    )
    entry = buffers.setdefault(
        key,
        {
            "main_channel_id": main_channel_id,
            "message_ids": [],
            # Only direct main-channel updates can safely be edited to add a
            # report link. A linked-discussion auto-forward is not the source
            # channel message, so deliberately keep this unset for that path.
            "source_message": source_message,
            "revision": 0,
        },
    )
    if message_id not in entry["message_ids"]:
        entry["message_ids"].append(message_id)
    if source_message is not None:
        current_source_id = _as_int(
            getattr(entry.get("source_message"), "message_id", None)
        )
        if current_source_id is None or message_id < current_source_id:
            entry["source_message"] = source_message
    entry["revision"] = int(entry.get("revision") or 0) + 1

    context.job_queue.run_once(
        _flush_main_channel_media_group_backup,
        when=MAIN_CHANNEL_MEDIA_GROUP_BACKUP_WAIT_SECONDS,
        data={"key": key, "revision": entry["revision"]},
        name=f"publish-main-channel-media-group-backup:{key}",
    )


async def _edit_backup_post_via_bot(
    context: ContextTypes.DEFAULT_TYPE,
    backup_channel_id: int,
    backup_message_id: int,
    source_message,
) -> None:
    """Edit a backup post that was originally created by this bot."""
    if (media := _edited_message_media(source_message)) is not None:
        await context.bot.edit_message_media(
            chat_id=backup_channel_id,
            message_id=backup_message_id,
            media=media,
        )
    elif getattr(source_message, "text", None) is not None:
        await context.bot.edit_message_text(
            chat_id=backup_channel_id,
            message_id=backup_message_id,
            text=source_message.text or "",
            entities=getattr(source_message, "entities", None),
            disable_web_page_preview=True,
        )
    elif getattr(source_message, "caption", None) is not None:
        await context.bot.edit_message_caption(
            chat_id=backup_channel_id,
            message_id=backup_message_id,
            caption=source_message.caption or "",
            caption_entities=getattr(source_message, "caption_entities", None),
        )
    else:
        raise RuntimeError("主频道编辑不包含可同步的文本、说明或媒体")


def _message_has_custom_emoji(source_message) -> bool:
    """Whether a Bot API message contains Telegram custom-emoji entities."""
    for entities in (
        getattr(source_message, "entities", None),
        getattr(source_message, "caption_entities", None),
    ):
        for entity in entities or ():
            entity_type = getattr(entity, "type", None)
            if entity_type == MessageEntity.CUSTOM_EMOJI or str(entity_type) == "custom_emoji":
                return True
    return False


async def _sync_main_post_edit_to_one_backup(
    context: ContextTypes.DEFAULT_TYPE,
    source_message,
    config: dict,
    *,
    main_channel_id=None,
    main_message_id=None,
    backup_channel_id: Optional[int] = None,
) -> bool:
    """Synchronize an edited primary post's text/caption to its backup copy."""
    main_channel_id = _as_int(
        main_channel_id if main_channel_id is not None else config.get("channel_id")
    )
    main_message_id = _as_int(
        main_message_id if main_message_id is not None else getattr(source_message, "message_id", None)
    )
    backup_channel_id = _as_int(backup_channel_id) if backup_channel_id is not None else _backup_channel_id(config, main_channel_id)
    if main_channel_id is None or main_message_id is None or backup_channel_id is None:
        return False
    mapping = _backup_post_mapping(main_channel_id, main_message_id, backup_channel_id)
    if (
        _as_int(mapping.get("backup_channel_id")) != backup_channel_id
        or _as_int(mapping.get("backup_message_id")) is None
    ):
        # Posts cloned by the protocol forwarder before backup mirroring was
        # added already have their exact old→new IDs in history_forward_state.
        # Recover only those exact IDs. Do not infer a backup message from a
        # nearby post: manual posts can break the sequence and point an edit at
        # an unrelated B-channel message.
        historic = _collect_cloned_history_mappings(backup_channel_id, main_channel_id)
        historic_item = historic.get((main_channel_id, main_message_id), {})
        historic_backup_message_id = _as_int(historic_item.get("target_message_id"))
        resolved_backup_message_id = historic_backup_message_id

        if resolved_backup_message_id is None:
            # An edit must only ever target the existing mirrored message.
            # There is no safe way to identify it without an exact mapping;
            # publishing another copy here makes every image edit look like a
            # new post in the backup channel.
            print(
                "备用频道主帖编辑跳过：未找到原帖映射，不会重新发布 "
                f"main={main_channel_id}/{main_message_id} backup={backup_channel_id}"
            )
            return False

        _record_backup_post_mapping(
            main_channel_id,
            main_message_id,
            backup_channel_id,
            resolved_backup_message_id,
        )
        mapping = {
            "backup_channel_id": backup_channel_id,
            "backup_message_id": resolved_backup_message_id,
        }
    backup_message_id = int(mapping["backup_message_id"])
    mapping_transport = str(mapping.get("transport") or "")
    attempted_transports = []
    try:
        # A protocol-account mirror can fall back to the Bot API if that
        # account is temporarily unavailable. Record the actual sender for
        # new posts. For older mappings without that field, prefer the
        # configured protocol account, then try the bot once: only the
        # original sender can edit a channel post.
        prefer_telethon = (
            mapping_transport == "telethon"
            or (not mapping_transport and _backup_channel_use_telethon(config))
        )
        if prefer_telethon:
            attempted_transports.append("协议号")
            try:
                await _edit_backup_post_via_telethon(
                    context,
                    config,
                    backup_channel_id,
                    backup_message_id,
                    source_message,
                )
                _record_backup_post_mapping(
                    main_channel_id,
                    main_message_id,
                    backup_channel_id,
                    backup_message_id,
                    transport="telethon",
                )
                return True
            except Exception as telethon_exc:
                # A legacy mapping does not say whether a prior protocol
                # mirror fell back to Bot API. For ordinary content, try the
                # bot below before reporting an edit failure.
                last_exc = telethon_exc
        else:
            last_exc = None

        if _message_has_custom_emoji(source_message):
            # The protocol sender is required to retain premium/custom emoji
            # reliably. Leave the existing backup post intact rather than
            # silently replacing its entities through the Bot API fallback.
            detail = f"协议号编辑失败：{last_exc}" if last_exc is not None else "原帖由机器人发送"
            print(
                "备用频道主帖编辑跳过：帖子含会员表情，不会改用机器人以免表情丢失 "
                f"main={main_channel_id}/{main_message_id} "
                f"backup={backup_channel_id}/{backup_message_id}: {detail}"
            )
            return False

        attempted_transports.append("机器人")
        try:
            await _edit_backup_post_via_bot(
                context,
                backup_channel_id,
                backup_message_id,
                source_message,
            )
            _record_backup_post_mapping(
                main_channel_id,
                main_message_id,
                backup_channel_id,
                backup_message_id,
                transport="bot",
            )
            return True
        except Exception as bot_exc:
            if last_exc is not None:
                raise RuntimeError(
                    f"协议号编辑失败：{last_exc}; 机器人编辑失败：{bot_exc}"
                ) from bot_exc
            raise
    except Exception as exc:
        # Do not delete a mapping or create a replacement post after an edit
        # failure. The existing backup message is still the only valid target;
        # re-sending would duplicate a photo/video instead of editing it.
        if "message is not modified" not in str(exc).lower():
            print(
                "备用频道主帖编辑同步失败，已保留原帖且不会重新发布 "
                f"main={main_channel_id}/{main_message_id} backup={backup_channel_id}/{backup_message_id} "
                f"transports={'→'.join(attempted_transports)}: {exc}"
            )
        return False


async def _sync_main_post_edit_to_backup(
    context: ContextTypes.DEFAULT_TYPE,
    source_message,
    config: dict,
    *,
    main_channel_id=None,
    main_message_id=None,
) -> bool:
    """Synchronize a primary-post edit to every configured backup channel."""
    resolved_main = _as_int(
        main_channel_id if main_channel_id is not None else config.get("channel_id")
    )
    if resolved_main is None:
        return False
    results = []
    for backup_channel_id in _backup_channel_ids(config, resolved_main):
        results.append(await _sync_main_post_edit_to_one_backup(
            context,
            source_message,
            config,
            main_channel_id=resolved_main,
            main_message_id=main_message_id,
            backup_channel_id=backup_channel_id,
        ))
    return any(results)


async def _publish_comment_to_backup_discussion(
    context: ContextTypes.DEFAULT_TYPE,
    submission: dict,
    config: dict,
    main_channel_id: int,
    main_message_id: int,
) -> bool:
    """Reply below the backup channel's matching post, never as a standalone post."""
    backup_channel_id = _backup_channel_id(config, main_channel_id)
    if backup_channel_id is None:
        return False
    backup_post = _backup_post_mapping(main_channel_id, main_message_id)
    backup_message_id = _as_int(backup_post.get("backup_message_id"))
    if _as_int(backup_post.get("backup_channel_id")) != backup_channel_id or backup_message_id is None:
        print(
            "备用频道评论跳过：未找到主帖镜像映射 "
            f"main={main_channel_id}/{main_message_id} backup={backup_channel_id}"
        )
        return False

    comment_map = _load_comment_map()
    mapping = comment_map.get(_comment_map_key(backup_channel_id, backup_message_id))
    if not isinstance(mapping, dict):
        keyword_data = _load_keyword_map()
        _resolved, _failed, changed = await _restore_cloned_discussion_mappings(
            context,
            config=config,
            target_channel_id=backup_channel_id,
            target_message_ids=[backup_message_id],
            comment_map=comment_map,
            keyword_data=keyword_data,
        )
        if changed:
            _save_comment_map(comment_map)
            _save_keyword_map(keyword_data)
        mapping = comment_map.get(_comment_map_key(backup_channel_id, backup_message_id))
    if not isinstance(mapping, dict):
        print(
            "备用频道评论跳过：未找到备用帖讨论组映射 "
            f"backup={backup_channel_id}/{backup_message_id}"
        )
        return False

    discussion_chat_id = _as_int(mapping.get("discussion_chat_id"))
    discussion_message_id = _as_int(mapping.get("discussion_message_id"))
    if discussion_chat_id is None or discussion_message_id is None:
        return False
    try:
        copied = await context.bot.copy_message(
            chat_id=discussion_chat_id,
            from_chat_id=submission["user_chat_id"],
            message_id=submission["user_message_id"],
            reply_to_message_id=discussion_message_id,
            reply_markup=publish_buttons_keyboard(
                config,
                button_key="comment_buttons",
            ),
        )
        submission["backup_discussion_chat_id"] = discussion_chat_id
        submission["backup_discussion_message_id"] = copied.message_id
        return True
    except Exception as exc:
        print(
            "备用频道评论发布失败 "
            f"discussion={discussion_chat_id}/{discussion_message_id}: {exc}"
        )
        return False


def _checkin_command_text(config: dict, key: str, default: str) -> str:
    value = str((config or {}).get(key) or default).strip()
    return value[:30] or default


def _checkin_duration_seconds(config: dict) -> int:
    try:
        hours = int((config or {}).get("checkin_duration_hours", 8))
    except (TypeError, ValueError):
        hours = 8
    return max(1, min(hours, 168)) * 3600


CHECKIN_AUTO_REACTION_DEFAULT_EMOJI = "👍"
CHECKIN_AUTO_REACTION_CACHE_KEY = "checkin_auto_reaction_usernames"
CHECKIN_AUTO_REACTION_CACHE_SECONDS = 30


def _checkin_auto_reaction_emoji(config: dict) -> str:
    value = str((config or {}).get("checkin_auto_reaction_emoji") or "").strip()
    return value or CHECKIN_AUTO_REACTION_DEFAULT_EMOJI


def _clear_checkin_auto_reaction_cache(context: ContextTypes.DEFAULT_TYPE) -> None:
    context.application.bot_data.pop(CHECKIN_AUTO_REACTION_CACHE_KEY, None)


def _checkin_usernames_for_reaction(
    context: ContextTypes.DEFAULT_TYPE, config: dict
) -> set[str]:
    """Return every roster username without requiring an active check-in."""
    now_ts = int(time.time())
    checkin_channel_id = _checkin_channel_id(config)
    cached = context.application.bot_data.get(CHECKIN_AUTO_REACTION_CACHE_KEY)
    if (
        isinstance(cached, dict)
        and cached.get("channel_id") == checkin_channel_id
        and int(cached.get("expires_at", 0) or 0) > now_ts
    ):
        return {
            str(username).strip().lstrip("@").lower()
            for username in cached.get("usernames", [])
            if str(username).strip()
        }

    data = _load_checkin_posts()
    usernames = set()
    for post in data.get("posts", {}).values():
        if (
            not isinstance(post, dict)
            or _as_int(post.get("channel_id")) != checkin_channel_id
        ):
            continue
        usernames.update(
            str(username).strip().lstrip("@").lower()
            for username in (post.get("eligible_usernames") or [])
            if str(username).strip()
        )

    context.application.bot_data[CHECKIN_AUTO_REACTION_CACHE_KEY] = {
        "channel_id": checkin_channel_id,
        "usernames": sorted(usernames),
        "expires_at": now_ts + CHECKIN_AUTO_REACTION_CACHE_SECONDS,
    }
    return usernames


def _load_checkin_posts() -> dict:
    data = load_json(CHECKIN_POSTS_FILE)
    if not isinstance(data, dict):
        data = {}
    posts = data.get("posts")
    if not isinstance(posts, dict):
        posts = {}
    data["posts"] = posts
    return data


def _save_checkin_posts(data: dict) -> None:
    posts = data.get("posts", {}) if isinstance(data, dict) else {}
    if isinstance(posts, dict) and len(posts) > 5000:
        oldest = sorted(
            posts.items(),
            key=lambda item: int((item[1] or {}).get("created_at", 0) or 0),
        )[: len(posts) - 5000]
        for key, _ in oldest:
            posts.pop(key, None)
    save_json(CHECKIN_POSTS_FILE, data)


def _clean_keyword_value(value: str) -> str:
    text = str(value or "").strip().lstrip("#").strip()

    text = re.sub(
        r'(\d+)(p)',
        lambda m: f"{int(m.group(1)) // 100}{m.group(2)}",
        text
    )
    return text

def _user_mark_labels(config: dict) -> list[str]:
    labels = (config or {}).get("user_mark_labels", [])
    if not isinstance(labels, list):
        return []
    result = []
    for label in labels:
        value = str(label or "").strip()[:30]
        if value and value not in result:
            result.append(value)
    return result[:30]


def is_user_mark_report_group_member(user_id: int, config: dict) -> bool:
    """Whether a user exists in the bot's saved member list for the result group.

    The Bot API cannot enumerate every group member.  User marking therefore
    deliberately relies on the member records already collected by the bot,
    rather than making a live ``get_chat_member`` request here.
    """
    report_chat_id = _as_int((config or {}).get("user_mark_report_chat_id"))
    try:
        user_id = int(user_id)
    except (TypeError, ValueError):
        return False
    if report_chat_id is None or user_id <= 0:
        return False
    members = load_json(os.path.join("data", "group_users", f"{report_chat_id}.json"))
    return isinstance(members, dict) and str(user_id) in members


def _load_user_marks() -> dict:
    data = load_json(USER_MARK_FILE)
    if not isinstance(data, dict):
        data = {}
    users = data.get("users")
    if not isinstance(users, dict):
        data["users"] = {}
    return data


def _save_user_marks(data: dict) -> None:
    users = data.get("users", {}) if isinstance(data, dict) else {}
    if isinstance(users, dict) and len(users) > 20000:
        oldest = sorted(
            users,
            key=lambda user_id: int((users.get(user_id) or {}).get("updated_at", 0) or 0),
        )[:len(users) - 20000]
        for user_id in oldest:
            users.pop(user_id, None)
    save_json(USER_MARK_FILE, data)


def _user_mark_target_from_user(user) -> dict:
    return {
        "user_id": int(getattr(user, "id", 0) or 0),
        "name": str(getattr(user, "full_name", "") or getattr(user, "first_name", "") or "用户").strip(),
        "username": str(getattr(user, "username", "") or "").strip().lstrip("@"),
    }


def _user_mark_target_from_shared_user(shared_user) -> dict:
    """Build a mark target from Telegram's bottom-keyboard user picker."""
    first_name = str(getattr(shared_user, "first_name", "") or "").strip()
    last_name = str(getattr(shared_user, "last_name", "") or "").strip()
    username = str(getattr(shared_user, "username", "") or "").strip().lstrip("@")
    name = " ".join(part for part in (first_name, last_name) if part) or username or "用户"
    return {
        "user_id": int(getattr(shared_user, "user_id", 0) or 0),
        "name": name[:128],
        "username": username[:32],
    }


def _ensure_user_mark_target(target: dict) -> dict:
    data = _load_user_marks()
    user_id = int(target.get("user_id", 0) or 0)
    if user_id <= 0:
        return {}
    record = data["users"].setdefault(str(user_id), {
        "user_id": user_id,
        "name": "用户",
        "username": "",
        "marks": {},
        "updated_at": int(time.time()),
    })
    if not isinstance(record.get("marks"), dict):
        record["marks"] = {}
    if target.get("name"):
        record["name"] = str(target["name"])[:128]
    if target.get("username"):
        record["username"] = str(target["username"]).lstrip("@")[:32]
    record["updated_at"] = int(time.time())
    _save_user_marks(data)
    return record


def _user_mark_record(user_id: int) -> dict:
    data = _load_user_marks()
    record = data.get("users", {}).get(str(user_id), {})
    return record if isinstance(record, dict) else {}


def _user_mark_result_text(target: dict, config: dict) -> str:
    record = _user_mark_record(int(target.get("user_id", 0) or 0))
    name = str(record.get("name") or target.get("name") or "用户")
    username = str(record.get("username") or target.get("username") or "").lstrip("@")
    marks = record.get("marks", {}) if isinstance(record.get("marks"), dict) else {}
    labels = _user_mark_labels(config)
    total = sum(max(0, int(marks.get(label, 0) or 0)) for label in labels)
    lines = [
        "🏷 用户标记查询",
        "",
        f"用户：{name}" + (f" (@{username})" if username else ""),
        f"用户 ID：{target.get('user_id')}",
        f"标记总次数：{total}",
        "",
        "标签统计：",
    ]
    if labels:
        lines.extend(f"{label}：{int(marks.get(label, 0) or 0)} 次" for label in labels)
    else:
        lines.append("未配置可选标签。")
    return "\n".join(lines)


def _user_mark_result_keyboard(target_user_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("🏷 标记", callback_data=f"publish:user_mark_open:{target_user_id}")
    ]])


def _user_mark_selection_keyboard(labels: list[str], selected: set[int], target_user_id: int) -> InlineKeyboardMarkup:
    rows = []
    for index, label in enumerate(labels):
        rows.append([InlineKeyboardButton(
            f"{'✅' if index in selected else '☑️'} {label}",
            callback_data=f"publish:user_mark_toggle:{target_user_id}:{index}",
        )])
    rows.append([
        InlineKeyboardButton("✅ 确定", callback_data=f"publish:user_mark_confirm:{target_user_id}"),
        InlineKeyboardButton("🔄 重新选择", callback_data=f"publish:user_mark_reset:{target_user_id}"),
    ])
    return InlineKeyboardMarkup(rows)


def _user_mark_selection_text(target: dict, labels: list[str], selected: set[int]) -> str:
    name = str(target.get("name") or "用户")
    chosen = "、".join(labels[index] for index in sorted(selected) if 0 <= index < len(labels))
    return "\n".join([
        "🏷 选择标记标签",
        "",
        f"用户：{name}（ID：{target.get('user_id')}）",
        f"已选择：{chosen or '未选择'}",
        "",
        "可多选；完成后点击“确定”提交。",
    ])


def _user_mark_selection_state(context, query, target_user_id: int) -> dict:
    state = (context.user_data or {}).get(USER_MARK_SELECTION_KEY)
    message = getattr(query, "message", None)
    chat_id = getattr(getattr(message, "chat", None), "id", None)
    message_id = getattr(message, "message_id", None)
    if not isinstance(state, dict) or (
        state.get("target_user_id") != target_user_id
        or state.get("chat_id") != chat_id
        or state.get("message_id") != message_id
    ):
        record = _user_mark_record(target_user_id)
        state = {
            "target_user_id": target_user_id,
            "name": str(record.get("name") or "用户"),
            "username": str(record.get("username") or ""),
            "chat_id": chat_id,
            "message_id": message_id,
            "selected": set(),
        }
        context.user_data[USER_MARK_SELECTION_KEY] = state
    selected = state.get("selected", set())
    state["selected"] = set(selected) if isinstance(selected, (set, list, tuple)) else set()
    return state


async def _handle_user_mark_callback(query, context: ContextTypes.DEFAULT_TYPE, config: dict):
    parts = query.data.split(":")
    if len(parts) < 3:
        return await query.answer("标记参数无效。", show_alert=True)
    action = parts[1]
    try:
        target_user_id = int(parts[2])
    except (TypeError, ValueError):
        return await query.answer("用户参数无效。", show_alert=True)
    actor = getattr(query, "from_user", None)
    if not actor or not is_user_mark_report_group_member(getattr(actor, "id", 0), config):
        return await query.answer(
            "仅结果群的已记录成员可以查看或标记用户标签。",
            show_alert=True,
        )
    labels = _user_mark_labels(config)
    target_record = _user_mark_record(target_user_id)
    target = {
        "user_id": target_user_id,
        "name": str(target_record.get("name") or "用户"),
        "username": str(target_record.get("username") or ""),
    }
    if action == "user_mark_open":
        if not labels:
            return await query.answer("尚未配置可选标签。", show_alert=True)
        state = _user_mark_selection_state(context, query, target_user_id)
        await query.answer()
        return await query.edit_message_text(
            _user_mark_selection_text(target, labels, state["selected"]),
            reply_markup=_user_mark_selection_keyboard(labels, state["selected"], target_user_id),
        )
    if action == "user_mark_toggle":
        if len(parts) != 4:
            return await query.answer("标签参数无效。", show_alert=True)
        try:
            index = int(parts[3])
        except ValueError:
            return await query.answer("标签参数无效。", show_alert=True)
        if index < 0 or index >= len(labels):
            return await query.answer("标签已失效，请重新打开标记。", show_alert=True)
        state = _user_mark_selection_state(context, query, target_user_id)
        selected = state["selected"]
        if index in selected:
            selected.remove(index)
        else:
            selected.add(index)
        await query.answer()
        return await query.edit_message_text(
            _user_mark_selection_text(target, labels, selected),
            reply_markup=_user_mark_selection_keyboard(labels, selected, target_user_id),
        )
    if action == "user_mark_reset":
        state = _user_mark_selection_state(context, query, target_user_id)
        state["selected"] = set()
        await query.answer("已清空选择。")
        return await query.edit_message_text(
            _user_mark_selection_text(target, labels, state["selected"]),
            reply_markup=_user_mark_selection_keyboard(labels, state["selected"], target_user_id),
        )
    if action == "user_mark_confirm":
        state = _user_mark_selection_state(context, query, target_user_id)
        selected = sorted(index for index in state["selected"] if 0 <= index < len(labels))
        if not selected:
            return await query.answer("请先选择至少一个标签。", show_alert=True)
        data = _load_user_marks()
        record = data["users"].setdefault(str(target_user_id), {
            "user_id": target_user_id,
            "name": target["name"],
            "username": target["username"],
            "marks": {},
        })
        marks = record.setdefault("marks", {})
        for index in selected:
            label = labels[index]
            marks[label] = int(marks.get(label, 0) or 0) + 1
        record["updated_at"] = int(time.time())
        _save_user_marks(data)
        context.user_data.pop(USER_MARK_SELECTION_KEY, None)
        await query.answer("✅ 标记已提交。")
        return await query.edit_message_text(
            _user_mark_result_text(target, config),
            reply_markup=_user_mark_result_keyboard(target_user_id),
        )
    return await query.answer("标记操作无效。", show_alert=True)


async def _handle_user_mark_users_shared(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """Show/manage marks for a user selected from the private bottom keyboard."""
    msg = update.message
    chat = update.effective_chat
    actor = update.effective_user
    shared = getattr(msg, "users_shared", None) if msg else None
    if not msg or not shared or int(getattr(shared, "request_id", 0) or 0) != USER_MARK_REQUEST_ID:
        return False
    if not chat or chat.type != "private":
        return True
    if not actor:
        return True

    config = load_publish_config()
    labels = _user_mark_labels(config)
    if not bool(config.get("user_mark_enabled", False)):
        await msg.reply_text("❌ 请先在投稿设置中开启“用户标记”。")
        return True
    if not is_user_mark_report_group_member(actor.id, config):
        await msg.reply_text("❌ 仅结果群的已记录成员可以使用用户标签。")
        return True
    if not labels:
        await msg.reply_text("❌ 请先在投稿设置的“用户标记设置”中配置可选标签。")
        return True

    users = list(getattr(shared, "users", ()) or ())[:1]
    if not users:
        await msg.reply_text("❌ 未收到所选用户的信息，请重新选择。")
        return True
    target = _user_mark_target_from_shared_user(users[0])
    if not target.get("user_id"):
        await msg.reply_text("❌ 所选用户无效，请重新选择。")
        return True

    _ensure_user_mark_target(target)
    await msg.reply_text(
        _user_mark_result_text(target, config),
        reply_markup=_user_mark_result_keyboard(target["user_id"]),
    )
    return True


async def _user_mark_users_shared_interceptor(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if await _handle_user_mark_users_shared(update, context):
        raise ApplicationHandlerStop


async def _handle_user_mark_query(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    msg = update.message
    chat = update.effective_chat
    if not msg or not chat or chat.type not in {"group", "supergroup"}:
        return False
    if str(msg.text or "").strip() != USER_MARK_COMMAND or not msg.reply_to_message:
        return False
    config = load_publish_config()
    if not bool(config.get("user_mark_enabled", False)):
        return False
    actor = update.effective_user
    if not actor or not is_user_mark_report_group_member(actor.id, config):
        return True
    report_chat_id = _as_int(config.get("user_mark_report_chat_id"))
    labels = _user_mark_labels(config)
    target_user = getattr(msg.reply_to_message, "from_user", None)
    if report_chat_id is None or not labels or not target_user or getattr(target_user, "is_bot", False):
        return True
    target = _user_mark_target_from_user(target_user)
    if not target.get("user_id"):
        return True
    _ensure_user_mark_target(target)
    try:
        await context.bot.send_message(
            chat_id=report_chat_id,
            text=_user_mark_result_text(target, config),
            reply_markup=_user_mark_result_keyboard(target["user_id"]),
        )
    except Exception as exc:
        print(f"发送用户标记查询结果失败: {exc}")
    return True


async def _user_mark_interceptor(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if await _handle_user_mark_query(update, context):
        raise ApplicationHandlerStop


def _checkin_post_key(channel_id: int, message_id: int) -> str:
    return f"{channel_id}:{message_id}"


CHECKIN_CHANNEL_OPTIONS = {
    "main": "主频道",
    "backup": "备用频道",
}


def _checkin_channel_mode(config: dict) -> str:
    mode = str((config or {}).get("checkin_channel") or "main").lower()
    return mode if mode in CHECKIN_CHANNEL_OPTIONS else "main"


def _checkin_channel_id(config: dict) -> Optional[int]:
    main_channel_id = _as_int((config or {}).get("channel_id"))
    if _checkin_channel_mode(config) == "backup":
        return _backup_channel_id(config or {}, main_channel_id) or main_channel_id
    return main_channel_id


def _checkin_channel_label(config: dict) -> str:
    mode = _checkin_channel_mode(config)
    channel_id = _checkin_channel_id(config)
    label = CHECKIN_CHANNEL_OPTIONS[mode]
    if mode == "backup" and channel_id == _as_int((config or {}).get("channel_id")):
        return f"{label}（未设置，已回退主频道）"
    return f"{label}：{channel_id if channel_id is not None else '未设置'}"


def _cleanup_expired_checkin_posts(data: dict, now_ts: int = None) -> bool:
    """Expire only check-in states; published posts remain eligible forever."""
    now_ts = int(now_ts or time.time())
    changed = False
    for post in data.get("posts", {}).values():
        if not isinstance(post, dict):
            continue
        checkins = post.get("checkins")
        if not isinstance(checkins, dict):
            post["checkins"] = {}
            changed = True
            continue
        for user_id, checkin in list(checkins.items()):
            if not isinstance(checkin, dict):
                checkins.pop(user_id, None)
                changed = True
                continue
            # Compatibility with older records that only had checked_at.
            expires_at = int(checkin.get("expires_at", 0) or 0)
            if expires_at and expires_at <= now_ts:
                checkins.pop(user_id, None)
                changed = True
    return changed


def _has_active_checkin(post: dict, now_ts: int) -> bool:
    """Return whether a registered post has at least one unexpired check-in."""
    checkins = post.get("checkins") if isinstance(post, dict) else None
    if not isinstance(checkins, dict):
        return False
    return any(
        isinstance(checkin, dict)
        and (
            not int(checkin.get("expires_at", 0) or 0)
            or int(checkin.get("expires_at", 0) or 0) > now_ts
        )
        for checkin in checkins.values()
    )


def _checkin_contact_keys(post: dict, config: dict) -> set[str]:
    """Return normalized Telegram contacts used to de-duplicate online posts."""
    usernames = {
        str(username or "").strip().lstrip("@").lower()
        for username in (post.get("eligible_usernames") or [])
    }
    usernames.discard("")
    if usernames:
        return usernames

    fields = post.get("fields", {}) if isinstance(post, dict) else {}
    if not isinstance(fields, dict):
        return set()
    configured_label = str(config.get("checkin_user_label") or "联系").strip()
    labels = [configured_label]
    for label in ("联系", "联系方式"):
        if label not in labels:
            labels.append(label)
    for label in labels:
        for value in fields.get(label, []) if isinstance(fields.get(label), list) else []:
            usernames.update(
                username.lower()
                for username in re.findall(r"@([A-Za-z0-9_]{5,32})", str(value or ""))
            )
    return usernames


def _current_main_online_checkin_posts(
    posts: list[dict], config: dict, now_ts: int,
) -> list[dict]:
    """Keep only configured check-in-channel posts, one newest post per contact."""
    checkin_channel_id = _checkin_channel_id(config)
    if checkin_channel_id is None:
        return []
    candidates = [
        post for post in posts
        if (
            isinstance(post, dict)
            and _as_int(post.get("channel_id")) == checkin_channel_id
            and _as_int(post.get("message_id")) is not None
            and _as_int(post.get("message_id")) > 0
            and _has_active_checkin(post, now_ts)
        )
    ]
    # If a contact has been reposted, show the newest current-main post only.
    # Stable ordering also keeps the generated text/link order predictable.
    candidates.sort(
        key=lambda post: (
            int(post.get("created_at", 0) or 0),
            int(post.get("message_id", 0) or 0),
        ),
        reverse=True,
    )
    selected = []
    seen_contacts = set()
    for post in candidates:
        contacts = _checkin_contact_keys(post, config)
        if contacts and contacts.intersection(seen_contacts):
            continue
        selected.append(post)
        seen_contacts.update(contacts)
    return selected


def _register_checkin_post(
    config: dict,
    channel_id: int,
    message_id: int,
    entries: list[dict],
) -> None:
    """Register eligible usernames and display fields for a newly published main post."""
    channel_id = _as_int(channel_id)
    message_id = _as_int(message_id)
    if (
        not bool(config.get("checkin_enabled", False))
        or channel_id is None
        or message_id is None
        or message_id <= 0
        or channel_id != _checkin_channel_id(config)
    ):
        return

    user_label = str(config.get("checkin_user_label") or "联系").strip()
    users = []
    fields: dict[str, list[str]] = {}
    for entry in entries or []:
        if not isinstance(entry, dict):
            continue
        label = str(entry.get("label") or "").strip()
        raw = str(entry.get("raw") or entry.get("key") or "").strip()
        if label and raw:
            fields.setdefault(label, [])
            if raw not in fields[label]:
                fields[label].append(raw)

    # The setting normally contains a field label such as “联系”. If an old
    # config contains a username/value instead, gracefully fall back to the
    # standard contact fields so publishing still creates a check-in record.
    user_labels = [user_label] if user_label in fields else []
    if not user_labels:
        user_labels = [label for label in ("联系", "联系方式") if label in fields]
    for label in user_labels:
        for raw in fields.get(label, []):
            for username in re.findall(r"@([A-Za-z0-9_]{5,32})", raw):
                if username.lower() not in users:
                    users.append(username.lower())
    if not users:
        # An edited post may remove its contact field. Remove any previous
        # eligibility record so users cannot keep checking in against stale data.
        data = _load_checkin_posts()
        key = _checkin_post_key(int(channel_id), int(message_id))
        if data.get("posts", {}).pop(key, None) is not None:
            _save_checkin_posts(data)
        return
    data = _load_checkin_posts()
    _cleanup_expired_checkin_posts(data)
    key = _checkin_post_key(int(channel_id), int(message_id))
    old = data["posts"].get(key, {})
    existing_checkins = old.get("checkins", {}) if isinstance(old, dict) else {}
    # Keep only still-eligible users after an admin edits a post.
    checkins = {
        uid: item for uid, item in existing_checkins.items()
        if isinstance(item, dict) and str(item.get("username", "")).lower() in users
    }
    now_ts = int(time.time())
    data["posts"][key] = {
        "channel_id": int(channel_id),
        "message_id": int(message_id),
        "created_at": int(old.get("created_at", now_ts) or now_ts) if isinstance(old, dict) else now_ts,
        "eligible_usernames": users,
        "fields": fields,
        "checkins": checkins,
    }
    _save_checkin_posts(data)


def _checkin_field_values(
    post: dict,
    label: str,
    *,
    recover_from_keyword_index: bool = True,
) -> list[str]:
    values = (post.get("fields", {}) or {}).get(label, [])
    if isinstance(values, list) and values:
        return [str(item) for item in values if item]
    # Scanning the complete keyword index is expensive.  The online roster
    # deliberately skips this legacy recovery path so it can reply promptly.
    if not recover_from_keyword_index:
        return []
    # Recover display fields for posts recorded by an older version before
    # fields were persisted in the check-in file.
    channel_id = _as_int(post.get("channel_id"))
    message_id = _as_int(post.get("message_id"))
    recovered = []
    for records in _load_keyword_map().values():
        for record in records if isinstance(records, list) else []:
            if (
                isinstance(record, dict)
                and _as_int(record.get("channel_id")) == channel_id
                and _as_int(record.get("channel_message_id")) == message_id
                and str(record.get("label") or "").strip() == label
            ):
                value = str(record.get("raw") or record.get("key") or "").strip()
                if value and value not in recovered:
                    recovered.append(value)
    return recovered


def _rebuild_checkin_posts_from_keyword_index(config: dict) -> int:
    """Recreate persistent check-in eligibility for posts indexed before this feature."""
    checkin_channel_id = _checkin_channel_id(config)
    if checkin_channel_id is None:
        return 0
    grouped: dict[int, list[dict]] = {}
    for records in _load_keyword_map().values():
        for record in records if isinstance(records, list) else []:
            if not isinstance(record, dict) or _as_int(record.get("channel_id")) != checkin_channel_id:
                continue
            message_id = _as_int(record.get("channel_message_id"))
            if message_id is None:
                continue
            grouped.setdefault(message_id, []).append({
                "label": record.get("label", ""),
                "raw": record.get("raw") or record.get("key") or "",
                "key": record.get("key", ""),
            })
    before = len(_load_checkin_posts().get("posts", {}))
    for message_id, entries in grouped.items():
        _register_checkin_post(config, checkin_channel_id, message_id, entries)
    after = len(_load_checkin_posts().get("posts", {}))
    return max(0, after - before)


def _checkin_display_labels(config: dict) -> list[str]:
    """Parse one or more online-roster display fields in their configured order."""
    raw = str((config or {}).get("checkin_display_label") or "艺名")
    labels = []
    for label in re.split(r"[+＋,，、\n]+", raw):
        label = label.strip()[:30]
        if label and label not in labels:
            labels.append(label)
    return labels or ["艺名"]


async def _hydrate_checkin_post_fields(
    context: ContextTypes.DEFAULT_TYPE,
    post: dict,
    config: dict,
) -> bool:
    """Fetch a legacy primary post through the active protocol client and re-extract fields."""
    display_labels = _checkin_display_labels(config)
    if all(_checkin_field_values(post, label) for label in display_labels):
        return False
    channel_id = _as_int(post.get("channel_id"))
    message_id = _as_int(post.get("message_id"))
    if channel_id is None or message_id is None:
        return False
    session_name = str(
        config.get("discussion_mapping_session")
        or _backup_channel_forward_session(config)
        or "main"
    ).strip()
    try:
        from channel.telethon_forwarder import SESSION_CLIENTS_BY_BOT, request_telethon_refresh
    except Exception:
        return False
    bot_name = str(context.application.bot_data.get("name", "") or "")
    client = SESSION_CLIENTS_BY_BOT.get(bot_name, {}).get(session_name)
    if client is None:
        request_telethon_refresh(bot_name)
        return False
    try:
        source = await client.get_messages(channel_id, ids=message_id)
        if source is None:
            return False
        entries = _extract_routing_keywords(
            SimpleNamespace(text=getattr(source, "message", "") or "", caption=None),
            config,
        )
        if not entries:
            return False
        _register_checkin_post(config, channel_id, message_id, entries)
        return True
    except Exception as exc:
        print(f"在线打卡补全帖子字段失败 channel={channel_id}/{message_id}: {exc}")
        return False


def _checkin_display_value(
    post: dict,
    config: dict,
    *,
    recover_from_keyword_index: bool = True,
) -> str:
    # Multiple configured fields are concatenated without a separator, e.g.
    # “艺名+课费” renders as “雪500p”.
    parts = []
    for label in _checkin_display_labels(config):
        values = _checkin_field_values(
            post,
            label,
            recover_from_keyword_index=recover_from_keyword_index,
        )
        if values:
            parts.append("、".join(_clean_keyword_value(item) for item in values))
    if parts:
        return "".join(parts)[:100]
    fallback_values = _checkin_field_values(
        post,
        str(config.get("checkin_user_label") or "联系").strip(),
        recover_from_keyword_index=recover_from_keyword_index,
    )
    if fallback_values:
        return "、".join(fallback_values)[:100]
    return "在线用户"


def _checkin_group_value_for_label(
    post: dict,
    label: str,
    *,
    recover_from_keyword_index: bool = True,
) -> str:
    """Read one configured roster grouping value from a post."""
    label = str(label or "").strip()
    if not label:
        return ""
    values = _checkin_field_values(
        post,
        label,
        recover_from_keyword_index=recover_from_keyword_index,
    )
    if values:
        return "、".join(_clean_keyword_value(item) for item in values)[:100]
    return "未分类"


def _checkin_group_value(
    post: dict,
    config: dict,
    *,
    recover_from_keyword_index: bool = True,
) -> str:
    return _checkin_group_value_for_label(
        post,
        str(config.get("checkin_group_label") or ""),
        recover_from_keyword_index=recover_from_keyword_index,
    )


def _checkin_subgroup_value(
    post: dict,
    config: dict,
    *,
    recover_from_keyword_index: bool = True,
) -> str:
    return _checkin_group_value_for_label(
        post,
        str(config.get("checkin_subgroup_label") or ""),
        recover_from_keyword_index=recover_from_keyword_index,
    )


def _group_online_checkin_posts(
    posts: list[dict],
    config: dict,
    *,
    recover_from_keyword_index: bool = True,
) -> dict[str, dict[str, list[dict]]]:
    """Group active check-in posts in primary -> secondary display order."""
    grouped: dict[str, dict[str, list[dict]]] = {}
    for post in posts:
        primary = _checkin_group_value(
            post,
            config,
            recover_from_keyword_index=recover_from_keyword_index,
        )
        secondary = _checkin_subgroup_value(
            post,
            config,
            recover_from_keyword_index=recover_from_keyword_index,
        )
        grouped.setdefault(primary, {}).setdefault(secondary, []).append(post)
    return grouped


# =========================
# 老师列表 / 收录展示
# 实现在 channel.publish_roster；下方注册前保留兼容 facade。
# =========================

def _online_baby_payload(config: dict):
    """Build the same online-baby roster used by manual group requests."""
    data = _load_checkin_posts()
    posts = data.get("posts", {}) if isinstance(data, dict) else {}
    if not isinstance(posts, dict) or not posts:
        return None

    online_posts = _current_main_online_checkin_posts(
        list(posts.values()), config, int(time.time())
    )
    if not online_posts:
        return None

    grouped = _group_online_checkin_posts(
        online_posts, config, recover_from_keyword_index=False
    )
    online_text = _checkin_command_text(config, "checkin_online_text", "在线宝宝")
    lines = [f"🟢 {online_text}"]
    link_items = []

    for group, subgrouped_posts in grouped.items():
        if group:
            lines.extend(["", f"【{group}】"])
        for subgroup, group_posts in subgrouped_posts.items():
            if subgroup:
                lines.append(f"〔{subgroup}〕")
            names = []
            for post in group_posts:
                channel_id = _as_int(post.get("channel_id"))
                message_id = _as_int(post.get("message_id"))
                link = (
                    _fallback_channel_message_link(channel_id, message_id)
                    if channel_id is not None and message_id is not None
                    else None
                )
                name_text = _checkin_display_value(
                    post, config, recover_from_keyword_index=False
                )
                names.append(name_text)
                if link:
                    link_items.append((name_text, link))
            if names:
                lines.append("  ".join(names))

    result_text = "\n".join(lines)
    entities = []
    search_start = 0
    for name_text, link in link_items:
        offset = result_text.find(name_text, search_start)
        if offset >= 0:
            entities.append(
                MessageEntity(
                    type=MessageEntity.TEXT_LINK,
                    offset=offset,
                    length=len(name_text),
                    url=link,
                )
            )
            search_start = offset + len(name_text)
    entities = MessageEntity.adjust_message_entities_to_utf_16(result_text, entities)
    return result_text, entities, len(online_posts)


def _utf16_text_length(text: str) -> int:
    """Telegram MessageEntity offsets and limits are measured in UTF-16 units."""
    return len(text.encode("utf-16-le")) // 2


ONLINE_BABY_ENTITIES_PER_MESSAGE = 90


def _split_online_baby_payload(
    text: str,
    entities: list[MessageEntity],
    *,
    limit: int = 4096,
) -> list[tuple[str, list[MessageEntity]]]:
    """Split the roster without losing text-link entities in later messages."""
    if (
        _utf16_text_length(text) <= limit
        and len(entities or []) <= ONLINE_BABY_ENTITIES_PER_MESSAGE
    ):
        return [(text, entities)]

    utf16_offsets = [0]
    for char in text:
        utf16_offsets.append(utf16_offsets[-1] + _utf16_text_length(char))

    chunks = []
    start = 0
    while start < len(text):
        end = start
        while end < len(text) and utf16_offsets[end + 1] - utf16_offsets[start] <= limit:
            end += 1

        # Keep roster groups together where possible. An entity crossing this
        # boundary is recreated in both messages below.
        if end < len(text):
            line_break = text.rfind("\n", start + 1, end + 1)
            if line_break > start:
                end = line_break + 1

        chunk_start = utf16_offsets[start]
        chunk_end = utf16_offsets[end]
        overlapping_entities = [
            entity
            for entity in entities or []
            if int(entity.offset) < chunk_end
            and int(entity.offset) + int(entity.length) > chunk_start
        ]
        # Telegram can reject or silently discard later formatting entities in
        # a very dense message. Keep each roster part well below that limit in
        # addition to the normal 4096-character text limit.
        if len(overlapping_entities) > ONLINE_BABY_ENTITIES_PER_MESSAGE:
            last_entity = overlapping_entities[ONLINE_BABY_ENTITIES_PER_MESSAGE - 1]
            entity_end = int(last_entity.offset) + int(last_entity.length)
            while end > start and utf16_offsets[end] > entity_end:
                end -= 1
            chunk_end = utf16_offsets[end]

        chunk_entities = []
        for entity in entities or []:
            entity_start = int(entity.offset)
            entity_end = entity_start + int(entity.length)
            overlap_start = max(chunk_start, entity_start)
            overlap_end = min(chunk_end, entity_end)
            if overlap_start >= overlap_end:
                continue

            entity_data = entity.to_dict()
            entity_data["offset"] = overlap_start - chunk_start
            entity_data["length"] = overlap_end - overlap_start
            chunk_entities.append(MessageEntity.de_json(entity_data, bot=None))

        chunks.append((text[start:end], chunk_entities))
        start = end

    return chunks


async def _send_online_baby_payload(
    context: ContextTypes.DEFAULT_TYPE,
    chat_id: int,
    text: str,
    entities: list[MessageEntity],
    *,
    config: Optional[dict] = None,
    reply_to_message=None,
) -> None:
    """Deliver every online-baby roster chunk with its matching link entities.

    A roster can span multiple messages.  The configured check-in buttons go
    on the final chunk so they remain visually at the bottom of the roster.
    """
    chunks = _split_online_baby_payload(text, entities)
    reply_markup = publish_buttons_keyboard(config or {}, button_key="checkin_buttons")
    for index, (chunk_text, chunk_entities) in enumerate(chunks):
        chunk_markup = reply_markup if index == len(chunks) - 1 else None
        if reply_to_message is not None:
            await reply_to_message.reply_text(
                chunk_text,
                entities=chunk_entities or None,
                disable_web_page_preview=True,
                reply_markup=chunk_markup,
            )
        else:
            await context.bot.send_message(
                chat_id=chat_id,
                text=chunk_text,
                entities=chunk_entities or None,
                disable_web_page_preview=True,
                reply_markup=chunk_markup,
            )


async def send_online_babies_to_group(
    context: ContextTypes.DEFAULT_TYPE,
    chat_id: int,
) -> bool:
    """Proactively publish the online-baby roster to one configured group."""
    config = load_default_publish_profile()
    if not bool(config.get("checkin_enabled", False)):
        return False
    payload = _online_baby_payload(config)
    if not payload:
        return False
    text, entities, _ = payload
    await _send_online_baby_payload(
        context,
        chat_id,
        text,
        entities,
        config=config,
    )
    return True


async def send_teachers_to_group(
    context: ContextTypes.DEFAULT_TYPE,
    chat_id: int,
    *,
    filter_text: str = "",
) -> bool:
    """Proactively publish the same filtered roster as ``老师 [参数]``."""
    config = load_default_publish_profile()
    if not bool(config.get("collection_display_enabled", False)):
        return False

    posts = _load_collection_display_posts(config)
    if not posts:
        return False

    filter_text = str(filter_text or "").strip()
    primary_label, secondary_label = _collection_display_category_labels(config)
    # Match the manual command: parameters filter only the configured category
    # fields, so do not publish an unexpected unfiltered roster when neither
    # category is configured.
    if filter_text and not primary_label and not secondary_label:
        return False

    items = _filter_collection_display_posts(posts, config, filter_text)
    if not items:
        return False

    token = _store_teacher_filter_result(config, filter_text, items)
    text, entities, keyboard = _teacher_list_filtered_payload(
        config, token, _TEACHER_LIST_FILTER_CACHE[token], page=0
    )
    await context.bot.send_message(
        chat_id=chat_id,
        text=text,
        entities=entities or None,
        disable_web_page_preview=True,
        reply_markup=keyboard,
    )
    return True


async def _handle_checkin_group_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    msg = update.message
    if not msg or not msg.text:
        return False
    chat = update.effective_chat
    if not chat or chat.type not in {"group", "supergroup"}:
        return False
    command = msg.text.strip()
    config = load_default_publish_profile()
    checkin_command = _checkin_command_text(config, "checkin_command_text", "打卡")
    cancel_command = _checkin_command_text(config, "checkin_cancel_command_text", "取消打卡")
    online_command = _checkin_command_text(config, "checkin_online_command_text", "在线宝宝")
    online_text = _checkin_command_text(config, "checkin_online_text", "在线宝宝")
    collection_command = _collection_display_command_text(config)

    collection_filter = ""
    if command == collection_command:
        collection_filter = ""
    elif command.startswith(collection_command) and len(command) > len(collection_command):
        suffix = command[len(collection_command):]
        if suffix[:1].isspace():
            collection_filter = suffix.strip()
        else:
            collection_filter = None
    else:
        collection_filter = None

    if collection_filter is not None:
        if not bool(config.get("collection_display_enabled", False)):
            # The feature switch is also a command gate: silently consume the
            # configured command so a disabled teacher list cannot fall through
            # to group AI or other ordinary-text handlers.
            return True
        await _reply_collection_display(
            msg, context, config, filter_text=collection_filter
        )
        return True

    # A bare category value is an alias for ``老师 <分类>``.  Only consume the
    # message when it actually matches a configured category, so unrelated
    # group chat can continue through the normal message pipeline.
    if bool(config.get("collection_display_enabled", False)):
        primary_label, secondary_label = _collection_display_category_labels(config)
        if command and (primary_label or secondary_label):
            posts = _load_collection_display_posts(config)
            if _filter_collection_display_posts(posts, config, command):
                await _reply_collection_display(
                    msg, context, config, filter_text=command, posts=posts
                )
                return True

    if command not in {checkin_command, cancel_command, online_command}:
        return False
    if not bool(config.get("checkin_enabled", False)):
        return False

    if command == online_command:
        started_at = time.perf_counter()
        payload = _online_baby_payload(config)
        if not payload:
            await msg.reply_text("当前暂无在线宝宝。")
            return True
        result_text, entities, online_count = payload
        await _send_online_baby_payload(
            context,
            int(update.effective_chat.id),
            result_text,
            entities,
            config=config,
            reply_to_message=msg,
        )
        elapsed = time.perf_counter() - started_at
        if elapsed >= 0.5:
            print(f"[性能] 在线宝宝响应耗时 {elapsed:.3f}s posts={online_count}")
        return True

    if not update.effective_user:
        return False
    data = _load_checkin_posts()
    if _cleanup_expired_checkin_posts(data):
        _save_checkin_posts(data)
    posts = data.get("posts", {})
    if not posts:
        _rebuild_checkin_posts_from_keyword_index(config)
        data = _load_checkin_posts()
        posts = data.get("posts", {})
    username = str(update.effective_user.username or "").strip().lstrip("@").lower()

    if command in {checkin_command, cancel_command}:
        if not username:
            # await msg.reply_text("❗ 打卡需要先设置 Telegram 用户名（@username）。")
            return True
        checkin_channel_id = _checkin_channel_id(config)
        matched = [
            post for post in posts.values()
            if (
                isinstance(post, dict)
                and _as_int(post.get("channel_id")) == checkin_channel_id
                and username in (post.get("eligible_usernames") or [])
            )
        ]
        if not matched:
            # await msg.reply_text("❗ 当前没有包含你用户名的有效帖子，无法打卡。")
            return True
        changed = 0
        for post in matched:
            checkins = post.setdefault("checkins", {})
            if command == checkin_command:
                
                now = datetime.now(BJ_TZ)
                expires_at_dt = now + timedelta(
                    seconds=_checkin_duration_seconds(config)
                )

                next_midnight = (now + timedelta(days=1)).replace(
                    hour=0,
                    minute=0,
                    second=0,
                    microsecond=0,
                )

                if expires_at_dt > next_midnight:
                    expires_at_dt = next_midnight
                    
                # 最终仍然保存 Unix 时间戳
                expires_at = int(expires_at_dt.timestamp())
    
                checkins[str(update.effective_user.id)] = {
                    "username": username,
                    "name": update.effective_user.full_name,
                    "checked_at": int(time.time()),
                    "expires_at": expires_at,
                }
                changed += 1
            elif str(update.effective_user.id) in checkins:
                checkins.pop(str(update.effective_user.id), None)
                changed += 1
        _save_checkin_posts(data)
        _clear_checkin_auto_reaction_cache(context)
        await msg.reply_text(
            f"✅ 已{'打卡' if command == checkin_command else '取消打卡'}，"
            f"{'打卡成功，牛马上线' if command == checkin_command else '下线成功，祝早日财富自由'}"
        )
        return True

    return True


async def _checkin_group_interceptor(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if await _handle_checkin_group_message(update, context):
        raise ApplicationHandlerStop


async def _auto_react_to_online_checkin_member(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    """Add the configured reaction when a currently online roster member speaks."""
    message = update.message
    chat = update.effective_chat
    user = update.effective_user
    if (
        not message
        or not chat
        or chat.type not in {"group", "supergroup"}
        or not user
        or bool(getattr(user, "is_bot", False))
    ):
        return

    config = load_default_publish_profile()
    if not (
        bool(config.get("checkin_enabled", False))
        and bool(config.get("checkin_auto_reaction_enabled", False))
    ):
        return
    username = str(getattr(user, "username", "") or "").strip().lstrip("@").lower()
    if not username or username not in _checkin_usernames_for_reaction(context, config):
        return

    try:
        await context.bot.set_message_reaction(
            chat_id=chat.id,
            message_id=message.message_id,
            reaction=_checkin_auto_reaction_emoji(config),
        )
    except TelegramError as exc:
        # Groups may restrict available reactions; do not let that affect the
        # member's normal message processing.
        print(f"在线打卡自动点赞失败 chat={chat.id} message={message.message_id}: {exc}")


def _checkin_settings_text(config: dict) -> str:
    group_label = str(config.get("checkin_group_label") or "").strip() or "不分组"
    subgroup_label = str(config.get("checkin_subgroup_label") or "").strip() or "不分组"
    return "\n".join([
        "🟢 在线打卡设置",
        "",
        f"状态：{'✅ 开启' if config.get('checkin_enabled', False) else '🚫 关闭'}",
        f"打卡频道：{_checkin_channel_label(config)}",
        f"有效时间：{_checkin_duration_seconds(config) // 3600} 小时",
        f"打卡用户名字段：{config.get('checkin_user_label') or '联系'}",
        f"展示文字字段：{config.get('checkin_display_label') or '艺名'}",
        f"一级分组字段：{group_label}",
        f"二级分组字段：{subgroup_label}",
        f"打卡文案：{_checkin_command_text(config, 'checkin_command_text', '打卡')}",
        f"取消文案：{_checkin_command_text(config, 'checkin_cancel_command_text', '取消打卡')}",
        f"在线展示文案：{_checkin_command_text(config, 'checkin_online_command_text', '在线宝宝')}",
        f"展示文案：{_checkin_command_text(config, 'checkin_online_text', '在线宝宝')}",
        f"榜单人员发言自动点赞：{'✅ 开启' if config.get('checkin_auto_reaction_enabled', False) else '🚫 关闭'}",
        f"点赞表情：{_checkin_auto_reaction_emoji(config)}"
        + ("（默认）" if not str(config.get('checkin_auto_reaction_emoji') or '').strip() else ""),
        f"底部按钮：{len(_publish_buttons(config, 'checkin_buttons'))} 个",
        "",
        "管理员发布带 @用户名 的主频道帖子后，对应用户可按上述文案打卡或取消。设置底部按钮后，会显示在在线榜单消息底部。",
    ])


def _checkin_settings_keyboard(config: dict) -> InlineKeyboardMarkup:
    enabled = bool(config.get("checkin_enabled", False))
    group_label = str(config.get("checkin_group_label") or "").strip() or "不分组"
    subgroup_label = str(config.get("checkin_subgroup_label") or "").strip() or "不分组"
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(
            f"{'✅' if enabled else '🚫'} 在线打卡",
            callback_data="publish:toggle_checkin",
        )],
        [InlineKeyboardButton(
            f"🔗 打卡频道：{_checkin_channel_label(config)}",
            callback_data="publish:toggle_checkin_channel",
        )],
        [InlineKeyboardButton(
            f"⏱ 有效时间：{_checkin_duration_seconds(config) // 3600} 小时",
            callback_data="publish:checkin_duration",
        )],
        [
            InlineKeyboardButton(
                f"👤 用户名字段：{config.get('checkin_user_label') or '联系'}",
                callback_data="publish:checkin_user_label",
            ),
            InlineKeyboardButton(
                f"📝 展示字段：{config.get('checkin_display_label') or '艺名'}",
                callback_data="publish:checkin_display_label",
            ),
        ],
        [
            InlineKeyboardButton(
                f"🗂 一级分组：{group_label}",
                callback_data="publish:checkin_group_label",
            ),
            InlineKeyboardButton(
                f"🗃 二级分组：{subgroup_label}",
                callback_data="publish:checkin_subgroup_label",
            ),
        ],
        [
            InlineKeyboardButton(
                f"✅ 打卡文案：{_checkin_command_text(config, 'checkin_command_text', '打卡')}",
                callback_data="publish:checkin_command_text",
            ),
            InlineKeyboardButton(
                f"🚫 取消文案：{_checkin_command_text(config, 'checkin_cancel_command_text', '取消打卡')}",
                callback_data="publish:checkin_cancel_command_text",
            ),
        ],
        [   InlineKeyboardButton(
                f"🟢 在线文案：{_checkin_command_text(config, 'checkin_online_command_text', '在线宝宝')}",
                callback_data="publish:checkin_online_command_text",
            ),
            InlineKeyboardButton(
            f"输出正文文案：{_checkin_command_text(config, 'checkin_online_text', '在线宝宝')}",
            callback_data="publish:checkin_online_text",
            )
        ],
        [InlineKeyboardButton(
            f"{'✅' if bool(config.get('checkin_auto_reaction_enabled', False)) else '🚫'} 榜单人员发言自动点赞",
            callback_data="publish:toggle_checkin_auto_reaction",
        )],
        [InlineKeyboardButton(
            f"👍 点赞表情：{_checkin_auto_reaction_emoji(config)}",
            callback_data="publish:checkin_auto_reaction_emoji",
        )],
        [InlineKeyboardButton(
            f"🔘 底部按钮设置（{len(_publish_buttons(config, 'checkin_buttons'))}）",
            callback_data="publish:checkin_buttons",
        )],
        [InlineKeyboardButton("⬅️ 返回", callback_data="publish:back")],
    ])


def _collection_display_settings_text(config: dict) -> str:
    group_label = str(config.get("collection_display_group_label") or "").strip() or "不分组"
    subgroup_label = str(config.get("collection_display_subgroup_label") or "").strip() or "不分组"
    return "\n".join([
        "📚 收录展示设置",
        "",
        f"状态：{'✅ 开启' if config.get('collection_display_enabled', False) else '🚫 关闭'}",
        f"触发文案：{_collection_display_command_text(config)}",
        f"展示标题：{_checkin_command_text(config, 'collection_display_text', '收录老师')}",
        f"展示字段：{config.get('collection_display_label') or '艺名'}",
        f"链接频道：{_collection_display_channel_label(config)}",
        f"一级分组字段：{group_label}",
        f"二级分组字段：{subgroup_label}",
        "",
        "展示字段可填写“#”：会显示关键词设置中提取的所有 #关键词（例如 #成都 #高新区）。",
        "在群内发送触发文案（例如“老师”）即可分页展示；可加一级/二级分类参数，例如“老师 成都”。",
    ])


def _collection_display_settings_keyboard(config: dict) -> InlineKeyboardMarkup:
    enabled = bool(config.get("collection_display_enabled", False))
    group_label = str(config.get("collection_display_group_label") or "").strip() or "不分组"
    subgroup_label = str(config.get("collection_display_subgroup_label") or "").strip() or "不分组"
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(
            f"{'✅' if enabled else '🚫'} 收录展示",
            callback_data="publish:toggle_collection_display",
        )],
        [
            InlineKeyboardButton(
                f"💬 触发文案：{_collection_display_command_text(config)}",
                callback_data="publish:collection_display_command_text",
            ),
            InlineKeyboardButton(
                f"📌 展示标题：{_checkin_command_text(config, 'collection_display_text', '收录老师')}",
                callback_data="publish:collection_display_text",
            ),
        ],
        [InlineKeyboardButton(
            f"📝 展示字段：{config.get('collection_display_label') or '艺名'}",
            callback_data="publish:collection_display_label",
        )],
        [InlineKeyboardButton(
            f"🔗 链接频道：{_collection_display_channel_label(config)}",
            callback_data="publish:toggle_collection_display_channel",
        )],
        [
            InlineKeyboardButton(
                f"🗂 一级分组：{group_label}",
                callback_data="publish:collection_display_group_label",
            ),
            InlineKeyboardButton(
                f"🗃 二级分组：{subgroup_label}",
                callback_data="publish:collection_display_subgroup_label",
            ),
        ],
        [InlineKeyboardButton("⬅️ 返回发布设置", callback_data="publish:back")],
    ])


def _user_mark_settings_text(config: dict) -> str:
    report_chat_id = _as_int(config.get("user_mark_report_chat_id"))
    labels = _user_mark_labels(config)
    return "\n".join([
        "🏷 用户标记设置",
        "",
        f"状态：{'✅ 开启' if config.get('user_mark_enabled', False) else '🚫 关闭'}",
        f"固定命令：回复用户消息后发送“{USER_MARK_COMMAND}”",
        f"结果群：{report_chat_id if report_chat_id is not None else '未设置'}",
        f"可选标签：{'、'.join(labels) if labels else '未设置'}",
        "",
        "仅结果群中机器人已记录的成员可以使用用户标签；查询结果会发送到结果群。",
        "点击“标记”可多选标签，确定后每个已选标签加 1。",
    ])


def _user_mark_settings_keyboard(config: dict) -> InlineKeyboardMarkup:
    enabled = bool(config.get("user_mark_enabled", False))
    labels = _user_mark_labels(config)
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(
            f"{'✅' if enabled else '🚫'} 用户标记",
            callback_data="publish:toggle_user_mark",
        )],
        [InlineKeyboardButton(
            f"👥 结果群：{_as_int(config.get('user_mark_report_chat_id')) or '未设置'}",
            callback_data="publish:user_mark_report_chat",
        )],
        [InlineKeyboardButton(
            f"🏷 设置标签（{len(labels)}）",
            callback_data="publish:user_mark_labels",
        )],
        [InlineKeyboardButton("🗑 清空标签", callback_data="publish:user_mark_labels_clear")],
        [InlineKeyboardButton("⬅️ 返回", callback_data="publish:back")],
    ])


async def _handle_user_mark_settings_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    stage = (context.user_data or {}).get(USER_MARK_SETTING_KEY)
    if not stage:
        return False
    msg = update.message
    if not msg or not msg.text or not update.effective_user:
        return True
    if not has_admin_permission(context, update.effective_user.id, "submission_config"):
        context.user_data.pop(USER_MARK_SETTING_KEY, None)
        return False
    value = msg.text.strip()
    config = load_publish_config()
    if value in {"取消", "返回"}:
        context.user_data.pop(USER_MARK_SETTING_KEY, None)
        await msg.reply_text("已取消用户标记设置。", reply_markup=_user_mark_settings_keyboard(config))
        return True
    if stage == "report_chat":
        chat_id = _as_int(value)
        if chat_id is None or chat_id >= 0:
            await msg.reply_text("❗ 请输入目标群 ID，例如：-1001234567890。")
            return True
        config["user_mark_report_chat_id"] = chat_id
    elif stage == "labels":
        labels = []
        for label in re.split(r"[,，、\n]+", value):
            label = label.strip()[:30]
            if label and label not in labels:
                labels.append(label)
        if not labels:
            await msg.reply_text("❗ 请至少输入一个标签，多个标签可用逗号或换行分隔。")
            return True
        config["user_mark_labels"] = labels[:30]
    else:
        context.user_data.pop(USER_MARK_SETTING_KEY, None)
        return False
    save_publish_config(config)
    context.user_data.pop(USER_MARK_SETTING_KEY, None)
    await msg.reply_text("✅ 用户标记设置已保存。\n\n" + _user_mark_settings_text(config), reply_markup=_user_mark_settings_keyboard(config))
    return True


def _record_publish_channel_change(config: dict, old_channel_id, new_channel_id) -> None:
    """Remember a main-channel switch for later automatic history rebinding."""
    old_channel_id = _as_int(old_channel_id)
    new_channel_id = _as_int(new_channel_id)
    if old_channel_id is None or new_channel_id is None or old_channel_id == new_channel_id:
        return
    history = config.get("channel_change_history")
    if not isinstance(history, list):
        history = []
    record = {
        "old_channel_id": old_channel_id,
        "new_channel_id": new_channel_id,
        "changed_at": int(time.time()),
    }
    history = [
        item for item in history
        if not (
            isinstance(item, dict)
            and _as_int(item.get("old_channel_id")) == old_channel_id
            and _as_int(item.get("new_channel_id")) == new_channel_id
        )
    ]
    history.append(record)
    config["channel_change_history"] = history[-20:]
    config["pending_history_post_migration"] = record


def _promotable_backup_post_pairs(old_channel_id: int, backup_channel_id: int) -> list[tuple[int, int]]:
    """Return the recorded old-main → backup message pairs for a failover.

    A backup channel is populated by the normal mirror flow, which stores an
    exact message-ID pair for every copied post (including every item of an
    album).  Those pairs let us move local indexes without reading the old,
    potentially inaccessible channel.
    """
    pairs = []
    mappings = _load_backup_post_map().get("mappings", {})
    if not isinstance(mappings, dict):
        return pairs
    for raw_key, mapping in mappings.items():
        if not isinstance(mapping, dict):
            continue
        try:
            source_channel_text, source_message_text = str(raw_key).rsplit(":", 1)
        except ValueError:
            continue
        source_channel_id = _as_int(source_channel_text)
        source_message_id = _as_int(source_message_text)
        mirror = _backup_post_mapping(source_channel_id, source_message_id, backup_channel_id)
        target_channel_id = _as_int(mirror.get("backup_channel_id"))
        target_message_id = _as_int(mirror.get("backup_message_id"))
        if (
            source_channel_id == old_channel_id
            and target_channel_id == backup_channel_id
            and source_message_id is not None
            and source_message_id > 0
            and target_message_id is not None
            and target_message_id > 0
        ):
            pairs.append((source_message_id, target_message_id))
    return sorted(set(pairs))


def _clear_or_apply_promoted_discussion_mapping(
    keyword_data: dict,
    comment_map: dict,
    channel_id: int,
    message_id: int,
) -> bool:
    """Do not retain the old channel's discussion ID after a failover.

    If we already know the promoted backup post's own linked-discussion
    message, apply it.  Otherwise clear the stale source mapping so a new
    comment is never posted under the sealed channel's discussion thread.
    """
    mapping = comment_map.get(_comment_map_key(channel_id, message_id))
    discussion_chat_id = _as_int(mapping.get("discussion_chat_id")) if isinstance(mapping, dict) else None
    discussion_message_id = _as_int(mapping.get("discussion_message_id")) if isinstance(mapping, dict) else None
    changed = False
    for records in keyword_data.values():
        for record in records if isinstance(records, list) else []:
            if not isinstance(record, dict):
                continue
            if (
                _as_int(record.get("channel_id")) != channel_id
                or _as_int(record.get("channel_message_id")) != message_id
            ):
                continue
            if discussion_chat_id is not None and discussion_message_id is not None:
                if (
                    _as_int(record.get("discussion_chat_id")) != discussion_chat_id
                    or _as_int(record.get("discussion_message_id")) != discussion_message_id
                ):
                    record["discussion_chat_id"] = discussion_chat_id
                    record["discussion_message_id"] = discussion_message_id
                    changed = True
            else:
                for field in ("discussion_chat_id", "discussion_message_id"):
                    if field in record:
                        record.pop(field, None)
                        changed = True
    return changed


def _relocate_checkin_posts(
    source_channel_id: int,
    target_channel_id: int,
    message_pairs: list[tuple[int, int]],
) -> int:
    """Move online-roster records to their mirrored or reposted channel posts."""
    data = _load_checkin_posts()
    posts = data["posts"]
    moved = 0
    for source_message_id, target_message_id in message_pairs:
        old_key = _checkin_post_key(source_channel_id, source_message_id)
        new_key = _checkin_post_key(target_channel_id, target_message_id)
        record = posts.pop(old_key, None)
        if not isinstance(record, dict):
            continue
        record["channel_id"] = target_channel_id
        record["message_id"] = target_message_id
        # A collision is unusual, but retaining all active check-ins is safer
        # than replacing a record if this backup was promoted more than once.
        existing = posts.get(new_key)
        if isinstance(existing, dict):
            checkins = existing.setdefault("checkins", {})
            if isinstance(checkins, dict):
                checkins.update(record.get("checkins", {}) if isinstance(record.get("checkins"), dict) else {})
            existing_users = existing.setdefault("eligible_usernames", [])
            if isinstance(existing_users, list):
                for username in record.get("eligible_usernames", []):
                    if username not in existing_users:
                        existing_users.append(username)
            existing_fields = existing.setdefault("fields", {})
            if isinstance(existing_fields, dict):
                for label, values in (record.get("fields", {}) or {}).items():
                    target_values = existing_fields.setdefault(label, [])
                    if isinstance(target_values, list):
                        for value in values if isinstance(values, list) else []:
                            if value not in target_values:
                                target_values.append(value)
        else:
            posts[new_key] = record
        moved += 1
    if moved:
        _save_checkin_posts(data)
    return moved


def _promote_backup_channel_to_main(config: dict, backup_slot: int = 1) -> dict:
    """Promote the configured mirror and migrate all locally mirrored indexes.

    This is intentionally local-file only: when a main channel is sealed we
    must not depend on reading it.  Posts which were not mirrored remain out
    of the current-main index rather than leaving users with dead links.
    """
    old_channel_id = _as_int(config.get("channel_id"))
    backup_channel_id = (
        _backup_channel_2_id(config, old_channel_id)
        if backup_slot == 2
        else _backup_channel_id(config, old_channel_id)
    )
    if old_channel_id is None or backup_channel_id is None:
        raise ValueError("没有可提升的备用频道")

    message_pairs = _promotable_backup_post_pairs(old_channel_id, backup_channel_id)
    reports_data = _load_comment_reports()
    keyword_data = _load_keyword_map()
    user_posts = load_json(USER_MESSAGE_FILE)
    if not isinstance(user_posts, list):
        user_posts = []

    relinked_reports, _ = _relocate_post_indexes_for_pairs(
        reports_data,
        keyword_data,
        user_posts,
        source_channel_id=old_channel_id,
        target_channel_id=backup_channel_id,
        message_pairs=message_pairs,
    )

    # Keyword/reply records must use the promoted post's linked discussion,
    # never the source post's old discussion mapping.
    comment_map = _load_comment_map()
    for _old_message_id, backup_message_id in message_pairs:
        _clear_or_apply_promoted_discussion_mapping(
            keyword_data,
            comment_map,
            backup_channel_id,
            backup_message_id,
        )

    # Keep the existing promotion behavior of persisting all three indexes,
    # including when no source records happened to match a mirrored post.
    _save_comment_reports(reports_data)
    _save_keyword_map(keyword_data)
    save_json(USER_MESSAGE_FILE, user_posts)
    checkin_posts = _relocate_checkin_posts(
        old_channel_id,
        backup_channel_id,
        message_pairs,
    )

    _set_backup_channel_route(config, old_channel_id, backup_channel_id)
    _record_publish_channel_change(config, old_channel_id, backup_channel_id)
    config["channel_id"] = backup_channel_id

    # Keep the default publication destination aligned with the newly promoted
    # main channel. Without this, normal bot submissions can keep publishing
    # into the retired main while searches/comments already point at the new
    # one, which looks like a failed promotion to administrators.
    profile_id = config.get(PUBLISH_PROFILE_META_KEY)
    if profile_id is not None:
        root_config = load_publish_registry()
        targets = _submission_targets(root_config)
        for target in targets:
            if target["id"] == profile_id:
                target["channel_id"] = backup_channel_id
                break
        root_config[SUBMISSION_TARGETS_KEY] = targets
        save_publish_config(root_config)
    else:
        targets = _submission_targets(config)
        for target in targets:
            if target["name"] == "默认频道" and target["channel_id"] == old_channel_id:
                target["channel_id"] = backup_channel_id
                config[SUBMISSION_TARGETS_KEY] = targets
                break

    # The promoted channel cannot also remain a backup. When backup 2 is
    # promoted, backup 1 remains the mirror for the new main channel.
    if backup_slot == 2:
        config["backup_channel_2_id"] = None
    else:
        config["backup_channel_id"] = _as_int(config.get("backup_channel_2_id"))
        config["backup_channel_2_id"] = None
    save_publish_config(config)
    return {
        "old_channel_id": old_channel_id,
        "new_channel_id": backup_channel_id,
        "message_pairs": message_pairs,
        "relinked_reports": relinked_reports,
        "checkin_posts": checkin_posts,
    }


async def _resolve_promoted_discussions_task(
    context: ContextTypes.DEFAULT_TYPE,
    new_channel_id: int,
    message_ids: list[int],
    notify_chat_id: int,
) -> None:
    """Backfill linked-discussion mappings for promoted historical posts."""
    if not message_ids:
        return
    comment_map = _load_comment_map()
    keyword_data = _load_keyword_map()
    resolved, failed, changed = await _restore_cloned_discussion_mappings(
        context,
        config=load_publish_config(),
        target_channel_id=new_channel_id,
        target_message_ids=message_ids,
        comment_map=comment_map,
        keyword_data=keyword_data,
    )
    if changed:
        _save_comment_map(comment_map)
        _save_keyword_map(keyword_data)
    if resolved or failed:
        try:
            await context.bot.send_message(
                chat_id=notify_chat_id,
                text=(
                    "📌 备用频道历史帖讨论区关联完成\n"
                    f"已关联：{resolved} 条\n"
                    f"未关联：{failed} 条"
                ),
            )
        except Exception as exc:
            print(f"备用频道提升后发送讨论区关联结果失败: {exc}")


def _comment_map_key(channel_id, message_id) -> str:
    return f"{channel_id}:{message_id}"


def _load_comment_map() -> dict:
    data = load_json(COMMENT_MAP_FILE)
    return data if isinstance(data, dict) else {}


def _save_comment_map(data: dict) -> None:
    # Keep the mapping bounded; old channel posts no longer need new comments.
    if len(data) > 3000:
        oldest = sorted(
            data.items(),
            key=lambda item: int((item[1] or {}).get("created_at", 0) or 0),
        )[: len(data) - 3000]
        for key, _ in oldest:
            data.pop(key, None)
    save_json(COMMENT_MAP_FILE, data)


def _load_comment_reports() -> dict:
    data = load_json(COMMENT_REPORTS_FILE)
    if not isinstance(data, dict):
        data = {}
    reports = data.get("reports")
    if not isinstance(reports, dict):
        reports = {}
    aliases = data.get("aliases")
    if not isinstance(aliases, dict):
        aliases = {}
    data["reports"] = reports
    data["aliases"] = aliases
    return data


_OPTIONAL_REPORT_COMMENT_LOCATION_KEYS = (
    "forward_channel_id",
    "forward_message_id",
    "main_discussion_chat_id",
    "main_discussion_message_id",
    "backup_discussion_chat_id",
    "backup_discussion_message_id",
    "source_channel_id",
    "source_message_id",
)


def _compact_comment_report_storage(data: dict) -> None:
    """Remove values that can be recovered without losing report history.

    A report's root fields describe its current post.  ``posts`` is the
    historical-post collection, but older writes also inserted the same current
    post there.  Keeping both copies made the report file grow quickly while
    adding no information.  The read helper already combines the root post with
    historical posts, so persist only historical entries here.

    JSON has no practical distinction between missing optional locations and
    locations explicitly set to ``null`` in this store.  Omitting those values,
    along with empty collections, keeps the file compact while all existing
    ``.get()`` readers remain backward compatible.
    """
    reports = data.get("reports") if isinstance(data, dict) else None
    if not isinstance(reports, dict):
        return

    for report in reports.values():
        if not isinstance(report, dict):
            continue

        current_key = _report_post_key(
            report.get("channel_id"), report.get("message_id")
        )
        posts = report.get("posts")
        if isinstance(posts, list):
            historical_posts = []
            for post in posts:
                if (
                    isinstance(post, dict)
                    and current_key[0] is not None
                    and _report_post_key(post.get("channel_id"), post.get("message_id"))
                    == current_key
                ):
                    # The root record is authoritative for the current post.
                    continue
                if isinstance(post, dict) and post.get("subjects") == []:
                    post.pop("subjects", None)
                historical_posts.append(post)
            if historical_posts:
                report["posts"] = historical_posts
            else:
                report.pop("posts", None)

        if report.get("subjects") == []:
            report.pop("subjects", None)
        if report.get("comments") == []:
            report.pop("comments", None)
        if report.get("updated_at") == report.get("created_at"):
            # Every reader already falls back to created_at when updated_at is
            # absent, so the identical duplicate timestamp is unnecessary.
            report.pop("updated_at", None)

        comments = report.get("comments")
        if not isinstance(comments, list):
            continue
        for comment in comments:
            if not isinstance(comment, dict):
                continue
            for key in _OPTIONAL_REPORT_COMMENT_LOCATION_KEYS:
                if comment.get(key) is None:
                    comment.pop(key, None)


def _save_comment_reports(data: dict) -> None:
    """Persist reports without discarding historical comments.

    The former 3,000-record hard limit evicted the oldest report regardless of
    whether it contained approved comments.  A later repost then recreated the
    same username as an empty report, making its historical report appear to
    have vanished.  Keep a substantially larger cache and, if it ever needs
    trimming, remove only empty report shells.  Reports with comment history
    are never silently deleted.
    """
    reports = data.get("reports", {}) if isinstance(data, dict) else {}
    if isinstance(reports, dict) and len(reports) > MAX_COMMENT_REPORTS:
        empty_report_ids = sorted(
            (
                report_id
                for report_id, report in reports.items()
                if isinstance(report, dict) and not report.get("comments")
            ),
            key=lambda report_id: int(
                (reports.get(report_id) or {}).get("created_at", 0) or 0
            ),
        )
        remove_count = min(len(reports) - MAX_COMMENT_REPORTS, len(empty_report_ids))
        for report_id in empty_report_ids[:remove_count]:
            reports.pop(report_id, None)
    _compact_comment_report_storage(data)
    save_json(COMMENT_REPORTS_FILE, data)


def _report_id_from_subject_entries(subject_entries: Optional[list[dict]]) -> str:
    """Use the first Telegram @username in a post as its stable report ID."""
    for entry in subject_entries or []:
        if not isinstance(entry, dict):
            continue
        raw = str(entry.get("raw") or entry.get("key") or "")
        match = re.search(r"@([A-Za-z0-9_]{5,32})", raw)
        if match:
            return match.group(1).lower()
    return uuid.uuid4().hex[:16]


def _report_subject_entries(entries: Optional[list[dict]]) -> list[dict]:
    """Normalize the fields extracted from one current channel post."""
    subjects = []
    for entry in entries or []:
        if not isinstance(entry, dict):
            continue
        label = str(entry.get("label") or "").strip()
        value = str(entry.get("value") or entry.get("raw") or entry.get("key") or "").strip()
        if label and value and not any(
            item.get("label") == label and item.get("value") == value
            for item in subjects
        ):
            subjects.append({"label": label, "value": value})
    return subjects


def _report_post_key(channel_id, message_id) -> tuple[Optional[int], Optional[int]]:
    return _as_int(channel_id), _as_int(message_id)


def _report_post_refs(report: dict) -> list[dict]:
    """Return every source post ever associated with one username report.

    Older records stored only the latest ``channel_id`` / ``message_id``.  Keep
    that record as the first source reference so existing reports migrate
    automatically when they are opened or updated.
    """
    if not isinstance(report, dict):
        return []
    refs = []
    seen = set()
    candidates = list(report.get("posts", []) or [])
    candidates.insert(
        0,
        {
            "channel_id": report.get("channel_id"),
            "message_id": report.get("message_id"),
            "subjects": report.get("subjects", []),
            "created_at": report.get("created_at", 0),
        },
    )
    for item in candidates:
        if not isinstance(item, dict):
            continue
        channel_id, message_id = _report_post_key(
            item.get("channel_id"), item.get("message_id")
        )
        if channel_id is None or message_id is None:
            continue
        key = (channel_id, message_id)
        if key in seen:
            continue
        seen.add(key)
        subjects = item.get("subjects", [])
        refs.append(
            {
                "channel_id": channel_id,
                "message_id": message_id,
                "subjects": _report_subject_entries(subjects),
                "created_at": int(item.get("created_at", 0) or 0),
            }
        )
    return refs


def _store_report_post_refs(report: dict, refs: list[dict]) -> bool:
    """Save normalized source references and report whether storage changed."""
    normalized = _report_post_refs({"posts": refs})
    current_key = _report_post_key(
        report.get("channel_id"), report.get("message_id")
    )
    # The root record stores the current post.  ``posts`` only needs the
    # remaining historical posts; _report_post_refs() combines both on read.
    if current_key[0] is not None:
        normalized = [
            ref
            for ref in normalized
            if _report_post_key(ref.get("channel_id"), ref.get("message_id"))
            != current_key
        ]
    previous = report.get("posts", []) if isinstance(report, dict) else []
    if not isinstance(previous, list):
        previous = []
    if previous == normalized:
        return False
    if normalized:
        report["posts"] = normalized
    else:
        report.pop("posts", None)
    return True


def _add_report_post_ref(
    report: dict,
    channel_id,
    message_id,
    *,
    subjects: Optional[list[dict]] = None,
    created_at=None,
) -> bool:
    """Add/update a source post while retaining every older publication."""
    channel_id, message_id = _report_post_key(channel_id, message_id)
    if channel_id is None or message_id is None:
        return False
    refs = _report_post_refs(report)
    normalized_subjects = _report_subject_entries(subjects)
    for ref in refs:
        if _report_post_key(ref.get("channel_id"), ref.get("message_id")) != (
            channel_id,
            message_id,
        ):
            continue
        changed = False
        if (
            _report_post_key(report.get("channel_id"), report.get("message_id"))
            == (channel_id, message_id)
            and normalized_subjects
            and report.get("subjects") != normalized_subjects
        ):
            report["subjects"] = normalized_subjects
            changed = True
        if normalized_subjects and ref.get("subjects") != normalized_subjects:
            ref["subjects"] = normalized_subjects
            changed = True
        if created_at and not ref.get("created_at"):
            ref["created_at"] = int(created_at)
            changed = True
        if changed:
            _store_report_post_refs(report, refs)
        return changed
    refs.append(
        {
            "channel_id": channel_id,
            "message_id": message_id,
            "subjects": normalized_subjects,
            "created_at": int(created_at or time.time()),
        }
    )
    _store_report_post_refs(report, refs)
    return True


def _report_has_post_ref(report: dict, channel_id, message_id) -> bool:
    key = _report_post_key(channel_id, message_id)
    return key in {
        _report_post_key(ref.get("channel_id"), ref.get("message_id"))
        for ref in _report_post_refs(report)
    }


def _create_comment_report(
    channel_id: int, message_id: int, report_id: str, subject_entries: Optional[list[dict]] = None
) -> None:
    message_id = _require_published_message_id(message_id, "创建评论报告")
    data = _load_comment_reports()
    # A formatter-owned report URL may retain an older contact username. If an
    # edit has already bound that URL as an alias, keep updating the canonical
    # report instead of creating a second, empty report record.
    report_id = _resolve_report_id(data, report_id)
    existing = data["reports"].get(report_id)
    comments = existing.get("comments", []) if isinstance(existing, dict) else []
    if not isinstance(comments, list):
        comments = []

    # A republish keeps the report's comments *and* every original post.  One
    # report ID represents one username, so its public report must aggregate
    # comments from all publications of that username rather than only the
    # latest post.
    report = dict(existing) if isinstance(existing, dict) else {}
    report.update({
        "channel_id": int(channel_id),
        "message_id": message_id,
        "created_at": int(report.get("created_at", int(time.time())) or int(time.time())),
        "updated_at": int(time.time()),
        "subjects": _report_subject_entries(subject_entries),
        "comments": comments,
    })
    _add_report_post_ref(
        report,
        channel_id,
        message_id,
        subjects=subject_entries,
        created_at=int(time.time()),
    )
    # Retain the current fields for compatibility while ``posts`` preserves
    # the complete publication history.
    report.pop("previous_channel_id", None)
    report.pop("previous_message_id", None)
    data["reports"][report_id] = report
    # The report record may be created after approved comments already exist
    # for this post. Recover them from the durable review queue at creation.
    _backfill_report_comments(report, report_id)
    _save_comment_reports(data)


def _update_comment_report_subjects(
    channel_id, message_id, subject_entries: Optional[list[dict]]
) -> int:
    """Replace fields in every report reference bound to an edited post."""
    channel_id = _as_int(channel_id)
    message_id = _as_int(message_id)
    if channel_id is None or message_id is None:
        return 0
    subjects = _report_subject_entries(subject_entries)
    data = _load_comment_reports()
    updated = 0
    for report in data.get("reports", {}).values():
        if not isinstance(report, dict):
            continue

        changed = False
        if (
            _as_int(report.get("channel_id")) == channel_id
            and _as_int(report.get("message_id")) == message_id
            and report.get("subjects") != subjects
        ):
            report["subjects"] = subjects
            changed = True

        # Reports created by older releases can keep the post fields only in
        # ``posts``. Updating the root record alone left stale city/category
        # data behind, which later made the report and collection disagree.
        refs = _report_post_refs(report)
        for ref in refs:
            if _report_post_key(ref.get("channel_id"), ref.get("message_id")) != (
                channel_id,
                message_id,
            ):
                continue
            if ref.get("subjects") != subjects:
                ref["subjects"] = subjects
                changed = True
        if changed:
            _store_report_post_refs(report, refs)
            report["updated_at"] = int(time.time())
            updated += 1
    if updated:
        _save_comment_reports(data)
    return updated


def _normalize_report_username(value: str) -> str:
    username = str(value or "").strip().lstrip("@").lower()
    return username if re.fullmatch(r"[a-z0-9_]{5,32}", username) else ""


def _resolve_report_id(data: dict, report_id: str) -> str:
    current = str(report_id or "").strip()
    aliases = data.get("aliases", {}) if isinstance(data, dict) else {}
    seen = set()
    while current and current not in seen and isinstance(aliases, dict) and current in aliases:
        seen.add(current)
        current = str(aliases[current] or "").strip()
    return current


def _get_comment_report(report_id: str):
    data = _load_comment_reports()
    resolved_id = _resolve_report_id(data, report_id)
    report = data.get("reports", {}).get(resolved_id)
    if not isinstance(report, dict):
        return None

    # Migrate legacy single-post records and restore approved comments from
    # every publication that belongs to this username report.
    changed = _store_report_post_refs(report, _report_post_refs(report))
    if _backfill_report_comments(report, resolved_id):
        changed = True
    if changed:
        _save_comment_reports(data)
    return report


def _find_report_id_by_username(username: str) -> str:
    """Find the current report for @username, including older subject-based records."""
    username = _normalize_report_username(username)
    if not username:
        return ""
    data = _load_comment_reports()
    report_id = _resolve_report_id(data, username)
    if isinstance(data.get("reports", {}).get(report_id), dict):
        return report_id
    needle = f"@{username}".lower()
    matches = []
    for candidate_id, report in data.get("reports", {}).items():
        if not isinstance(report, dict):
            continue
        for subject in report.get("subjects", []) or []:
            if isinstance(subject, dict) and str(subject.get("value") or "").lower() == needle:
                matches.append((candidate_id, report))
                break
    if not matches:
        return ""
    matches.sort(key=lambda item: int((item[1] or {}).get("updated_at", 0) or (item[1] or {}).get("created_at", 0) or 0), reverse=True)
    return str(matches[0][0])


def _create_report_from_indexed_username_posts(username: str) -> bool:
    """Create a username report from already-indexed channel posts.

    A post can be collected before its report record exists (for example, if
    report links were enabled only later).  Private ``@username`` lookup should
    still open a report in that case: the keyword index is enough to identify
    the post and recover its saved fields.
    """
    username = _normalize_report_username(username)
    if not username:
        return False

    data = _load_keyword_map()
    posts: dict[tuple[int, int], int] = {}
    for records in data.values():
        for record in records if isinstance(records, list) else []:
            if not isinstance(record, dict):
                continue
            raw = str(record.get("raw") or record.get("key") or "")
            usernames = {
                item.lower()
                for item in re.findall(r"@([A-Za-z0-9_]{5,32})", raw)
            }
            if username not in usernames:
                continue
            channel_id = _as_int(record.get("channel_id"))
            message_id = _as_int(record.get("channel_message_id"))
            if (
                channel_id is None
                or message_id is None
                or message_id <= 0
            ):
                continue
            key = (channel_id, message_id)
            posts[key] = max(posts.get(key, 0), int(record.get("created_at", 0) or 0))

    if not posts:
        return False

    # Each record in the keyword index is one field. Reassemble every field of
    # each matched post so the newly created report has the same subject data
    # as a report created during normal publication.
    subjects_by_post: dict[tuple[int, int], list[dict]] = {
        key: [] for key in posts
    }
    for records in data.values():
        for record in records if isinstance(records, list) else []:
            if not isinstance(record, dict):
                continue
            key = (
                _as_int(record.get("channel_id")),
                _as_int(record.get("channel_message_id")),
            )
            if key not in subjects_by_post:
                continue
            label = str(record.get("label") or "").strip()
            value = str(record.get("raw") or record.get("key") or "").strip()
            if label and value:
                subjects_by_post[key].append({"label": label, "value": value})

    for (channel_id, message_id), _created_at in sorted(
        posts.items(), key=lambda item: item[1]
    ):
        _create_comment_report(
            channel_id,
            message_id,
            username,
            subject_entries=subjects_by_post[(channel_id, message_id)],
        )
    return True


def _merge_report_username(old_username: str, new_username: str) -> tuple[bool, str]:
    """Move old username report history under the new username report ID."""
    old_username = _normalize_report_username(old_username)
    new_username = _normalize_report_username(new_username)
    if not old_username or not new_username:
        return False, "用户名格式无效。"
    if old_username == new_username:
        return False, "新旧用户名相同，无需迁移。"

    data = _load_comment_reports()
    old_id = _find_report_id_by_username(old_username)
    if not old_id:
        return False, f"未找到 @{old_username} 的历史报告。"
    old_id = _resolve_report_id(data, old_id)
    old_report = data.get("reports", {}).get(old_id)
    if not isinstance(old_report, dict):
        return False, f"未找到 @{old_username} 的历史报告。"

    new_id = _resolve_report_id(data, new_username)
    new_report = data.get("reports", {}).get(new_id)
    if not isinstance(new_report, dict):
        new_report = dict(old_report)
        new_report["comments"] = []
        new_report["migrated_from_report_ids"] = []
        data["reports"][new_username] = new_report
        new_id = new_username

    merged_comments = list(new_report.get("comments", []) or [])
    seen_comments = {
        (
            str(item.get("forward_channel_id")),
            str(item.get("forward_message_id")),
            str(item.get("created_at")),
            str(item.get("content")),
        )
        for item in merged_comments if isinstance(item, dict)
    }
    for comment in old_report.get("comments", []) or []:
        if not isinstance(comment, dict):
            continue
        key = (
            str(comment.get("forward_channel_id")),
            str(comment.get("forward_message_id")),
            str(comment.get("created_at")),
            str(comment.get("content")),
        )
        if key not in seen_comments:
            merged_comments.append(comment)
            seen_comments.add(key)
    new_report["comments"] = merged_comments[-1000:]
    # Historical recovery is keyed by the report username. Carry deletion
    # tombstones into the renamed report as well, otherwise old deleted
    # comments would return after a username migration.
    deleted_comment_ids = (
        _deleted_report_comment_identity_keys(new_report)
        | _deleted_report_comment_identity_keys(old_report)
    )
    if deleted_comment_ids:
        new_report[REPORT_DELETED_COMMENT_IDENTITIES_KEY] = sorted(deleted_comment_ids)
    history = new_report.setdefault("migrated_from_report_ids", [])
    if old_id not in history:
        history.append(old_id)
    new_report["updated_at"] = int(time.time())
    new_report["username_migrated_from"] = old_username
    new_report["username"] = new_username
    data["reports"][new_id] = new_report
    if old_id != new_id:
        data["reports"].pop(old_id, None)
    data["aliases"][old_username] = new_id
    data["aliases"][old_id] = new_id
    _save_comment_reports(data)
    return True, f"✅ 已将 @{old_username} 的报告迁移到 @{new_username}。"


async def _handle_username_report_lookup(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """Open the latest report when a user sends an exact Telegram username.

    Operators commonly paste the username without its ``@`` prefix.  Treat
    both forms as a report lookup, while requiring the entire private message
    to be one valid username so ordinary sentences still pass through.
    """
    msg = update.message
    chat = update.effective_chat
    if not msg or not msg.text or not chat or chat.type != "private":
        return False
    raw_username = msg.text.strip()
    username = _normalize_report_username(raw_username)
    if not raw_username.startswith("@") or not username:
        return False
    report_id = _find_report_id_by_username(username)
    if not report_id and _create_report_from_indexed_username_posts(username):
        report_id = _find_report_id_by_username(username)
    if not report_id:
        await msg.reply_text(f"❗ 未找到 @{username} 的报告。")
        return True
    report = _get_comment_report(report_id)
    if not report:
        await msg.reply_text(f"❗ @{username} 的报告暂时无法读取，请稍后重试。")
        return True
    text, markup = _report_list_view(report_id, report, 1)
    await msg.reply_text(text, reply_markup=markup, disable_web_page_preview=True)
    return True


async def _handle_report_username_migration_input(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> bool:
    stage = (context.user_data or {}).get(REPORT_USERNAME_MIGRATION_KEY)
    if not isinstance(stage, dict):
        return False
    msg = update.message
    if not msg or not msg.text:
        return True
    if not update.effective_user or not has_admin_permission(
        context, update.effective_user.id, "submission_config"
    ):
        context.user_data.pop(REPORT_USERNAME_MIGRATION_KEY, None)
        return False
    text = msg.text.strip()
    if text in {"取消", "返回"}:
        context.user_data.pop(REPORT_USERNAME_MIGRATION_KEY, None)
        await msg.reply_text("已取消用户名报告迁移。")
        return True
    username = _normalize_report_username(text)
    if not username:
        await msg.reply_text("❗ 请输入有效 Telegram 用户名，例如：@newname。")
        return True
    if stage.get("step") == "new":
        stage["new_username"] = username
        stage["step"] = "old"
        await msg.reply_text(
            f"新用户名：@{username}\n\n"
            "请继续输入旧用户名，例如：@oldname。\n"
            "旧用户名的报告评论会合并到新用户名报告下。"
        )
        return True
    if stage.get("step") == "old":
        new_username = str(stage.get("new_username") or "")
        ok, result = _merge_report_username(username, new_username)
        context.user_data.pop(REPORT_USERNAME_MIGRATION_KEY, None)
        await msg.reply_text(result)
        return True
    context.user_data.pop(REPORT_USERNAME_MIGRATION_KEY, None)
    return False


def _comment_content(msg, max_length: int = 3500) -> str:
    text = str(getattr(msg, "text", None) or getattr(msg, "caption", None) or "").strip()
    if not text:
        if getattr(msg, "photo", None):
            text = "[图片评论]"
        elif getattr(msg, "video", None):
            text = "[视频评论]"
        elif getattr(msg, "document", None):
            text = "[文件评论]"
        elif getattr(msg, "voice", None):
            text = "[语音评论]"
        else:
            text = "[媒体评论]"
    return text if len(text) <= max_length else text[: max_length - 1] + "…"


def _comment_nickname(msg) -> str:
    """Return the sender's visible Telegram name without username or ID."""
    user = getattr(msg, "from_user", None)
    if not user:
        return "匿名用户"
    return str(
        getattr(user, "full_name", "") or getattr(user, "first_name", "") or "匿名用户"
    ).strip()


def _comment_author(msg) -> str:
    name = _comment_nickname(msg)
    user = getattr(msg, "from_user", None)
    username = str(getattr(user, "username", "") or "").strip() if user else ""
    return f"{name} (@{username})" if username else name


def _load_original_publish_info() -> dict:
    data = load_json(ORIGINAL_PUBLISH_INFO_FILE)
    return data if isinstance(data, dict) else {}


def _save_original_publish_info(data: dict) -> None:
    """Persist original records without sorting the full store on every post."""
    valid = {
        str(token): item
        for token, item in (data or {}).items()
        if isinstance(item, dict)
    }
    # Normal writes are append/update-only. Sorting every saved original post
    # for every publication is expensive; only prune once the cap is exceeded.
    if len(valid) > 5000:
        records = sorted(
            valid.items(),
            key=lambda item: int(item[1].get("created_at") or 0),
            reverse=True,
        )
        valid = dict(records[:5000])
    save_json(ORIGINAL_PUBLISH_INFO_FILE, valid)


_ORIGINAL_INFO_USERNAME_RE = re.compile(
    r"(?<![A-Za-z0-9_@])@([A-Za-z][A-Za-z0-9_]{4,31})(?![A-Za-z0-9_])"
)


def _original_info_username(text: str) -> str:
    """Return the first Telegram username used to identify an original post."""
    match = _ORIGINAL_INFO_USERNAME_RE.search(str(text or ""))
    return match.group(1).lower() if match else ""


def _serialize_original_info_entities(message, *, is_text: bool) -> list[dict]:
    """Save source entities so the original-info view keeps Telegram styling."""
    source_entities = (
        getattr(message, "entities", None)
        if is_text
        else getattr(message, "caption_entities", None)
    )
    result = []
    for entity in source_entities or []:
        if isinstance(entity, dict):
            result.append(dict(entity))
            continue
        try:
            serialized = entity.to_dict()
        except Exception:
            continue
        if isinstance(serialized, dict):
            result.append(serialized)
    return result


def _original_info_entities(context: ContextTypes.DEFAULT_TYPE, record: dict) -> list[MessageEntity]:
    """Restore persisted Telegram entities for the original-info reply."""
    entities = []
    for entity in record.get("entities", []) if isinstance(record, dict) else []:
        if not isinstance(entity, dict):
            continue
        try:
            entities.append(MessageEntity.de_json(entity, context.bot))
        except Exception:
            continue
    return entities


def _store_original_publish_info(message, *, channel_id=None) -> str:
    raw_text = getattr(message, "text", None)
    is_text = raw_text is not None
    if raw_text is None:
        raw_text = getattr(message, "caption", None)
    # Keep all user-visible whitespace/newlines exactly as supplied. The
    # filtered channel post may be normalized, but its “原始信息” view must not.
    text = str(raw_text or "")
    if not text.strip():
        return ""

    username = _original_info_username(text)
    # Like personal reports, one contact username has one durable record. A
    # later publication updates that record and reuses its deep-link token.
    token = f"user_{username}" if username else uuid.uuid4().hex[:20]
    data = _load_original_publish_info()
    if username:
        for old_token, old_record in list(data.items()):
            if not isinstance(old_record, dict) or old_token == token:
                continue
            old_username = str(old_record.get("username") or "").strip().lower()
            old_username = old_username or _original_info_username(old_record.get("text", ""))
            if old_username == username:
                data.pop(old_token, None)

    previous = data.get(token)
    created_at = int(previous.get("created_at") or time.time()) if isinstance(previous, dict) else int(time.time())
    data[token] = {
        "text": text,
        "entities": _serialize_original_info_entities(message, is_text=is_text),
        "username": username,
        "created_at": created_at,
        "updated_at": int(time.time()),
        "channel_id": _as_int(channel_id),
        "source_chat_id": _as_int(getattr(message, "chat_id", None)),
        "source_message_id": _as_int(getattr(message, "message_id", None)),
    }
    _save_original_publish_info(data)
    return token


async def _original_info_deep_link(context: ContextTypes.DEFAULT_TYPE, token: str) -> Optional[str]:
    cache_key = "publish_original_link_bot_username"
    username = str(context.application.bot_data.get(cache_key) or "").strip().lstrip("@")
    if not username:
        username = str(getattr(context.bot, "username", "") or "").strip().lstrip("@")
    if not username:
        try:
            username = str((await context.bot.get_me()).username or "").strip().lstrip("@")
        except Exception:
            return None
    context.application.bot_data[cache_key] = username
    return f"https://t.me/{username}?start=original_{token}" if username and token else None


async def handle_original_info_start_parameter(update: Update, context: ContextTypes.DEFAULT_TYPE, parameter: str) -> bool:
    if not isinstance(parameter, str) or not parameter.startswith("original_"):
        return False
    token = parameter.removeprefix("original_").strip()
    record = _load_original_publish_info().get(token)
    if not isinstance(record, dict):
        if update.message:
            await update.message.reply_text("❗ 原始信息不存在、已清理或链接已失效。")
        return True
    text = str(record.get("text") or "")
    if update.message:
        # Send the title separately so original entity offsets stay untouched.
        # Original posts are normally well below Telegram's 4096-character
        # limit; retain the legacy truncation safeguard for exceptional input.
        await update.message.reply_text("📄 发布前原始信息：")
        await update.message.reply_text(
            text[:4096],
            entities=_original_info_entities(context, record) if len(text) <= 4096 else None,
            disable_web_page_preview=True,
        )
    return True


async def _report_deep_link(context: ContextTypes.DEFAULT_TYPE, report_id: str):
    username = str(getattr(context.bot, "username", "") or "").strip().lstrip("@")
    if not username:
        try:
            username = str((await context.bot.get_me()).username or "").strip().lstrip("@")
        except Exception:
            return None
    return f"https://t.me/{username}?start=report_{report_id}" if username else None


def _load_queued_publications() -> dict:
    """Load follow-up work for posts Telegram accepted with ``message_id=0``."""
    data = load_json(QUEUED_PUBLICATIONS_FILE)
    return data if isinstance(data, dict) else {}


def _save_queued_publications(data: dict) -> None:
    """Persist queued-publication state and discard old completed records."""
    now = int(time.time())
    cleaned = {}
    for key, value in (data or {}).items():
        if not isinstance(value, dict):
            continue
        finished_at = int(value.get("finished_at") or 0)
        queued_at = int(value.get("queued_at") or 0)
        # Finished records only guard against duplicate channel_post updates;
        # keeping them for one day is enough and prevents unbounded JSON growth.
        if finished_at and finished_at < now - 86400:
            continue
        if not finished_at and queued_at and queued_at < now - 7 * 86400:
            continue
        cleaned[str(key)] = value
    save_json(QUEUED_PUBLICATIONS_FILE, cleaned)


def _queue_main_publication_follow_up(
    *,
    target_channel_id: int,
    expected_text: str,
    expected_message_count: int,
    report_id: str = "",
    report_url: str = "",
    keyword_entries: Optional[list[dict]] = None,
    mirror_to_backup: bool = False,
    report_link_embedded: bool = False,
    comment_submission_link_enabled: bool = False,
    source_chat_id: Optional[int] = None,
    source_message_id: Optional[int] = None,
    source_message_ids: Optional[list[int]] = None,
) -> str:
    """Remember work that needs a real channel message ID.

    Telegram can acknowledge a copy with ``message_id=0`` while it is still
    uploading/queuing a large album.  Reports, backup mirrors, and local post
    records must wait for the later ``channel_post`` update, not a timer.
    """
    publication_id = uuid.uuid4().hex
    data = _load_queued_publications()
    data[publication_id] = {
        "status": "awaiting_channel_post",
        "target_channel_id": int(target_channel_id),
        "expected_text": str(expected_text or "").strip(),
        "expected_message_count": max(1, int(expected_message_count or 1)),
        "report_id": str(report_id or ""),
        "report_url": str(report_url or ""),
        "keyword_entries": keyword_entries if isinstance(keyword_entries, list) else [],
        "mirror_to_backup": bool(mirror_to_backup),
        "report_link_embedded": bool(report_link_embedded),
        "comment_submission_link_enabled": bool(comment_submission_link_enabled),
        "source_chat_id": _as_int(source_chat_id),
        "source_message_id": _as_int(source_message_id),
        "source_message_ids": [
            message_id
            for message_id in (_as_int(value) for value in (source_message_ids or []))
            if message_id is not None
        ],
        "queued_at": int(time.time()),
        "delivery_message_ids": [],
    }
    _save_queued_publications(data)
    print(
        "已登记 Telegram 排队发布后续操作 "
        f"publication={publication_id} channel={target_channel_id}"
    )
    return publication_id


def _message_publish_text(msg) -> str:
    return str(getattr(msg, "text", None) or getattr(msg, "caption", None) or "").strip()


def _match_queued_main_publication(msg, channel_id: int) -> tuple[Optional[str], Optional[dict]]:
    """Match a delivered channel post to a previously queued main post.

    A media album has one shared ``media_group_id``.  Once its first item is
    matched, the group ID binds all later items without relying on a timeout.
    """
    data = _load_queued_publications()
    media_group_id = str(getattr(msg, "media_group_id", None) or "")
    delivered_text = _message_publish_text(msg)
    candidates = []
    for publication_id, item in data.items():
        if not isinstance(item, dict) or item.get("status") != "awaiting_channel_post":
            continue
        if _as_int(item.get("target_channel_id")) != int(channel_id):
            continue
        if media_group_id and str(item.get("delivery_media_group_id") or "") == media_group_id:
            return str(publication_id), item
        if item.get("delivery_message_ids"):
            continue
        expected_text = str(item.get("expected_text") or "").strip()
        # Prefer an exact caption/text match.  Media-only albums have no
        # caption to compare, so Telegram's FIFO delivery order is the safe
        # fallback for records awaiting their first item.
        if expected_text and expected_text != delivered_text:
            continue
        candidates.append((int(item.get("queued_at") or 0), str(publication_id), item))
    if not candidates:
        return None, None
    _queued_at, publication_id, item = min(candidates, key=lambda value: value[0])
    return publication_id, item


async def _finalize_queued_main_publication(
    context: ContextTypes.DEFAULT_TYPE,
    publication_id: str,
    publication: dict,
    source_message,
    channel_id: int,
) -> None:
    """Run ID-dependent follow-up operations after Telegram really posts."""
    message_ids = [
        message_id
        for message_id in (_as_int(value) for value in publication.get("delivery_message_ids", []))
        if message_id is not None
    ]
    if not message_ids:
        return
    first_message_id = message_ids[0]
    config = load_publish_config_for_channel(channel_id)
    if config is None:
        return
    entries = _extract_routing_keywords(source_message, config)
    report_id = str(publication.get("report_id") or "")
    report_url = str(publication.get("report_url") or "")

    try:
        if report_id:
            if not report_url:
                report_url = await _report_deep_link(context, report_id) or ""
            _create_comment_report(
                channel_id,
                first_message_id,
                report_id,
                subject_entries=entries or publication.get("keyword_entries", []),
            )
            
            # if report_url and not bool(publication.get("report_link_embedded", False)):
            #     embedded = await _append_report_link_to_original_post(
            #         context,
            #         source_message,
            #         channel_id,
            #         first_message_id,
            #         report_url,
            #     )
            #     if not embedded:
            #         await _send_report_link_companion(context, channel_id, report_url)

        report_url_to_append = (
            "" if bool(publication.get("report_link_embedded", False)) else report_url
        )
        if bool(publication.get("comment_submission_link_enabled", False)):
            await _append_comment_submission_link_to_original_post(
                context,
                source_message,
                channel_id,
                first_message_id,
                report_url=report_url_to_append,
            )
        elif report_url_to_append:
            await _append_report_link_to_original_post(
                context,
                source_message,
                channel_id,
                first_message_id,
                report_url_to_append,
            )

        if bool(publication.get("mirror_to_backup", False)):
            await _mirror_main_post_to_backups(
                context,
                config,
                channel_id,
                first_message_id,
                main_message_ids=message_ids,
            )

        source_chat_id = _as_int(publication.get("source_chat_id"))
        source_message_id = _as_int(publication.get("source_message_id"))
        if source_chat_id is not None and source_message_id is not None:
            data = _load_cannel_message()
            if not any(
                _as_int(item.get("channel_id")) == channel_id
                and _as_int(item.get("channel_message_id")) == first_message_id
                for item in data
                if isinstance(item, dict)
            ):
                data.append({
                    "user_id": None,
                    "user_chat_id": source_chat_id,
                    "username": None,
                    "user_message_id": source_message_id,
                    "source_message_ids": publication.get("source_message_ids") or [source_message_id],
                    "channel_message_id": first_message_id,
                    "channel_id": channel_id,
                    "publish_time": int(time.time()),
                })
                save_json(USER_MESSAGE_FILE, data)
    except Exception as exc:
        # The post is already live.  Keep the record so an administrator can
        # inspect/retry it instead of silently losing the missing report link.
        publication["status"] = "follow_up_failed"
        publication["follow_up_error"] = str(exc)[:500]
        publication["failed_at"] = int(time.time())
        print(f"排队发布后续处理失败 publication={publication_id}: {exc}")
    else:
        publication["status"] = "completed"
        publication["finished_at"] = int(time.time())
        publication["report_url"] = report_url
        print(
            "✅ 已完成 Telegram 排队发布后续操作 "
            f"publication={publication_id} channel={channel_id} message={first_message_id}"
        )
    data = _load_queued_publications()
    data[publication_id] = publication
    _save_queued_publications(data)


async def _capture_queued_main_publication(
    context: ContextTypes.DEFAULT_TYPE,
    msg,
    channel_id: int,
) -> None:
    """Track actual delivery of a queued post and finalize it event-by-event."""
    publication_id, publication = _match_queued_main_publication(msg, channel_id)
    if not publication_id or not isinstance(publication, dict):
        return

    message_id = _as_int(getattr(msg, "message_id", None))
    if message_id is None:
        return
    message_ids = publication.setdefault("delivery_message_ids", [])
    if message_id not in message_ids:
        message_ids.append(message_id)
    media_group_id = str(getattr(msg, "media_group_id", None) or "")
    if media_group_id:
        publication["delivery_media_group_id"] = media_group_id
    publication["last_delivery_at"] = int(time.time())

    expected_count = max(1, int(publication.get("expected_message_count") or 1))
    delivered_count = len(message_ids)
    should_finalize = expected_count == 1 or delivered_count >= expected_count
    data = _load_queued_publications()
    data[publication_id] = publication
    _save_queued_publications(data)
    if should_finalize:
        await _finalize_queued_main_publication(
            context, publication_id, publication, msg, channel_id
        )


def _mark_bot_rule_post(context: ContextTypes.DEFAULT_TYPE, channel_id: int, message_id: int) -> None:
    guard = context.application.bot_data.setdefault(BOT_RULE_POST_GUARD_KEY, {})
    if not isinstance(guard, dict):
        guard = {}
        context.application.bot_data[BOT_RULE_POST_GUARD_KEY] = guard
    now = time.time()
    for key, created_at in list(guard.items()):
        if now - float(created_at or 0) > BOT_RULE_POST_GUARD_TTL_SECONDS:
            guard.pop(key, None)
    guard[(int(channel_id), int(message_id))] = now


def _is_bot_rule_post(context: ContextTypes.DEFAULT_TYPE, channel_id: int, message_id: int) -> bool:
    guard = context.application.bot_data.get(BOT_RULE_POST_GUARD_KEY, {})
    if not isinstance(guard, dict):
        return False
    created_at = guard.get((int(channel_id), int(message_id)))
    return created_at is not None and time.time() - float(created_at or 0) <= BOT_RULE_POST_GUARD_TTL_SECONDS


async def _append_post_deep_links(
    context: ContextTypes.DEFAULT_TYPE,
    source_message,
    channel_id: int,
    message_id: int,
    *,
    report_url: str = "",
    comment_url: str = "",
) -> bool:
    """Append report/write-report links to the original post without losing entities.

    The original post keeps Telegram's native discussion entry because this
    edits its body/caption rather than attaching an inline keyboard. Existing
    entities are retained and the newly appended links receive their own
    ``TEXT_LINK`` entities, so formatted posts are safe too.
    """
    # A field-filtered bot post already has its final text at first send. Never
    # let delayed report/comment-link jobs edit it with a stale source payload.
    if _is_bot_rule_post(context, channel_id, message_id):
        print(f"ℹ️ 已跳过机器人发布规则帖的延后编辑 channel={channel_id} message={message_id}")
        return False

    lines: list[tuple[str, int, int, str]] = []
    if report_url:
        # Do not use the raw deep-link URL as the visible anchor text. Telegram
        # can auto-detect/shorten ``?start=report_xxx`` and override the entity
        # target. A neutral label keeps the complete URL in TEXT_LINK.url.
        prefix = "📋 老师个人报告："
        report_label = "点击查看"
        lines.append((f"{prefix}{report_label}", len(prefix), len(report_label), report_url))
    if comment_url:
        label = "\n ✍️ 写报告"
        lines.append((label, 0, len(label), comment_url))
    if not lines:
        return False

    text = getattr(source_message, "text", None)
    caption = getattr(source_message, "caption", None)
    has_media = any(
        getattr(source_message, attribute, None)
        for attribute in ("photo", "video", "document", "animation", "audio", "voice")
    )

    async def edit_body(body: str, entities, *, is_caption: bool) -> bool:
        # Templates often already end with one or more blank lines. Normalize
        # the boundary before the personal-report block to exactly ``\n\n``.
        body_without_trailing_newlines = body.rstrip("\n")
        separator = "\n\n" if body_without_trailing_newlines else ""
        new_body = f"{body_without_trailing_newlines}{separator}" + "\n".join(line[0] for line in lines)
        limit = 1024 if is_caption else 4096
        if len(new_body) > limit:
            return False

        new_entities = list(entities or [])
        line_start = len(body_without_trailing_newlines) + len(separator)
        for index, (line, link_offset, link_length, url) in enumerate(lines):
            if index:
                line_start += 1  # newline between the appended lines
            prefix = new_body[:line_start + link_offset]
            new_entities.append(
                MessageEntity(
                    type=MessageEntity.TEXT_LINK,
                    offset=len(prefix.encode("utf-16-le")) // 2,
                    length=len(line[link_offset:link_offset + link_length].encode("utf-16-le")) // 2,
                    url=url,
                )
            )
            line_start += len(line)

        if is_caption:
            await context.bot.edit_message_caption(
                chat_id=channel_id,
                message_id=message_id,
                caption=new_body,
                caption_entities=new_entities or None,
            )
        else:
            await context.bot.edit_message_text(
                chat_id=channel_id,
                message_id=message_id,
                text=new_body,
                entities=new_entities or None,
                disable_web_page_preview=True,
            )
        return True

    try:
        if text is not None:
            return await edit_body(
                str(text),
                getattr(source_message, "entities", None),
                is_caption=False,
            )
        if caption is not None or has_media:
            return await edit_body(
                str(caption or ""),
                getattr(source_message, "caption_entities", None),
                is_caption=True,
            )
    except Exception as exc:
        print(f"追加帖子报告链接失败: {exc}")
    return False


async def _append_report_link_to_original_post(
    context: ContextTypes.DEFAULT_TYPE,
    source_message,
    channel_id: int,
    message_id: int,
    report_url: str,
) -> bool:
    """Compatibility wrapper for adding only the personal-report link."""
    return await _append_post_deep_links(
        context,
        source_message,
        channel_id,
        message_id,
        report_url=report_url,
    )


async def _send_report_link_companion(
    context: ContextTypes.DEFAULT_TYPE, channel_id: int, report_url: str
) -> None:
    """Fallback: send a stable named report link after the source post."""
    prefix = "📋 老师个人报告："
    label = "点击查看"
    await context.bot.send_message(
        chat_id=channel_id,
        text=f"{prefix}{label}",
        entities=[
            MessageEntity(
                type=MessageEntity.TEXT_LINK,
                offset=len(prefix.encode("utf-16-le")) // 2,
                length=len(label.encode("utf-16-le")) // 2,
                url=report_url,
            )
        ],
        disable_web_page_preview=True,
    )


def _report_comment_from_submission(
    submission: dict,
    *,
    forward_message_id=None,
    created_at=None,
) -> dict:
    """Build the durable public-report record for one approved comment."""
    if forward_message_id is None:
        forward_message_id = submission.get("channel_message_id")
    target = _comment_target_from_submission(submission)
    comment = {
        "author": str(submission.get("report_author") or "用户"),
        "content": str(submission.get("report_content") or "[评论内容]"),
        "forward_channel_id": _as_int(submission.get("forward_channel_id")),
        "forward_message_id": _as_int(forward_message_id),
        "main_discussion_chat_id": _as_int(submission.get("main_discussion_chat_id")),
        "main_discussion_message_id": _as_int(submission.get("main_discussion_message_id")),
        "backup_discussion_chat_id": _as_int(submission.get("backup_discussion_chat_id")),
        "backup_discussion_message_id": _as_int(submission.get("backup_discussion_message_id")),
        # Bind the comment to the source publication so a username report can
        # show comments from each of its historical posts separately.
        "source_channel_id": _as_int(target.get("channel_id")),
        "source_message_id": _as_int(target.get("message_id")),
        "created_at": int(
            created_at
            or submission.get("reviewed_at")
            or submission.get("submitted_at")
            or time.time()
        ),
    }
    button_config = submission.get("comment_button_config")
    if isinstance(button_config, dict):
        comment["comment_button_config"] = button_config
    return comment


def _report_comment_identity(comment: dict) -> tuple:
    """Stable identity used to make normal writes and recovery idempotent."""
    forward_channel_id = _as_int(comment.get("forward_channel_id"))
    forward_message_id = _as_int(comment.get("forward_message_id"))
    if forward_channel_id is not None and forward_message_id is not None:
        return ("forward", forward_channel_id, forward_message_id)
    return (
        "fallback",
        _as_int(comment.get("main_discussion_chat_id")),
        _as_int(comment.get("main_discussion_message_id")),
        str(comment.get("author") or ""),
        str(comment.get("content") or ""),
    )


def _report_comment_identity_key(comment: dict) -> str:
    """Return a JSON-safe key for a durable deleted-comment tombstone."""
    return json.dumps(
        _report_comment_identity(comment),
        ensure_ascii=True,
        separators=(",", ":"),
    )


def _deleted_report_comment_identity_keys(report: dict) -> set[str]:
    """Read manually deleted comment identities from a report safely."""
    if not isinstance(report, dict):
        return set()
    deleted = report.get(REPORT_DELETED_COMMENT_IDENTITIES_KEY, [])
    if not isinstance(deleted, list):
        return set()
    return {item for item in deleted if isinstance(item, str) and item}


def _is_report_comment_deleted(report: dict, comment: dict) -> bool:
    return _report_comment_identity_key(comment) in _deleted_report_comment_identity_keys(report)


def _mark_report_comment_deleted(report: dict, comment: dict) -> bool:
    """Persist a deletion so historical backfill cannot restore the comment."""
    if not isinstance(report, dict) or not isinstance(comment, dict):
        return False
    identity_key = _report_comment_identity_key(comment)
    deleted = list(_deleted_report_comment_identity_keys(report))
    if identity_key in deleted:
        return False
    deleted.append(identity_key)
    # Deterministic storage makes data-file changes easier to inspect and keeps
    # duplicate deletion clicks idempotent.
    report[REPORT_DELETED_COMMENT_IDENTITIES_KEY] = sorted(deleted)
    return True


def _add_report_comment_if_missing(report: dict, comment: dict) -> bool:
    # Approved submissions are replayed when a report is opened. Respect an
    # administrator's explicit deletion before attempting that recovery.
    if _is_report_comment_deleted(report, comment):
        return False
    comments = report.setdefault("comments", [])
    if not isinstance(comments, list):
        comments = []
        report["comments"] = comments
    identity = _report_comment_identity(comment)
    for existing in comments:
        if not isinstance(existing, dict) or _report_comment_identity(existing) != identity:
            continue
        # Older stored comments did not record which source post they belong
        # to. Merge that metadata during recovery without duplicating them.
        changed = False
        for key in ("source_channel_id", "source_message_id"):
            if existing.get(key) is None and comment.get(key) is not None:
                existing[key] = comment[key]
                changed = True
        return changed
    comments.append(comment)
    if len(comments) > 1000:
        del comments[:-1000]
    return True


def _report_usernames(report: dict, report_id: str = "") -> set[str]:
    usernames = {_normalize_report_username(report_id)}
    for subject in report.get("subjects", []) if isinstance(report, dict) else []:
        if not isinstance(subject, dict):
            continue
        value = str(subject.get("value") or "")
        for username in re.findall(r"@([A-Za-z0-9_]{5,32})", value):
            usernames.add(_normalize_report_username(username))
    return {username for username in usernames if username}


def _submission_mentions_report_username(submission: dict, usernames: set[str]) -> bool:
    if not usernames or not isinstance(submission, dict):
        return False
    content = str(submission.get("report_content") or "")
    mentioned = {
        _normalize_report_username(username)
        for username in re.findall(r"@([A-Za-z0-9_]{5,32})", content)
    }
    return bool(usernames & mentioned)


def _keyword_post_refs_for_report_usernames(usernames: set[str]) -> list[dict]:
    """Find every indexed post whose fields contain one of ``usernames``.

    Report IDs are derived from Telegram usernames, while a user can republish
    the same profile after changing the primary channel.  The keyword index is
    the durable source that links those otherwise separate posts together.
    """
    if not usernames:
        return []

    posts = {}
    for records in _load_keyword_map().values():
        for record in records or []:
            if not isinstance(record, dict):
                continue
            channel_id, message_id = _report_post_key(
                record.get("channel_id"), record.get("channel_message_id")
            )
            if channel_id is None or message_id is None:
                continue

            raw = str(record.get("raw") or record.get("key") or "").strip()
            record_usernames = {
                _normalize_report_username(username)
                for username in re.findall(r"@([A-Za-z0-9_]{5,32})", raw)
            }
            key = (channel_id, message_id)
            post = posts.setdefault(
                key,
                {
                    "channel_id": channel_id,
                    "message_id": message_id,
                    "subjects": [],
                    "created_at": 0,
                    "matches_username": False,
                },
            )
            label = str(record.get("label") or "").strip()
            if label and raw:
                post["subjects"].append({"label": label, "value": raw})
            post["created_at"] = max(
                int(post["created_at"] or 0), int(record.get("created_at", 0) or 0)
            )
            if usernames & record_usernames:
                post["matches_username"] = True

    result = []
    for post in posts.values():
        if not post.pop("matches_username", False):
            continue
        post["subjects"] = _report_subject_entries(post["subjects"])
        result.append(post)
    return result


def _backfill_report_comments(report: dict, report_id: str = "") -> int:
    """Recover posts and approved comments for every publication of a username."""
    if not isinstance(report, dict):
        return 0
    usernames = _report_usernames(report, report_id)
    if not usernames:
        return 0

    changed = 0
    # Discover every historical/current post with this exact username first.
    # Unlike the previous channel-scoped recovery, this also covers posts from
    # an old primary channel after a channel migration.
    for post in _keyword_post_refs_for_report_usernames(usernames):
        if _add_report_post_ref(
            report,
            post["channel_id"],
            post["message_id"],
            subjects=post["subjects"],
            created_at=post["created_at"],
        ):
            changed += 1

    known_post_keys = {
        _report_post_key(ref.get("channel_id"), ref.get("message_id"))
        for ref in _report_post_refs(report)
    }
    for submission in _load_pending_submissions().values():
        if not isinstance(submission, dict):
            continue
        if submission.get("status") != "approved" or submission.get("submission_kind") != "comment":
            continue
        target = _comment_target_from_submission(submission)
        target_key = _report_post_key(target.get("channel_id"), target.get("message_id"))
        if target_key[0] is None or target_key[1] is None:
            continue
        if target_key not in known_post_keys:
            # Some legacy indexed posts no longer retain their keyword record.
            # Their approved comment still gives a safe, exact username match.
            if not _submission_mentions_report_username(submission, usernames):
                continue
            source_created_at = int(
                submission.get("reviewed_at")
                or submission.get("submitted_at")
                or time.time()
            )
            if _add_report_post_ref(
                report,
                target_key[0],
                target_key[1],
                created_at=source_created_at,
            ):
                changed += 1
                known_post_keys.add(target_key)
        comment = _report_comment_from_submission(submission)
        if _add_report_comment_if_missing(report, comment):
            changed += 1
    return changed


def _append_report_comment(submission: dict, forwarded_message) -> None:
    target = _comment_target_from_submission(submission)
    channel_id = _as_int(target.get("channel_id"))
    message_id = _as_int(target.get("message_id"))
    if channel_id is None or message_id is None:
        return
    data = _load_comment_reports()
    report = None
    for item in data["reports"].values():
        if isinstance(item, dict) and _report_has_post_ref(item, channel_id, message_id):
            report = item
            break
    if report is None:
        return

    # Persist every public copy of the comment. The administrator's report
    # editor needs these exact IDs to edit the forwarding-channel copy and the
    # replies below the main/backup channel posts in place.
    comment = _report_comment_from_submission(
        submission,
        forward_message_id=getattr(forwarded_message, "message_id", None),
        created_at=int(time.time()),
    )
    if _add_report_comment_if_missing(report, comment):
        _save_comment_reports(data)


def _count_migratable_report_comments(target_channel_id: int) -> int:
    total = 0
    for report in _load_comment_reports().get("reports", {}).values():
        if not isinstance(report, dict):
            continue
        for comment in report.get("comments", []) or []:
            if not isinstance(comment, dict):
                continue
            old_channel = _as_int(comment.get("forward_channel_id"))
            old_message = _as_int(comment.get("forward_message_id"))
            if old_channel is not None and old_message is not None and old_channel != target_channel_id:
                total += 1
    return total


async def _migrate_report_comments(
    context: ContextTypes.DEFAULT_TYPE, target_channel_id: int
) -> tuple[int, int, int, int]:
    """Copy recorded comments to a new forward channel and rewrite report links.

    Returns ``(migrated, restored_from_content, skipped, failed)``. Every
    successful copy or content restoration updates stored channel/message IDs,
    so report detail links immediately point at the new channel and a retry
    will not duplicate already-migrated comments.
    """
    data = _load_comment_reports()
    migrated = restored_from_content = skipped = failed = 0
    changed = False
    for report in data.get("reports", {}).values():
        if not isinstance(report, dict):
            continue
        comments = report.get("comments", [])
        if not isinstance(comments, list):
            continue
        for comment in comments:
            if not isinstance(comment, dict):
                skipped += 1
                continue
            source_channel_id = _as_int(comment.get("forward_channel_id"))
            source_message_id = _as_int(comment.get("forward_message_id"))
            if source_channel_id == target_channel_id:
                skipped += 1
                continue
            if source_channel_id is None or source_message_id is None:
                skipped += 1
                continue
            try:
                copied = await context.bot.copy_message(
                    chat_id=target_channel_id,
                    from_chat_id=source_channel_id,
                    message_id=source_message_id,
                )
                migration_mode = "copy"
            except Exception as copy_exc:
                # The old forward channel may have removed the historical
                # message. Reports retain the comment body specifically so we
                # can still restore a readable text version to the new channel.
                content = str(comment.get("content") or "").strip()
                author = str(comment.get("author") or "用户").strip()
                if not content:
                    failed += 1
                    print(
                        "[评论迁移] 原消息不存在且报告未保存内容 "
                        f"from={source_channel_id}/{source_message_id}: {copy_exc}"
                    )
                    continue
                # restore_text = f"💬 历史评论迁移\n作者：{author}\n\n{content}"
                restore_text  = f"{content}"
                try:
                    copied = await context.bot.send_message(
                        chat_id=target_channel_id,
                        text=restore_text[:4096],
                        disable_web_page_preview=True,
                    )
                    migration_mode = "content_restore"
                    restored_from_content += 1
                    print(
                        "[评论迁移] 原消息不可复制，已按报告内容恢复 "
                        f"from={source_channel_id}/{source_message_id} to={target_channel_id}"
                    )
                except Exception as restore_exc:
                    failed += 1
                    print(
                        "[评论迁移] 转发和内容恢复均失败 "
                        f"from={source_channel_id}/{source_message_id}: copy={copy_exc}; restore={restore_exc}"
                    )
                    continue
            comment["forward_channel_id"] = target_channel_id
            comment["forward_message_id"] = copied.message_id
            comment["migrated_at"] = int(time.time())
            comment["migration_mode"] = migration_mode
            migrated += 1
            changed = True
    if changed:
        _save_comment_reports(data)
    return migrated, restored_from_content, skipped, failed


async def _run_comment_migration_task(
    context: ContextTypes.DEFAULT_TYPE, target_channel_id: int, notify_chat_id: int
) -> None:
    try:
        migrated, restored_from_content, skipped, failed = await _migrate_report_comments(context, target_channel_id)
        await context.bot.send_message(
            chat_id=notify_chat_id,
            text=(
                "✅ 历史评论迁移完成\n"
                f"新转发频道：{target_channel_id}\n"
                f"成功迁移：{migrated} 条\n"
                f"其中按报告内容恢复：{restored_from_content} 条\n"
                f"无需迁移/缺少记录：{skipped} 条\n"
                f"失败：{failed} 条\n\n"
                "报告中的“打开转发频道评论”已自动指向新频道。"
            ),
        )
    finally:
        context.application.bot_data["comment_migration_in_progress"] = False


def _load_post_migration_state() -> dict:
    data = load_json(POST_MIGRATION_STATE_FILE)
    if not isinstance(data, dict):
        data = {}
    migrations = data.get("migrations")
    if not isinstance(migrations, dict):
        migrations = {}
    data["migrations"] = migrations
    return data


def _save_post_migration_state(data: dict) -> None:
    save_json(POST_MIGRATION_STATE_FILE, data if isinstance(data, dict) else {"migrations": {}})


def _post_migration_key(source_channel_id: int, target_channel_id: int) -> str:
    return f"{source_channel_id}:{target_channel_id}"


def _collect_cloned_history_mappings(
    target_channel_id: int,
    source_channel_id: Optional[int] = None,
) -> dict[tuple[int, int], dict]:
    """Read exact old→new IDs written by the channel-clone forwarder.

    The migration requires both the user-supplied old channel and current new
    channel to match the stored mapping. This avoids rebinding a report to a
    cloned post from an unrelated source channel.
    """
    state = load_json(HISTORY_FORWARD_STATE_FILE)
    message_maps = state.get("message_maps", {}) if isinstance(state, dict) else {}
    if not isinstance(message_maps, dict):
        return {}

    mappings: dict[tuple[int, int], dict] = {}
    for raw_key, record in message_maps.items():
        try:
            session_name, source_text, target_text, _rule_hash = str(raw_key).rsplit(":", 3)
        except ValueError:
            continue
        mapped_source_channel_id = _as_int(source_text)
        mapped_target_channel_id = _as_int(target_text)
        if (
            mapped_source_channel_id is None
            or mapped_target_channel_id != target_channel_id
            or (
                source_channel_id is not None
                and mapped_source_channel_id != source_channel_id
            )
        ):
            continue
        messages = record.get("messages", {}) if isinstance(record, dict) else {}
        if not isinstance(messages, dict):
            continue
        for source_message_text, target_message_ids in messages.items():
            source_message_id = _as_int(source_message_text)
            if source_message_id is None or source_message_id <= 0:
                continue
            values = target_message_ids if isinstance(target_message_ids, list) else []
            target_message_id = next(
                (value for value in (_as_int(item) for item in values) if value and value > 0),
                None,
            )
            if target_message_id is None:
                continue
            mappings.setdefault(
                (mapped_source_channel_id, source_message_id),
                {
                    "target_channel_id": target_channel_id,
                    "target_message_id": target_message_id,
                    "session_name": session_name,
                },
            )
    return mappings


def _count_migratable_history_posts(
    target_channel_id: int,
    source_channel_id: Optional[int] = None,
) -> int:
    mappings = _collect_cloned_history_mappings(target_channel_id, source_channel_id)
    state = _load_post_migration_state()
    total = 0
    for (mapped_source_channel_id, source_message_id), mapping in mappings.items():
        migration = state["migrations"].get(
            _post_migration_key(mapped_source_channel_id, target_channel_id),
            {},
        )
        posts = migration.get("posts", {}) if isinstance(migration, dict) else {}
        if _as_int(posts.get(str(source_message_id))) != mapping["target_message_id"]:
            total += 1
    return total


def _relocate_post_indexes(
    reports_data: dict,
    keyword_data: dict,
    user_posts: list,
    *,
    source_channel_id: int,
    source_message_id: int,
    target_channel_id: int,
    target_message_id: int,
) -> list[str]:
    """Point report/keyword/random-view records at an existing cloned post."""
    report_ids = []
    for report_id, report in reports_data.get("reports", {}).items():
        if not isinstance(report, dict):
            continue
        if (
            _as_int(report.get("channel_id")) == source_channel_id
            and _as_int(report.get("message_id")) == source_message_id
        ):
            report["migrated_from_channel_id"] = source_channel_id
            report["migrated_from_message_id"] = source_message_id
            report["channel_id"] = target_channel_id
            report["message_id"] = target_message_id
            report["migrated_at"] = int(time.time())
            report_ids.append(str(report_id))

    for records in keyword_data.values():
        for record in records if isinstance(records, list) else []:
            if not isinstance(record, dict):
                continue
            if (
                _as_int(record.get("channel_id")) == source_channel_id
                and _as_int(record.get("channel_message_id")) == source_message_id
            ):
                record["channel_id"] = target_channel_id
                record["channel_message_id"] = target_message_id
                record["migrated_at"] = int(time.time())

    for item in user_posts:
        if not isinstance(item, dict):
            continue
        if (
            _as_int(item.get("channel_id")) == source_channel_id
            and _as_int(item.get("channel_message_id")) == source_message_id
        ):
            item["channel_id"] = target_channel_id
            item["channel_message_id"] = target_message_id
            item["migrated_at"] = int(time.time())

    return report_ids


def _relocate_post_indexes_for_pairs(
    reports_data: dict,
    keyword_data: dict,
    user_posts: list,
    *,
    source_channel_id: int,
    target_channel_id: int,
    message_pairs: list[tuple[int, int]],
) -> tuple[int, bool]:
    """Relocate all indexes for a mirrored source/target message mapping.

    Promotion used to call :func:`_relocate_post_indexes` once per post. Apart
    from doing repeated full scans, an interrupted older promotion could leave
    its local indexes at the old main channel. This bulk form makes the normal
    promotion and its one-time recovery use the same atomic mapping rules.
    """
    message_map = {
        int(source_message_id): int(target_message_id)
        for source_message_id, target_message_id in message_pairs
        if _as_int(source_message_id) is not None
        and _as_int(target_message_id) is not None
        and _as_int(source_message_id) > 0
        and _as_int(target_message_id) > 0
    }
    if not message_map:
        return 0, False

    changed = False
    report_count = 0
    for report_id, report in reports_data.get("reports", {}).items():
        if not isinstance(report, dict):
            continue
        source_message_id = _as_int(report.get("message_id"))
        if (
            _as_int(report.get("channel_id")) != source_channel_id
            or source_message_id not in message_map
        ):
            continue
        report["migrated_from_channel_id"] = source_channel_id
        report["migrated_from_message_id"] = source_message_id
        report["channel_id"] = target_channel_id
        report["message_id"] = message_map[source_message_id]
        report["migrated_at"] = int(time.time())
        report_count += 1
        changed = True

    for records in keyword_data.values():
        for record in records if isinstance(records, list) else []:
            if not isinstance(record, dict):
                continue
            source_message_id = _as_int(record.get("channel_message_id"))
            if (
                _as_int(record.get("channel_id")) != source_channel_id
                or source_message_id not in message_map
            ):
                continue
            record["channel_id"] = target_channel_id
            record["channel_message_id"] = message_map[source_message_id]
            record["migrated_at"] = int(time.time())
            changed = True

    for item in user_posts:
        if not isinstance(item, dict):
            continue
        source_message_id = _as_int(item.get("channel_message_id"))
        if (
            _as_int(item.get("channel_id")) != source_channel_id
            or source_message_id not in message_map
        ):
            continue
        item["channel_id"] = target_channel_id
        item["channel_message_id"] = message_map[source_message_id]
        item["migrated_at"] = int(time.time())
        changed = True

    return report_count, changed


# Each runtime checks a historic promotion at most once. The configuration
# itself remains the source of truth, so a later channel switch has a new key.
_PROMOTED_BACKUP_REPAIR_CACHE: set[tuple] = set()


def _repair_promoted_backup_indexes(config: dict) -> None:
    """Repair indexes left on an old main channel by a past backup promotion.

    The repair intentionally requires both a recorded channel transition and
    exact mirror message pairs. It therefore cannot migrate arbitrary old
    channel content after a manual channel-ID edit. It is primarily invoked
    before the collected-teacher roster is rebuilt, allowing affected bots to
    recover on the next ``老师列表`` click without another channel operation.
    """
    current_channel_id = _as_int((config or {}).get("channel_id"))
    if current_channel_id is None:
        return

    history = (config or {}).get("channel_change_history")
    pending = (config or {}).get("pending_history_post_migration")
    transitions = []
    for item in ([pending] if isinstance(pending, dict) else []) + (
        history if isinstance(history, list) else []
    ):
        if not isinstance(item, dict):
            continue
        source_channel_id = _as_int(item.get("old_channel_id"))
        target_channel_id = _as_int(item.get("new_channel_id"))
        if (
            source_channel_id is not None
            and source_channel_id != current_channel_id
            and target_channel_id == current_channel_id
            and source_channel_id not in transitions
        ):
            transitions.append(source_channel_id)
    if not transitions:
        return

    mappings = _load_backup_post_map().get("mappings", {})
    if not isinstance(mappings, dict):
        return
    transition_pairs: list[tuple[int, list[tuple[int, int]]]] = []
    for source_channel_id in transitions:
        pairs = []
        for raw_key, mapping in mappings.items():
            if not isinstance(mapping, dict):
                continue
            try:
                raw_source_channel_id, raw_source_message_id = str(raw_key).rsplit(":", 1)
            except ValueError:
                continue
            if _as_int(raw_source_channel_id) != source_channel_id:
                continue
            target_channel_id = _as_int(mapping.get("backup_channel_id"))
            source_message_id = _as_int(raw_source_message_id)
            target_message_id = _as_int(mapping.get("backup_message_id"))
            if (
                target_channel_id == current_channel_id
                and source_message_id is not None
                and source_message_id > 0
                and target_message_id is not None
                and target_message_id > 0
            ):
                pairs.append((source_message_id, target_message_id))
        if pairs:
            transition_pairs.append((source_channel_id, sorted(set(pairs))))
    if not transition_pairs:
        return

    repair_key = (
        str(get_runtime_bot_name() or ""),
        current_channel_id,
        tuple((source, len(pairs), pairs[-1]) for source, pairs in transition_pairs),
    )
    if repair_key in _PROMOTED_BACKUP_REPAIR_CACHE:
        return

    try:
        reports_data = _load_comment_reports()
        keyword_data = _load_keyword_map()
        user_posts = load_json(USER_MESSAGE_FILE)
        if not isinstance(user_posts, list):
            user_posts = []
        comment_map = _load_comment_map()

        indexes_changed = discussion_changed = False
        for source_channel_id, pairs in transition_pairs:
            _report_count, changed = _relocate_post_indexes_for_pairs(
                reports_data,
                keyword_data,
                user_posts,
                source_channel_id=source_channel_id,
                target_channel_id=current_channel_id,
                message_pairs=pairs,
            )
            indexes_changed = indexes_changed or changed
            for _source_message_id, target_message_id in pairs:
                discussion_changed = (
                    _clear_or_apply_promoted_discussion_mapping(
                        keyword_data,
                        comment_map,
                        current_channel_id,
                        target_message_id,
                    )
                    or discussion_changed
                )
            _relocate_checkin_posts(source_channel_id, current_channel_id, pairs)

        if indexes_changed or discussion_changed:
            _save_comment_reports(reports_data)
            _save_keyword_map(keyword_data)
            save_json(USER_MESSAGE_FILE, user_posts)
    except Exception as exc:
        # The roster must remain available even if a malformed legacy file
        # cannot be repaired automatically. A later click can retry it.
        print(f"备用频道提升索引自动修复失败: {exc}")
        return

    _PROMOTED_BACKUP_REPAIR_CACHE.add(repair_key)


def _apply_discussion_mapping_to_keyword_data(
    keyword_data: dict,
    channel_id: int,
    message_id: int,
    discussion_chat_id: int,
    discussion_message_id: int,
) -> bool:
    changed = False
    for records in keyword_data.values():
        for record in records if isinstance(records, list) else []:
            if not isinstance(record, dict):
                continue
            if (
                _as_int(record.get("channel_id")) == channel_id
                and _as_int(record.get("channel_message_id")) == message_id
            ):
                record["discussion_chat_id"] = discussion_chat_id
                record["discussion_message_id"] = discussion_message_id
                changed = True
    return changed


def _discussion_mapping_unavailable(exc: Exception) -> bool:
    """Whether Telegram reports that a channel post has no discussion parent.

    ``GetDiscussionMessageRequest`` uses ``MESSAGE_ID_INVALID`` / “message ID
    used in the peer was invalid” when the post has no linked-discussion copy.
    That is an expected state for historical posts created before comments were
    enabled, or for a backup channel without a linked discussion group.
    """
    detail = str(exc).lower()
    return any(
        marker in detail
        for marker in (
            "message id used in the peer was invalid",
            "message_id_invalid",
            "msg_id_invalid",
        )
    )


async def _restore_cloned_discussion_mappings(
    context: ContextTypes.DEFAULT_TYPE,
    config: dict,
    target_channel_id: int,
    target_message_ids: list[int],
    comment_map: dict,
    keyword_data: dict,
) -> tuple[int, int, bool]:
    """Resolve linked-discussion messages for already-cloned channel posts.

    Cloned messages may have reached the discussion group while the old channel
    was still configured, so the normal update handler intentionally ignored
    them. Resolve them through the configured protocol account now, then write
    the normal comment-map and keyword-map records expected by comment review.
    """
    unresolved = [
        message_id for message_id in target_message_ids
        if not isinstance(comment_map.get(_comment_map_key(target_channel_id, message_id)), dict)
    ]
    if not unresolved:
        return 0, 0, False

    try:
        from telethon import utils as telethon_utils
        from channel.telethon_forwarder import SESSION_CLIENTS_BY_BOT, request_telethon_refresh
    except Exception as exc:
        print(f"[历史主帖关联] Telethon 讨论组映射组件不可用: {exc}")
        return 0, len(unresolved), False

    # Prefer an explicitly configured discussion resolver. For a bot that
    # mirrors to a backup through a dedicated protocol account, that account is
    # the safest fallback; only then use the legacy shared main session.
    session_name = str(
        config.get("discussion_mapping_session")
        or config.get("backup_channel_session")
        or "main"
    ).strip()
    bot_name = str(context.application.bot_data.get("name", "") or "")
    client = SESSION_CLIENTS_BY_BOT.get(bot_name, {}).get(session_name)
    if client is None:
        # Never open a second TelegramClient against the same SQLite .session
        # file here: Telethon will try to write session state and can produce
        # "database is locked" plus orphaned send/receive tasks. Ask the shared
        # forwarder loop to start the configured session instead.
        request_telethon_refresh(bot_name)
        print(
            "[历史主帖关联] 讨论组映射协议号尚未就绪，已请求协议号转发器刷新 "
            f"bot={bot_name} session={session_name}"
        )
        return 0, len(unresolved), False

    resolved = failed = 0
    changed = False
    for message_id in unresolved:
        try:
            # Telethon's helper invokes GetDiscussionMessageRequest and returns
            # the discussion peer plus the automatic-forward message ID.
            discussion_peer, discussion_message_id = await client._get_comment_data(
                target_channel_id,
                message_id,
            )
            discussion_chat_id = int(telethon_utils.get_peer_id(discussion_peer))
            comment_map[_comment_map_key(target_channel_id, message_id)] = {
                "discussion_chat_id": discussion_chat_id,
                "discussion_message_id": int(discussion_message_id),
                "created_at": int(time.time()),
                "migrated_at": int(time.time()),
            }
            _apply_discussion_mapping_to_keyword_data(
                keyword_data,
                target_channel_id,
                message_id,
                discussion_chat_id,
                int(discussion_message_id),
            )
            resolved += 1
            changed = True
        except Exception as exc:
            failed += 1
            if _discussion_mapping_unavailable(exc):
                # This is not a transport or permission failure.  Leave the
                # mapping absent so callers can safely skip only the optional
                # backup-discussion copy instead of posting it standalone.
                print(
                    "[历史主帖关联] 帖子没有可用讨论组映射，已跳过 "
                    f"channel={target_channel_id} message={message_id}"
                )
            else:
                print(
                    "[历史主帖关联] 获取新频道讨论组映射失败 "
                    f"channel={target_channel_id} message={message_id}: {exc}"
                )
    return resolved, failed, changed


async def _migrate_historical_posts(
    context: ContextTypes.DEFAULT_TYPE,
    target_channel_id: int,
    source_channel_id: int,
) -> tuple[int, int, int, int, int, int]:
    """Rebind only mappings whose old and new channel IDs both match.

    Also restores the target channel's discussion-message mapping so comments
    on migrated posts continue to publish below the new cloned main post.
    """
    mappings = _collect_cloned_history_mappings(target_channel_id, source_channel_id)
    state = _load_post_migration_state()
    reports_data = _load_comment_reports()
    keyword_data = _load_keyword_map()
    user_posts = _load_cannel_message()
    if not isinstance(user_posts, list):
        user_posts = []

    rebound = already_done = reports_relinked = checkin_posts_relinked = 0
    target_message_ids = []
    checkin_message_pairs: list[tuple[int, int]] = []
    data_changed = False
    for (mapped_source_channel_id, source_message_id), mapping in mappings.items():
        target_message_id = mapping["target_message_id"]
        migration_key = _post_migration_key(mapped_source_channel_id, target_channel_id)
        migration = state["migrations"].setdefault(
            migration_key,
            {"posts": {}, "created_at": int(time.time())},
        )
        posts = migration.setdefault("posts", {})
        if not isinstance(posts, dict):
            posts = migration["posts"] = {}
        if _as_int(posts.get(str(source_message_id))) == target_message_id:
            already_done += 1
        else:
            posts[str(source_message_id)] = target_message_id
            migration["mode"] = "history_forward_state"
            migration["session_name"] = mapping.get("session_name", "")
            migration["updated_at"] = int(time.time())
            _save_post_migration_state(state)
            rebound += 1

        if target_message_id not in target_message_ids:
            target_message_ids.append(target_message_id)
        checkin_message_pairs.append((source_message_id, target_message_id))
        report_ids = _relocate_post_indexes(
            reports_data,
            keyword_data,
            user_posts,
            source_channel_id=mapped_source_channel_id,
            source_message_id=source_message_id,
            target_channel_id=target_channel_id,
            target_message_id=target_message_id,
        )
        reports_relinked += len(report_ids)
        data_changed = True

    # The online roster stores its own channel/message pointer. Move it along
    # with the report and keyword indexes so its text links cannot keep opening
    # the retired main channel after a historical repost/clone migration.
    checkin_posts_relinked = _relocate_checkin_posts(
        source_channel_id,
        target_channel_id,
        checkin_message_pairs,
    )

    comment_map = _load_comment_map()
    discussion_resolved, discussion_failed, discussion_changed = await _restore_cloned_discussion_mappings(
        context,
        config=load_publish_config(),
        target_channel_id=target_channel_id,
        target_message_ids=target_message_ids,
        comment_map=comment_map,
        keyword_data=keyword_data,
    )
    if discussion_changed:
        _save_comment_map(comment_map)
        data_changed = True
    if data_changed:
        _save_comment_reports(reports_data)
        _save_keyword_map(keyword_data)
        save_json(USER_MESSAGE_FILE, user_posts)
    return (
        rebound,
        already_done,
        reports_relinked,
        checkin_posts_relinked,
        discussion_resolved,
        discussion_failed,
    )


async def _run_historical_post_migration_task(
    context: ContextTypes.DEFAULT_TYPE,
    source_channel_id: int,
    target_channel_id: int,
    notify_chat_id: int,
) -> None:
    try:
        (
            rebound,
            already_done,
            reports_relinked,
            checkin_posts_relinked,
            discussion_resolved,
            discussion_failed,
        ) = await _migrate_historical_posts(
            context,
            target_channel_id,
            source_channel_id,
        )
        await context.bot.send_message(
            chat_id=notify_chat_id,
            text=(
                "✅ 已关联已克隆历史主帖\n"
                f"旧频道：{source_channel_id}\n"
                f"新频道：{target_channel_id}\n"
                f"新关联帖子：{rebound} 条\n"
                f"已关联跳过：{already_done} 条\n"
                f"已重新绑定报告：{reports_relinked} 个\n"
                f"已迁移在线宝宝链接：{checkin_posts_relinked} 条\n"
                f"已恢复讨论组映射：{discussion_resolved} 条\n"
                f"讨论组映射失败：{discussion_failed} 条\n\n"
                "已同时校验 history_forward_state 中的旧频道和新频道 ID；"
                "没有访问或复制已经失效的旧频道。"
            ),
        )
    finally:
        context.application.bot_data["history_post_migration_in_progress"] = False


def _migration_source_counts(target_channel_id: int) -> dict[int, int]:
    counts: dict[int, int] = {}
    for source_channel_id, _source_message_id in _collect_cloned_history_mappings(target_channel_id):
        counts[source_channel_id] = counts.get(source_channel_id, 0) + 1
    return counts


def _migration_source_keyboard(source_counts: dict[int, int]) -> InlineKeyboardMarkup:
    rows = []
    for source_channel_id, count in sorted(source_counts.items()):
        rows.append([
            InlineKeyboardButton(
                f"旧频道 {source_channel_id}（{count} 条映射）",
                callback_data=f"publish:migrate_history_source:{source_channel_id}",
            )
        ])
    rows.append([InlineKeyboardButton("⬅️ 返回", callback_data="publish:back")])
    return InlineKeyboardMarkup(rows)


async def _start_historical_post_migration(
    query,
    context: ContextTypes.DEFAULT_TYPE,
    source_channel_id: int,
    target_channel_id: int,
) -> None:
    total = _count_migratable_history_posts(target_channel_id, source_channel_id)
    if total <= 0:
        await query.answer("这组旧/新频道没有待关联的消息映射。", show_alert=True)
        return
    context.application.bot_data["history_post_migration_in_progress"] = True
    notify_chat_id = query.message.chat_id if query.message else query.from_user.id
    context.application.create_task(
        _run_historical_post_migration_task(
            context,
            source_channel_id,
            target_channel_id,
            notify_chat_id,
        ),
        name=f"history-post-rebind:{source_channel_id}:{target_channel_id}",
    )
    await query.answer("已开始自动关联。", show_alert=False)
    await query.edit_message_text(
        f"🔄 已确认频道变更并开始关联 {total} 条历史主帖。\n"
        f"旧频道：{source_channel_id}\n新频道：{target_channel_id}\n"
        "消息映射来自 history_forward_state，无需访问旧频道。"
    )


def _report_subjects(report: dict) -> list[dict]:
    """Return report fields in the configured keyword-label order.

    Report fields are usually recorded in extraction order.  Older reports and
    reports reconstructed from the keyword index, however, are assembled by
    iterating JSON index buckets, whose order is unrelated to the order set in
    “关键词设置”.  Sort only for display so historical data stays intact while
    every report consistently follows the active channel's configuration.
    """
    if not isinstance(report, dict):
        return []
    subjects = _report_subject_entries(report.get("subjects", []))
    if len(subjects) < 2:
        return subjects

    config = load_publish_config_for_channel(report.get("channel_id"))
    if not isinstance(config, dict):
        config = load_publish_config()
    order = {
        label: position
        for position, label in enumerate(_keyword_labels(config))
    }
    # Keep multiple values under the same label and unknown/legacy labels in
    # their stored order.  Python's stable sort preserves this tie-breaker.
    return sorted(
        subjects,
        key=lambda item: order.get(str(item.get("label") or "").strip(), len(order)),
    )


def _report_subject_text(report: dict) -> str:
    subjects = _report_subjects(report)

    if not subjects:
        return "收录对象：未识别"

    grouped = {}

    for item in subjects:
        label = str(item.get("label") or "").strip()
        value = str(item.get("value") or "").strip()

        if not label or not value:
            continue

        grouped.setdefault(label, []).append(value)

    if not grouped:
        return "收录对象：未识别"

    lines = []

    for label, values in grouped.items():
        lines.append(f"{label}：" + "、".join(values))

    return "\n".join(lines)


def _comment_date(comment: dict) -> str:
    """Display report-comment time in the current bot's configured timezone."""
    try:
        return bot_datetime_from_timestamp(
            int(comment.get("created_at", 0) or 0)
        ).strftime("%Y-%m-%d %H:%M")
    except Exception:
        return "未知日期"


def _comment_created_at(comment: dict) -> int:
    try:
        return int(comment.get("created_at", 0) or 0)
    except (AttributeError, TypeError, ValueError):
        return 0


def _report_comments_newest_first(report: dict) -> list[tuple[int, dict]]:
    """Return report comments ordered newest-first while retaining source indexes."""
    comments = report.get("comments", []) if isinstance(report, dict) else []
    if not isinstance(comments, list):
        return []
    indexed_comments = [
        (index, comment)
        for index, comment in enumerate(comments)
        if isinstance(comment, dict)
    ]
    # The original list index makes entries with the same timestamp stable and
    # keeps a just-added comment ahead of older entries.
    return sorted(
        indexed_comments,
        key=lambda item: (_comment_created_at(item[1]), item[0]),
        reverse=True,
    )


def _report_list_view(report_id: str, report: dict, page: int):
    ordered_comments = _report_comments_newest_first(report)
    total = len(ordered_comments)
    post_refs = _report_post_refs(report)
    pages = max(1, (total + REPORT_PAGE_SIZE - 1) // REPORT_PAGE_SIZE)
    page = max(1, min(page, pages))
    start = (page - 1) * REPORT_PAGE_SIZE
    rows = []
    lines = [
        "📋 帖子评论报告",
        "",
        f"关联帖子：{len(post_refs)} 条",
        f"报告总数：{total} 条评论（最新评论在前）",
        f"当前页：{page}/{pages}",
        _report_subject_text(report),
        "",
        "请选择下方评论查看详情：",
    ]
    # 仅调试的时候打开
    # if post_refs:
    #     rows.append([
    #         InlineKeyboardButton(
    #             f"📄 查看关联帖子（{len(post_refs)}）",
    #             callback_data=f"publish:report_posts:{report_id}:1",
    #         )
    #     ])
    for position, (index, comment) in enumerate(
        ordered_comments[start : start + REPORT_PAGE_SIZE],
        start=start,
    ):
        author = str(comment.get("author") or "用户")[:28]
        date_text = _comment_date(comment)
        # Do not put comment content into the report overview. It is available
        # only after the viewer selects this entry.
        rows.append([InlineKeyboardButton(
            f"📅 {date_text} · {position + 1}. {author}",
            callback_data=f"publish:report_detail:{report_id}:{page}:{index}",
        )])
    if not ordered_comments:
        lines.append("暂无已审核并转发的评论。")
    nav = []
    if page > 1:
        nav.append(InlineKeyboardButton("⬅️ 上一页", callback_data=f"publish:report_page:{report_id}:{page - 1}"))
    if page < pages:
        nav.append(InlineKeyboardButton("➡️ 下一页", callback_data=f"publish:report_page:{report_id}:{page + 1}"))
    if nav:
        rows.append(nav)
    return "\n".join(lines), InlineKeyboardMarkup(rows)


def _report_post_comment_count(report: dict, post: dict) -> int:
    channel_id, message_id = _report_post_key(
        post.get("channel_id"), post.get("message_id")
    )
    return sum(
        1
        for comment in report.get("comments", []) or []
        if isinstance(comment, dict)
        and _report_post_key(
            comment.get("source_channel_id"), comment.get("source_message_id")
        )
        == (channel_id, message_id)
    )


def _report_post_label(post: dict, position: int) -> str:
    for subject in post.get("subjects", []) or []:
        if not isinstance(subject, dict):
            continue
        value = str(subject.get("value") or "").strip()
        if value:
            return value[:35]
    return f"历史帖子 #{post.get('message_id', position)}"


def _report_posts_view(report_id: str, report: dict, page: int):
    """Paginate every source post belonging to the same report username."""
    refs = _report_post_refs(report)
    refs.sort(key=lambda post: int(post.get("created_at", 0) or 0), reverse=True)
    total = len(refs)
    pages = max(1, (total + REPORT_PAGE_SIZE - 1) // REPORT_PAGE_SIZE)
    page = max(1, min(page, pages))
    start = (page - 1) * REPORT_PAGE_SIZE
    rows = []
    lines = [
        "📄 该用户名的全部关联帖子",
        "",
        f"共 {total} 条帖子，所有帖子的评论已汇总到报告页。",
        f"当前页：{page}/{pages}",
        "",
        "点击下方按钮可打开对应原帖：",
    ]
    for position, post in enumerate(refs[start : start + REPORT_PAGE_SIZE], start=start + 1):
        label = _report_post_label(post, position)
        comment_count = _report_post_comment_count(report, post)
        link = _fallback_channel_message_link(
            post.get("channel_id"), post.get("message_id")
        )
        button_text = f"📄 {position}. {label} · {comment_count} 条评论"[:64]
        if link:
            rows.append([InlineKeyboardButton(button_text, url=link)])
    nav = []
    if page > 1:
        nav.append(
            InlineKeyboardButton(
                "⬅️ 上一页",
                callback_data=f"publish:report_posts:{report_id}:{page - 1}",
            )
        )
    if page < pages:
        nav.append(
            InlineKeyboardButton(
                "➡️ 下一页",
                callback_data=f"publish:report_posts:{report_id}:{page + 1}",
            )
        )
    if nav:
        rows.append(nav)
    rows.append([
        InlineKeyboardButton(
            "⬅️ 返回全部评论",
            callback_data=f"publish:report_page:{report_id}:1",
        )
    ])
    return "\n".join(lines), InlineKeyboardMarkup(rows)

def _can_manage_report_comments(context: ContextTypes.DEFAULT_TYPE, user_id: int) -> bool:
    """Allow the owner/super-admins and delegated review administrators."""
    return has_admin_permission(context, user_id, "submission_review")


def _report_comment_detail_view(
    report_id: str,
    report: dict,
    page: int,
    index: int,
    *,
    can_manage: bool = False,
):
    comments = report.get("comments", []) if isinstance(report, dict) else []
    if not isinstance(comments, list) or index < 0 or index >= len(comments):
        return None, None
    comment = comments[index]
    if not isinstance(comment, dict):
        return None, None

    ordered_comments = _report_comments_newest_first(report)
    ordered_indexes = [item_index for item_index, _item in ordered_comments]
    try:
        position = ordered_indexes.index(index)
    except ValueError:
        return None, None

    source_channel_id = _as_int(comment.get("source_channel_id"))
    source_message_id = _as_int(comment.get("source_message_id"))
    source_post_text = (
        f"所属帖子：#{source_message_id}"
        if source_channel_id is not None and source_message_id is not None
        else "所属帖子：历史记录未关联"
    )
    text = "\n".join([
        "💬 评论详情",
        "",
        _report_subject_text(report),
        source_post_text,
        f"评论日期：{_comment_date(comment)}",
        f"作者：{comment.get('author') or '用户'}",
        "",
        str(comment.get("content") or "[媒体评论]"),
    ])
    rows = []
    source_link = _fallback_channel_message_link(source_channel_id, source_message_id)
    # 原来的帖子删掉了会跳不过去
    # if source_link:
    #     rows.append([InlineKeyboardButton("📄 打开所属原帖", url=source_link)])
    link = _fallback_channel_message_link(comment.get("forward_channel_id"), comment.get("forward_message_id"))
    if link:
        rows.append([InlineKeyboardButton("🔗 打开转发频道评论", url=link)])
    if can_manage:
        rows.append([
            InlineKeyboardButton("✏️ 编辑评论", callback_data=f"publish:rce:{report_id}:{page}:{index}"),
            InlineKeyboardButton("🗑 删除评论", callback_data=f"publish:rcd:{report_id}:{page}:{index}"),
        ])

    nav_row = []
    previous_position = position - 1
    next_position = position + 1
    if previous_position >= 0:
        previous_index = ordered_indexes[previous_position]
        previous_page = previous_position // REPORT_PAGE_SIZE + 1
        nav_row.append(InlineKeyboardButton(
            "⬅️ 上一条",  # newer comment
            callback_data=f"publish:report_detail:{report_id}:{previous_page}:{previous_index}",
        ))
    nav_row.append(InlineKeyboardButton(
        "⬅️ 返回报告",
        callback_data=f"publish:report_page:{report_id}:{page}",
    ))
    if next_position < len(ordered_indexes):
        next_index = ordered_indexes[next_position]
        next_page = next_position // REPORT_PAGE_SIZE + 1
        nav_row.append(InlineKeyboardButton(
            "➡️ 下一条",
            callback_data=f"publish:report_detail:{report_id}:{next_page}:{next_index}",
        ))
    rows.append(nav_row)
    return text, InlineKeyboardMarkup(rows)


def _comment_button_config_snapshot(config: dict) -> dict:
    """Store the exact comment-button setup used when a comment is published."""
    return {
        "bottom_comment_buttons_enabled": bool(
            (config or {}).get("bottom_comment_buttons_enabled", False)
        ),
        "comment_buttons": [
            {
                "text": str(button.get("text") or "").strip(),
                "url": str(button.get("url") or "").strip(),
            }
            for button in _publish_buttons(config or {}, "comment_buttons")
            if str(button.get("text") or "").strip()
            and str(button.get("url") or "").strip()
        ],
    }


def _report_comment_reply_markup(comment: dict):
    """Rebuild the keyboard attached to a comment before its body is edited.

    Older report records did not save a button snapshot, so use the current
    comment-button configuration for them. New records retain their original
    button layout even if the configuration changes later.
    """
    snapshot = comment.get("comment_button_config") if isinstance(comment, dict) else None
    config = snapshot if isinstance(snapshot, dict) else load_publish_config()
    return publish_buttons_keyboard(config, button_key="comment_buttons")


async def _edit_report_comment_message(
    context: ContextTypes.DEFAULT_TYPE,
    chat_id: int,
    message_id: int,
    content: str,
    destination: str,
    *,
    reply_markup=None,
) -> bool:
    """Edit a copied comment while retaining its preview and inline buttons."""
    try:
        await context.bot.edit_message_text(
            chat_id=chat_id,
            message_id=message_id,
            text=content,
            # Edited comments should behave like newly posted comments: URLs
            # retain Telegram's link preview instead of being silently hidden.
            disable_web_page_preview=False,
            # Passing the existing configured keyboard prevents Telegram from
            # removing the buttons during the text edit.
            reply_markup=reply_markup,
        )
        return True
    except BadRequest as text_exc:
        detail = str(text_exc).lower()
        if "message is not modified" in detail:
            return True
        # A media comment has no text body; its editable body is the caption.
        if not any(
            marker in detail
            for marker in (
                "there is no text in the message to edit",
                "message text is empty",
                "message can't be edited",
            )
        ):
            print(
                f"评论编辑同步失败 destination={destination} "
                f"chat={chat_id} message={message_id}: {text_exc}"
            )
            return False
    except Exception as exc:
        print(
            f"评论编辑同步失败 destination={destination} "
            f"chat={chat_id} message={message_id}: {exc}"
        )
        return False

    try:
        await context.bot.edit_message_caption(
            chat_id=chat_id,
            message_id=message_id,
            caption=content,
            reply_markup=reply_markup,
        )
        return True
    except Exception as caption_exc:
        if "message is not modified" not in str(caption_exc).lower():
            print(
                f"评论编辑同步失败 destination={destination} "
                f"chat={chat_id} message={message_id}: {caption_exc}"
            )
        return False


async def _sync_report_comment_edit(
    context: ContextTypes.DEFAULT_TYPE,
    comment: dict,
    content: str,
) -> tuple[int, int, int]:
    """Synchronize an edited report comment to every recorded public copy.

    Returns ``(synced, untracked, failed)``. Legacy records only contain the
    forwarding-channel ID, so their old main/backup discussion copies cannot
    be located safely and are counted as untracked instead of duplicated.
    """
    targets = (
        ("转发频道", "forward_channel_id", "forward_message_id"),
        ("主频道评论区", "main_discussion_chat_id", "main_discussion_message_id"),
        ("备用频道评论区", "backup_discussion_chat_id", "backup_discussion_message_id"),
    )
    synced = untracked = failed = 0
    reply_markup = _report_comment_reply_markup(comment)
    seen = set()
    for destination, chat_key, message_key in targets:
        chat_id = _as_int(comment.get(chat_key))
        message_id = _as_int(comment.get(message_key))
        if chat_id is None or message_id is None:
            untracked += 1
            continue
        target_key = (chat_id, message_id)
        if target_key in seen:
            continue
        seen.add(target_key)
        if await _edit_report_comment_message(
            context,
            chat_id,
            message_id,
            content,
            destination,
            reply_markup=reply_markup,
        ):
            synced += 1
        else:
            failed += 1
    return synced, untracked, failed


async def _delete_report_comment_message(
    context: ContextTypes.DEFAULT_TYPE,
    chat_id: int,
    message_id: int,
    destination: str,
) -> bool:
    """Delete one public copy of a report comment.

    A comment can exist below the source post, below its backup-post mirror,
    and in the optional forwarding channel.  Treat Telegram's ``not found``
    response as success so deletion is idempotent: a second click, or a copy
    that was removed manually, must not prevent the remaining copies from
    being deleted.
    """
    try:
        await _retry_flood_control(
            lambda: context.bot.delete_message(
                chat_id=chat_id,
                message_id=message_id,
            ),
            action=f"删除{destination}评论",
        )
        return True
    except BadRequest as exc:
        detail = str(exc).lower()
        if any(
            marker in detail
            for marker in (
                "message to delete not found",
                "message not found",
                "message_id_invalid",
            )
        ):
            return True
        print(
            f"评论删除同步失败 destination={destination} "
            f"chat={chat_id} message={message_id}: {exc}"
        )
    except Exception as exc:
        print(
            f"评论删除同步失败 destination={destination} "
            f"chat={chat_id} message={message_id}: {exc}"
        )
    return False


async def _sync_report_comment_deletion(
    context: ContextTypes.DEFAULT_TYPE,
    comment: dict,
) -> tuple[int, int, int]:
    """Delete every recorded Telegram copy of a report comment.

    Returns ``(deleted, untracked, failed)``.  The forwarding-channel copy is
    optional, whereas the main-discussion copy is the native comment below the
    original post.  A backup-discussion copy is removed too when the source
    post has been mirrored.  Legacy report rows which lack a location are kept
    as ``untracked`` rather than guessing a Telegram message ID.
    """
    targets = (
        ("原帖评论区", "main_discussion_chat_id", "main_discussion_message_id"),
        ("备用帖评论区", "backup_discussion_chat_id", "backup_discussion_message_id"),
        ("转发频道", "forward_channel_id", "forward_message_id"),
    )
    deleted = untracked = failed = 0
    seen = set()
    for destination, chat_key, message_key in targets:
        chat_id = _as_int(comment.get(chat_key))
        message_id = _as_int(comment.get(message_key))
        if chat_id is None or message_id is None:
            untracked += 1
            continue
        target_key = (chat_id, message_id)
        if target_key in seen:
            continue
        seen.add(target_key)
        if await _delete_report_comment_message(
            context,
            chat_id,
            message_id,
            destination,
        ):
            deleted += 1
        else:
            failed += 1
    return deleted, untracked, failed


async def _handle_report_comment_edit_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    stage = (context.user_data or {}).get(REPORT_COMMENT_EDIT_KEY)
    if not isinstance(stage, dict):
        return False
    msg = update.message
    user = update.effective_user
    if not msg or not user:
        return True
    if not _can_manage_report_comments(context, user.id):
        context.user_data.pop(REPORT_COMMENT_EDIT_KEY, None)
        return False
    content = (msg.text or "").strip()
    if content in {"取消", "返回"}:
        # Restore the original comment-detail page instead of leaving the
        # report message on the edit prompt.
        try:
            data = _load_comment_reports()
            report_id = str(stage.get("report_id") or "")
            resolved_id = _resolve_report_id(data, report_id)
            report = data.get("reports", {}).get(resolved_id)
            index = int(stage.get("index"))
            detail_text, detail_markup = _report_comment_detail_view(
                report_id,
                report,
                int(stage.get("page", 1) or 1),
                index,
                can_manage=True,
            )
            if detail_text and stage.get("chat_id") and stage.get("message_id"):
                await context.bot.edit_message_text(
                    chat_id=stage["chat_id"],
                    message_id=stage["message_id"],
                    text=detail_text,
                    reply_markup=detail_markup,
                    disable_web_page_preview=True,
                )
        except Exception as exc:
            print(f"恢复报告评论详情消息失败: {exc}")
        context.user_data.pop(REPORT_COMMENT_EDIT_KEY, None)
        await msg.reply_text("✅ 已取消编辑，已返回评论详情。")
        return True
    if not content:
        await msg.reply_text("❗ 请发送新的文字评论内容，或发送“取消”。")
        return True
    if len(content) > 4000:
        await msg.reply_text("❗ 评论内容不能超过 4000 个字符。")
        return True

    data = _load_comment_reports()
    report_id = str(stage.get("report_id") or "")
    resolved_id = _resolve_report_id(data, report_id)
    report = data.get("reports", {}).get(resolved_id)
    try:
        index = int(stage.get("index"))
        comment = report.get("comments", [])[index] if isinstance(report, dict) else None
    except (TypeError, ValueError, IndexError):
        comment = None
    if not isinstance(comment, dict):
        context.user_data.pop(REPORT_COMMENT_EDIT_KEY, None)
        await msg.reply_text("❗ 该评论不存在或已删除。")
        return True

    # Alter the report's saved content first, then update every stored public
    # copy (forwarding channel, main discussion, and backup discussion).
    comment["content"] = content
    data["reports"][resolved_id] = report
    _save_comment_reports(data)
    context.user_data.pop(REPORT_COMMENT_EDIT_KEY, None)
    synced, untracked, failed = await _sync_report_comment_edit(
        context,
        comment,
        content,
    )

    try:
        detail_text, detail_markup = _report_comment_detail_view(
            report_id,
            report,
            int(stage.get("page", 1) or 1),
            index,
            can_manage=True,
        )
        if detail_text and stage.get("chat_id") and stage.get("message_id"):
            await context.bot.edit_message_text(
                chat_id=stage["chat_id"],
                message_id=stage["message_id"],
                text=detail_text,
                reply_markup=detail_markup,
                disable_web_page_preview=True,
            )
    except Exception as exc:
        print(f"更新报告评论详情消息失败: {exc}")
    result = f"✅ 评论内容已修改，并同步到 {synced} 个位置。"
    if untracked:
        result += f"\n⚠️ {untracked} 个历史位置未保存消息定位，无法安全同步。"
    if failed:
        result += f"\n⚠️ {failed} 个位置同步失败，请检查机器人编辑消息权限。"
    await msg.reply_text(result)
    return True


async def handle_report_start_parameter(update: Update, context: ContextTypes.DEFAULT_TYPE, parameter: str) -> bool:
    if not isinstance(parameter, str) or not parameter.startswith("report_"):
        return False
    report_id = parameter.removeprefix("report_").strip()
    report = _get_comment_report(report_id)
    if not report:
        if update.message:
            await update.message.reply_text("❗ 该报告不存在或已过期。")
        return True
    text, markup = _report_list_view(report_id, report, 1)
    if update.message:
        await update.message.reply_text(text, reply_markup=markup, disable_web_page_preview=True)
    return True


def _as_int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _published_message_id_or_scheduled(result, operation: str) -> Optional[int]:
    """Return a positive ID, or ``None`` when Telegram queued the send.

    The Bot API uses ``message_id=0`` for a message accepted but automatically
    scheduled for later delivery. It is not a publish failure, but it cannot be
    persisted or used for follow-up actions until Telegram emits the real
    ``channel_post`` update.
    """
    value = getattr(result, "message_id", result)
    message_id = _as_int(value)
    if message_id == 0:
        print(f"{operation} 已进入 Telegram 发布队列，等待真实消息 ID。")
        return None
    if message_id is None or message_id < 0:
        raise RuntimeError(
            f"{operation} returned an invalid Telegram message ID: {value!r}"
        )
    return message_id


def _require_published_message_id(result, operation: str) -> int:
    """Return a positive message ID before persisting post-related data."""
    message_id = _published_message_id_or_scheduled(result, operation)
    if message_id is None:
        raise RuntimeError(f"{operation} 尚在 Telegram 发布队列，暂无真实消息 ID")
    return message_id


def _publish_failure_detail(exc: Exception) -> str:
    """Return an actionable review error without hiding the real failure."""
    if isinstance(exc, Forbidden):
        return "机器人在目标频道或讨论组没有发言/发布权限。"
    if isinstance(exc, BadRequest):
        raw = str(exc)
        lower = raw.lower()
        if "chat not found" in lower:
            return "频道或讨论组 ID 不正确，或机器人尚未加入目标频道。"
        if "message to reply not found" in lower:
            return "未找到主频道帖子的讨论组映射。请使用新发布的主频道帖子评论。"
        if "not enough rights" in lower or "forbidden" in lower:
            return "机器人缺少目标频道或讨论组的发言权限。"
        if "message can't be edited" in lower or "message is not modified" in lower:
            return "无法移除主频道帖子的底部按钮以启用原生评论。请确认该帖子由机器人发布。"
        return f"Telegram 返回：{raw[:240]}"
    return str(exc)[:300] or "未知错误"


def _comment_target_from_submission(submission: dict):
    target = submission.get("comment_target")
    return target if isinstance(target, dict) else {}


def _comment_target_recipient_text(target: dict) -> str:
    """Return the person/keyword represented by a comment target post."""
    if not isinstance(target, dict):
        return "未指定"

    channel_id = _as_int(target.get("channel_id"))
    message_id = _as_int(target.get("message_id"))
    if channel_id is None or message_id is None:
        return "未指定"

    matches = []
    for records in _load_keyword_map().values():
        for record in records or []:
            if not isinstance(record, dict):
                continue
            if (
                _as_int(record.get("channel_id")) == channel_id
                and _as_int(record.get("channel_message_id")) == message_id
            ):
                raw = str(record.get("raw") or "").lstrip("#").strip()
                if raw:
                    matches.append((str(record.get("label") or "关键词").strip(), raw))

    # A post can be found via contact details, location, or tags. Include both
    # its stage name and contact details so reviewers can identify the recipient
    # immediately, regardless of which keyword the user searched for.
    artist_names = []
    contacts = []
    for label, raw in matches:
        if label == "艺名" and raw not in artist_names:
            artist_names.append(raw)
        elif label in {"联系", "联系方式"} and raw not in contacts:
            contacts.append(raw)

    details = []
    if artist_names:
        details.append(f"艺名：{'、'.join(artist_names)}")
    if contacts:
        details.append(f"联系方式：{'、'.join(contacts)}")
    if details:
        return "；".join(details)
    if matches:
        label, raw = matches[0]
        return f"{label}：{raw}"
    return f"对应帖子（频道 {channel_id} / 消息 {message_id}）"


def _submission_recipient_text(submission: dict) -> str:
    """Describe where/who a submission is intended for in review notices."""
    saved_recipient = str(submission.get("recipient") or "").strip()
    target = _comment_target_from_submission(submission)
    if target:
        # Re-resolve existing queue entries as well, so older pending records
        # gain the contact details added to the review notice format.
        recipient = _comment_target_recipient_text(target)
        if not recipient.startswith("对应帖子（"):
            return recipient
    if saved_recipient:
        return saved_recipient

    if submission.get("submission_kind") == "forward":
        return "转发频道"
    return "主频道"


def _keyword_labels(config: dict) -> list[str]:
    labels = config.get("keyword_extract_labels", [])
    if not isinstance(labels, list):
        return []
    result = []
    for label in labels:
        # Accept common separator input such as “标签、艺名” or “标签.艺名”
        # in addition to commas/newlines, so every field is indexed separately.
        for value in re.split(r"[,，、\n.。]+", str(label or "")):
            value = value.strip()
            if value and value not in result:
                result.append(value[:30])
    return result


def _normalize_routing_keyword(value: str) -> str:
    value = str(value or "").strip()
    # Tags are commonly used for stage names, but searches should use the name.
    if value.startswith("#"):
        value = value[1:].strip()
    return value.lower()


def _extract_routing_keywords(msg, config: dict) -> list[dict]:
    text = str(
        getattr(msg, "text", None)
        or getattr(msg, "caption", None)
        or ""
    )

    if not text:
        return []

    result = []

    for label in _keyword_labels(config):
        # ``#`` is a special extraction rule rather than a literal field
        # label: every #keyword is indexed, ending at whitespace. This lets a
        # single post collect multiple values such as ``#成都 #高新区``.
        if label == "#":
            for raw in re.findall(r"#[^\s#]+", text):
                key = _normalize_routing_keyword(raw)
                if key and not any(
                    item["key"] == key and item["label"] == label
                    for item in result
                ):
                    result.append({
                        "label": label,
                        "key": key,
                        "raw": raw,
                    })
            continue

        # Support both “标签：#示例” and “【标签】：#示例” field styles.
        field_prefix = (
            rf"(?:[【\[（(]\s*)?{re.escape(label)}\s*(?:[】\]）)])?\s*[：:]?"
        )
        if label == "标签":
            # 找到“标签”字段
            pattern = re.compile(
                rf"{field_prefix}(.*)",
                re.IGNORECASE | re.DOTALL,
            )

            match = pattern.search(text)
            if not match:
                continue

            # Keep multiline tag blocks. Existing templates often place the
            # first tag line after “标签：” and continue the remaining #tags
            # on following lines. Stop before the next configured field so
            # values like “区域：#浦东区” are not mistaken for tags.
            content = match.group(1)
            following_labels = [
                item for item in _keyword_labels(config)
                if item and item != "标签"
            ]
            if following_labels:
                next_field_pattern = "|".join(
                    re.escape(item) for item in following_labels
                )
                next_field = re.search(
                    rf"\n\s*(?:[【\[（(]\s*)?(?:{next_field_pattern})"
                    rf"\s*(?:[】\]）)])?\s*[：:]",
                    content,
                    re.IGNORECASE,
                )
                if next_field:
                    content = content[:next_field.start()]

            # 标签字段仅收录 #xxx 格式的标签，保持原有规则。
            for raw in re.findall(r"#[^\s#]+", content):
                key = _normalize_routing_keyword(raw)

                if key and not any(
                    item["key"] == key and item["label"] == label
                    for item in result
                ):
                    result.append({
                        "label": label,
                        "key": key,
                        "raw": raw,
                    })

        else:
            # 普通字段：取 label 后第一个非空白内容
            pattern = re.compile(
                rf"{field_prefix}\s*([^\s]+)",
                re.IGNORECASE,
            )

            for match in pattern.finditer(text):
                raw = match.group(1).strip()
                key = _normalize_routing_keyword(raw)

                if key and not any(
                    item["key"] == key and item["label"] == label
                    for item in result
                ):
                    result.append({
                        "label": label,
                        "key": key,
                        "raw": raw,
                    })

    return result


def _load_keyword_map() -> dict:
    data = load_json(KEYWORD_MAP_FILE)
    return data if isinstance(data, dict) else {}


def _save_keyword_map(data: dict) -> None:
    """Save the complete keyword index without silently dropping posts.

    Search pagination can only display records that still exist in the index.
    The former per-key ``[-30:]`` retention caused a popular keyword to appear
    to have exactly 30 results even after pagination was added.  Keep all valid
    records; only malformed non-list entries are discarded.
    """
    for key, records in list(data.items()):
        if not isinstance(records, list):
            data.pop(key, None)
    save_json(KEYWORD_MAP_FILE, data)


def _remove_post_collection(channel_id, message_id) -> dict:
    """Remove every locally stored collection record for one primary channel post.

    Keyword lookup and group keyword replies both read ``publish_keyword_map``;
    removing all of this post's records therefore also prevents future keyword
    replies for the post.  The channel message itself and any existing discussion
    comments are deliberately left untouched.
    """
    channel_id = _as_int(channel_id)
    message_id = _as_int(message_id)
    result = {
        "keyword_records": 0,
        "checkin_post": False,
        "comment_mapping": False,
        "backup_mapping": False,
        "report_subjects": 0,
    }
    if channel_id is None or message_id is None or message_id <= 0:
        return result

    # Remove every extracted keyword field for the post, including records under
    # keys other than the one used for the current search.
    keyword_data = _load_keyword_map()
    keyword_changed = False
    for key, records in list(keyword_data.items()):
        if not isinstance(records, list):
            continue
        kept = []
        for record in records:
            is_target = (
                isinstance(record, dict)
                and _as_int(record.get("channel_id")) == channel_id
                and _as_int(record.get("channel_message_id")) == message_id
            )
            if is_target:
                result["keyword_records"] += 1
                keyword_changed = True
            else:
                kept.append(record)
        if kept:
            keyword_data[key] = kept
        elif records:
            keyword_data.pop(key, None)
    if keyword_changed:
        _save_keyword_map(keyword_data)

    # A check-in record can include active check-ins, so remove the whole post
    # record rather than merely clearing its eligible usernames.
    checkin_data = _load_checkin_posts()
    checkin_key = _checkin_post_key(channel_id, message_id)
    if checkin_data.get("posts", {}).pop(checkin_key, None) is not None:
        result["checkin_post"] = True
        _save_checkin_posts(checkin_data)

    # Stop old keyword/comment flows from continuing to target this uncollected
    # post. Also clear the matching backup discussion mapping, when one exists.
    post_key = _comment_map_key(channel_id, message_id)
    backup_data = _load_backup_post_map()
    backup_mapping = backup_data.get("mappings", {}).pop(post_key, None)
    if backup_mapping is not None:
        result["backup_mapping"] = True
        _save_backup_post_map(backup_data)

    comment_data = _load_comment_map()
    comment_changed = comment_data.pop(post_key, None) is not None
    if isinstance(backup_mapping, dict):
        backup_channel_id = _as_int(backup_mapping.get("backup_channel_id"))
        backup_message_id = _as_int(backup_mapping.get("backup_message_id"))
        if backup_channel_id is not None and backup_message_id is not None:
            backup_key = _comment_map_key(backup_channel_id, backup_message_id)
            comment_changed = comment_data.pop(backup_key, None) is not None or comment_changed
    if comment_changed:
        result["comment_mapping"] = True
        _save_comment_map(comment_data)

    # Keep any historical comment report, but remove the collection fields shown
    # on it so it cannot continue exposing deleted keyword information.
    result["report_subjects"] = _update_comment_report_subjects(
        channel_id,
        message_id,
        [],
    )
    return result


def _keyword_post_delete_callback_data(route: dict) -> Optional[str]:
    """Return a compact callback that always targets the primary indexed post."""
    channel_id = _as_int(route.get("source_channel_id"))
    message_id = _as_int(route.get("source_message_id"))
    if channel_id is None:
        channel_id = _as_int(route.get("channel_id"))
    if message_id is None:
        message_id = _as_int(route.get("channel_message_id"))
    if channel_id is None or message_id is None or message_id <= 0:
        return None
    callback_data = f"publish:keyword_post_delete:{channel_id}:{message_id}"
    # Telegram callback_data is limited to 64 bytes. These numeric IDs normally
    # fit comfortably, but do not render an unusable button for malformed data.
    return callback_data if len(callback_data.encode("utf-8")) <= 64 else None


def _register_post_keywords(entries: list[dict], channel_id, message_id) -> None:
    message_id = _as_int(message_id)
    # Telegram message IDs are strictly positive. Do not index malformed
    # callback/update data, otherwise it becomes an unreachable :0 record.
    if message_id is None or message_id <= 0:
        return

    if not entries:
        _update_comment_report_subjects(channel_id, message_id, [])
        return
    data = _load_keyword_map()
    now = int(time.time())
    for entry in entries:
        key = entry.get("key")
        if not key:
            continue
        records = data.setdefault(key, [])
        records[:] = [
            item for item in records
            if not (
                str(item.get("channel_id")) == str(channel_id)
                and int(item.get("channel_message_id", 0) or 0) == int(message_id)
                and item.get("label") == entry.get("label")
            )
        ]
        records.append({
            "label": entry.get("label", ""),
            "raw": entry.get("raw", key),
            "channel_id": channel_id,
            "channel_message_id": message_id,
            "created_at": now,
        })
    _save_keyword_map(data)
    _update_comment_report_subjects(channel_id, message_id, entries)


def _replace_post_keywords_from_channel_edit(
    entries: list[dict], channel_id, message_id
) -> int:
    """Replace all keyword records for one edited main-channel post.

    Unlike normal publication, an edit can remove or rename an existing keyword,
    so stale entries for the same post must be removed across every keyword key.
    Existing discussion mapping is retained for the replacement records.
    """
    data = _load_keyword_map()
    retained_mapping = {}
    for key, records in list(data.items()):
        if not isinstance(records, list):
            continue
        kept = []
        for record in records:
            is_same_post = (
                isinstance(record, dict)
                and str(record.get("channel_id")) == str(channel_id)
                and int(record.get("channel_message_id", 0) or 0) == int(message_id)
            )
            if is_same_post:
                for field in ("discussion_chat_id", "discussion_message_id"):
                    if record.get(field) is not None:
                        retained_mapping[field] = record[field]
            else:
                kept.append(record)
        if kept:
            data[key] = kept
        else:
            data.pop(key, None)

    # The discussion map is the source of truth if the old keyword records did
    # not include it (for example, when an earlier edit occurred before mapping).
    mapping = _load_comment_map().get(_comment_map_key(channel_id, message_id), {})
    if isinstance(mapping, dict):
        retained_mapping.setdefault("discussion_chat_id", mapping.get("discussion_chat_id"))
        retained_mapping.setdefault("discussion_message_id", mapping.get("discussion_message_id"))

    now = int(time.time())
    for entry in entries:
        key = entry.get("key")
        if not key:
            continue
        record = {
            "label": entry.get("label", ""),
            "raw": entry.get("raw", key),
            "channel_id": channel_id,
            "channel_message_id": message_id,
            "created_at": now,
        }
        if retained_mapping.get("discussion_chat_id") is not None:
            record["discussion_chat_id"] = retained_mapping["discussion_chat_id"]
        if retained_mapping.get("discussion_message_id") is not None:
            record["discussion_message_id"] = retained_mapping["discussion_message_id"]
        data.setdefault(key, []).append(record)

    _save_keyword_map(data)
    _update_comment_report_subjects(channel_id, message_id, entries)
    return len(entries)


def _update_keyword_comment_mapping(channel_id, message_id, discussion_chat_id, discussion_message_id) -> None:
    data = _load_keyword_map()
    changed = False
    for records in data.values():
        if not isinstance(records, list):
            continue
        for record in records:
            if (
                str(record.get("channel_id")) == str(channel_id)
                and int(record.get("channel_message_id", 0) or 0) == int(message_id)
            ):
                record["discussion_chat_id"] = discussion_chat_id
                record["discussion_message_id"] = discussion_message_id
                changed = True
    if changed:
        _save_keyword_map(data)


def _find_keyword_routes(
    query: str,
    *,
    require_discussion: bool = True,
    keyword_data: Optional[dict] = None,
    limit: Optional[int] = None,
) -> list[dict]:
    """Find indexed channel posts for a keyword.

    Results are deduplicated by source post, so a post containing the same
    matching value in multiple indexed fields is presented once.  ``limit`` is
    intentionally opt-in: user-facing searches retain every matched post and
    let the keyboard paginator decide what to render.
    """
    key = _normalize_routing_keyword(query)
    if not key:
        return []
    data = keyword_data if isinstance(keyword_data, dict) else _load_keyword_map()
    # Searches are scoped to the configured search source. It defaults to the
    # main channel, but a continuously mirrored backup may be selected when
    # public searches must open the backup's posts instead.
    search_config = load_default_publish_profile()
    search_channel_id = _keyword_search_channel_id(search_config)
    matches = []
    for stored_key, records in data.items():
        if key not in stored_key:
            continue
        for record in records or []:
            if not isinstance(record, dict):
                continue
            channel_id = _as_int(record.get("channel_id"))
            message_id = _as_int(record.get("channel_message_id"))
            if search_channel_id is not None and channel_id != search_channel_id:
                continue
            if require_discussion and not record.get("discussion_message_id"):
                continue
            if channel_id is not None and message_id is not None:
                matches.append({**record, "key": stored_key})

    matches.sort(key=lambda item: int(item.get("created_at", 0) or 0), reverse=True)
    deduped = []
    seen_posts = set()
    for route in matches:
        post_key = (
            _as_int(route.get("channel_id")),
            _as_int(route.get("channel_message_id")),
        )
        if post_key in seen_posts:
            continue
        seen_posts.add(post_key)
        deduped.append(route)
        if limit is not None and len(deduped) >= max(0, limit):
            break
    return deduped

async def _restore_missing_discussion_mappings_for_keyword(
    context: ContextTypes.DEFAULT_TYPE,
    query: str,
) -> tuple[int, int]:
    """Best-effort recovery of native discussion parents for matched posts.

    A channel post can be indexed before its automatic forward reaches the
    linked discussion group, or that update can be missed during a restart.
    A recovered parent lets the submission appear as a native comment.  Its
    absence must not block a submission, though: approval will skip the native
    comment and still publish the copy to the forwarding channel.
    """
    candidates = _find_keyword_routes(
        query,
        require_discussion=False,
        limit=KEYWORD_DISCUSSION_MAPPING_RECOVERY_LIMIT,
    )
    missing_by_channel: dict[int, list[int]] = {}
    for route in candidates:
        if _as_int(route.get("discussion_message_id")) is not None:
            continue
        channel_id = _as_int(route.get("channel_id"))
        message_id = _as_int(route.get("channel_message_id"))
        if channel_id is None or message_id is None:
            continue
        message_ids = missing_by_channel.setdefault(channel_id, [])
        if message_id not in message_ids:
            message_ids.append(message_id)

    if not missing_by_channel:
        return 0, 0

    config = load_default_publish_profile()
    comment_map = _load_comment_map()
    keyword_data = _load_keyword_map()
    resolved_total = 0
    failed_total = 0
    changed = False
    for channel_id, message_ids in missing_by_channel.items():
        resolved, failed, mapping_changed = await _restore_cloned_discussion_mappings(
            context,
            config=config,
            target_channel_id=channel_id,
            target_message_ids=message_ids,
            comment_map=comment_map,
            keyword_data=keyword_data,
        )
        resolved_total += resolved
        failed_total += failed
        changed = changed or mapping_changed

    if changed:
        _save_comment_map(comment_map)
        _save_keyword_map(keyword_data)
    return resolved_total, failed_total


def _find_keyword_routes_with_artist(
    query: str,
    *,
    require_discussion: bool = True,
) -> list[dict]:
    """Find keyword routes and attach the artist name of the same post."""
    data = _load_keyword_map()
    routes = _find_keyword_routes(
        query,
        require_discussion=require_discussion,
        keyword_data=data,
    )

    if not routes:
        return []

    # Only build artist labels for posts actually present in this result set.
    # The previous implementation traversed the complete keyword index twice
    # for every lookup.
    result_post_keys = {
        (_as_int(route.get("channel_id")), _as_int(route.get("channel_message_id")))
        for route in routes
    }
    artist_map = {}
    for records in data.values():
        for record in records or []:
            if not isinstance(record, dict) or record.get("label") != "艺名":
                continue
            post_key = (
                _as_int(record.get("channel_id")),
                _as_int(record.get("channel_message_id")),
            )
            if post_key not in result_post_keys:
                continue
            artist_name = str(record.get("raw", "")).lstrip("#").strip()
            if artist_name:
                artist_map[post_key] = artist_name

    result = []

    for route in routes:
        route = dict(route)

        if route.get("label") == "标签":
            channel_id = route.get("channel_id")
            message_id = route.get("channel_message_id")

            if channel_id and message_id:
                artist_name = artist_map.get(
                    (int(channel_id), int(message_id))
                )
                if artist_name:
                    route["艺名"] = artist_name

        result.append(route)

    return result

KEYWORD_SEARCH_CHANNEL_OPTIONS = {
    "main": "主频道",
    "backup": "备用频道",
}


def _keyword_search_channel_mode(config: dict) -> str:
    mode = str((config or {}).get("keyword_search_channel") or "main").lower()
    return mode if mode in KEYWORD_SEARCH_CHANNEL_OPTIONS else "main"


def _keyword_search_channel_id(config: dict) -> Optional[int]:
    main_channel_id = _as_int((config or {}).get("channel_id"))
    if _keyword_search_channel_mode(config) == "backup":
        return _backup_channel_id(config or {}, main_channel_id) or main_channel_id
    return main_channel_id


def _keyword_search_channel_label(config: dict) -> str:
    mode = _keyword_search_channel_mode(config)
    channel_id = _keyword_search_channel_id(config)
    label = KEYWORD_SEARCH_CHANNEL_OPTIONS[mode]
    if mode == "backup" and channel_id == _as_int((config or {}).get("channel_id")):
        return f"{label}（未设置，已回退主频道）"
    return f"{label}：{channel_id if channel_id is not None else '未设置'}"


KEYWORD_SEARCH_DISPLAY_OPTIONS = {
    "main": "主频道帖子",
    "backup": "备用频道帖子",
    "all": "主频道 + 备用频道",
}


def _keyword_post_search_display_mode(config: dict) -> str:
    mode = str((config or {}).get("keyword_post_search_display_mode") or "main").lower()
    return mode if mode in KEYWORD_SEARCH_DISPLAY_OPTIONS else "main"


def _keyword_post_search_display_keyboard(config: dict) -> InlineKeyboardMarkup:
    current = _keyword_post_search_display_mode(config)
    rows = [[InlineKeyboardButton(
        f"🔎 搜索频道：{_keyword_search_channel_label(config)}",
        callback_data="publish:keyword_search_channel_toggle",
    )]]
    for mode, label in KEYWORD_SEARCH_DISPLAY_OPTIONS.items():
        rows.append([InlineKeyboardButton(
            f"{'✅' if mode == current else '⚪'} {label}",
            callback_data=f"publish:keyword_search_display_set:{mode}",
        )])
    rows.append([InlineKeyboardButton("⬅️ 返回", callback_data="publish:back")])
    return InlineKeyboardMarkup(rows)


def _backup_keyword_route(
    route: dict,
    config: dict,
    *,
    backup_mappings: Optional[dict] = None,
    historic_mappings: Optional[dict] = None,
):
    source_channel_id = _as_int(route.get("channel_id"))
    source_message_id = _as_int(route.get("channel_message_id"))
    backup_channel_id = _backup_channel_id(config, source_channel_id)
    if source_channel_id is None or source_message_id is None or backup_channel_id is None:
        return None

    if backup_mappings is None:
        backup_mappings = _load_backup_post_map().get("mappings", {})
    mapping = (backup_mappings or {}).get(
        _comment_map_key(source_channel_id, source_message_id),
        {},
    )
    mapping = mapping if isinstance(mapping, dict) else {}
    backup_message_id = _as_int(mapping.get("backup_message_id"))
    if _as_int(mapping.get("backup_channel_id")) != backup_channel_id or backup_message_id is None:
        if historic_mappings is None:
            historic_mappings = _collect_cloned_history_mappings(
                backup_channel_id,
                source_channel_id,
            )
        historic_item = (historic_mappings or {}).get((source_channel_id, source_message_id), {})
        backup_message_id = _as_int(historic_item.get("target_message_id"))
    if backup_message_id is None:
        return None
    return {
        **route,
        "channel_id": backup_channel_id,
        "channel_message_id": backup_message_id,
        "display_channel": "备用频道",
        "source_channel_id": source_channel_id,
        "source_message_id": source_message_id,
    }


def _keyword_post_display_routes(routes: list[dict], config: dict) -> list[dict]:
    """Turn primary keyword index records into main/backup/all view routes."""
    mode = _keyword_post_search_display_mode(config)
    main_channel_id = _as_int(config.get("channel_id"))
    search_channel_id = _keyword_search_channel_id(config)
    search_channel_mode = _keyword_search_channel_mode(config)
    primary = [
        {
            **route,
            "display_channel": KEYWORD_SEARCH_CHANNEL_OPTIONS[search_channel_mode],
        }
        for route in routes
        if search_channel_id is None or _as_int(route.get("channel_id")) == search_channel_id
    ]
    # A backup source is already the destination users asked to search. Do not
    # attempt to map it through the primary channel's mirror table again.
    if search_channel_mode == "backup" or mode == "main":
        return primary

    # The backup-map and history-forward files are shared by all rows in this
    # one search.  Load each once instead of scanning them for every result.
    backup_channel_id = _backup_channel_id(config, main_channel_id)
    backup_mappings = _load_backup_post_map().get("mappings", {})
    historic_mappings = (
        _collect_cloned_history_mappings(backup_channel_id, main_channel_id)
        if backup_channel_id is not None and main_channel_id is not None
        else {}
    )
    result = []
    for route in primary:
        backup_route = _backup_keyword_route(
            route,
            config,
            backup_mappings=backup_mappings,
            historic_mappings=historic_mappings,
        )
        if mode == "backup":
            if backup_route:
                result.append(backup_route)
        else:
            result.append(route)
            if backup_route:
                result.append(backup_route)
    deduped = []
    seen = set()
    for route in result:
        key = (_as_int(route.get("channel_id")), _as_int(route.get("channel_message_id")))
        if key in seen:
            continue
        seen.add(key)
        deduped.append(route)
    return deduped


def _fallback_channel_message_link(channel_id, message_id):
    channel = str(channel_id or "")
    if channel.startswith("-100") and str(message_id).isdigit():
        return f"https://t.me/c/{channel[4:]}/{message_id}"
    return None


async def _route_message_link(context: ContextTypes.DEFAULT_TYPE, route: dict):
    """Build a channel post link without repeatedly querying the same chat.

    Group keyword replies can match many message IDs in one channel. The
    previous implementation called ``get_chat`` for every message ID, making
    a query such as a popular tag wait for hundreds of serial Bot API calls.
    The channel link prefix is stable enough for a short in-memory cache; the
    message ID is appended for each individual result.
    """
    channel_id = route.get("channel_id")
    # Keyword routes use channel_message_id; check-in records use message_id.
    message_id = route.get("channel_message_id") or route.get("message_id")
    message_id_text = str(message_id or "").strip()
    if not channel_id or not message_id_text:
        return _fallback_channel_message_link(channel_id, message_id)

    cache = context.application.bot_data.setdefault(CHANNEL_LINK_CACHE_KEY, {})
    if not isinstance(cache, dict):
        cache = {}
        context.application.bot_data[CHANNEL_LINK_CACHE_KEY] = cache
    cache_key = str(channel_id)
    now = time.monotonic()
    cached = cache.get(cache_key)
    if isinstance(cached, dict) and float(cached.get("expires_at", 0) or 0) > now:
        prefix = str(cached.get("prefix") or "").rstrip("/")
        return f"{prefix}/{message_id_text}" if prefix else None

    prefix = ""
    try:
        chat = await context.bot.get_chat(channel_id)
        username = str(getattr(chat, "username", "") or "").strip().lstrip("@")
        if username:
            prefix = f"https://t.me/{username}"
    except Exception:
        pass

    if not prefix:
        fallback_link = _fallback_channel_message_link(channel_id, message_id)
        if fallback_link:
            prefix = fallback_link.rsplit("/", 1)[0]

    cache[cache_key] = {
        "prefix": prefix,
        "expires_at": now + CHANNEL_LINK_CACHE_TTL_SEC,
    }
    return f"{prefix}/{message_id_text}" if prefix else None


def _keyword_result_page(routes: list[dict], page: int) -> tuple[list[dict], int, int, int]:
    """Return one safe Telegram-keyboard page of keyword search routes."""
    total = len(routes) if isinstance(routes, list) else 0
    pages = max(1, (total + KEYWORD_SEARCH_PAGE_SIZE - 1) // KEYWORD_SEARCH_PAGE_SIZE)
    try:
        page = int(page or 1)
    except (TypeError, ValueError):
        page = 1
    page = max(1, min(page, pages))
    start = (page - 1) * KEYWORD_SEARCH_PAGE_SIZE
    return routes[start : start + KEYWORD_SEARCH_PAGE_SIZE], page, pages, start


def _keyword_route_button_label(route: dict, *, include_channel: bool = False) -> str:
    label = str(route.get("label", "关键词"))[:12]
    value = str(route.get("raw", route.get("key", "")))[:30]
    artist_name = str(route.get("艺名", "")).strip()
    artist_suffix = (
        f" · 艺名：{artist_name[:20]}"
        if label == "标签" and artist_name
        else ""
    )
    channel_prefix = f"{str(route.get('display_channel') or '主频道')} · " if include_channel else ""
    return f"{channel_prefix}{label}：{value}{artist_suffix}"


def _keyword_page_navigation(action: str, page: int, pages: int) -> list[InlineKeyboardButton]:
    rows = []
    if page > 1:
        rows.append(InlineKeyboardButton("⬅️ 上一页", callback_data=f"publish:{action}:{page - 1}"))
    if page < pages:
        rows.append(InlineKeyboardButton("➡️ 下一页", callback_data=f"publish:{action}:{page + 1}"))
    return rows


def _keyword_submission_results_keyboard(
    routes: list[dict],
    page: int = 1,
) -> InlineKeyboardMarkup:
    """Build paginated target choices for the 投稿 keyword flow.

    Do not resolve a Telegram URL for every result here.  A broad search used
    to call ``get_chat`` once per row before rendering, which made large result
    sets feel slow.  The chosen target's link is resolved only after selection.
    """
    visible_routes, page, pages, start = _keyword_result_page(routes, page)
    rows = []
    for offset, route in enumerate(visible_routes):
        index = start + offset
        rows.append([InlineKeyboardButton(
            f"选择 {_keyword_route_button_label(route)}",
            callback_data=f"publish:keyword_pick:{index}",
        )])
    navigation = _keyword_page_navigation("keyword_page", page, pages)
    if navigation:
        rows.append(navigation)
    return InlineKeyboardMarkup(rows)


def _keyword_post_results_keyboard(
    routes: list[dict],
    page: int = 1,
) -> InlineKeyboardMarkup:
    """Build a paginated selectable list for collected-post search results."""
    visible_routes, page, pages, start = _keyword_result_page(routes, page)
    rows = []
    for offset, route in enumerate(visible_routes):
        index = start + offset
        rows.append([InlineKeyboardButton(
            f"查看 {_keyword_route_button_label(route, include_channel=True)}",
            callback_data=f"publish:keyword_post_pick:{index}",
        )])
    navigation = _keyword_page_navigation("keyword_post_page", page, pages)
    if navigation:
        rows.append(navigation)
    rows.append([InlineKeyboardButton("❌ 取消查询", callback_data="publish:keyword_post_search_cancel")])
    return InlineKeyboardMarkup(rows)


def _keyword_post_result_keyboard(
    route: dict,
    link: Optional[str],
    *,
    show_delete_button: bool = False,
) -> InlineKeyboardMarkup:
    """Controls shown beneath a viewed collection post."""
    first_row = []
    if link:
        first_row.append(InlineKeyboardButton("🔗 查看对应帖子", url=link))
    if show_delete_button:
        callback_data = _keyword_post_delete_callback_data(route)
        if callback_data:
            first_row.append(InlineKeyboardButton("🗑 删除收录", callback_data=callback_data))
    rows = [first_row] if first_row else []
    rows.append([InlineKeyboardButton("⬅️ 返回", callback_data="publish:keyword_post_return")])
    return InlineKeyboardMarkup(rows)


async def _send_keyword_post_result(
    message,
    context: ContextTypes.DEFAULT_TYPE,
    route: dict,
    *,
    show_delete_button: bool = False,
) -> None:
    """Send the indexed channel post to a private lookup requester.

    Copying shows the full original post inside the bot chat. If Telegram does
    not allow copying (for example, protected content), a channel link is used
    as the fallback. Administrators also receive a control to remove this
    message ID's local collection records.
    """
    label = str(route.get("label", "关键词"))
    value = str(route.get("raw", route.get("key", "")))
    link = await _route_message_link(context, route)
    copied = False
    try:
        await context.bot.copy_message(
            chat_id=message.chat_id,
            from_chat_id=route["channel_id"],
            message_id=route["channel_message_id"],
        )
        copied = True
    except Exception as exc:
        print(f"关键词帖子复制失败: {exc}")

    if copied or link or show_delete_button:
        await message.reply_text(
            f"🔎 已找到 {label}：{value}",
            reply_markup=_keyword_post_result_keyboard(
                route,
                link,
                show_delete_button=show_delete_button,
            ),
            disable_web_page_preview=True,
        )
    else:
        await message.reply_text("❗ 已找到对应帖子，但暂时无法打开或复制该消息。")


def _has_active_publish_text_input_state(user_data: dict) -> bool:
    """Whether this module's group=10 input handler owns the next text.

    This is separate from the broader non-search guard because these states
    must be processed *before* bot.py's private-forward handler as well.
    """
    if not isinstance(user_data, dict):
        return False
    return any(
        bool(user_data.get(key))
        for key in (
            # Prompts handled later in _handle_text_input(). Keep this list
            # explicit so a waiting state owned by another module is not
            # accidentally consumed here.
            "waiting_post",
            "waiting_submission_reward_group_id",
            "waiting_forward_channel_id",
            "waiting_backup_channel_id",
            "waiting_channel_id",
            SUBMISSION_TARGET_INPUT_KEY,
            "waiting_limit",
            "waiting_add_ad",
            "waiting_edit_ad",
            REJECT_REASON_KEY,
            KEYWORD_LABEL_INPUT_KEY,
            PENDING_PROOF_KEY,
            "submission_reward_points_field",
            "publish_button_input",
            "edit_ad_id",
        )
    )


def _has_active_non_search_input_state(user_data: dict) -> bool:
    """Whether private text currently belongs to a settings/management flow.

    ``input_search_enabled`` is intentionally global only while the user is
    idle.  Settings callbacks set a short-lived state in ``user_data`` (for
    example ``waiting_channel_id``); allowing the global search to consume that
    value first prevents the later settings handler from ever seeing it.
    """
    if not isinstance(user_data, dict):
        return False

    # All current ``waiting_*`` flags represent a prompt for the next private
    # message.  ``waiting_post`` is included here too; a false value is harmless.
    if any(
        bool(value)
        for key, value in user_data.items()
        if isinstance(key, str) and key.startswith("waiting_")
    ):
        return True

    input_state_keys = (
        REJECT_REASON_KEY,
        TEMPLATE_DRAFT_KEY,
        TEMPLATE_FLOW_KEY,
        KEYWORD_LABEL_INPUT_KEY,
        PENDING_PROOF_KEY,
        REPORT_COMMENT_EDIT_KEY,
        REPORT_USERNAME_MIGRATION_KEY,
        GROUP_KEYWORD_REPLY_STAGE_KEY,
        COLLECTION_DISPLAY_SETTING_KEY,
        USER_MARK_SETTING_KEY,
        "publish_checkin_setting_field",
        "submission_reward_points_field",
        "publish_button_input",
        "edit_ad_id",
        "start_welcome_edit",
        "private_forward_self_service_stage",
        "multi_bot_stage",
        # State keys owned by adjacent private-message configuration modules.
        "channel_config",
        "channel_config_default_session",
        "channel_config_file",
        "channel_config_panel",
        "channel_config_session_select",
        "format_output_waiting_for_forward",
        "rank_admin_draft",
        # Group-setting prompts are handled by their own private-message
        # handler and must not be interpreted as collected-post keywords.
        "group_setting_stage",
    )
    return any(bool(user_data.get(key)) for key in input_state_keys)


async def _handle_keyword_post_search_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """Handle explicit or always-on private collected-post lookup."""
    config = load_default_publish_profile()
    always_on = bool(config.get("input_search_enabled", False))
    user_data = context.user_data or {}
    if not always_on and not user_data.get(KEYWORD_POST_SEARCH_INPUT_KEY):
        return False

    # Global input search is active only while no other flow owns the next
    # private message.  This must run before the group=10 settings handler,
    # so it explicitly yields to every settings/management input state.
    if _has_active_non_search_input_state(user_data):
        return False

    msg = update.message
    if not msg or not msg.text or not update.effective_chat:
        return True
    if update.effective_chat.type != "private":
        return False

    query = msg.text.strip()
    if query in {"取消", "返回"}:
        context.user_data.pop(KEYWORD_POST_SEARCH_INPUT_KEY, None)
        context.user_data.pop(KEYWORD_POST_RESULTS_KEY, None)
        context.user_data.pop(KEYWORD_POST_RESULTS_PAGE_KEY, None)
        if always_on:
            await msg.reply_text(
                "🔎 输入搜索已开启，请继续输入要查询的收录关键词。"
                "如需退出该模式，请让管理员在“机器人设置”中关闭“输入搜索”。"
            )
        else:
            await msg.reply_text(
                "已取消帖子关键词查询。",
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("⬅️ 返回首页", callback_data="start:back")]
                ]),
            )
        return True
    if not query or len(query) > 64 or "\n" in query or any(char.isspace() for char in query):
        await msg.reply_text("❗ 请发送一个不含空格的关键词，例如：悠悠 或 @youyouabc。")
        return True

    # A new keyword invalidates buttons generated for the previous one.
    context.user_data.pop(KEYWORD_POST_RESULTS_KEY, None)
    context.user_data.pop(KEYWORD_POST_RESULTS_PAGE_KEY, None)
    config = load_default_publish_profile()
    routes = _keyword_post_display_routes(
        _find_keyword_routes_with_artist(query, require_discussion=False),
        config,
    )
    if not routes:
        await msg.reply_text("❗ 未找到对应收录帖子。你可以继续输入其他关键词，或发送“取消”。")
        return True

    if len(routes) == 1:
        context.user_data.pop(KEYWORD_POST_SEARCH_INPUT_KEY, None)
        user = update.effective_user
        show_delete_button = bool(user) and has_admin_permission(
            context,
            user.id,
            "submission_config",
        )
        await _send_keyword_post_result(
            msg,
            context,
            routes[0],
            show_delete_button=show_delete_button,
        )
        return True

    context.user_data[KEYWORD_POST_RESULTS_KEY] = routes
    context.user_data[KEYWORD_POST_RESULTS_PAGE_KEY] = 1
    _visible_routes, page, pages, _start = _keyword_result_page(routes, 1)
    await msg.reply_text(
        f"找到 {len(routes)} 个对应帖子，请选择要查看的帖子（第 {page}/{pages} 页）：",
        reply_markup=_keyword_post_results_keyboard(routes, page),
    )
    return True


def _keyword_route_keyboard(route: dict, link: str, enabled: bool):
    rows = []
    if link:
        rows.append([InlineKeyboardButton("🔗 查看对应消息", url=link)])
    rows.extend(create_post_keyboard(enabled).inline_keyboard)
    return InlineKeyboardMarkup(rows)


def _keyword_group_reply_rules(config: dict) -> list[dict]:
    rules = config.get("keyword_group_reply_rules", []) if isinstance(config, dict) else []
    if not isinstance(rules, list):
        return []
    result = []
    for rule in rules:
        if not isinstance(rule, dict):
            continue
        input_label = str(rule.get("input_label") or "").strip()[:30]
        reply_label = str(rule.get("reply_label") or "").strip()[:30]
        if not input_label:
            continue
        try:
            rule_id = int(rule.get("id", 0) or 0)
        except (TypeError, ValueError):
            rule_id = 0
        if rule_id <= 0:
            continue
        result.append({
            "id": rule_id,
            "input_label": input_label,
            "reply_label": reply_label,
            "display_text": str(
                rule.get("display_text") or (f"{reply_label}：{{value}}" if reply_label else "已找到对应帖子")
            )[:500],
            "default_text": str(rule.get("default_text") or "")[:500],
            "button_text": str(
                rule.get("button_text") or ("联系 {value}" if reply_label else "查看对应帖子")
            )[:64],
            "enabled": bool(rule.get("enabled", True)),
        })
    return result


def _group_keyword_reply_settings_text(config: dict) -> str:
    rules = _keyword_group_reply_rules(config)
    lines = [
        "💬 群关键词回复",
        "",
        f"状态：{'✅ 开启' if config.get('keyword_group_reply_enabled', False) else '🚫 关闭'}",
        f"规则数量：{len(rules)}",
        "",
        "群成员发送艺名等关键词时，机器人会从同一收录帖子中查找对应字段，",
        "也支持直接发送已收录的标签、区域、课费、联系方式等条件，命中后返回对应老师。",
        "没有匹配结果时不会发送关键词回复；多个联系方式会显示多个按钮。",
    ]
    if rules:
        lines.extend(["", "当前规则："])
        for rule in rules:
            default_text = rule.get("default_text") or "未设置"
            lines.append(
                f"#{rule['id']} 输入「{rule['input_label']}」 → "
                f"{'回复「' + rule['reply_label'] + '」' if rule['reply_label'] else '跳转对应帖子'}\n"
                f"默认咨询文字：{default_text[:80]}"
            )
    return "\n".join(lines)


def _group_keyword_reply_settings_keyboard(config: dict) -> InlineKeyboardMarkup:
    enabled = bool(config.get("keyword_group_reply_enabled", False))
    rows = [
        [InlineKeyboardButton(
            f"{'✅' if enabled else '🚫'} 群关键词回复",
            callback_data="publish:toggle_group_keyword_reply",
        )],
        [InlineKeyboardButton("➕ 添加规则", callback_data="publish:group_keyword_reply_add")],
    ]
    for rule in _keyword_group_reply_rules(config):
        rows.append([InlineKeyboardButton(
            f"📝 {rule['input_label']} → {rule['reply_label'] or '查看帖子'}",
            callback_data=f"publish:group_keyword_reply_view:{rule['id']}",
        )])
    rows.append([InlineKeyboardButton("⬅️ 返回", callback_data="publish:back")])
    return InlineKeyboardMarkup(rows)


def _group_keyword_reply_rule_text(rule: dict) -> str:
    return "\n".join([
        "💬 群关键词回复规则",
        f"输入关键词字段：{rule.get('input_label', '')}",
        f"回复关键词字段：{rule.get('reply_label') or '未配置（按钮跳转对应帖子）'}",
        f"显示文案：{rule.get('display_text') or '已找到对应帖子'}",
        f"私聊预填文字：{rule.get('default_text') or '未设置'}",
        f"按钮文案：{rule.get('button_text') or ('联系 {value}' if rule.get('reply_label') else '查看对应帖子')}",
        f"状态：{'✅ 开启' if rule.get('enabled', True) else '🚫 关闭'}",
    ])


def _group_keyword_reply_rule_keyboard(rule: dict) -> InlineKeyboardMarkup:
    rule_id = int(rule["id"])
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("✏️ 输入字段", callback_data=f"publish:group_keyword_reply_field:input_label:{rule_id}"),
            InlineKeyboardButton("✏️ 回复字段", callback_data=f"publish:group_keyword_reply_field:reply_label:{rule_id}"),
        ],
        [
            InlineKeyboardButton("📝 显示文案", callback_data=f"publish:group_keyword_reply_field:display_text:{rule_id}"),
            InlineKeyboardButton("💬 私聊预填", callback_data=f"publish:group_keyword_reply_field:default_text:{rule_id}"),
        ],
        [InlineKeyboardButton("🔘 按钮文案", callback_data=f"publish:group_keyword_reply_field:button_text:{rule_id}")],
        [InlineKeyboardButton(
            f"{'🚫 关闭' if rule.get('enabled', True) else '✅ 开启'} 此规则",
            callback_data=f"publish:group_keyword_reply_toggle:{rule_id}",
        )],
        [InlineKeyboardButton("🗑 删除规则", callback_data=f"publish:group_keyword_reply_delete:{rule_id}")],
        [InlineKeyboardButton("⬅️ 返回规则列表", callback_data="publish:group_keyword_reply")],
    ])


def _find_group_keyword_reply_values(query: str, input_label: str, reply_label: str) -> list[dict]:
    """Find reply-label values from posts matching one configured input label."""
    query_key = _normalize_routing_keyword(query)
    if not query_key:
        return []
    data = _load_keyword_map()
    search_channel_id = _keyword_search_channel_id(load_default_publish_profile())
    source_posts = set()
    for stored_key, records in data.items():
        if query_key != _normalize_routing_keyword(stored_key):
            continue
        for record in records if isinstance(records, list) else []:
            if not isinstance(record, dict):
                continue
            if str(record.get("label") or "").strip() != input_label:
                continue
            channel_id = _as_int(record.get("channel_id"))
            message_id = _as_int(record.get("channel_message_id"))
            if (
                channel_id is not None
                and message_id is not None
                and (search_channel_id is None or channel_id == search_channel_id)
            ):
                source_posts.add((channel_id, message_id))

    if not reply_label:
        return [
            {"value": "", "channel_id": channel_id, "message_id": message_id}
            for channel_id, message_id in sorted(source_posts)
        ]

    values = []
    seen = set()
    for records in data.values():
        for record in records if isinstance(records, list) else []:
            if not isinstance(record, dict):
                continue
            if str(record.get("label") or "").strip() != reply_label:
                continue
            channel_id = _as_int(record.get("channel_id"))
            message_id = _as_int(record.get("channel_message_id"))
            if (channel_id, message_id) not in source_posts:
                continue
            value = str(record.get("raw") or record.get("key") or "").strip()
            if value and value not in seen:
                seen.add(value)
                values.append({
                    "value": value,
                    "channel_id": channel_id,
                    "message_id": message_id,
                })
    return values


def _find_group_keyword_condition_values(query: str, input_label: str) -> list[dict]:
    """Find the primary field for posts matching a non-primary condition.

    For example, with ``艺名`` as the configured input field, a member can
    directly send a stored ``标签``/``区域``/``课费`` value. The response then
    links to the matching post(s) and uses the artist name as its label.
    """
    query_key = _normalize_routing_keyword(query)
    if not query_key:
        return []
    data = _load_keyword_map()
    search_channel_id = _keyword_search_channel_id(load_default_publish_profile())
    matched_posts = set()
    for stored_key, records in data.items():
        if query_key != _normalize_routing_keyword(stored_key):
            continue
        for record in records if isinstance(records, list) else []:
            if not isinstance(record, dict):
                continue
            # The configured input label is handled by the existing direct
            # keyword lookup. This fallback is only for other post conditions.
            if str(record.get("label") or "").strip() == input_label:
                continue
            channel_id = _as_int(record.get("channel_id"))
            message_id = _as_int(record.get("channel_message_id"))
            if (
                channel_id is not None
                and message_id is not None
                and (search_channel_id is None or channel_id == search_channel_id)
            ):
                matched_posts.add((channel_id, message_id))

    if not matched_posts:
        return []

    values = []
    seen = set()
    for records in data.values():
        for record in records if isinstance(records, list) else []:
            if not isinstance(record, dict):
                continue
            if str(record.get("label") or "").strip() != input_label:
                continue
            channel_id = _as_int(record.get("channel_id"))
            message_id = _as_int(record.get("channel_message_id"))
            if (channel_id, message_id) not in matched_posts:
                continue
            value = str(record.get("raw") or record.get("key") or "").lstrip("#").strip()
            if not value:
                continue
            item_key = (value, channel_id, message_id)
            if item_key in seen:
                continue
            seen.add(item_key)
            values.append({
                "value": value,
                "channel_id": channel_id,
                "message_id": message_id,
            })
    return values


def _telegram_contact_buttons(
    value: str,
    button_template: str,
    query: str,
    default_text_template: str,
    all_contacts: list[str],
) -> list[InlineKeyboardButton]:
    """Build Telegram private-chat links, optionally with a prefilled text."""
    usernames = re.findall(r"@([A-Za-z0-9_]{5,32})", str(value or ""))
    if not usernames:
        return []
    buttons = []
    for username in dict.fromkeys(usernames):
        contact = f"@{username}"
        try:
            label = str(button_template or "联系 {value}").format(
                value=contact,
                keyword=query,
            )
        except Exception:
            label = f"联系 {contact}"
        default_text = _render_group_keyword_default_text(
            default_text_template,
            query,
            [contact, *[item for item in all_contacts if item != contact]],
        )
        url = f"https://t.me/{username}"
        if default_text:
            # Telegram opens the username's private chat and pre-fills this
            # message in its composer (the same behavior as t.me/name?text=...).
            url += "?text=" + quote(default_text, safe="")
        buttons.append(InlineKeyboardButton(label[:64] or contact, url=url))
    return buttons


def _render_group_keyword_display_text(rule: dict, query: str, contacts: list[str]) -> str:
    template = str(rule.get("display_text") or "{value}")
    values = "、".join(contacts)
    try:
        return template.format(
            keyword=query,
            value=contacts[0] if contacts else "",
            values=values,
            contacts=values,
            input_label=rule.get("input_label", ""),
            reply_label=rule.get("reply_label", ""),
        )[:500]
    except Exception:
        return template[:500]


def _render_group_keyword_default_text(template: str, query: str, contacts: list[str]) -> str:
    if not template:
        return ""
    try:
        return str(template).format(
            keyword=query,
            value=contacts[0] if contacts else "",
            contacts="、".join(contacts),
        )[:500]
    except Exception:
        return str(template)[:500]


def _purge_group_keyword_reply_cache() -> None:
    now = time.monotonic()
    for token, state in list(_GROUP_KEYWORD_REPLY_CACHE.items()):
        if float(state.get("expires_at", 0) or 0) <= now:
            _GROUP_KEYWORD_REPLY_CACHE.pop(token, None)


def _store_group_keyword_reply_results(query: str, entries: list[dict]) -> str:
    _purge_group_keyword_reply_cache()
    while len(_GROUP_KEYWORD_REPLY_CACHE) >= GROUP_KEYWORD_REPLY_CACHE_MAX_ENTRIES:
        oldest = min(
            _GROUP_KEYWORD_REPLY_CACHE,
            key=lambda key: float(_GROUP_KEYWORD_REPLY_CACHE[key].get("expires_at", 0) or 0),
        )
        _GROUP_KEYWORD_REPLY_CACHE.pop(oldest, None)
    token = uuid.uuid4().hex[:12]
    _GROUP_KEYWORD_REPLY_CACHE[token] = {
        "expires_at": time.monotonic() + GROUP_KEYWORD_REPLY_CACHE_TTL_SEC,
        "query": str(query or "")[:64],
        "entries": entries,
    }
    return token


def _get_group_keyword_reply_results(token: str) -> Optional[dict]:
    _purge_group_keyword_reply_cache()
    state = _GROUP_KEYWORD_REPLY_CACHE.get(str(token or ""))
    return state if isinstance(state, dict) else None


def _group_keyword_reply_payload(token: str, state: dict, page: int) -> tuple[str, InlineKeyboardMarkup]:
    entries = state.get("entries") if isinstance(state.get("entries"), list) else []
    total = len(entries)
    pages = max(1, (total + GROUP_KEYWORD_REPLY_PAGE_SIZE - 1) // GROUP_KEYWORD_REPLY_PAGE_SIZE)
    try:
        page = int(page or 1)
    except (TypeError, ValueError):
        page = 1
    page = max(1, min(page, pages))
    start = (page - 1) * GROUP_KEYWORD_REPLY_PAGE_SIZE
    visible_entries = entries[start : start + GROUP_KEYWORD_REPLY_PAGE_SIZE]

    text = f"🔎 共找到 <b>{total}</b> 条结果 · 当前第 {page}/{pages} 页"
    rows = []
    for entry in visible_entries:
        button_text = str(entry.get("button_text") or "查看对应帖子")[:64]
        url = str(entry.get("url") or "").strip()
        if url:
            rows.append([InlineKeyboardButton(button_text or "查看对应帖子", url=url)])

    navigation = []
    if page > 1:
        navigation.append(InlineKeyboardButton(
            "⬅️ 上一页", callback_data=f"publish:group_keyword_page:{token}:{page - 1}"
        ))
    if page < pages:
        navigation.append(InlineKeyboardButton(
            "➡️ 下一页", callback_data=f"publish:group_keyword_page:{token}:{page + 1}"
        ))
    if navigation:
        rows.append(navigation)
    return text, InlineKeyboardMarkup(rows)


async def _handle_group_keyword_reply(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    msg = update.message
    chat = update.effective_chat
    user = update.effective_user
    if not msg or not chat or chat.type not in {"group", "supergroup"}:
        return False
    if not msg.text or (user and user.is_bot):
        return False

    config = load_default_publish_profile()
    query = msg.text.strip()
    if (
        not query
        or len(query) > 64
        or "\n" in query
        or any(char.isspace() for char in query)
        or query.isdigit()
    ):
        return False
    if not bool(config.get("keyword_group_reply_enabled", False)):
        return False

    entries = []
    seen_entries = set()
    for rule in _keyword_group_reply_rules(config):
        if not rule.get("enabled", True):
            continue
        values = _find_group_keyword_reply_values(
            query,
            rule["input_label"],
            rule["reply_label"],
        )
        matched_by_condition = False
        if not values:
            # A label/region/price can be sent directly. Display the matched
            # teacher's configured primary value and link to its source post.
            values = _find_group_keyword_condition_values(query, rule["input_label"])
            matched_by_condition = bool(values)
        if not values:
            continue

        reply_label = str(rule.get("reply_label") or "").strip()
        contacts = [item["value"] for item in values if item.get("value")]
        for item in values:
            if reply_label and not matched_by_condition:
                buttons = _telegram_contact_buttons(
                    item["value"],
                    rule["button_text"],
                    query,
                    rule.get("default_text", ""),
                    contacts,
                )
                for button in buttons:
                    button_text = str(button.text or "联系")[:64]
                    url = str(button.url or "").strip()
                    key = (button_text, url)
                    if not url or key in seen_entries:
                        continue
                    seen_entries.add(key)
                    entries.append({
                        "summary": _render_group_keyword_display_text(
                            rule, query, [str(item.get("value") or "")]
                        ),
                        "button_text": button_text,
                        "url": url,
                    })
                continue

            link = await _route_message_link(context, {
                "channel_id": item.get("channel_id"),
                "channel_message_id": item.get("message_id"),
            })
            if not link:
                continue
            result_value = str(item.get("value") or "对应帖子")
            try:
                button_text = str(rule.get("button_text") or "查看对应帖子").format(
                    keyword=result_value if matched_by_condition else query,
                    value=result_value,
                )
            except Exception:
                button_text = "查看对应帖子"
            key = (button_text[:64] or "查看对应帖子", link)
            if key in seen_entries:
                continue
            seen_entries.add(key)
            entries.append({
                "summary": (
                    f"老师：{result_value}"
                    if matched_by_condition
                    else _render_group_keyword_display_text(rule, query, [result_value])
                ),
                "button_text": button_text[:64] or "查看对应帖子",
                "url": link,
            })

    if not entries:
        return False
    token = _store_group_keyword_reply_results(query, entries)
    response_text, markup = _group_keyword_reply_payload(
        token, _GROUP_KEYWORD_REPLY_CACHE[token], page=1
    )
    await safe_reply(
        update,
        context,
        response_text,
        html=True,
        reply_markup=markup,
        auto_delete_seconds=0,
        bot_reply=True,
    )
    return True


def _submission_mode_button_text(config: dict, *, anonymous: bool) -> str:
    """Build a submission-mode label and expose its approved-comment reward."""
    emoji = "🙈" if anonymous else "👤"
    mode = "匿名投稿" if anonymous else "实名投稿"
    if not bool((config or {}).get("submission_reward_enabled", False)):
        return f"{emoji} {mode}投稿"

    points_key = (
        "submission_reward_anonymous_points"
        if anonymous
        else "submission_reward_real_points"
    )
    points = _submission_reward_points((config or {}).get(points_key))
    return f"{emoji} {mode}+{points}分" if points > 0 else f"{emoji} {mode}投稿"


def _keyword_submission_mode_keyboard(route: dict, link: str) -> InlineKeyboardMarkup:
    config = load_publish_config()
    rows = []
    if link:
        rows.append([InlineKeyboardButton("🔗 查看对应帖子", url=link)])
    rows.append([
        InlineKeyboardButton(
            _submission_mode_button_text(config, anonymous=True),
            callback_data="publish:keyword_submit_mode:anonymous",
        ),
        InlineKeyboardButton(
            _submission_mode_button_text(config, anonymous=False),
            callback_data="publish:keyword_submit_mode:real",
        ),
    ])
    rows.append([InlineKeyboardButton("⬅️ 返回", callback_data="start:back")])
    return InlineKeyboardMarkup(rows)


def _keyword_settings_text(config: dict) -> str:
    labels = _keyword_labels(config)
    sample = "【艺名】：#丹丹\n【联系方式】：@dandan\n#成都 #高新区"
    return (
        "🔑 评论关键词设置\n\n"
        f"当前提取标签：{'、'.join(labels) if labels else '未设置'}\n\n"
        "管理员发布到主频道时，机器人会从内容中提取这些标签对应的值，"
        "并映射到主频道消息 ID 与讨论组评论 ID。\n\n"
        f"示例：\n{sample}\n"
        "设置“艺名”可提取丹丹；设置“联系方式”可提取 @dandan。\n"
        "设置“#”后，会提取全文所有 # 后的内容，以空格或换行结束；"
        "一条内容可收录多个，例如 #成都 #高新区。"
    )

def _keyword_settings_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("✏️ 设置提取标签", callback_data="publish:keywords_set")],
        [InlineKeyboardButton("🗑 清空标签", callback_data="publish:keywords_clear")],
        [InlineKeyboardButton("⬅️ 返回", callback_data="publish:back")],
    ])


def _load_pending_submissions() -> dict:
    """Load review queue. JSON storage keeps pending reviews after a restart."""
    data = load_json(PENDING_SUBMISSIONS_FILE)
    return data if isinstance(data, dict) else {}


def _save_pending_submissions(data: dict) -> None:
    save_json(PENDING_SUBMISSIONS_FILE, data)


def _owner_id(context: ContextTypes.DEFAULT_TYPE):
    """Read the owner from this app instead of a process-global multi-bot value."""
    try:
        return int(context.application.bot_data.get("owner_id"))
    except (TypeError, ValueError):
        return None


def _review_keyboard(submission_id: str):
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton(
                "✅ 通过并发布",
                callback_data=f"publish:review_approve:{submission_id}",
            ),
            InlineKeyboardButton(
                "❌ 拒绝",
                callback_data=f"publish:review_reject:{submission_id}",
            ),
        ]
    ])


def _submission_author_text(msg) -> str:
    user = getattr(msg, "from_user", None)
    if not user:
        return "未知用户"
    name = " ".join(
        part for part in [getattr(user, "first_name", ""), getattr(user, "last_name", "")]
        if part
    ).strip()
    username = getattr(user, "username", None)
    if username:
        return f"{name or '用户'} (@{username}, ID: {user.id})"
    return f"{name or '用户'} (ID: {user.id})"


def _append_published_submission(
    msg,
    published_message_id: int,
    published_channel_id=None,
) -> None:
    """Store a published submission for the existing random-view feature."""
    published_message_id = _require_published_message_id(
        published_message_id, "记录已发布投稿"
    )
    user = getattr(msg, "from_user", None)
    data = _load_cannel_message()
    data.append({
        "user_id": getattr(user, "id", None),
        "user_chat_id": msg.chat_id,
        "username": getattr(user, "username", None),
        "user_message_id": msg.message_id,
        "channel_message_id": published_message_id,
        "channel_id": published_channel_id,
        "publish_time": int(time.time()),
    })
    save_json(USER_MESSAGE_FILE, data)


def _review_prompt_text(submission: dict) -> str:
    has_proof = (
        submission.get("proof_chat_id") is not None
        and submission.get("proof_message_id") is not None
    )
    proof_status = "已上传" if has_proof else "未要求"
    recipient = _submission_recipient_text(submission)

    return (
        f"📝 收到新的{'匿名' if submission.get('anonymous') else '实名'}投稿，请审核。\n"
        f"投稿人：{submission.get('author', '未知用户')}\n"
        f"投稿对象：{recipient}\n"
        f"审核凭证：{proof_status}\n"
        f"投稿编号：{submission.get('id', '未知')}"
    )


def _reject_reason_cancel_keyboard(submission_id: str):
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton(
                "⬅️ 取消拒绝",
                callback_data=f"publish:review_reject_cancel:{submission_id}",
            )
        ]
    ])


def _submission_message_ids(submission: dict) -> list[int]:
    """Return every source message ID for one submission, in album order."""
    raw_ids = submission.get("source_message_ids")
    if isinstance(raw_ids, (list, tuple)):
        result = []
        for value in raw_ids:
            message_id = _as_int(value)
            if message_id is not None and message_id not in result:
                result.append(message_id)
        if result:
            return result

    message_id = _as_int(submission.get("user_message_id"))
    return [message_id] if message_id is not None else []


async def _forward_submission_messages(
    context: ContextTypes.DEFAULT_TYPE,
    chat_id: int,
    submission: dict,
) -> None:
    """Forward one message or a complete Telegram media album for review."""
    message_ids = _submission_message_ids(submission)
    if not message_ids:
        raise RuntimeError("投稿缺少原始消息 ID")
    if len(message_ids) == 1:
        await _retry_flood_control(
            lambda: context.bot.forward_message(
                chat_id=chat_id,
                from_chat_id=submission["user_chat_id"],
                message_id=message_ids[0],
            ),
            action="转发投稿给审核管理员",
        )
        return
    await _retry_flood_control(
        lambda: context.bot.forward_messages(
            chat_id=chat_id,
            from_chat_id=submission["user_chat_id"],
            message_ids=message_ids,
        ),
        action="转发投稿相册给审核管理员",
    )


async def _send_submission_for_review(
    context: ContextTypes.DEFAULT_TYPE,
    submission_id: str,
    submission: dict,
):
    """Forward the submission and optional proof to owner, then send controls."""
    owner_id = _owner_id(context)
    if owner_id is None:
        raise RuntimeError("未配置机器人所有者")

    # An album must be forwarded as all of its source messages; forwarding only
    # the first item made multi-image 投稿 appear as a single image to reviewers.
    await _forward_submission_messages(context, int(owner_id), submission)
    # Proof is optional.  Normal submissions have no proof_* fields, so do
    # not index them unconditionally (which previously raised KeyError).
    proof_chat_id = submission.get("proof_chat_id")
    proof_message_ids = submission.get("proof_message_ids") or [submission.get("proof_message_id")]
    proof_message_ids = [
        message_id
        for message_id in (_as_int(value) for value in proof_message_ids)
        if message_id is not None
    ]
    if proof_chat_id is not None and proof_message_ids:
        if len(proof_message_ids) == 1:
            await context.bot.forward_message(
                chat_id=owner_id,
                from_chat_id=proof_chat_id,
                message_id=proof_message_ids[0],
            )
        else:
            await context.bot.forward_messages(
                chat_id=owner_id,
                from_chat_id=proof_chat_id,
                message_ids=proof_message_ids,
            )
    elif proof_chat_id is not None or submission.get("proof_message_id") is not None:
        print(
            "审核凭证数据不完整，跳过转发凭证 "
            f"submission={submission_id}"
        )

    # Send review work to the owner and every delegated reviewer. Each recipient
    # gets independent controls; the persisted submission state prevents duplicate publishing.
    reviewer_ids = {int(owner_id), *get_delegated_admin_ids(context, "submission_review")}
    prompt = _review_prompt_text({**submission, "id": submission_id})
    failures = []
    for reviewer_id in reviewer_ids:
        try:
            await _retry_flood_control(
                lambda: context.bot.send_message(
                    chat_id=reviewer_id,
                    text=prompt,
                    reply_markup=_review_keyboard(submission_id),
                ),
                action="发送审核通知",
            )
        except Exception as exc:
            failures.append(str(exc))
    if len(failures) == len(reviewer_ids):
        raise RuntimeError("所有审核管理员均无法接收审核通知，请先让管理员私聊机器人。")


async def _finalize_rejection(
    context: ContextTypes.DEFAULT_TYPE,
    submission_id: str,
    submission: dict,
    reason: str = "",
):
    submission["status"] = "rejected"
    submission["reviewed_at"] = int(time.time())
    if reason:
        submission["reject_reason"] = reason

    pending = _load_pending_submissions()
    pending[submission_id] = submission
    _save_pending_submissions(pending)

    notice = "❌ 很抱歉，您的投稿未通过审核。"
    if reason:
        notice += f"\n\n审核原因：{reason}"
    try:
        await context.bot.send_message(chat_id=submission["user_chat_id"], text=notice)
    except Exception as exc:
        print("投稿拒绝通知失败:", exc)


async def _capture_comment_source_message(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    """Capture discussion forwards and refresh keywords after channel edits."""
    msg = update.effective_message
    if not msg:
        return

    root_config = load_publish_registry()
    message_channel_id = _as_int(getattr(getattr(msg, "chat", None), "id", None))
    config = load_publish_config_for_channel(message_channel_id, root_config)
    main_channel_id = _as_int(config.get("channel_id")) if config else None
    edited_channel_post = getattr(update, "edited_channel_post", None)
    if (
        edited_channel_post is not None
        and main_channel_id is not None
        and int(getattr(getattr(msg, "chat", None), "id", 0) or 0) == main_channel_id
    ):
        entries = _extract_routing_keywords(msg, config)
        post_text = str(getattr(msg, "text", None) or getattr(msg, "caption", None) or "")
        authoritative = await _load_authoritative_main_post_content(
            context, config, main_channel_id, msg.message_id
        )
        if authoritative is not None:
            entries, post_text = authoritative
        count = _replace_post_keywords_from_channel_edit(
            entries, main_channel_id, msg.message_id
        )
        _sync_report_link_aliases_for_post(
            main_channel_id, msg.message_id, post_text
        )
        print(
            "✅ 已更新编辑后频道帖关键词 "
            f"channel={main_channel_id} message={msg.message_id} keywords={count}"
        )

        _update_comment_report_position(
            config,
            main_channel_id,
            msg.message_id,
            entries,
        )
        
        _register_checkin_post(config, main_channel_id, msg.message_id, entries)
        await _sync_main_post_edit_to_backup(context, msg, config)
        return

    channel_post = getattr(update, "channel_post", None)
    if (
        channel_post is not None
        and main_channel_id is not None
        and int(getattr(getattr(msg, "chat", None), "id", 0) or 0) == main_channel_id
    ):
        # New or republished channel posts can bypass the normal owner-publish
        # flow, so rebuild the complete keyword index from their current text.
        entries = _extract_routing_keywords(msg, config)
        _register_post_keywords(entries, main_channel_id, msg.message_id)
        _register_checkin_post(config, main_channel_id, msg.message_id, entries)
        # A large copy may return message_id=0.  The real channel_post update
        # is the authoritative completion signal for its report link/mirror.
        
        _sync_report_link_aliases_for_post(
            main_channel_id,
            msg.message_id,
            str(getattr(msg, "text", None) or getattr(msg, "caption", None) or ""),
        )
        _update_comment_report_position(
            config,
            main_channel_id,
            msg.message_id,
            entries,
        )

        # 投稿-created posts already attach their own write-report action.
        # Remember this one-shot marker before deciding whether this is a direct
        # channel post or a queued 投稿 delivery.
        submission_owns_write_report_link = _consume_submission_write_report_link_marker(
            context, main_channel_id, msg.message_id
        )

        # 判断这条消息是否属于机器人发布队列。
        # 队列中的消息由 _finalize_queued_main_publication 负责备份，
        # 这里不能再次复制，否则会造成备用频道重复。
        queued_id, queued_publication = _match_queued_main_publication(
            msg,
            main_channel_id,
        )

        if queued_id and isinstance(queued_publication, dict):
            await _capture_queued_main_publication(
                context,
                msg,
                main_channel_id,
            )
        else:
            # This setting is for posts sent directly in the configured channel.
            # A 投稿-created post owns its write-report action and must not get
            # a second one from its later channel_post update.
            add_write_report_link = bool(
                config.get("channel_post_write_report_enabled", False)
            ) and bool(config.get("comment_forward_enabled", False))
            is_media_group = bool(getattr(msg, "media_group_id", None))

            # Telegram sends every manually posted album item as an individual
            # channel_post update. Wait for the complete group so the first
            # album item gets one write-report link and the backup remains one
            # grouped album.
            if is_media_group:
                if (
                    not submission_owns_write_report_link
                    and (
                        bool(_backup_channel_ids(config, main_channel_id))
                        or add_write_report_link
                    )
                ):
                    await _queue_main_channel_media_group_backup(
                        context,
                        msg,
                        source_message=msg,
                    )
            else:
                if add_write_report_link and not submission_owns_write_report_link:
                    await _append_comment_submission_link_to_original_post(
                        context, msg, main_channel_id, msg.message_id
                    )
                # A non-album post can be mirrored immediately.
                await _mirror_main_post_to_backups(
                    context,
                    config,
                    main_channel_id,
                    msg.message_id,
                )

        print(
            "✅ 已收录新发布频道帖关键词 "
            f"channel={main_channel_id} message={msg.message_id} keywords={len(entries)}"
        )
        return

    sender_chat = getattr(msg, "sender_chat", None)
    origin = getattr(msg, "forward_origin", None)
    origin_chat = getattr(origin, "chat", None) if origin else None
    legacy_forward_chat = getattr(msg, "forward_from_chat", None)
    channel_id = (
        getattr(sender_chat, "id", None)
        or getattr(origin_chat, "id", None)
        or getattr(legacy_forward_chat, "id", None)
    )
    channel_message_id = (
        getattr(origin, "message_id", None)
        or getattr(msg, "forward_from_message_id", None)
    )
    if channel_id is None or channel_message_id is None:
        return
    # Discussion forwards originate from the configured publication channel,
    # not from the discussion chat. Resolve that channel's profile as well.
    config = load_publish_config_for_channel(channel_id, root_config)
    if config is None:
        return

    # Some bots receive an edit only through the linked discussion group's
    # automatic forward (edited_message), not as edited_channel_post. The
    # forwarded content mirrors the edited channel post, so refresh its keyword
    # records using the source channel/message IDs in that update.

    if getattr(update, "edited_message", None) is not None:
        entries = _extract_routing_keywords(msg, config)
        post_text = str(getattr(msg, "text", None) or getattr(msg, "caption", None) or "")
        authoritative = await _load_authoritative_main_post_content(
            context, config, int(channel_id), int(channel_message_id)
        )
        if authoritative is not None:
            entries, post_text = authoritative
        count = _replace_post_keywords_from_channel_edit(
            entries, channel_id, channel_message_id
        )
        _sync_report_link_aliases_for_post(
            int(channel_id), int(channel_message_id), post_text
        )
        print(
            "✅ 已通过讨论组编辑更新频道帖关键词 "
            f"channel={channel_id} message={channel_message_id} keywords={count}"
        )

        # 更新对应频道帖的评论报告定位
        _update_comment_report_position(
            config,
            int(channel_id),
            int(channel_message_id),
            entries,
        )

        _register_checkin_post(
            config, int(channel_id), int(channel_message_id), entries
        )

        await _sync_main_post_edit_to_backup(
            context,
            msg,
            config,
            main_channel_id=channel_id,
            main_message_id=channel_message_id,
        )
        # A linked-discussion edit is only a fallback delivery path for the
        # source channel edit.  Collection synchronization must work even when
        # the optional comment-forward feature is disabled; do not continue on
        # to create/update a discussion mapping in that configuration.
        return

    if not bool(config.get("comment_forward_enabled", False)):
        return

    # 首次收到讨论组自动转发，收录关键词
    entries = _extract_routing_keywords(msg, config)

    _register_post_keywords(
        entries, int(channel_id), int(channel_message_id)
    )
    _register_checkin_post(
        config, int(channel_id), int(channel_message_id), entries
    )

    # 更新用户名对应的报告定位
    _update_comment_report_position(
        config,
        int(channel_id),
        int(channel_message_id),
        entries,
    )

    print(
        "✅ 已通过讨论组转发收录频道帖关键词 "
        f"channel={channel_id} message={channel_message_id} keywords={len(entries)}"
    )

    records = _load_comment_map()
    records[_comment_map_key(channel_id, channel_message_id)] = {
        "discussion_chat_id": msg.chat_id,
        "discussion_message_id": msg.message_id,
        "created_at": int(time.time()),
    }
    _save_comment_map(records)
    _update_keyword_comment_mapping(channel_id, channel_message_id, msg.chat_id, msg.message_id)
    print(f"✅ 已通过 Bot API 写入 discussion 映射 {channel_id}/{channel_message_id} -> {msg.chat_id}/{msg.message_id}")

    # Some Telegram setups deliver a new channel post to this bot only as the
    # linked discussion group's automatic forward.  An album still arrives as
    # one update per item on this fallback path; copying each immediately
    # destroys its media-group relationship in the backup channel.  Buffer by
    # the source channel's IDs and copy the completed album in one operation.
    if getattr(msg, "media_group_id", None):
        await _queue_main_channel_media_group_backup(
            context,
            msg,
            main_channel_id=channel_id,
            main_message_id=channel_message_id,
        )
    else:
        await _mirror_main_post_to_backups(
            context,
            config,
            int(channel_id),
            int(channel_message_id),
        )



def _sync_report_link_aliases_for_post(
    channel_id: int,
    message_id: int,
    post_text: str,
) -> int:
    """Bind formatter-owned report links to an existing report for this post.

    A contact username may change after a post has been published. The visible
    post can still contain its old ``?start=report_<id>`` URL while the report
    store is keyed by the newly extracted username. Resolve that old URL to a
    report already associated with this exact channel post so recipients never
    see a false “report expired” page.
    """
    linked_ids = {
        match.group(1).strip().lower()
        for match in _REPORT_START_PARAMETER_RE.finditer(str(post_text or ""))
        if match.group(1).strip()
    }
    if not linked_ids:
        return 0
    channel_id = _as_int(channel_id)
    message_id = _as_int(message_id)
    if channel_id is None or message_id is None:
        return 0

    data = _load_comment_reports()
    candidates = []
    for candidate_id, report in data.get("reports", {}).items():
        if not isinstance(report, dict) or not _report_has_post_ref(
            report, channel_id, message_id
        ):
            continue
        candidates.append((str(candidate_id), report))
    if not candidates:
        return 0

    # Prefer the report with actual history, then the most recently maintained
    # one. This keeps all old deep links pointed at the useful report when
    # earlier versions created duplicate records for one post.
    candidates.sort(
        key=lambda item: (
            len(item[1].get("comments", []) if isinstance(item[1].get("comments"), list) else []),
            int(item[1].get("updated_at", 0) or item[1].get("created_at", 0) or 0),
        ),
        reverse=True,
    )
    canonical_id = candidates[0][0]
    aliases = data.setdefault("aliases", {})
    changed = 0
    for linked_id in linked_ids:
        resolved_id = _resolve_report_id(data, linked_id)
        if linked_id == canonical_id or resolved_id == canonical_id:
            continue
        aliases[linked_id] = canonical_id
        changed += 1
    if changed:
        _save_comment_reports(data)
    return changed


async def _load_authoritative_main_post_content(
    context: ContextTypes.DEFAULT_TYPE,
    config: dict,
    channel_id: int,
    message_id: int,
) -> Optional[tuple[list[dict], str]]:
    """Fetch the current main-channel content through the configured session.

    Telegram's linked-discussion edit update can occasionally contain only a
    partial automatic-forward payload. The protocol client sees the source
    channel message itself, so use it as the authoritative source before
    replacing indexed collection fields.
    """
    channel_id = _as_int(channel_id)
    message_id = _as_int(message_id)
    if channel_id is None or message_id is None or message_id <= 0:
        return None
    session_name = str(
        config.get("discussion_mapping_session")
        or _backup_channel_forward_session(config)
        or "main"
    ).strip()
    try:
        from channel.telethon_forwarder import SESSION_CLIENTS_BY_BOT, request_telethon_refresh
    except Exception:
        return None
    bot_name = str(context.application.bot_data.get("name", "") or "")
    client = SESSION_CLIENTS_BY_BOT.get(bot_name, {}).get(session_name)
    if client is None:
        request_telethon_refresh(bot_name)
        return None
    try:
        source = await client.get_messages(channel_id, ids=message_id)
        if source is None:
            return None
        text = str(getattr(source, "message", "") or "")
        entries = _extract_routing_keywords(
            SimpleNamespace(text=text, caption=None), config
        )
        return entries, text
    except Exception as exc:
        print(
            "读取编辑后频道原帖失败 "
            f"channel={channel_id} message={message_id}: {exc}"
        )
        return None


def _update_comment_report_position(
    config: dict,
    channel_id: int,
    message_id: int,
    entries: list[dict],
) -> None:
    """根据帖子中的用户名更新评论报告的最新定位。"""

    if not (
        bool(config.get("report_link_enabled", False))
        and bool(config.get("comment_forward_enabled", False))
    ):
        return

    report_id = _report_id_from_subject_entries(entries)

    if not report_id:
        return

    try:
        _create_comment_report(
            channel_id,
            message_id,
            report_id,
            subject_entries=entries,
        )

        print(
            "✅ 已更新评论报告定位 "
            f"report_id={report_id} "
            f"channel={channel_id} "
            f"message={message_id}"
        )

    except Exception as exc:
        print(
            f"❌ 更新评论报告定位失败 "
            f"report_id={report_id}: {exc}"
        )
        
async def _start_comment_submission(query, context: ContextTypes.DEFAULT_TYPE, config: dict):
    parts = query.data.split(":")
    if len(parts) != 4:
        return await query.answer("评论数据无效。", show_alert=True)
    if not bool(config.get("comment_forward_enabled", False)):
        return await query.answer("评论并转发功能未开启。", show_alert=True)

    channel_id = _as_int(parts[2])
    message_id = _as_int(parts[3])
    if channel_id is None or message_id is None:
        return await query.answer("评论数据无效。", show_alert=True)
    if str(channel_id) != str(config.get("channel_id")):
        return await query.answer("该帖子不是当前主频道的帖子。", show_alert=True)

    user = query.from_user
    context.user_data[COMMENT_TARGET_KEY] = {
        "channel_id": channel_id,
        "message_id": message_id,
    }
    context.user_data["waiting_post"] = False
    try:
        await context.bot.send_message(
            chat_id=user.id,
            text=(
                "💬 已定位到对应帖子。\n"
                "请选择匿名投稿或实名投稿，选择后才会开始输入投稿内容。"
            ),
            reply_markup=_keyword_submission_mode_keyboard(
                {"channel_id": channel_id, "message_id": message_id},
                _fallback_channel_message_link(channel_id, message_id),
            ),
        )
    except Exception:
        context.user_data.pop(COMMENT_TARGET_KEY, None)
        context.user_data["waiting_post"] = False
        return await query.answer(
            "请先私聊机器人并发送 /start，再点击评论。",
            show_alert=True,
        )
    return await query.answer("请到与机器人的私聊发送评论内容。", show_alert=True)


async def _comment_deep_link(
    context: ContextTypes.DEFAULT_TYPE,
    channel_id,
    message_id,
):
    """Create a Telegram start link so the comment button opens the bot directly."""
    username = str(getattr(context.bot, "username", "") or "").strip().lstrip("@")
    if not username:
        try:
            me = await context.bot.get_me()
            username = str(getattr(me, "username", "") or "").strip().lstrip("@")
        except Exception as exc:
            print("获取机器人用户名失败，无法生成写报告链接:", exc)
            return None
    if not username:
        return None
    parameter = f"comment_{channel_id}_{message_id}"
    return f"https://t.me/{username}?start={parameter}"


def _mark_submission_write_report_link(
    context: ContextTypes.DEFAULT_TYPE,
    channel_id: int,
    message_id: int,
) -> None:
    """Mark a 投稿-created post whose write-report link is handled by 投稿."""
    markers = context.application.bot_data.setdefault(
        CHANNEL_POST_WRITE_REPORT_SKIP_KEY, set()
    )
    if not isinstance(markers, set):
        markers = set()
        context.application.bot_data[CHANNEL_POST_WRITE_REPORT_SKIP_KEY] = markers
    # Channel message IDs never repeat. Keep the transient guard bounded so a
    # long-running bot does not retain one entry for every historical post.
    if len(markers) >= 2000:
        markers.clear()
    markers.add((int(channel_id), int(message_id)))


def _consume_submission_write_report_link_marker(
    context: ContextTypes.DEFAULT_TYPE,
    channel_id: int,
    message_id: int,
) -> bool:
    """Return whether 投稿 already owns the write-report link for this post."""
    markers = context.application.bot_data.get(CHANNEL_POST_WRITE_REPORT_SKIP_KEY)
    if not isinstance(markers, set):
        return False
    marker = (int(channel_id), int(message_id))
    if marker not in markers:
        return False
    markers.remove(marker)
    return True


async def _append_comment_submission_link_to_original_post(
    context: ContextTypes.DEFAULT_TYPE,
    source_message,
    channel_id: int,
    message_id: int,
    *,
    report_url: str = "",
) -> bool:
    """Append the direct write-report link to the same main-channel message."""
    comment_url = await _comment_deep_link(context, channel_id, message_id)
    return await _append_post_deep_links(
        context,
        source_message,
        channel_id,
        message_id,
        report_url=report_url,
        comment_url=comment_url or "",
    )


async def handle_comment_start_parameter(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    parameter: str,
) -> bool:
    """Start a comment submission from a Telegram deep link parameter."""
    if not isinstance(parameter, str) or not parameter.startswith("comment_"):
        return False
    parts = parameter.split("_", 2)
    if len(parts) != 3:
        return False
    channel_id = _as_int(parts[1])
    message_id = _as_int(parts[2])
    config = load_publish_config()
    if (
        channel_id is None
        or message_id is None
        or not bool(config.get("comment_forward_enabled", False))
        or str(channel_id) != str(config.get("channel_id"))
    ):
        if update.message:
            await update.message.reply_text("❗ 该评论入口已失效或评论并转发功能未开启。")
        return True

    context.user_data[COMMENT_TARGET_KEY] = {
        "channel_id": channel_id,
        "message_id": message_id,
    }
    # A direct post link skips only keyword searching. It must still use the
    # same anonymous/real-name choice and the normal review pipeline.
    context.user_data["waiting_post"] = False
    if update.message:
        await update.message.reply_text(
            "💬 已定位到对应帖子。\n"
            "请选择匿名投稿或实名投稿，选择后才会开始输入投稿内容。",
            reply_markup=_keyword_submission_mode_keyboard(
                {"channel_id": channel_id, "message_id": message_id},
                _fallback_channel_message_link(channel_id, message_id),
            ),
        )
    return True


def _format_output_embeds_report_url(format_output: Optional[dict], report_url: str) -> bool:
    """Return whether a formatter rule already added this exact report link.

    Format-output rules can append a personal report link before the normal
    投稿 pipeline runs.  The publish pipeline also adds its report link after
    the channel message has an ID.  When both features resolve to the same
    URL, adding it again produces two identical report links.
    """
    if not report_url or not isinstance(format_output, dict):
        return False
    return report_url in str(format_output.get("text") or "")


def _serialize_format_output(
    output_text: str,
    entities: list[MessageEntity],
    rule: dict,
) -> dict:
    """Store formatter output in a review-safe, JSON-serializable shape."""
    return {
        "text": output_text,
        "entities": [entity.to_dict() for entity in entities],
        "rule_id": rule.get("id"),
        # Formatter rules may resolve report identity from a configured source
        # field (for example “电报” / “联系”). Persist it through review so the
        # final channel post uses the same ID rather than a fallback UUID.
        "report_id": str(rule.get("_personal_report_id") or ""),
    }


def _format_output_entities(context: ContextTypes.DEFAULT_TYPE, payload: dict) -> list[MessageEntity]:
    """Restore persisted PTB entities before publishing a formatted 投稿."""
    return [
        MessageEntity.de_json(entity, context.bot)
        for entity in payload.get("entities", [])
        if isinstance(entity, dict)
    ]


def _published_link_source(context: ContextTypes.DEFAULT_TYPE, source_message, submission: dict):
    """Return the exact text/caption that was published before appending links."""
    formatted = submission.get("format_output") if isinstance(submission, dict) else None
    if not isinstance(formatted, dict):
        return source_message
    output_text = str(formatted.get("text") or "")
    if not output_text:
        return source_message
    entities = _format_output_entities(context, formatted)
    if bool(submission.get("format_output_is_text", False)):
        return SimpleNamespace(text=output_text, entities=entities, caption=None)
    return SimpleNamespace(
        text=None,
        caption=output_text,
        caption_entities=entities,
        # Marks this as media so an empty formatted caption can still be edited.
        photo=True,
    )


async def _format_submission_once(
    context: ContextTypes.DEFAULT_TYPE,
    message,
) -> Optional[dict]:
    """Format a forwarded channel submission when its source has a rule.

    Plain user messages and forwarded channels without a format rule deliberately
    retain the existing copy-to-channel behavior.
    """
    from format_output import format_message_for_publish

    formatted = await format_message_for_publish(
        context, message, allow_native_copy=True
    )
    if not formatted:
        return None
    output_text, entities, rule = formatted
    if not output_text:
        raise ValueError("格式化后的输出内容为空，请检查格式输出规则。")
    if len(output_text) > 4096:
        raise ValueError("格式化后的输出超过 Telegram 4096 字符限制，请调整格式输出规则。")
    if message.text is None and len(output_text) > 1024:
        raise ValueError(
            "格式化后的媒体说明超过 Telegram 1024 字符限制，请调整格式输出规则。"
        )
    return _serialize_format_output(output_text, entities, rule)


async def _copy_formatted_submission_to_channel(
    context: ContextTypes.DEFAULT_TYPE,
    submission: dict,
    target_channel_id,
    reply_markup,
):
    """Publish one saved format-output result while retaining attached media."""
    formatted = submission.get("format_output")
    if not isinstance(formatted, dict):
        return None

    output_text = str(formatted.get("text", ""))
    if not output_text:
        raise RuntimeError("格式化投稿缺少输出内容")
    entities = _format_output_entities(context, formatted)
    message_ids = _submission_message_ids(submission)
    if not message_ids:
        raise RuntimeError("投稿缺少原始消息 ID")

    # Text submissions are sent as the rendered output, just like the
    # standalone “格式输出” action.
    if len(message_ids) == 1 and submission.get("format_output_is_text", False):
        published = await _retry_flood_control(
            lambda: context.bot.send_message(
                chat_id=target_channel_id,
                text=output_text,
                entities=entities or None,
                reply_markup=reply_markup,
                disable_web_page_preview=True,
            ),
            action="发送格式化投稿",
        )
        return SimpleNamespace(
            message_id=published.message_id,
            message_ids=[published.message_id],
            scheduled=False,
        )

    # ``copy_message`` can replace a media caption at copy time, preserving the
    # media itself and avoiding a brief unformatted post in the target channel.
    if len(message_ids) == 1:
        copied = await _retry_flood_control(
            lambda: context.bot.copy_message(
                chat_id=target_channel_id,
                from_chat_id=submission["user_chat_id"],
                message_id=message_ids[0],
                caption=output_text,
                caption_entities=entities or None,
                reply_markup=reply_markup,
            ),
            action="复制格式化投稿",
        )
        published_message_id = _published_message_id_or_scheduled(
            copied, "复制格式化投稿到频道"
        )
        if published_message_id is None:
            return SimpleNamespace(message_id=None, message_ids=[], scheduled=True)
        return SimpleNamespace(
            message_id=published_message_id,
            message_ids=[published_message_id],
            scheduled=False,
        )

    # Bot API does not allow overriding an album caption in ``copy_messages``.
    # Copy the album first (to preserve its grouping), then update its first
    # item, where Telegram stores the submission caption.
    copied_ids = await _retry_flood_control(
        lambda: context.bot.copy_messages(
            chat_id=target_channel_id,
            from_chat_id=submission["user_chat_id"],
            message_ids=message_ids,
        ),
        action="复制格式化投稿相册",
    )
    if not copied_ids:
        raise RuntimeError("格式化投稿相册复制失败")
    published_message_ids = [
        _published_message_id_or_scheduled(item, "复制格式化投稿相册到频道")
        for item in copied_ids
    ]
    if any(message_id is None for message_id in published_message_ids):
        return SimpleNamespace(message_id=None, message_ids=[], scheduled=True)
    await _retry_flood_control(
        lambda: context.bot.edit_message_caption(
            chat_id=target_channel_id,
            message_id=published_message_ids[0],
            caption=output_text,
            caption_entities=entities or None,
        ),
        action="更新格式化投稿相册说明",
    )
    return SimpleNamespace(
        message_id=published_message_ids[0],
        message_ids=published_message_ids,
        scheduled=False,
    )


async def _send_bot_rule_message_directly(
    context: ContextTypes.DEFAULT_TYPE,
    message,
    target_channel_id: int,
    text: str,
    config: dict,
    *,
    add_comment_button: bool,
):
    """Send a filtered single message without copying the original payload.

    ``copy_message`` is ideal for ordinary submissions, but a field-filtered
    post must never rely on Telegram later replacing a copied caption/text with
    the source payload. Sending the media/file ID directly makes the filtered
    body the only body Telegram receives.
    """
    reply_markup = None if add_comment_button else publish_buttons_keyboard(config)
    common = {"chat_id": target_channel_id, "reply_markup": reply_markup}
    if getattr(message, "text", None) is not None:
        sent = await context.bot.send_message(text=text, disable_web_page_preview=True, **common)
    elif getattr(message, "photo", None):
        sent = await context.bot.send_photo(
            photo=message.photo[-1].file_id, caption=text, **common
        )
    elif getattr(message, "video", None):
        sent = await context.bot.send_video(
            video=message.video.file_id, caption=text, **common
        )
    elif getattr(message, "animation", None):
        sent = await context.bot.send_animation(
            animation=message.animation.file_id, caption=text, **common
        )
    elif getattr(message, "document", None):
        sent = await context.bot.send_document(
            document=message.document.file_id, caption=text, **common
        )
    else:
        return None
    return SimpleNamespace(
        message_id=sent.message_id,
        message_ids=[sent.message_id],
        scheduled=False,
    )


async def _copy_submission_to_channel(
    context: ContextTypes.DEFAULT_TYPE,
    submission: dict,
    target_channel_id,
    config: dict,
    *,
    button_key: str = "buttons",
    add_comment_button: bool = False,
    register_keywords: bool = True,
):
    """Copy original user content to a channel and optionally append comment action."""

    # 主频道帖子如果需要保留 Telegram 原生评论入口，则不添加 InlineKeyboard。
    # 否则根据 button_key 添加对应的底部按钮。
    reply_markup = None

    if not add_comment_button:
        reply_markup = publish_buttons_keyboard(
            config,
            button_key=button_key,
        )

    formatted_published = await _copy_formatted_submission_to_channel(
        context, submission, target_channel_id, reply_markup
    )
    if formatted_published is not None:
        published = formatted_published
        message_ids = _submission_message_ids(submission)
    else:
        message_ids = _submission_message_ids(submission)
    if not message_ids:
        raise RuntimeError("投稿缺少原始消息 ID")

    if formatted_published is None and len(message_ids) == 1:
        copied = await _retry_flood_control(
            lambda: context.bot.copy_message(
                chat_id=target_channel_id,
                from_chat_id=submission["user_chat_id"],
                message_id=message_ids[0],
                reply_markup=reply_markup,
            ),
            action="复制投稿到频道",
        )
        published_message_id = _published_message_id_or_scheduled(
            copied, "复制投稿到频道"
        )
        if published_message_id is None:
            return SimpleNamespace(message_id=None, message_ids=[], scheduled=True)
        published = SimpleNamespace(
            message_id=published_message_id,
            message_ids=[],
            scheduled=False,
        )
    elif formatted_published is None:
        # copy_messages preserves Telegram's media-album grouping. The Bot API
        # does not allow reply_markup on this endpoint, so album posts retain
        # all media and deliberately omit the optional bottom button row.
        copied_ids = await _retry_flood_control(
            lambda: context.bot.copy_messages(
                chat_id=target_channel_id,
                from_chat_id=submission["user_chat_id"],
                message_ids=message_ids,
            ),
            action="复制投稿相册到频道",
        )
        if not copied_ids:
            raise RuntimeError("投稿相册复制失败")
        published_message_ids = [
            _published_message_id_or_scheduled(item, "复制投稿相册到频道")
            for item in copied_ids
        ]
        if any(message_id is None for message_id in published_message_ids):
            return SimpleNamespace(message_id=None, message_ids=[], scheduled=True)
        published = SimpleNamespace(
            message_id=published_message_ids[0],
            message_ids=published_message_ids,
            scheduled=False,
        )

    if len(message_ids) == 1:
        published.message_ids = [published.message_id]

    if add_comment_button:
        for published_message_id in published.message_ids:
            _mark_submission_write_report_link(
                context, int(target_channel_id), int(published_message_id)
            )

    if register_keywords and submission.get("keyword_entries"):
        _register_post_keywords(
            submission["keyword_entries"],
            target_channel_id,
            published.message_id,
        )

        _register_checkin_post(
            config,
            int(target_channel_id),
            published.message_id,
            submission["keyword_entries"],
        )

    # The post link is appended by the caller once it has the final source
    # message.  Do not send a companion message: report and write-report links
    # must stay on this same post.
    return published


def _reply_target_not_found(exc: Exception) -> bool:
    """Whether Telegram rejected a reply because its parent message is stale."""
    detail = str(exc).lower()
    return (
        "message to be replied not found" in detail
        or "reply message not found" in detail
    )


def _discussion_parent_not_found(exc: Exception) -> bool:
    """Whether a comment cannot be attached to its main-post discussion parent.

    This is deliberately narrower than a general publishing failure.  A missing
    linked-discussion message should not discard an already approved comment:
    it can still be copied to the forwarding channel and retained in the
    report.  Permission, flood-control, and other delivery failures must still
    be reported to the reviewer normally.
    """
    detail = str(exc).lower()
    return _reply_target_not_found(exc) or any(
        marker in detail
        for marker in (
            "未能重新获取该主帖的讨论组消息",
            "评论讨论组映射无效",
            "重新获取的评论讨论组映射无效",
            "该主帖在讨论组中的父消息不存在或已被删除",
        )
    )


async def _refresh_discussion_mapping_for_post(
    context: ContextTypes.DEFAULT_TYPE,
    config: dict,
    channel_id: int,
    message_id: int,
    comment_map: dict,
) -> dict:
    """Re-resolve one post's linked-discussion parent via the protocol account.

    Stored discussion mappings can become invalid after a linked group migration,
    a manual deletion, or a channel clone.  Remove the stale value first because
    _restore_cloned_discussion_mappings intentionally skips keys that already
    exist in the map.
    """
    map_key = _comment_map_key(channel_id, message_id)
    comment_map.pop(map_key, None)
    keyword_data = _load_keyword_map()
    _resolved, _failed, changed = await _restore_cloned_discussion_mappings(
        context,
        config=config,
        target_channel_id=channel_id,
        target_message_ids=[message_id],
        comment_map=comment_map,
        keyword_data=keyword_data,
    )
    if changed:
        _save_comment_map(comment_map)
        _save_keyword_map(keyword_data)

    mapping = comment_map.get(map_key)
    if not isinstance(mapping, dict):
        raise RuntimeError(
            "未能重新获取该主帖的讨论组消息。请确认频道已绑定讨论组，"
            "且配置的协议号可访问频道及讨论组。"
        )
    return mapping


async def _copy_submission_to_discussion(
    context: ContextTypes.DEFAULT_TYPE,
    submission: dict,
    discussion_chat_id: int,
    discussion_message_id: int,
    reply_markup=None,
):
    """Copy all album items as replies and return the first copied message."""
    message_ids = _submission_message_ids(submission)
    if not message_ids:
        raise RuntimeError("投稿缺少原始消息 ID")
    first_copied = None
    for index, message_id in enumerate(message_ids):
        copied = await _retry_flood_control(
            lambda: context.bot.copy_message(
                chat_id=discussion_chat_id,
                from_chat_id=submission["user_chat_id"],
                message_id=message_id,
                reply_to_message_id=discussion_message_id,
                # An inline keyboard can only be attached once for an album reply.
                reply_markup=reply_markup if index == 0 else None,
            ),
            action="发布投稿评论",
        )
        if first_copied is None:
            first_copied = copied
    return first_copied


async def _publish_comment_and_forward(
    context: ContextTypes.DEFAULT_TYPE,
    submission: dict,
    config: dict,
):
    """Post approved content as a linked-discussion comment and mirror it onward.

    If Telegram no longer has the automatic-forward message in the linked
    discussion group, the comment cannot be attached below the main post.  In
    that one recoverable case, keep the approval moving: publish the forwarding
    copy and save it to the source post's report instead of failing the review.
    """
    target = _comment_target_from_submission(submission)
    main_channel_id = _as_int(target.get("channel_id"))
    main_message_id = _as_int(target.get("message_id"))
    forward_channel_id = _as_int(config.get("forward_channel_id"))
    if main_channel_id is None or main_message_id is None:
        raise RuntimeError("评论目标无效")
    if forward_channel_id is None:
        raise RuntimeError("未设置转发频道")

    # A submission may be retried after a previous review attempt.  Do not
    # carry a stale fallback flag into a successful retry.
    submission.pop("comment_report_only", None)
    submission.pop("comment_report_only_reason", None)

    main_comment = None
    try:
        comment_map = _load_comment_map()
        mapping = comment_map.get(_comment_map_key(main_channel_id, main_message_id))
        if not isinstance(mapping, dict):
            # A post copied into a replacement channel may have entered its
            # linked discussion group before that channel became the configured
            # main channel, so resolve and persist its native parent now.
            mapping = await _refresh_discussion_mapping_for_post(
                context,
                config,
                main_channel_id,
                main_message_id,
                comment_map,
            )

        discussion_chat_id = _as_int(mapping.get("discussion_chat_id"))
        discussion_message_id = _as_int(mapping.get("discussion_message_id"))
        if discussion_chat_id is None or discussion_message_id is None:
            raise RuntimeError("评论讨论组映射无效")

        # Main posts created in comment mode have no inline markup, so this
        # reply is shown as a native comment below the original channel post.
        # Unlike the channel post itself, a discussion reply can safely carry
        # the configured comment buttons.  Preserve the snapshot for later
        # report-editor updates.
        submission["comment_button_config"] = _comment_button_config_snapshot(config)
        comment_reply_markup = publish_buttons_keyboard(
            config,
            button_key="comment_buttons",
        )
        try:
            main_comment = await _copy_submission_to_discussion(
                context,
                submission,
                discussion_chat_id,
                discussion_message_id,
                reply_markup=comment_reply_markup,
            )
        except BadRequest as exc:
            if not _reply_target_not_found(exc):
                raise

            # The map existed but pointed at a deleted/migrated automatic-
            # forward message. Rebuild it once, then retry exactly once.
            print(
                "评论讨论组父消息失效，正在刷新映射 "
                f"channel={main_channel_id} message={main_message_id}: {exc}"
            )
            mapping = await _refresh_discussion_mapping_for_post(
                context,
                config,
                main_channel_id,
                main_message_id,
                comment_map,
            )
            discussion_chat_id = _as_int(mapping.get("discussion_chat_id"))
            discussion_message_id = _as_int(mapping.get("discussion_message_id"))
            if discussion_chat_id is None or discussion_message_id is None:
                raise RuntimeError("重新获取的评论讨论组映射无效")
            try:
                main_comment = await _copy_submission_to_discussion(
                    context,
                    submission,
                    discussion_chat_id,
                    discussion_message_id,
                    reply_markup=comment_reply_markup,
                )
            except BadRequest as retry_exc:
                if _reply_target_not_found(retry_exc):
                    raise RuntimeError(
                        "该主帖在讨论组中的父消息不存在或已被删除，无法作为评论发布。"
                    ) from retry_exc
                raise
    except Exception as exc:
        if not _discussion_parent_not_found(exc):
            raise
        # Do not store a known-invalid discussion reply ID in the report.  The
        # forwarding-channel copy below remains a durable public reference.
        submission.pop("main_discussion_chat_id", None)
        submission.pop("main_discussion_message_id", None)
        submission["comment_report_only"] = True
        submission["comment_report_only_reason"] = str(exc)[:500]
        print(
            "未找到主频道讨论组父消息，评论将仅收录到报告并继续转发 "
            f"channel={main_channel_id} message={main_message_id}: {exc}"
        )
    else:
        submission["main_discussion_chat_id"] = discussion_chat_id
        submission["main_discussion_message_id"] = _as_int(
            getattr(main_comment, "message_id", None)
        )

    submission["forward_channel_id"] = forward_channel_id
    forwarded = await _copy_submission_to_channel(
        context,
        submission,
        forward_channel_id,
        config,
        button_key="comment_buttons",
    )
    if getattr(forwarded, "scheduled", False):
        return forwarded

    # There is no main-discussion reply to mirror when Telegram lost the
    # parent.  The forwarding copy is still recorded in the report below.
    if main_comment is not None:
        await _publish_comment_to_backup_discussion(
            context,
            submission,
            config,
            main_channel_id,
            main_message_id,
        )
    # This must happen after the backup copy: _append_report_comment persists
    # every available public message ID for future administrator edits.  In the
    # report-only fallback it intentionally stores no main-discussion IDs.
    _append_report_comment(submission, forwarded)
    return forwarded


async def _handle_review_callback(query, context: ContextTypes.DEFAULT_TYPE, config: dict):
    """Approve, reject, or collect a rejection reason for a submission."""
    parts = query.data.split(":", 2)
    if len(parts) != 3 or not parts[2]:
        return await query.answer("审核数据无效。", show_alert=True)

    if not has_admin_permission(context, query.from_user.id, "submission_review"):
        return await query.answer("你没有稿件审核权限。", show_alert=True)

    action, submission_id = parts[1], parts[2]
    pending = _load_pending_submissions()
    submission = pending.get(submission_id)
    if not isinstance(submission, dict):
        return await query.answer("该投稿不存在或已清理。", show_alert=True)

    profile_id = submission.get("publish_profile_id")
    if profile_id is not None:
        profile_config = load_publish_profile(profile_id)
        if profile_config.get(PUBLISH_PROFILE_META_KEY) == profile_id:
            config = profile_config

    status = submission.get("status", "pending")
    if status != "pending":
        status_text = {
            "awaiting_proof": "仍在等待凭证",
            "approved": "已通过",
            "rejected": "已拒绝",
            "publishing": "正在发布中",
        }.get(status, "已处理")
        return await query.answer(f"该投稿{status_text}，请勿重复处理。", show_alert=True)

    if action == "review_reject_cancel":
        reject_stage = (context.user_data or {}).get(REJECT_REASON_KEY)
        if isinstance(reject_stage, dict) and reject_stage.get("submission_id") == submission_id:
            context.user_data.pop(REJECT_REASON_KEY, None)
        await query.answer("已取消拒绝")
        return await query.edit_message_text(
            _review_prompt_text({**submission, "id": submission_id}),
            reply_markup=_review_keyboard(submission_id),
        )

    if action == "review_approve":
        target_channel_id = _as_int(submission.get("target_channel_id")) or _as_int(
            config.get("channel_id")
        )
        if target_channel_id is None:
            return await query.answer("未配置发布频道，无法发布。", show_alert=True)

        # Persist a transient state first to prevent two owner clicks from publishing twice.
        submission["status"] = "publishing"
        pending[submission_id] = submission
        _save_pending_submissions(pending)

        submission_kind = str(submission.get("submission_kind", "main"))
        try:
            # Only original submission content is published; proof is review-only.
            if submission_kind == "comment":
                published = await _publish_comment_and_forward(context, submission, config)
                target_channel_id = _as_int(config.get("forward_channel_id"))
            else:
                published = await _copy_submission_to_channel(
                    context,
                    submission,
                    target_channel_id,
                    config,
                )
                if not getattr(published, "scheduled", False):
                    context.application.create_task(
                        _mirror_main_post_to_backup(
                            context,
                            config,
                            int(target_channel_id),
                            published.message_id,
                            main_message_ids=getattr(published, "message_ids", None),
                        ),
                        name=f"review-backup:{target_channel_id}:{published.message_id}",
                    )
        except Exception as exc:
            submission["status"] = "pending"
            pending[submission_id] = submission
            _save_pending_submissions(pending)
            detail = _publish_failure_detail(exc)
            print("审核投稿发布失败:", exc)
            try:
                await query.message.reply_text(f"❌ 发布失败详情：\n{detail}")
            except Exception as notify_exc:
                print("发送发布失败详情失败:", notify_exc)
            return await query.answer("发布失败，详情已发送。", show_alert=True)

        scheduled = bool(getattr(published, "scheduled", False))
        submission["status"] = "approved"
        submission["reviewed_at"] = int(time.time())
        if scheduled:
            submission.pop("channel_message_id", None)
            submission["scheduled_at"] = int(time.time())
        else:
            submission["channel_message_id"] = published.message_id

        reward = _grant_approved_submission_reward(config, submission)
        submission["submission_reward"] = reward
        reward_notice = ""
        if reward.get("status") == "granted":
            reward_notice = f"\n\n🎁 审核奖励已到账：{reward['amount']} 积分。"
        elif reward.get("status") == "failed":
            print(
                "投稿已审核通过，但积分奖励未发放 "
                f"submission={submission_id}: {reward.get('error', 'unknown error')}"
            )

        pending[submission_id] = submission
        _save_pending_submissions(pending)

        if scheduled:
            try:
                await context.bot.send_message(
                    chat_id=submission["user_chat_id"],
                    text="✅ 您的投稿已审核通过，Telegram 正在排队发布。" + reward_notice,
                )
            except Exception as exc:
                print("投稿排队通知失败:", exc)
            try:
                await query.edit_message_reply_markup(reply_markup=None)
            except Exception as exc:
                print("更新审核消息失败:", exc)
            await query.answer("投稿已通过，正在排队发布。")
            return await query.message.reply_text(
                "✅ 投稿已通过，Telegram 正在排队发布；实际发出后会自动收录关键词和打卡。"
            )

        comment_fallback_notice = ""
        if submission.get("comment_report_only"):
            comment_fallback_notice = (
                "\n\n⚠️ 未找到主频道对应的讨论组消息；"
                "评论已继续发布到转发频道并收录到报告链接。"
            )

        data = _load_cannel_message()
        data.append({
            "user_id": submission.get("user_id"),
            "user_chat_id": submission["user_chat_id"],
            "username": submission.get("username"),
            "user_message_id": submission["user_message_id"],
            "source_message_ids": _submission_message_ids(submission),
            "channel_message_id": published.message_id,
            "channel_id": target_channel_id,
            "publish_time": int(time.time()),
        })
        save_json(USER_MESSAGE_FILE, data)

        try:
            await context.bot.send_message(
                chat_id=submission["user_chat_id"],
                text=(
                    "✅ 您的投稿已审核通过，并已发布到频道。"
                    + comment_fallback_notice
                    + reward_notice
                ),
            )
        except Exception as exc:
            print("投稿通过通知失败:", exc)

        try:
            await query.edit_message_reply_markup(reply_markup=None)
        except Exception as exc:
            print("更新审核消息失败:", exc)
        await query.answer("投稿已通过并发布。")
        return await query.message.reply_text(
            "✅ 已通过投稿并发布到频道。" + comment_fallback_notice
        )

    if action == "review_reject":
        if bool(config.get("reject_reason_required", False)):
            review_chat = getattr(getattr(query.message, "chat", None), "id", None)
            context.user_data[REJECT_REASON_KEY] = {
                "submission_id": submission_id,
                "review_chat_id": review_chat,
                "review_message_id": query.message.message_id,
            }
            await query.answer()
            return await query.edit_message_text(
                "❌ 请发送拒绝原因。\n\n"
                "该原因会通知投稿人；发送“取消”可返回审核。",
                reply_markup=_reject_reason_cancel_keyboard(submission_id),
            )

        await _finalize_rejection(context, submission_id, submission)
        try:
            await query.edit_message_reply_markup(reply_markup=None)
        except Exception as exc:
            print("更新审核消息失败:", exc)
        await query.answer("投稿已拒绝。")
        return await query.message.reply_text("❌ 已拒绝投稿，已通知投稿人。")

    return await query.answer("未知审核操作。", show_alert=True)


def _button_config_key(button_key: str) -> str:
    """Return a supported button collection key, defaulting safely to posts."""
    return button_key if button_key in BUTTON_CONFIG_KEYS else "buttons"


def _button_subject(button_key: str) -> str:
    """Return the user-facing owner of a stored button collection."""
    button_key = _button_config_key(button_key)
    if button_key == "comment_buttons":
        return "评论"
    if button_key == "checkin_buttons":
        return "打卡底部"
    return "投稿"


def _button_parent_callback(button_key: str) -> str:
    """Return the panel to reopen after configuring a button collection."""
    button_key = _button_config_key(button_key)
    if button_key == "comment_buttons":
        return "publish:comment_buttons"
    if button_key == "checkin_buttons":
        return "publish:checkin_buttons"
    return "publish:buttons"


def _checkin_button_manager_text(config: dict) -> str:
    buttons = _publish_buttons(config, "checkin_buttons")
    return button_manager_text(
        "打卡底部按钮设置",
        buttons,
        limit=MAX_PUBLISH_BUTTONS,
        description="展示在线榜单时，按钮会显示在最后一条消息底部。",
    )


def _checkin_button_manager_keyboard(config: dict) -> InlineKeyboardMarkup:
    buttons = _publish_buttons(config, "checkin_buttons")
    return button_manager_keyboard(
        buttons,
        button_callback=lambda action, index: f"publish:checkin_button_{action}:{index}",
        add_callback="publish:checkin_button_add",
        layout_callback="publish:button_layout:checkin_buttons",
        clear_callback="publish:checkin_button_clear",
        back_callback="publish:checkin_settings",
        back_label="⬅️ 返回打卡设置",
        limit=MAX_PUBLISH_BUTTONS,
    )


def _checkin_button_detail_text(index: int, button: dict) -> str:
    return button_detail_text("打卡底部按钮", index, button)


def _checkin_button_detail_keyboard(index: int, button: dict) -> InlineKeyboardMarkup:
    return button_detail_keyboard(
        button,
        field_callback=lambda field: f"publish:checkin_button_field:{index}:{field}",
        style_menu_callback=f"publish:checkin_button_style_menu:{index}",
        layout_callback="publish:button_layout:checkin_buttons",
        delete_callback=f"publish:checkin_button_delete:{index}",
        back_callback="publish:checkin_buttons",
    )


def _checkin_button_style_keyboard(index: int) -> InlineKeyboardMarkup:
    return button_style_keyboard(
        style_callback=lambda style: f"publish:checkin_button_style:{index}:{style}",
        back_callback=f"publish:checkin_button_open:{index}",
    )


def _publish_buttons(
    config: dict,
    button_key: str = "buttons",
) -> list[dict]:
    """Return a normalized shared-button collection for this configuration.

    ``inline_button_settings`` owns the URL-button schema and row-layout
    rules.  The publish settings keep their legacy numeric ``id`` only for
    identifying an item in this settings UI.
    """
    button_key = _button_config_key(button_key)
    raw_buttons = config.get(button_key, []) if isinstance(config, dict) else []
    if not isinstance(raw_buttons, list):
        return []
    limited_raw_buttons = raw_buttons[:MAX_PUBLISH_BUTTONS]
    valid_sources = [
        button
        for button in limited_raw_buttons
        if isinstance(button, dict)
        and str(button.get("text") or "").strip()
        and str(button.get("url") or "").strip()
    ]
    buttons = normalize_buttons(limited_raw_buttons, limit=MAX_PUBLISH_BUTTONS)
    for button, source in zip(buttons, valid_sources):
        if source.get("id") is not None:
            button["id"] = source["id"]
    return buttons


def _button_settings_text(config: dict, button_key: str = "buttons") -> str:
    button_key = _button_config_key(button_key)
    buttons = _publish_buttons(config, button_key)
    subject = _button_subject(button_key)
    description = (
        "展示在线榜单时，会在最后一条消息下方附加这些链接按钮。"
        if button_key == "checkin_buttons"
        else f"{subject}发布到频道时，会在消息下方附加这些链接按钮。"
    )
    lines = [
        f"🔘 {subject}按钮设置",
        description,
        "",
    ]
    if not buttons:
        lines.append("当前未设置按钮。")
    else:
        lines.append(f"当前已设置 {len(buttons)} 个按钮：")
        for button in buttons:
            lines.append(
                f"#{button.get('id')} {button.get('text', '未命名')}\n{button.get('url', '')}"
            )
    return "\n".join(lines)


def _publish_button_layout_text(config: dict, button_key: str = "buttons") -> str:
    button_key = _button_config_key(button_key)
    subject = _button_subject(button_key)
    lines = [
        f"📐 {subject}按钮 · 排版与排序",
        "点击上方按钮后可前后移动、交换位置，或设置是否与前一个按钮同一行。",
        "下方预设可快速设置每行 1 至 6 个按钮。",
        "",
        "当前排版：",
    ]
    for row_number, row_text in enumerate(layout_description(_publish_buttons(config, button_key)), start=1):
        lines.append(f"第 {row_number} 行：{html.escape(row_text)}")
    return "\n".join(lines)


def _publish_button_layout_keyboard(config: dict, button_key: str = "buttons"):
    button_key = _button_config_key(button_key)
    return layout_overview_keyboard(
        _publish_buttons(config, button_key),
        select_callback=lambda index: f"publish:button_layout_open:{button_key}:{index}",
        preset_callback=lambda per_row: f"publish:button_layout_preset:{button_key}:{per_row}",
        back_callback=_button_parent_callback(button_key),
    )


def _publish_button_layout_detail_keyboard(config: dict, button_key: str, index: int):
    button_key = _button_config_key(button_key)
    return layout_detail_keyboard(
        _publish_buttons(config, button_key),
        index,
        move_callback=lambda direction: f"publish:button_layout_move:{button_key}:{index}:{direction}",
        row_callback=lambda mode: f"publish:button_layout_row:{button_key}:{index}:{mode}",
        swap_callback=f"publish:button_layout_swap_menu:{button_key}:{index}",
        back_callback=f"publish:button_layout:{button_key}",
    )


def _publish_button_layout_swap_keyboard(config: dict, button_key: str, index: int):
    button_key = _button_config_key(button_key)
    return layout_swap_keyboard(
        _publish_buttons(config, button_key),
        index,
        swap_callback=lambda target: f"publish:button_layout_swap:{button_key}:{index}:{target}",
        back_callback=f"publish:button_layout_open:{button_key}:{index}",
    )


def _comment_button_settings_text(config: dict) -> str:
    """Compatibility wrapper for the comment-button settings screen."""
    return _button_settings_text(config, "comment_buttons")


def publish_buttons_keyboard(
    config: dict,
    *,
    button_key: str = "buttons",
    comment_channel_id=None,
    comment_message_id=None,
    comment_url: str = None,
):
    """Build the custom URL keyboard for a published post or comment."""
    button_key = _button_config_key(button_key)
    if button_key == "comment_buttons":
        if not bool(config.get("bottom_comment_buttons_enabled", False)):
            return None
    elif button_key == "buttons":
        if not bool(config.get("bottom_buttons_enabled", True)):
            return None

    # Use the same renderer as advertisement buttons so a stored ``new_row``
    # layout (and future visual button fields) behaves consistently everywhere.
    return build_reply_markup(
        _publish_buttons(config, button_key),
        limit=MAX_PUBLISH_BUTTONS,
    )


def publish_button_settings_keyboard(config: dict, button_key: str = "buttons"):
    button_key = _button_config_key(button_key)
    buttons = _publish_buttons(config, button_key)
    rows = [[InlineKeyboardButton(
        "➕ 添加按钮", callback_data=f"publish:button_add:{button_key}"
    )]]
    if buttons:
        rows.extend(
            [
                [InlineKeyboardButton(
                    "📐 排版与排序", callback_data=f"publish:button_layout:{button_key}"
                )],
                [InlineKeyboardButton(
                    "📝 修改按钮", callback_data=f"publish:button_edit:{button_key}"
                )],
                [InlineKeyboardButton(
                    "🗑 删除按钮", callback_data=f"publish:button_delete:{button_key}"
                )],
            ]
        )
    rows.append([InlineKeyboardButton("⬅️ 返回", callback_data=_button_parent_callback(button_key))])
    return InlineKeyboardMarkup(rows)


def _button_selection_keyboard(
    config: dict,
    action: str,
    button_key: str = "buttons",
):
    button_key = _button_config_key(button_key)
    rows = []
    for button in _publish_buttons(config, button_key):
        button_id = button.get("id")
        button_text = str(button.get("text", "未命名"))[:40]
        prefix = "📝" if action == "edit" else "🗑"
        rows.append(
            [
                InlineKeyboardButton(
                    f"{prefix} #{button_id} {button_text}",
                    callback_data=f"publish:button_{action}:{button_key}:{button_id}",
                )
            ]
        )
    rows.append([InlineKeyboardButton("⬅️ 返回", callback_data=_button_parent_callback(button_key))])
    return InlineKeyboardMarkup(rows)


def _legacy_button_selection(action: str):
    """Parse selection callbacks emitted before keys were colon-separated."""
    for operation in ("edit", "delete"):
        prefix = f"button_{operation}_"
        if not action.startswith(prefix):
            continue
        payload = action[len(prefix):]
        for button_key in sorted(BUTTON_CONFIG_KEYS, key=len, reverse=True):
            keyed_prefix = f"{button_key}_"
            if payload.startswith(keyed_prefix):
                payload = payload[len(keyed_prefix):]
                break
        else:
            button_key = "buttons"
        try:
            return operation, _button_config_key(button_key), int(payload)
        except ValueError:
            return None
    return None

def _normalize_button_url(value: str):
    url = (value or "").strip()
    if url.startswith("t.me/"):
        url = f"https://{url}"
    return url if is_valid_url(url) else None


def _clear_button_input(context: ContextTypes.DEFAULT_TYPE):
    context.user_data.pop("publish_button_input", None)


CUSTOM_USER_MENU_OPTIONS = (
    ("submission", "✍️ 我要投稿"),
    ("random_view", "🎲 随机查看"),
    ("channel_clone", "📣 克隆频道"),
    ("telethon_manage", "📱 管理协议号"),
    ("bot_channel_config", "📣 机器人配置"),
    ("group_config", "👥 群配置"),
    ("global_ad_config", "📢 全群广告配置"),
    ("keyword_post_search", "🔎 查找收录标签"),
)


def _custom_button_visible(config: dict, key: str) -> bool:
    if key == "submission":
        return bool(config.get("submission_enabled", True))
    if key == "random_view":
        return bool(config.get("random_view_enabled", True))
    values = config.get("custom_menu_buttons", {})
    return bool(values.get(key, True)) if isinstance(values, dict) else True


def _set_custom_button_visible(config: dict, key: str, visible: bool) -> bool:
    if key == "submission":
        config["submission_enabled"] = visible
        return True
    if key == "random_view":
        config["random_view_enabled"] = visible
        return True
    if key not in {item[0] for item in CUSTOM_USER_MENU_OPTIONS}:
        return False
    values = config.get("custom_menu_buttons")
    if not isinstance(values, dict):
        values = {}
        config["custom_menu_buttons"] = values
    values[key] = visible
    return True


def _custom_user_buttons_text(config: dict) -> str:
    lines = [
        "🧩 用户按钮显示设置",
        "",
        "以下规则只限制普通用户；机器人所有者和高级管理员始终显示全部按钮：",
    ]
    for key, label in CUSTOM_USER_MENU_OPTIONS:
        lines.append(f"{'✅' if _custom_button_visible(config, key) else '🚫'} {label}")
    return "\n".join(lines)


def _custom_user_buttons_keyboard(config: dict):
    rows = []
    for key, label in CUSTOM_USER_MENU_OPTIONS:
        rows.append([
            InlineKeyboardButton(
                f"{'✅' if _custom_button_visible(config, key) else '🚫'} {label}",
                callback_data=f"publish:custom_toggle:{key}",
            )
        ])
    rows.append([InlineKeyboardButton("⬅️ 返回", callback_data="start:back")])
    return InlineKeyboardMarkup(rows)


def _publish_templates(config: dict) -> list[dict]:
    templates = config.get("publish_templates", []) if isinstance(config, dict) else []
    return [item for item in templates if isinstance(item, dict) and item.get("id")]


def _template_by_id(config: dict, template_id: int):
    for template in _publish_templates(config):
        if int(template.get("id", 0) or 0) == int(template_id):
            return template
    return None


def _template_keys(template: dict) -> list[str]:
    sources = [str(template.get("text") or "")]
    for button in template.get("buttons", []) or []:
        if isinstance(button, dict):
            sources.extend([str(button.get("text") or ""), str(button.get("url") or "")])
    keys = []
    for source in sources:
        for key in TEMPLATE_KEY_PATTERN.findall(source):
            if key not in keys:
                keys.append(key)
    return keys


def _render_template_value(value: str, values: dict, *, html_mode: bool) -> str:
    def replace(match):
        raw = str(values.get(match.group(1), ""))
        return html.escape(raw) if html_mode else raw
    return TEMPLATE_KEY_PATTERN.sub(replace, str(value or ""))


# def _template_keyboard(template: dict, values: dict):
#     rows = []
#     for button in template.get("buttons", []) or []:
#         if not isinstance(button, dict):
#             continue
#         text = _render_template_value(str(button.get("text") or ""), values, html_mode=False).strip()
#         url = _render_template_value(str(button.get("url") or ""), values, html_mode=False).strip()
#         if text and _normalize_button_url(url):
#             rows.append([InlineKeyboardButton(text[:64], url=_normalize_button_url(url))])
#     return InlineKeyboardMarkup(rows) if rows else None


def _template_button_columns(template: dict) -> int:
    """Return the number of text links displayed on one line.

    Template links are deliberately rendered in the message body instead of as
    Telegram inline-keyboard buttons. Keep old templates compatible by using
    one link per line when the setting is absent or invalid.
    """
    try:
        return max(1, min(int(template.get("button_columns", 1) or 1), 8))
    except (TypeError, ValueError):
        return 1


def _template_keyboard(template: dict, values: dict):
    """Render configured template buttons as HTML text links.

    ``button_columns`` controls wrapping: links in the same row are separated
    by spaces, and a newline is inserted only after the configured count.
    """
    links = []

    for button in template.get("buttons", []) or []:
        if not isinstance(button, dict):
            continue

        text = _render_template_value(
            str(button.get("text") or ""),
            values,
            html_mode=False,
        ).strip()
        url = _render_template_value(
            str(button.get("url") or ""),
            values,
            html_mode=False,
        ).strip()
        url = _normalize_button_url(url)

        if text and url:
            # Escape rendered text/URL so a value cannot break the HTML body.
            links.append(
                f'<a href="{html.escape(url, quote=True)}">'
                f'{html.escape(text[:64])}</a>'
            )

    if not links:
        return None
    columns = _template_button_columns(template)
    return "\n".join(
        "  ".join(links[index:index + columns])
        for index in range(0, len(links), columns)
    )


def _render_template(template: dict, values: dict):
    html_mode = str(template.get("format") or "plain") == "html"
    text = _render_template_value(str(template.get("text") or ""), values, html_mode=html_mode)
    link_text = _template_keyboard(template, values)

    if link_text:
        # Text hyperlinks require HTML parsing.  For a plain-text body, escape
        # it first so it remains literal while the appended <a> tags work.
        if not html_mode:
            text = html.escape(text)
        text = f"{text.rstrip()}\n\n{link_text}"
        return text, None, "HTML"

    return text, None, "HTML" if html_mode else None


def _template_flow_preview(template: dict, values: dict) -> str:
    text, _, mode = _render_template(template, values)
    name = str(template.get("name", "未命名"))
    if mode == "HTML":
        name = html.escape(name)
    return "\n".join([
        f"🧩 模板预览：{name}",
        f"格式：{'HTML' if mode == 'HTML' else '纯文本'}",
        "",
        text,
        "",
        "确认发布到频道？",
    ])


def _template_settings_text(config: dict) -> str:
    templates = _publish_templates(config)
    lines = [
        "🧩 模板发布设置",
        "",
        f"状态：{'✅ 开启' if config.get('template_publish_enabled', False) else '🚫 关闭'}",
        f"模板数量：{len(templates)}",
        "",
        "模板正文支持 {键名} 占位符，例如：{艺名}、{联系方式}。",
        "超链接填写格式：按钮文字 | https://链接",
        "可设置每行显示几个超链接；同一行的链接以空格分隔。",
        "发布时机器人会逐项询问占位符的值。",
    ]
    return "\n".join(lines)


def _template_publish_keyboard(config: dict) -> InlineKeyboardMarkup:
    """Build the template picker used by the administrator publish flow."""
    rows = []
    for template in _publish_templates(config):
        template_id = int(template.get("id", 0) or 0)
        name = str(template.get("name") or f"模板 {template_id}")[:48]
        rows.append([
            InlineKeyboardButton(
                f"🧩 {name}",
                callback_data=f"publish:template_use:{template_id}",
            )
        ])
    rows.append([InlineKeyboardButton("⬅️ 返回", callback_data="start:back")])
    return InlineKeyboardMarkup(rows)


def _template_settings_keyboard(config: dict) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton("➕ 添加模板", callback_data="publish:template_add")],
    ]
    for template in _publish_templates(config):
        template_id = int(template.get("id", 0) or 0)
        name = str(template.get("name") or f"模板 {template_id}")[:46]
        rows.append([InlineKeyboardButton(f"📝 {name}", callback_data=f"publish:template_view:{template_id}")])
    rows.append([InlineKeyboardButton("⬅️ 返回", callback_data="publish:back")])
    return InlineKeyboardMarkup(rows)


def _template_detail_text(template: dict) -> str:
    keys = _template_keys(template)
    button_count = len(template.get("buttons", []) or [])
    return "\n".join([
        f"🧩 模板：{template.get('name', '未命名')}",
        f"格式：{'HTML' if template.get('format') == 'html' else '纯文本'}",
        f"占位键：{'、'.join(keys) if keys else '无'}",
        f"文本超链接：{button_count} 个（每行 {_template_button_columns(template)} 个）",
        "",
        str(template.get("text") or ""),
    ])


def _template_draft_preview(draft: dict) -> str:
    template = {
        "name": draft.get("name", "未命名"),
        "text": draft.get("text", ""),
        "format": draft.get("format", "plain"),
        "buttons": draft.get("buttons", []),
        "button_columns": draft.get("button_columns", 1),
    }
    return _template_detail_text(template) + "\n\n确认保存该模板？"


def _template_edit_keyboard(draft: dict) -> InlineKeyboardMarkup:
    """Keyboard for editing a draft without discarding its other fields."""
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("✏️ 模板名称", callback_data="publish:template_edit_field:name")],
        [InlineKeyboardButton("📝 模板正文", callback_data="publish:template_edit_field:text")],
        [InlineKeyboardButton("🔤 文本格式", callback_data="publish:template_edit_field:format")],
        [InlineKeyboardButton("🔗 文本超链接", callback_data="publish:template_edit_field:buttons")],
        [InlineKeyboardButton(
            f"↔️ 每行链接数（当前 {_template_button_columns(draft)}）",
            callback_data="publish:template_edit_field:button_columns",
        )],
        [InlineKeyboardButton("✅ 保存修改", callback_data="publish:template_save")],
        [InlineKeyboardButton("❌ 取消", callback_data="publish:template_cancel")],
    ])


def _template_format_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("纯文本", callback_data="publish:template_format:plain")],
        [InlineKeyboardButton("HTML 格式", callback_data="publish:template_format:html")],
        [InlineKeyboardButton("❌ 取消", callback_data="publish:template_cancel")],
    ])


# =========================
# 投稿奖励
# =========================
SUBMISSION_REWARD_POINTS_MAX = 999999


def _submission_reward_points(value) -> int:
    """Normalize a configured reward amount to the economy's supported range."""
    amount = _as_int(value)
    if amount is None:
        return 0
    return max(0, min(amount, SUBMISSION_REWARD_POINTS_MAX))


def _submission_reward_group_text(config: dict) -> str:
    group_id = _as_int((config or {}).get("submission_reward_group_id"))
    if group_id is None:
        return "未设置"
    title = str((config or {}).get("submission_reward_group_title") or "").strip()
    return f"{title} ({group_id})" if title else str(group_id)


def _submission_reward_settings_text(config: dict) -> str:
    enabled = bool((config or {}).get("submission_reward_enabled", False))
    anonymous_points = _submission_reward_points(
        (config or {}).get("submission_reward_anonymous_points")
    )
    real_points = _submission_reward_points(
        (config or {}).get("submission_reward_real_points")
    )
    return "\n".join([
        "🎁 评论奖励设置",
        "",
        f"奖励开关：{'✅ 已开启' if enabled else '❌ 已关闭'}",
        f"🙈 匿名评论奖励：{anonymous_points} 积分",
        f"👤 实名评论奖励：{real_points} 积分",
        f"积分添加群：{_submission_reward_group_text(config)}",
        "",
        "评论在管理员审核通过并成功发布后会自动发放积分。",
        "普通投稿不参与此奖励；奖励为 0 时该类型不发放积分。",
    ])


def _submission_reward_settings_keyboard(config: dict) -> InlineKeyboardMarkup:
    enabled = bool((config or {}).get("submission_reward_enabled", False))
    anonymous_points = _submission_reward_points(
        (config or {}).get("submission_reward_anonymous_points")
    )
    real_points = _submission_reward_points(
        (config or {}).get("submission_reward_real_points")
    )
    group_label = _submission_reward_group_text(config)
    rows = [
        [InlineKeyboardButton(
            f"{'✅' if enabled else '🚫'} 奖励开关",
            callback_data="publish:toggle_submission_reward",
        )],
        [
            InlineKeyboardButton(
                f"🙈 匿名奖励：{anonymous_points}",
                callback_data="publish:set_submission_reward_anonymous",
            ),
            InlineKeyboardButton(
                f"👤 实名奖励：{real_points}",
                callback_data="publish:set_submission_reward_real",
            ),
        ],
        [InlineKeyboardButton(
            f"👥 积分添加群：{group_label[:42]}",
            callback_data="publish:set_submission_reward_group",
        )],
    ]
    if _as_int((config or {}).get("submission_reward_group_id")) is not None:
        rows.append([InlineKeyboardButton(
            "🗑 清除积分添加群",
            callback_data="publish:clear_submission_reward_group",
        )])
    rows.append([InlineKeyboardButton("⬅️ 返回", callback_data="publish:back")])
    return InlineKeyboardMarkup(rows)


def _grant_approved_submission_reward(config: dict, submission: dict) -> dict:
    """Grant the configured points once an approved comment is published.

    The caller persists the returned record with the submission, which leaves a
    durable audit trail and avoids duplicate rewards for already handled items.
    """
    existing = submission.get("submission_reward")
    if isinstance(existing, dict) and existing.get("status") == "granted":
        return existing

    if not bool((config or {}).get("submission_reward_enabled", False)):
        return {"status": "disabled"}
    if str(submission.get("submission_kind", "main")) != "comment":
        return {"status": "not_applicable", "reason": "not_comment"}

    group_id = _as_int((config or {}).get("submission_reward_group_id"))
    user_id = _as_int(submission.get("user_id"))
    if group_id is None or user_id is None:
        return {"status": "not_configured"}

    points_key = (
        "submission_reward_anonymous_points"
        if bool(submission.get("anonymous", False))
        else "submission_reward_real_points"
    )
    amount = _submission_reward_points((config or {}).get(points_key))
    if amount <= 0:
        return {"status": "zero_amount", "amount": amount}

    try:
        balance = change_points(group_id, user_id, amount, reason="评论审核奖励")
    except Exception as exc:
        print(
            "评论奖励积分发放失败 "
            f"submission={submission.get('id', '')} group={group_id} user={user_id}: {exc}"
        )
        return {"status": "failed", "error": str(exc)[:300]}

    return {
        "status": "granted",
        "group_id": group_id,
        "group_title": str((config or {}).get("submission_reward_group_title") or ""),
        "amount": amount,
        "balance": balance,
        "granted_at": int(time.time()),
    }


# =========================
# 键盘
# =========================
def _publish_profile_selector_text(root_config: dict) -> str:
    targets = _submission_targets(root_config)
    return "\n".join([
        "⚙️ 投稿配置",
        "请选择需要独立配置的投稿频道。每个频道的审核、按钮、关键词、评论转发等设置互不影响。",
        "模板发布暂时已隐藏。",
        "",
        f"当前已配置 {len(targets)} 个投稿频道。",
    ])


def _publish_profile_selector_keyboard(root_config: dict) -> InlineKeyboardMarkup:
    rows = [[InlineKeyboardButton(
        f"⚙️ {target['name'][:35]}",
        callback_data=f"publish:profile_open:{target['id']}",
    )] for target in _submission_targets(root_config)]
    rows.append([InlineKeyboardButton("📚 管理投稿频道", callback_data="publish:submission_targets")])
    rows.append([InlineKeyboardButton("⬅️ 返回", callback_data="start:back")])
    return InlineKeyboardMarkup(rows)


def publish_setting_keyboard(config: dict):
    bottom_buttons_enabled = bool(config.get("bottom_buttons_enabled", True))
    bottom_comment_buttons_enabled = bool(config.get("bottom_comment_buttons_enabled", False))
    
    proof_required = bool(config.get("proof_required", False))
    reject_reason_required = bool(config.get("reject_reason_required", False))
    comment_forward_enabled = bool(config.get("comment_forward_enabled", False))
    continuous_submission_enabled = bool(config.get("continuous_submission_enabled", True))
    report_link_enabled = bool(config.get("report_link_enabled", False))
    channel_post_write_report_enabled = bool(
        config.get("channel_post_write_report_enabled", False)
    )
    template_publish_enabled = bool(config.get("template_publish_enabled", False))
    rows = [
        [
            InlineKeyboardButton("📢 发布频道", callback_data="publish:channel"),
            InlineKeyboardButton("📝 审核设置", callback_data="publish:review"),
        ],
        [InlineKeyboardButton("🎁 评论奖励", callback_data="publish:submission_reward")],
        # [InlineKeyboardButton("📊 每日发布上限", callback_data="publish:limit")],
        # [InlineKeyboardButton("📣 广告管理", callback_data="publish:ads")],
        # [InlineKeyboardButton("🔘 底部按钮设置", callback_data="publish:buttons")],
        [
            InlineKeyboardButton("🔑 关键词设置", callback_data="publish:keywords"),
            InlineKeyboardButton("💬 群关键词回复", callback_data="publish:group_keyword_reply"),
        ],
        [InlineKeyboardButton(
            f"🔎 搜索频道：{_keyword_search_channel_label(config)}",
            callback_data="publish:keyword_search_display",
        )],
        [
            InlineKeyboardButton("🟢 在线打卡设置", callback_data="publish:checkin_settings"),
            InlineKeyboardButton("🏷 用户标记设置", callback_data="publish:user_mark_settings"),
        ],
        [
            
            InlineKeyboardButton("🔘 底部按钮设置", callback_data="publish:buttons"),
            
            InlineKeyboardButton(
                f"{'✅' if bottom_buttons_enabled else '🚫'} 显示底部按钮",
                callback_data="publish:toggle_bottom_buttons",
            )
        ],
        [
            InlineKeyboardButton(
                f"{'✅' if proof_required else '🚫'} 审核凭证",
                callback_data="publish:toggle_proof_required",
            ),
            InlineKeyboardButton(
                f"{'✅' if reject_reason_required else '🚫'} 拒绝原因",
                callback_data="publish:toggle_reject_reason_required",
            ),
        ],
        [
            InlineKeyboardButton(
                f"{'✅' if comment_forward_enabled else '🚫'} 评论并转发",
                callback_data="publish:toggle_comment_forward",
            ),
            InlineKeyboardButton(
                "📨 转发频道",
                callback_data="publish:forward_channel",
            ),
        ],
        [        
            InlineKeyboardButton("🔘 评论底部按钮设置", callback_data="publish:comment_buttons"),
            InlineKeyboardButton(
                f"{'✅' if bottom_comment_buttons_enabled else '🚫'} 显示评论底部按钮",
                callback_data="publish:toggle_bottom_comment_buttons",
            )
        ],
        [
            InlineKeyboardButton(
                f"{'✅' if continuous_submission_enabled else '🚫'} 连续投稿",
                callback_data="publish:toggle_continuous_submission",
            ),
            # InlineKeyboardButton(
            #     f"{'✅' if continuous_submission_enabled else '🚫'} 提取历史报告",
            #     callback_data="publish:toggle_continuous_submission",
            # )
        ],
        [   
            InlineKeyboardButton(
            f"{'✅' if report_link_enabled else '🚫'} 生成报告链接",
            callback_data="publish:toggle_report_link",
            ),
            InlineKeyboardButton(
                    "📛 用户名报告迁移",
                     callback_data="publish:report_username_migrate",
                 ),
         ],
        [
            InlineKeyboardButton(
                f"{'✅' if channel_post_write_report_enabled else '🚫'} 频道发帖写报告",
                callback_data="publish:toggle_channel_post_write_report",
            ),
        ],
        [InlineKeyboardButton(
            "🔄 一键迁移历史评论到当前转发频道(防止转发频道炸了)",
            callback_data="publish:migrate_forward_comments",
        )],
        [InlineKeyboardButton(
            "🔗 关联已克隆历史主帖到当前发布频道",
            callback_data="publish:migrate_history_posts",
        )],
        [InlineKeyboardButton("⬅️ 返回", callback_data="start:back")]
    ]
    # 去掉主机器限制
    # if _is_master_runtime_bot():
        # This management entry is deliberately visible only in the master bot.
    rows.insert(
        5,
        [InlineKeyboardButton("📚 收录展示设置", callback_data="publish:collection_display_settings")],
    )
    
    return InlineKeyboardMarkup(rows)


def _submission_targets_text(config: dict) -> str:
    targets = _submission_targets(config)
    lines = [
        "📚 投稿频道规则",
        "管理员发起投稿时，可先选择要发布到哪个启用的频道；其余投稿、审核和发送流程保持不变。",
        "",
        f"当前：{len(targets)} / {MAX_SUBMISSION_TARGETS} 个频道规则",
    ]
    if not targets:
        lines.append("\n暂未设置额外投稿频道，管理员将继续使用主发布频道。")
    else:
        lines.append("")
        for target in targets:
            lines.append(
                f"{'✅' if target['enabled'] else '🚫'} #{target['id']} "
                f"{html.escape(target['name'])} · <code>{target['channel_id']}</code>"
            )
    return "\n".join(lines)


def _submission_targets_keyboard(config: dict) -> InlineKeyboardMarkup:
    targets = _submission_targets(config)
    rows = [
        [InlineKeyboardButton(
            f"⚙️ #{target['id']} {target['name'][:35]}",
            callback_data=f"publish:submission_target_open:{target['id']}",
        )]
        for target in targets
    ]
    if len(targets) < MAX_SUBMISSION_TARGETS:
        rows.append([InlineKeyboardButton("➕ 新增投稿频道", callback_data="publish:submission_target_add")])
    # This manager is opened from the top-level 投稿配置 selector, not from a
    # single profile's channel settings. Return there so users do not land in
    # whichever profile happened to be open previously.
    rows.append([InlineKeyboardButton("⬅️ 返回投稿配置", callback_data="publish:publishset")])
    return InlineKeyboardMarkup(rows)


def _submission_target_detail_text(target: dict) -> str:
    return "\n".join([
        f"📚 投稿频道规则 #{target['id']}",
        f"名称：{html.escape(target['name'])}",
        f"发布频道：<code>{target['channel_id']}</code>",
        f"状态：{'✅ 启用' if target['enabled'] else '🚫 停用'}",
        "",
        "启用后，管理员点击“我要投稿”会看到该频道的选择项。",
    ])


def _submission_target_detail_keyboard(target: dict) -> InlineKeyboardMarkup:
    target_id = target["id"]
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(
            f"{'✅' if target['enabled'] else '🚫'} 启用此频道",
            callback_data=f"publish:submission_target_toggle:{target_id}",
        )],
        [
            InlineKeyboardButton("✏️ 修改名称", callback_data=f"publish:submission_target_edit_name:{target_id}"),
            InlineKeyboardButton("✏️ 修改频道", callback_data=f"publish:submission_target_edit_channel:{target_id}"),
        ],
        [InlineKeyboardButton("🗑 删除此频道", callback_data=f"publish:submission_target_delete:{target_id}")],
        [InlineKeyboardButton("⬅️ 返回频道规则", callback_data="publish:submission_targets")],
    ])


def _submission_target_selection_keyboard(targets: list[dict]) -> InlineKeyboardMarkup:
    rows = [[InlineKeyboardButton(
        f"📢 {target['name'][:35]}",
        callback_data=f"publish:submission_target_choose:{target['id']}",
    )] for target in targets if target.get("enabled")]
    rows.append([InlineKeyboardButton("⬅️ 返回", callback_data="start:back")])
    return InlineKeyboardMarkup(rows)


def _bot_publish_rule_fields(config: dict) -> list[str]:
    raw = config.get("bot_publish_rule_fields", []) if isinstance(config, dict) else []
    if isinstance(raw, str):
        raw = re.split(r"[,，、\n]+", raw)
    if not isinstance(raw, list):
        return []
    fields = []
    seen = set()
    for raw_field in raw:
        field = str(raw_field or "").strip().rstrip("：:")[:30]
        key = field.lower()
        if field and key not in seen:
            fields.append(field)
            seen.add(key)
    return fields[:20]


def _apply_bot_publish_rule(text: str, config: dict) -> Optional[str]:
    """Keep configured field lines for administrator bot submissions.

    Besides the plain ``字段：内容`` form, accept the decorated formats that
    administrators commonly paste from channel posts, such as
    ``🍃艺名 #玩具`` and ``📡联系：@username``.  The saved output is normalized
    to the configured field name and a full-width colon.
    """
    if not bool(config.get("bot_publish_rule_enabled", False)):
        return None
    fields = _bot_publish_rule_fields(config)
    if not fields:
        return None

    kept = []
    for line in str(text or "").splitlines():
        for field in fields:
            # ``\W`` accepts decorative emoji/punctuation before a label but
            # does not consume Chinese/Latin label text.  Copied channel
            # templates often prefix values with ``#``; colon remains the
            # canonical input format.
            pattern = (
                rf"^\s*[\W_]*{re.escape(field)}[\s\]】）)]*"
                rf"(?:[：:]\s*(?P<colon_value>.+?)|(?P<hash_value>[#＃]\s*.+?))\s*$"
            )
            match = re.match(pattern, line, flags=re.IGNORECASE)
            if match:
                # In ``艺名 #玩具``, the hash belongs to the value (rather
                # than being discarded as punctuation), so tag-based search
                # and display remain unchanged after publication.
                value = match.group("colon_value") or match.group("hash_value")
                kept.append(f"{field}：{value.strip()}")
                break
    return "\n".join(kept) if kept else None


def _bot_publish_rule_text(config: dict) -> str:
    fields = _bot_publish_rule_fields(config)
    return "\n".join([
        "🤖 机器人发布规则",
        f"状态：{'✅ 开启' if config.get('bot_publish_rule_enabled', False) else '🚫 关闭'}",
        f"保留字段：{html.escape('、'.join(fields) if fields else '未设置')}",
        "",
        "开启后，管理员通过机器人投稿到本频道时，会在格式化后仅保留匹配的“字段：内容”行。",
        "例如设置 名字、区域、电报号 后，仅会保留这些字段的内容。",
    ])


def _bot_publish_rule_keyboard(config: dict) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(
            f"{'✅' if config.get('bot_publish_rule_enabled', False) else '🚫'} 启用规则",
            callback_data="publish:bot_publish_rule_toggle",
        )],
        [InlineKeyboardButton("✏️ 设置保留字段", callback_data="publish:bot_publish_rule_fields")],
        [InlineKeyboardButton("⬅️ 返回频道设置", callback_data="publish:channel")],
    ])


def publish_channel_keyboard(config: dict):
    backup_channel_id = _backup_channel_id(config)
    backup_channel_2_id = _backup_channel_2_id(config)
    rows = [
        [InlineKeyboardButton("📚 投稿频道规则", callback_data="publish:submission_targets")],
        [InlineKeyboardButton("🤖 机器人发布规则", callback_data="publish:bot_publish_rule")],
        [InlineKeyboardButton("✏️ 修改主频道", callback_data="publish:set_channel")],
        [InlineKeyboardButton(
            "✏️ 设置备用频道" if backup_channel_id is None else "✏️ 修改备用频道",
            callback_data="publish:set_backup_channel",
        )],
        [InlineKeyboardButton(
            "✏️ 设置备用频道 2" if backup_channel_2_id is None else "✏️ 修改备用频道 2",
            callback_data="publish:set_backup_channel_2",
        )],
    ]
    if backup_channel_id is not None:
        rows.append([InlineKeyboardButton(
            "🚨 备用频道升为主频道",
            callback_data="publish:promote_backup_channel",
        )])
        rows.append([InlineKeyboardButton("🗑 清除备用频道", callback_data="publish:clear_backup_channel")])
    if backup_channel_2_id is not None:
        rows.append([InlineKeyboardButton(
            "🚨 备用频道 2 升为主频道",
            callback_data="publish:promote_backup_channel_2",
        )])
        rows.append([InlineKeyboardButton("🗑 清除备用频道 2", callback_data="publish:clear_backup_channel_2")])
    if backup_channel_id is not None or backup_channel_2_id is not None:
        rows.append([InlineKeyboardButton(
            f"备用同步方式：{_backup_transport_label(config)}",
            callback_data="publish:backup_transport_toggle",
        )])
        if _backup_channel_use_telethon(config):
            rows.append([InlineKeyboardButton(
                f"📡 监听协议号：{_backup_channel_listen_session(config) or '未选择'}",
                callback_data="publish:backup_transport_listen_session",
            )])
            rows.append([InlineKeyboardButton(
                f"📤 转发协议号：{_backup_channel_forward_session(config) or '未选择'}",
                callback_data="publish:backup_transport_forward_session",
            )])
    rows.append([InlineKeyboardButton("⬅️ 返回", callback_data="publish:back")])
    return InlineKeyboardMarkup(rows)


def publish_review_keyboard(enabled):
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton(
                f"{'✅ 已开启' if enabled else '❌ 已关闭'}",
                callback_data="publish:toggle_review"
            )
        ],
        [InlineKeyboardButton("⬅️ 返回", callback_data="publish:back")]
    ])


def publish_limit_keyboard(limit):
    text = "♾ 不限制" if limit <= 0 else str(limit)

    return InlineKeyboardMarkup([
        [InlineKeyboardButton(f"当前：{text}", callback_data="noop")],
        [InlineKeyboardButton("✏️ 修改上限", callback_data="publish:set_limit")],
        [InlineKeyboardButton("🚫 不限制", callback_data="publish:unlimit")],
        [InlineKeyboardButton("⬅️ 返回", callback_data="publish:back")]
    ])


def publish_ads_keyboard(enabled):
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton(
                f"{'✅ 已启用' if enabled else '❌ 已禁用'}",
                callback_data="publish:toggle_ads"
            )
        ],
        [InlineKeyboardButton("➕ 添加广告", callback_data="publish:add_ad")],
        [InlineKeyboardButton("📝 编辑广告", callback_data="publish:edit_ad")],
        [InlineKeyboardButton("🗑 删除广告", callback_data="publish:delete_ad")],
        [InlineKeyboardButton("📋 广告列表", callback_data="publish:list_ad")],
        [InlineKeyboardButton("⬅️ 返回", callback_data="publish:back")]
    ])


# =========================
# 回调处理
# =========================

async def _handle_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):

    query = update.callback_query
    if not query or not query.data:
        return

    if not query.data.startswith("publish:"):
        return

    root_config = load_publish_registry()
    action = query.data.split(":")[1]
    parts = query.data.split(":")

    if action == "publishset":
        if not has_admin_permission(context, query.from_user.id, "submission_config"):
            return await query.answer("你没有投稿配置权限。", show_alert=True)
        context.user_data.pop(PUBLISH_SETTINGS_PROFILE_KEY, None)
        await query.answer()
        return await query.edit_message_text(
            _publish_profile_selector_text(root_config),
            reply_markup=_publish_profile_selector_keyboard(root_config),
        )

    if action == "profile_open":
        if not has_admin_permission(context, query.from_user.id, "submission_config"):
            return await query.answer("你没有投稿配置权限。", show_alert=True)
        try:
            profile_id = int(parts[2])
        except (IndexError, ValueError):
            return await query.answer("投稿频道参数无效。", show_alert=True)
        if not _find_submission_target(root_config, profile_id):
            return await query.answer("投稿频道不存在或已删除。", show_alert=True)
        context.user_data[PUBLISH_SETTINGS_PROFILE_KEY] = profile_id
        config = load_publish_profile(profile_id)
        await query.answer()
        return await query.edit_message_text(
            f"⚙️ 投稿配置 · {html.escape(_find_submission_target(root_config, profile_id)['name'])}",
            reply_markup=publish_setting_keyboard(config),
            parse_mode="HTML",
        )

    root_actions = {"submission_targets", "submission_target_add", "submission_target_open", "submission_target_toggle", "submission_target_edit_name", "submission_target_edit_channel", "submission_target_delete", "submission_target_choose", "publish"}
    profile_id = context.user_data.get(PUBLISH_SETTINGS_PROFILE_KEY)
    config = root_config if action in root_actions else (
        load_publish_profile(profile_id)
        if profile_id
        else load_default_publish_profile(root_config)
    )
    channel_id = config.get("channel_id")

    if action in {"user_mark_open", "user_mark_toggle", "user_mark_confirm", "user_mark_reset"}:
        return await _handle_user_mark_callback(query, context, config)

    if action in {"review_approve", "review_reject", "review_reject_cancel"}:
        return await _handle_review_callback(query, context, config)

    if action == "comment":
        return await _start_comment_submission(query, context, config)

    if action == "group_keyword_page":
        if len(parts) != 4:
            return await query.answer("查询分页参数无效。", show_alert=True)
        state = _get_group_keyword_reply_results(parts[2])
        if not state:
            return await query.answer("查询结果已过期，请重新发送关键词。", show_alert=True)
        try:
            requested_page = int(parts[3])
        except (TypeError, ValueError):
            return await query.answer("页码无效。", show_alert=True)
        text, markup = _group_keyword_reply_payload(parts[2], state, requested_page)
        await query.answer()
        return await query.edit_message_text(
            text,
            parse_mode="HTML",
            reply_markup=markup,
            disable_web_page_preview=True,
        )

    if action == "report_posts":
        parts = query.data.split(":")
        if len(parts) != 4:
            return await query.answer("关联帖子参数无效。", show_alert=True)
        try:
            page = int(parts[3])
        except ValueError:
            page = 1
        report = _get_comment_report(parts[2])
        if not report:
            return await query.answer("该报告不存在或已过期。", show_alert=True)
        text, markup = _report_posts_view(parts[2], report, page)
        await query.answer()
        return await query.edit_message_text(
            text,
            reply_markup=markup,
            disable_web_page_preview=True,
        )

    if action == "report_page":
        parts = query.data.split(":")
        if len(parts) != 4:
            return await query.answer("报告分页参数无效。", show_alert=True)
        try:
            page = int(parts[3])
        except ValueError:
            page = 1
        report = _get_comment_report(parts[2])
        if not report:
            return await query.answer("该报告不存在或已过期。", show_alert=True)
        text, markup = _report_list_view(parts[2], report, page)
        await query.answer()
        return await query.edit_message_text(text, reply_markup=markup, disable_web_page_preview=True)

    if action == "report_detail":
        parts = query.data.split(":")
        if len(parts) != 5:
            return await query.answer("报告详情参数无效。", show_alert=True)
        report = _get_comment_report(parts[2])
        try:
            page, index = int(parts[3]), int(parts[4])
        except ValueError:
            page, index = 1, -1
        detail_text, detail_markup = _report_comment_detail_view(
            parts[2],
            report,
            page,
            index,
            can_manage=bool(query.from_user and _can_manage_report_comments(context, query.from_user.id)),
        )
        if not detail_text:
            return await query.answer("该评论不存在或已清理。", show_alert=True)
        await query.answer()
        return await query.edit_message_text(
            detail_text,
            reply_markup=detail_markup,
            disable_web_page_preview=True,
        )

    if action in {"rce", "rcd"}:
        parts = query.data.split(":")
        if len(parts) != 5:
            return await query.answer("报告评论参数无效。", show_alert=True)
        if not query.from_user or not _can_manage_report_comments(context, query.from_user.id):
            return await query.answer("仅管理员可以编辑或删除评论。", show_alert=True)
        report_id = parts[2]
        try:
            page, index = int(parts[3]), int(parts[4])
        except ValueError:
            return await query.answer("报告评论参数无效。", show_alert=True)
        data = _load_comment_reports()
        resolved_id = _resolve_report_id(data, report_id)
        report = data.get("reports", {}).get(resolved_id)
        comments = report.get("comments", []) if isinstance(report, dict) else []
        if not isinstance(comments, list) or index < 0 or index >= len(comments):
            return await query.answer("该评论不存在或已清理。", show_alert=True)

        if action == "rce":
            context.user_data[REPORT_COMMENT_EDIT_KEY] = {
                "report_id": report_id,
                "page": page,
                "index": index,
                "chat_id": query.message.chat_id if query.message else None,
                "message_id": query.message.message_id if query.message else None,
            }
            await query.answer()
            return await query.edit_message_text(
                "✏️ 请发送新的评论内容。\n\n"
                "只会修改评论正文；作者、日期、转发消息等其他信息保持不变。\n"
                "发送“取消”可放弃修改。"
            )

        deleted_comment = comments[index]
        deleted, untracked, failed = await _sync_report_comment_deletion(
            context,
            deleted_comment,
        )

        # Remove the entry from the report even if a Telegram copy could not be
        # removed (for example, the bot lost delete permission).  The durable
        # tombstone prevents report backfill from resurrecting it; the callback
        # result tells the administrator exactly when a manual cleanup remains.
        comments.pop(index)
        _mark_report_comment_deleted(report, deleted_comment)
        data["reports"][resolved_id] = report
        _save_comment_reports(data)

        result = f"✅ 评论已删除，并清理了 {deleted} 个 Telegram 位置。"
        if untracked:
            result += f" {untracked} 个历史位置未保存消息定位，无法删除。"
        if failed:
            result += f" ⚠️ {failed} 个位置删除失败，请检查机器人删除消息权限。"
        text, markup = _report_list_view(report_id, report, page)
        await query.answer(result, show_alert=bool(failed))
        return await query.edit_message_text(
            text,
            reply_markup=markup,
            disable_web_page_preview=True,
        )

    if action == "checkin_view":
        parts = query.data.split(":")
        if len(parts) != 4:
            return await query.answer("帖子参数无效。", show_alert=True)
        channel_id = _as_int(parts[2])
        message_id = _as_int(parts[3])
        if channel_id is None or message_id is None:
            return await query.answer("帖子参数无效。", show_alert=True)
        try:
            await context.bot.copy_message(
                chat_id=query.message.chat_id,
                from_chat_id=channel_id,
                message_id=message_id,
            )
            return await query.answer("已发送帖子内容。")
        except Exception as exc:
            print(f"在线帖子查看失败 channel={channel_id}/{message_id}: {exc}")
            return await query.answer("暂时无法读取该帖子，请确认机器人可访问主频道。", show_alert=True)

    if action == "keyword_post_delete":
        if not has_admin_permission(context, query.from_user.id, "submission_config"):
            return await query.answer("你没有删除收录信息的权限。", show_alert=True)
        if len(parts) != 4:
            return await query.answer("删除参数无效。", show_alert=True)
        channel_message_id = _as_int(parts[3])
        indexed_channel_id = _as_int(parts[2])
        if indexed_channel_id is None or channel_message_id is None or channel_message_id <= 0:
            return await query.answer("删除参数无效。", show_alert=True)

        removed = _remove_post_collection(indexed_channel_id, channel_message_id)
        # If this result came from a multi-result search, remove both its main
        # and backup display routes before returning to that list.
        routes = (context.user_data or {}).get(KEYWORD_POST_RESULTS_KEY, [])
        if isinstance(routes, list):
            remaining_routes = []
            for route in routes:
                if not isinstance(route, dict):
                    continue
                route_channel_id = _as_int(route.get("source_channel_id"))
                route_message_id = _as_int(route.get("source_message_id"))
                if route_channel_id is None:
                    route_channel_id = _as_int(route.get("channel_id"))
                if route_message_id is None:
                    route_message_id = _as_int(route.get("channel_message_id"))
                if (route_channel_id, route_message_id) != (
                    indexed_channel_id,
                    channel_message_id,
                ):
                    remaining_routes.append(route)
            context.user_data[KEYWORD_POST_RESULTS_KEY] = remaining_routes

        details = []
        if removed["keyword_records"]:
            details.append(f"关键词 {removed['keyword_records']} 条")
        if removed["checkin_post"]:
            details.append("签到记录")
        if removed["comment_mapping"]:
            details.append("评论映射")
        if removed["backup_mapping"]:
            details.append("备用帖映射")
        if removed["report_subjects"]:
            details.append("报告收录字段")
        detail_text = "、".join(details) or "没有找到仍需清理的本地记录"
        await query.answer("✅ 收录信息已删除。")
        try:
            return await query.edit_message_text(
                f"✅ 已删除消息 ID {channel_message_id} 的收录信息。\n"
                f"已清理：{detail_text}。\n\n"
                "频道原帖和已发布的评论不会被删除；关键词查询、群关键词回复和签到将不再使用此帖。",
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("⬅️ 返回搜索结果", callback_data="publish:keyword_post_return")
                ]]),
            )
        except Exception as exc:
            print(f"删除帖子收录信息后的提示更新失败: {exc}")
            return

    if action == "keyword_post_search":
        context.user_data[KEYWORD_POST_SEARCH_INPUT_KEY] = True
        context.user_data.pop(KEYWORD_POST_RESULTS_KEY, None)
        context.user_data.pop(KEYWORD_POST_RESULTS_PAGE_KEY, None)
        await query.answer()
        # Keep the original start/menu page untouched. The search prompt is a
        # separate message, so cancelling naturally returns the user to it.
        return await query.message.reply_text(
            "🔎 请输入需要查询的收录老师 联系方式 标签 区域 类型 关键词，例如：悠悠 或 @×××× 以及 普陀 嫩妹之类的关键词 \n"
            "发送“取消”或点击下方按钮可退出查询。",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("❌ 取消查询", callback_data="publish:keyword_post_search_cancel")]
            ]),
        )

    if action == "keyword_post_return":
        routes = (context.user_data or {}).get(KEYWORD_POST_RESULTS_KEY, [])
        page = (context.user_data or {}).get(KEYWORD_POST_RESULTS_PAGE_KEY, 1)
        await query.answer()
        if isinstance(routes, list) and routes:
            _visible_routes, page, pages, _start = _keyword_result_page(routes, page)
            context.user_data[KEYWORD_POST_RESULTS_PAGE_KEY] = page
            return await query.edit_message_text(
                f"找到 {len(routes)} 个对应帖子，请选择要查看的帖子（第 {page}/{pages} 页）：",
                reply_markup=_keyword_post_results_keyboard(routes, page),
            )
        context.user_data[KEYWORD_POST_SEARCH_INPUT_KEY] = True
        return await query.edit_message_text(
            "🔎 请输入要查询的收录关键词，例如：悠悠 或 @youyouabc。\n"
            "发送“取消”可退出查询。",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("❌ 取消查询", callback_data="publish:keyword_post_search_cancel")]
            ]),
        )

    if action == "keyword_post_page":
        routes = (context.user_data or {}).get(KEYWORD_POST_RESULTS_KEY, [])
        try:
            requested_page = int(query.data.rsplit(":", 1)[1])
        except (TypeError, ValueError):
            return await query.answer("页码无效。", show_alert=True)
        if not isinstance(routes, list) or not routes:
            return await query.answer("关键词结果已失效，请重新搜索。", show_alert=True)
        _visible_routes, page, pages, _start = _keyword_result_page(routes, requested_page)
        context.user_data[KEYWORD_POST_RESULTS_PAGE_KEY] = page
        await query.answer()
        return await query.edit_message_text(
            f"找到 {len(routes)} 个对应帖子，请选择要查看的帖子（第 {page}/{pages} 页）：",
            reply_markup=_keyword_post_results_keyboard(routes, page),
        )

    if action == "keyword_page":
        routes = (context.user_data or {}).get(KEYWORD_RESULTS_KEY, [])
        try:
            requested_page = int(query.data.rsplit(":", 1)[1])
        except (TypeError, ValueError):
            return await query.answer("页码无效。", show_alert=True)
        if not isinstance(routes, list) or not routes:
            return await query.answer("关键词结果已失效，请重新搜索。", show_alert=True)
        _visible_routes, page, pages, _start = _keyword_result_page(routes, requested_page)
        context.user_data[KEYWORD_RESULTS_PAGE_KEY] = page
        await query.answer()
        return await query.edit_message_text(
            f"找到 {len(routes)} 个收录帖子，请选择（第 {page}/{pages} 页）：",
            reply_markup=_keyword_submission_results_keyboard(routes, page),
        )

    if action == "keyword_post_search_cancel":
        context.user_data.pop(KEYWORD_POST_SEARCH_INPUT_KEY, None)
        context.user_data.pop(KEYWORD_POST_RESULTS_KEY, None)
        context.user_data.pop(KEYWORD_POST_RESULTS_PAGE_KEY, None)
        await query.answer("已取消查询。")
        # The prompt was sent as a separate message, so deleting it exposes
        # the untouched start/menu page directly underneath.
        try:
            return await query.message.delete()
        except Exception:
            return await query.edit_message_text("已取消帖子关键词查询。")

    if action == "keyword_post_pick":
        results = (context.user_data or {}).get(KEYWORD_POST_RESULTS_KEY, [])
        try:
            result_index = int(query.data.split(":", 2)[2])
            route = results[result_index]
        except (ValueError, IndexError, TypeError):
            return await query.answer("关键词结果已失效，请重新搜索。", show_alert=True)
        context.user_data[KEYWORD_POST_SEARCH_INPUT_KEY] = True
        show_delete_button = has_admin_permission(
            context,
            query.from_user.id,
            "submission_config",
        )
        await query.answer()
        await _send_keyword_post_result(
            query.message,
            context,
            route,
            show_delete_button=show_delete_button,
        )
        try:
            return await query.edit_message_text("✅ 已发送对应帖子。")
        except Exception:
            return

    if action == "keyword_submit_mode":
        mode = query.data.split(":", 2)[2] if len(query.data.split(":", 2)) == 3 else ""
        if mode not in {"anonymous", "real"}:
            return await query.answer("投稿方式无效。", show_alert=True)
        if not isinstance(context.user_data.get(COMMENT_TARGET_KEY), dict):
            return await query.answer("选中的帖子已失效，请重新查询。", show_alert=True)
        anonymous = mode == "anonymous"
        context.user_data["post_no_name"] = anonymous
        context.user_data["waiting_post"] = True
        await query.answer("已选择匿名投稿。" if anonymous else "已选择实名投稿。")
        return await query.edit_message_text(
            f"{'🙈 匿名投稿' if anonymous else '👤 实名投稿'}已开启。\n\n"
            "请发送投稿内容，审核通过后会评论到选中的帖子下，并发布到转发频道。",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("⬅️ 取消", callback_data="start:back")]
            ]),
        )

    if action == "keyword_pick":
        results = (context.user_data or {}).get(KEYWORD_RESULTS_KEY, [])
        try:
            result_index = int(query.data.split(":", 2)[2])
            route = results[result_index]
        except (ValueError, IndexError, TypeError):
            return await query.answer("关键词结果已失效，请重新搜索。", show_alert=True)
        context.user_data.pop(KEYWORD_RESULTS_KEY, None)
        context.user_data.pop(KEYWORD_RESULTS_PAGE_KEY, None)
        context.user_data.pop(KEYWORD_INPUT_KEY, None)
        context.user_data[COMMENT_TARGET_KEY] = {
            "channel_id": route["channel_id"],
            "message_id": route["channel_message_id"],
        }
        context.user_data["waiting_post"] = False
        link = await _route_message_link(context, route)
        await query.answer()
        return await query.edit_message_text(
            f"✅ 已选择 {route.get('label', '关键词')}：{route.get('raw', route.get('key'))}。\n"
            "请选择匿名投稿或实名投稿，选择后才会开始输入投稿内容。",
            reply_markup=_keyword_submission_mode_keyboard(route, link),
        )

    # All remaining actions below are publishing configuration actions.  Do not
    # rely on the hidden start-menu button: callbacks can be forged manually.
    public_actions = {"publish", "channel_message", "checkin_view", "keyword_post_search", "keyword_post_search_cancel", "keyword_post_return", "keyword_submit_mode", "bottle_prev", "bottle_next", "accept_friend", "reject_friend", "back"}
    if action not in public_actions and not has_admin_permission(
        context, query.from_user.id, "submission_config"
    ):
        return await query.answer("你没有投稿配置权限。", show_alert=True)

    await query.answer()

    if action == "submission_reward":
        return await query.edit_message_text(
            _submission_reward_settings_text(config),
            reply_markup=_submission_reward_settings_keyboard(config),
        )

    if action == "toggle_submission_reward":
        config["submission_reward_enabled"] = not bool(
            config.get("submission_reward_enabled", False)
        )
        save_publish_config(config)
        return await query.edit_message_text(
            _submission_reward_settings_text(config),
            reply_markup=_submission_reward_settings_keyboard(config),
        )

    if action in {"set_submission_reward_anonymous", "set_submission_reward_real"}:
        field = (
            "submission_reward_anonymous_points"
            if action == "set_submission_reward_anonymous"
            else "submission_reward_real_points"
        )
        label = "匿名" if field == "submission_reward_anonymous_points" else "实名"
        context.user_data["submission_reward_points_field"] = field
        return await query.edit_message_text(
            f"请输入{label}评论审核通过后的奖励积分。\n"
            f"请输入 0 到 {SUBMISSION_REWARD_POINTS_MAX} 的整数；0 表示不奖励。",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("⬅️ 返回奖励设置", callback_data="publish:submission_reward")]
            ]),
        )

    if action == "set_submission_reward_group":
        context.user_data["waiting_submission_reward_group_id"] = True
        return await query.edit_message_text(
            "请输入用于添加积分的群 ID，例如：-1001234567890。\n\n"
            "机器人必须能访问该群；保存时会自动读取并展示群标题。",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("⬅️ 返回奖励设置", callback_data="publish:submission_reward")]
            ]),
        )

    if action == "clear_submission_reward_group":
        config["submission_reward_group_id"] = None
        config["submission_reward_group_title"] = ""
        save_publish_config(config)
        return await query.edit_message_text(
            _submission_reward_settings_text(config),
            reply_markup=_submission_reward_settings_keyboard(config),
        )

    if action == "toggle_template_publish":
        config["template_publish_enabled"] = not bool(config.get("template_publish_enabled", False))
        save_publish_config(config)
        return await query.edit_message_text(
            f"模板发布已{'开启' if config['template_publish_enabled'] else '关闭'}。",
            reply_markup=publish_setting_keyboard(config),
        )

    if action == "template_settings":
        return await query.edit_message_text(
            _template_settings_text(config),
            reply_markup=_template_settings_keyboard(config),
        )

    if action == "template_add":
        next_id = max((int(item.get("id", 0) or 0) for item in _publish_templates(config)), default=0) + 1
        context.user_data[TEMPLATE_DRAFT_KEY] = {
            "id": next_id,
            "step": "name",
            "format": "plain",
            "buttons": [],
            "button_columns": 1,
            "is_new": True,
        }
        return await query.edit_message_text(
            "请输入模板名称，例如：招聘发布。\n发送“取消”可放弃添加。"
        )

    if action == "template_format":
        draft = context.user_data.get(TEMPLATE_DRAFT_KEY)
        mode = query.data.split(":", 2)[2] if len(query.data.split(":", 2)) == 3 else ""
        if not isinstance(draft, dict) or mode not in {"plain", "html"}:
            return await query.answer("模板草稿已失效，请重新添加。", show_alert=True)

        # The body was received before this choice.  PTB exposes its original
        # Telegram entities as ``text_html``; use that representation only
        # when HTML was selected so bold/italic/link formatting is retained.
        if draft.get("body_plain") is not None:
            draft["text"] = (
                draft.get("body_html", draft["body_plain"])
                if mode == "html"
                else draft["body_plain"]
            )
            draft.pop("body_plain", None)
            draft.pop("body_html", None)
        draft["format"] = mode

        next_step = draft.pop("after_format_step", "buttons")
        if next_step == "edit_menu":
            draft["step"] = "edit_menu"
            return await query.edit_message_text(
                "请选择继续修改的项目，或保存修改：",
                reply_markup=_template_edit_keyboard(draft),
            )

        draft["step"] = "buttons"
        return await query.edit_message_text(
            "请输入文本超链接，每行一个：\n"
            "按钮文字 | https://example.com\n\n"
            "没有超链接请发送“无”。按钮文字和链接都可使用 {键名}。"
        )

    if action == "template_save":
        draft = context.user_data.get(TEMPLATE_DRAFT_KEY)
        if not isinstance(draft, dict) or not draft.get("name") or not draft.get("text"):
            return await query.answer("模板草稿不完整，请重新添加。", show_alert=True)
        if draft.get("step") not in {"confirm", "edit_menu"}:
            return await query.answer("请先完成当前编辑项目。", show_alert=True)
        templates = _publish_templates(config)
        templates = [item for item in templates if int(item.get("id", 0) or 0) != int(draft["id"])]
        templates.append({
            "id": int(draft["id"]),
            "name": str(draft["name"])[:50],
            "text": str(draft["text"]),
            "format": str(draft.get("format") or "plain"),
            "buttons": list(draft.get("buttons") or []),
            "button_columns": _template_button_columns(draft),
        })
        config["publish_templates"] = templates
        save_publish_config(config)
        context.user_data.pop(TEMPLATE_DRAFT_KEY, None)
        return await query.edit_message_text(
            "✅ 模板已保存。\n\n" + _template_settings_text(config),
            reply_markup=_template_settings_keyboard(config),
        )

    if action == "template_cancel":
        # Adding/editing a template belongs to the template-settings screen,
        # while cancelling an actual template *publication* must return to the
        # template picker the user came from.
        had_publish_flow = isinstance(context.user_data.get(TEMPLATE_FLOW_KEY), dict)
        context.user_data.pop(TEMPLATE_DRAFT_KEY, None)
        context.user_data.pop(TEMPLATE_FLOW_KEY, None)
        if had_publish_flow:
            return await query.edit_message_text(
                "已取消本次模板发布，请重新选择模板：",
                reply_markup=_template_publish_keyboard(config),
            )
        return await query.edit_message_text(
            _template_settings_text(config),
            reply_markup=_template_settings_keyboard(config),
        )

    if action == "template_view":
        try:
            template_id = int(query.data.split(":", 2)[2])
        except (ValueError, IndexError):
            return await query.answer("模板数据无效。", show_alert=True)
        template = _template_by_id(config, template_id)
        if not template:
            return await query.answer("模板不存在。", show_alert=True)
        return await query.edit_message_text(
            _template_detail_text(template),
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("✏️ 编辑模板", callback_data=f"publish:template_edit:{template_id}")],
                [InlineKeyboardButton("🗑 删除模板", callback_data=f"publish:template_delete:{template_id}")],
                [InlineKeyboardButton("⬅️ 返回模板列表", callback_data="publish:template_settings")],
            ]),
        )

    if action == "template_edit":
        try:
            template_id = int(query.data.split(":", 2)[2])
        except (ValueError, IndexError):
            return await query.answer("模板数据无效。", show_alert=True)
        template = _template_by_id(config, template_id)
        if not template:
            return await query.answer("模板不存在。", show_alert=True)
        context.user_data[TEMPLATE_DRAFT_KEY] = {
            "id": template_id,
            "name": str(template.get("name") or ""),
            "text": str(template.get("text") or ""),
            "format": str(template.get("format") or "plain"),
            "buttons": [dict(button) for button in template.get("buttons", []) if isinstance(button, dict)],
            "button_columns": _template_button_columns(template),
            "step": "edit_menu",
            "is_new": False,
        }
        return await query.edit_message_text(
            "✏️ 编辑模板：请选择要修改的项目。",
            reply_markup=_template_edit_keyboard(context.user_data[TEMPLATE_DRAFT_KEY]),
        )

    if action == "template_edit_field":
        draft = context.user_data.get(TEMPLATE_DRAFT_KEY)
        field = query.data.split(":", 2)[2] if len(query.data.split(":", 2)) == 3 else ""
        if not isinstance(draft, dict) or draft.get("step") != "edit_menu":
            return await query.answer("编辑草稿已失效，请重新打开模板。", show_alert=True)
        prompts = {
            "name": "请输入新的模板名称（最多 50 个字符）：",
            "text": "请输入新的模板正文。发送时的粗体、斜体、链接等格式会在选择 HTML 后保留。",
            "buttons": (
                "请输入文本超链接，每行一个：\n"
                "按钮文字 | https://example.com\n\n"
                "没有超链接请发送“无”。"
            ),
            "button_columns": "请输入每行显示几个超链接（1-8）。同一行的链接会用空格隔开：",
        }
        if field == "format":
            draft["after_format_step"] = "edit_menu"
            return await query.edit_message_text("请选择文本格式：", reply_markup=_template_format_keyboard())
        if field not in prompts:
            return await query.answer("不支持的编辑项目。", show_alert=True)
        draft["step"] = f"edit_{field}"
        return await query.edit_message_text(prompts[field])

    if action == "template_delete":
        try:
            template_id = int(query.data.split(":", 2)[2])
        except (ValueError, IndexError):
            return await query.answer("模板数据无效。", show_alert=True)
        config["publish_templates"] = [
            item for item in _publish_templates(config)
            if int(item.get("id", 0) or 0) != template_id
        ]
        save_publish_config(config)
        return await query.edit_message_text(
            "✅ 模板已删除。\n\n" + _template_settings_text(config),
            reply_markup=_template_settings_keyboard(config),
        )

    if action == "template_publish":
        if not bool(config.get("template_publish_enabled", False)):
            return await query.answer("模板发布尚未开启，请先在投稿设置中开启。", show_alert=True)
        templates = _publish_templates(config)
        if not templates:
            return await query.answer("请先在模板配置中添加模板。", show_alert=True)
        return await query.edit_message_text(
            "请选择要发布的模板：",
            reply_markup=_template_publish_keyboard(config),
        )

    if action == "template_use":
        try:
            template_id = int(query.data.split(":", 2)[2])
        except (ValueError, IndexError):
            return await query.answer("模板数据无效。", show_alert=True)
        template = _template_by_id(config, template_id)
        if not template:
            return await query.answer("模板不存在。", show_alert=True)
        keys = _template_keys(template)
        context.user_data[TEMPLATE_FLOW_KEY] = {"template_id": template_id, "keys": keys, "index": 0, "values": {}}
        if not keys:
            context.user_data[TEMPLATE_FLOW_KEY]["ready"] = True
            return await query.edit_message_text(
                _template_flow_preview(template, {}),
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("✅ 确认发布", callback_data="publish:template_confirm")],
                    [InlineKeyboardButton("❌ 取消", callback_data="publish:template_cancel")],
                ]),
                parse_mode=_render_template(template, {})[2],
            )
        return await query.edit_message_text(
            f"请填写 {len(keys)} 项中的第 1 项：\n\n<b>{html.escape(keys[0])}</b>",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ 取消", callback_data="publish:template_cancel")]]),
            parse_mode="HTML",
        )

    if action == "template_confirm":
        flow = context.user_data.get(TEMPLATE_FLOW_KEY)
        if not isinstance(flow, dict) or not flow.get("ready"):
            return await query.answer("模板填写尚未完成。", show_alert=True)
        template = _template_by_id(config, int(flow.get("template_id", 0) or 0))
        channel_id_int = _as_int(config.get("channel_id"))
        if not template or channel_id_int is None:
            return await query.answer("模板或发布频道不存在。", show_alert=True)
        rendered_text, markup, parse_mode = _render_template(template, flow.get("values", {}))
        # Template publishing follows the same main-post rules as ordinary
        # admin publishing: keyword registration, comment routing and optional
        # report link creation all use the configured publish channel.
        entries = _extract_routing_keywords(SimpleNamespace(text=rendered_text, caption=None), config)
        report_id = ""
        report_url = ""
        text_to_publish = rendered_text
        if bool(config.get("comment_forward_enabled", False)) and bool(config.get("report_link_enabled", False)):
            report_id = _report_id_from_subject_entries(entries)
            report_url = await _report_deep_link(context, report_id) or ""
            if report_url:
                link_for_text = html.escape(report_url) if parse_mode == "HTML" else report_url
                text_to_publish = f"{rendered_text.rstrip()}\n\n📋 评论报告：{link_for_text}"
        try:
            published = await context.bot.send_message(
                chat_id=channel_id_int,
                text=text_to_publish,
                parse_mode=parse_mode,
                reply_markup=markup,
                disable_web_page_preview=True,
            )
            published_message_id = _published_message_id_or_scheduled(
                published, "发布模板到频道"
            )
        except Exception as exc:
            return await query.answer(f"发布失败：{str(exc)[:100]}", show_alert=True)
        if published_message_id is None:
            _queue_main_publication_follow_up(
                target_channel_id=channel_id_int,
                expected_text=text_to_publish,
                expected_message_count=1,
                report_id=report_id,
                report_url=report_url,
                keyword_entries=entries,
                mirror_to_backup=True,
                report_link_embedded=bool(report_url),
                comment_submission_link_enabled=bool(
                    config.get("comment_forward_enabled", False)
                ),
            )
            context.user_data.pop(TEMPLATE_FLOW_KEY, None)
            await query.answer("Telegram 正在排队发布模板。")
            return await query.edit_message_text(
                "✅ Telegram 已接收模板，正在排队发布；实际发出后会自动收录关键词、打卡和报告链接。",
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("⬅️ 返回首页", callback_data="start:back")]
                ]),
            )
        published_source = published
        published = SimpleNamespace(message_id=published_message_id, scheduled=False)
        if bool(config.get("comment_forward_enabled", False)):
            _mark_submission_write_report_link(
                context, channel_id_int, published.message_id
            )
        if bool(config.get("comment_forward_enabled", False)) or bool(
            config.get("collection_display_enabled", False)
        ):
            _register_post_keywords(entries, channel_id_int, published.message_id)
        _register_checkin_post(config, channel_id_int, published.message_id, entries)

        if bot_publish_rule_text and submission_kind == "main":
            _mark_bot_rule_post(context, int(target_channel_id), published.message_id)

        if report_id and report_url:
            _create_comment_report(
                channel_id_int,
                published.message_id,
                report_id,
                subject_entries=entries,
            )
        if bool(config.get("comment_forward_enabled", False)):
            await _append_comment_submission_link_to_original_post(
                context,
                published_source,
                channel_id_int,
                published.message_id,
            )
        await _mirror_main_post_to_backups(
            context,
            config,
            channel_id_int,
            published.message_id,
        )
        context.user_data.pop(TEMPLATE_FLOW_KEY, None)
        await query.answer("✅ 模板已发布。")
        return await query.edit_message_text(
            "✅ 模板已按投稿规则发布到频道。",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ 返回首页", callback_data="start:back")]]),
        )

    if action == "toggle_submission":
        config["submission_enabled"] = not bool(config.get("submission_enabled", True))
        save_publish_config(config)
        return await query.edit_message_text(
            f"投稿开关已{'开启' if config['submission_enabled'] else '关闭'}。",
            reply_markup=publish_setting_keyboard(config),
        )

    if action == "toggle_continuous_submission":
        config["continuous_submission_enabled"] = not bool(
            config.get("continuous_submission_enabled", True)
        )
        save_publish_config(config)
        mode_text = "一次投稿完成后可继续发送" if config["continuous_submission_enabled"] else "一次投稿完成后自动结束"
        return await query.edit_message_text(
            f"连续投稿已{'开启' if config['continuous_submission_enabled'] else '关闭'}。\n{mode_text}",
            reply_markup=publish_setting_keyboard(config),
        )

    if action == "custom_buttons":
        if not has_admin_permission(context, query.from_user.id, "submission_config"):
            return await query.answer("你没有投稿配置权限。", show_alert=True)

        return await query.edit_message_text(
            _custom_user_buttons_text(config),
            reply_markup=_custom_user_buttons_keyboard(config),
        )

    if action == "custom_toggle":
        if not has_admin_permission(context, query.from_user.id, "submission_config"):
            return await query.answer("你没有投稿配置权限。", show_alert=True)

        key = query.data.split(":", 2)[2] if len(query.data.split(":", 2)) == 3 else ""
        if not key:
            return await query.answer("按钮配置无效。", show_alert=True)
        current = _custom_button_visible(config, key)
        if not _set_custom_button_visible(config, key, not current):
            return await query.answer("按钮配置无效。", show_alert=True)
        save_publish_config(config)
        return await query.edit_message_text(
            _custom_user_buttons_text(config),
            reply_markup=_custom_user_buttons_keyboard(config),
        )

    if action == "toggle_random_view":
        config["random_view_enabled"] = not bool(config.get("random_view_enabled", True))
        save_publish_config(config)
        return await query.edit_message_text(
            f"随机查看开关已{'开启' if config['random_view_enabled'] else '关闭'}。",
            reply_markup=publish_setting_keyboard(config),
        )

    if action == "toggle_bottom_buttons":
        config["bottom_buttons_enabled"] = not bool(
            config.get("bottom_buttons_enabled", True)
        )
        save_publish_config(config)
        return await query.edit_message_text(
            f"发布底部按钮已{'显示' if config['bottom_buttons_enabled'] else '隐藏'}。",
            reply_markup=publish_setting_keyboard(config),
        )
        
    if action == "toggle_bottom_comment_buttons":
        config["bottom_comment_buttons_enabled"] = not bool(
            config.get("bottom_comment_buttons_enabled", True)
        )
        save_publish_config(config)
        return await query.edit_message_text(
            f"评论底部按钮已{'显示' if config['bottom_comment_buttons_enabled'] else '隐藏'}。",
            reply_markup=publish_setting_keyboard(config),
        )

    if action == "toggle_proof_required":
        config["proof_required"] = not bool(config.get("proof_required", False))
        save_publish_config(config)
        return await query.edit_message_text(
            f"审核凭证已{'开启' if config['proof_required'] else '关闭'}。"
            "开启后，普通投稿人需上传凭证才会提交审核。",
            reply_markup=publish_setting_keyboard(config),
        )

    if action == "toggle_reject_reason_required":
        config["reject_reason_required"] = not bool(
            config.get("reject_reason_required", False)
        )
        save_publish_config(config)
        return await query.edit_message_text(
            f"拒绝原因已{'开启' if config['reject_reason_required'] else '关闭'}。"
            "开启后，审核人拒绝投稿时需要填写原因。",
            reply_markup=publish_setting_keyboard(config),
        )

    if action == "toggle_comment_forward":
        config["comment_forward_enabled"] = not bool(
            config.get("comment_forward_enabled", False)
        )
        save_publish_config(config)
        return await query.edit_message_text(
            f"评论并转发已{'开启' if config['comment_forward_enabled'] else '关闭'}。"
            "开启后，管理员发布到主频道的帖子会显示评论按钮。",
            reply_markup=publish_setting_keyboard(config),
        )

    if action == "migrate_history_posts":
        target_channel_id = _as_int(config.get("channel_id"))
        if target_channel_id is None:
            return await query.answer("请先将“发布频道”设置为新的目标频道。", show_alert=True)
        if context.application.bot_data.get("history_post_migration_in_progress"):
            return await query.answer("历史主帖正在关联，请稍候。", show_alert=True)

        source_counts = _migration_source_counts(target_channel_id)
        pending = config.get("pending_history_post_migration")
        recorded_source = (
            _as_int(pending.get("old_channel_id"))
            if isinstance(pending, dict)
            and _as_int(pending.get("new_channel_id")) == target_channel_id
            else None
        )
        if recorded_source is not None and source_counts.get(recorded_source):
            return await _start_historical_post_migration(
                query, context, recorded_source, target_channel_id
            )
        if len(source_counts) == 1:
            source_channel_id = next(iter(source_counts))
            return await _start_historical_post_migration(
                query, context, source_channel_id, target_channel_id
            )
        if not source_counts:
            return await query.answer(
                "未在 history_forward_state 中找到当前新频道的消息映射。",
                show_alert=True,
            )
        await query.answer()
        return await query.edit_message_text(
            "当前新频道对应多个旧频道来源，请选择要关联的旧频道：",
            reply_markup=_migration_source_keyboard(source_counts),
        )

    if action == "migrate_history_source":
        try:
            source_channel_id = int(query.data.split(":", 2)[2])
        except (ValueError, IndexError):
            return await query.answer("旧频道数据无效。", show_alert=True)
        target_channel_id = _as_int(config.get("channel_id"))
        if target_channel_id is None:
            return await query.answer("当前发布频道无效。", show_alert=True)
        if context.application.bot_data.get("history_post_migration_in_progress"):
            return await query.answer("历史主帖正在关联，请稍候。", show_alert=True)
        return await _start_historical_post_migration(
            query, context, source_channel_id, target_channel_id
        )

    if action == "report_username_migrate":
        context.user_data[REPORT_USERNAME_MIGRATION_KEY] = {"step": "new"}
        return await query.edit_message_text(
            "📛 用户名报告迁移\n\n"
            "请先输入新的用户名，例如：@bbb。\n"
            "下一步再输入旧用户名，例如：@aaa。\n\n"
            "旧报告的评论会合并到新用户名报告下；旧链接也会自动重定向到新报告。"
        )

    if action == "migrate_forward_comments":
        target_channel_id = _as_int(config.get("forward_channel_id"))
        if target_channel_id is None:
            return await query.answer("请先设置新的转发频道。", show_alert=True)
        if context.application.bot_data.get("comment_migration_in_progress"):
            return await query.answer("历史评论正在迁移，请稍候。", show_alert=True)
        total = _count_migratable_report_comments(target_channel_id)
        if total <= 0:
            return await query.answer("没有需要迁移的已记录评论。", show_alert=True)
        context.application.bot_data["comment_migration_in_progress"] = True
        notify_chat_id = query.message.chat_id if query.message else query.from_user.id
        context.application.create_task(
            _run_comment_migration_task(context, target_channel_id, notify_chat_id),
            name=f"comment-migration:{target_channel_id}",
        )
        await query.answer("已开始迁移。", show_alert=False)
        return await query.edit_message_text(
            f"🔄 正在迁移 {total} 条历史评论到新转发频道：{target_channel_id}\n"
            "完成后会向你发送结果，报告链接会自动改为定位新频道。"
        )

    if action == "toggle_report_link":
        config["report_link_enabled"] = not bool(config.get("report_link_enabled", False))
        save_publish_config(config)
        note = "管理员发布主频道帖子时会附加“查看报告”链接；评论审核通过并转发后会收录到报告。"
        if not bool(config.get("comment_forward_enabled", False)):
            note += "\n⚠️ 请同时开启“评论并转发”。"
        return await query.edit_message_text(
            f"报告链接已{'开启' if config['report_link_enabled'] else '关闭'}。\n{note}",
            reply_markup=publish_setting_keyboard(config),
        )

    if action == "toggle_channel_post_write_report":
        config["channel_post_write_report_enabled"] = not bool(
            config.get("channel_post_write_report_enabled", False)
        )
        save_publish_config(config)
        note = (
            "直接在发布频道发送新帖子时，机器人会在帖子底部追加“✍️ 写报告”入口。"
        )
        if not bool(config.get("comment_forward_enabled", False)):
            note += "\n⚠️ 还需要开启“评论并转发”，用户才能提交报告。"
        return await query.edit_message_text(
            f"频道发帖写报告已{'开启' if config['channel_post_write_report_enabled'] else '关闭'}。\n{note}",
            reply_markup=publish_setting_keyboard(config),
        )

    if action == "group_keyword_reply":
        return await query.edit_message_text(
            _group_keyword_reply_settings_text(config),
            reply_markup=_group_keyword_reply_settings_keyboard(config),
        )

    if action == "toggle_group_keyword_reply":
        config["keyword_group_reply_enabled"] = not bool(
            config.get("keyword_group_reply_enabled", False)
        )
        save_publish_config(config)
        return await query.edit_message_text(
            _group_keyword_reply_settings_text(config),
            reply_markup=_group_keyword_reply_settings_keyboard(config),
        )

    if action == "group_keyword_reply_add":
        rules = _keyword_group_reply_rules(config)
        if len(rules) >= 20:
            return await query.answer("最多只能设置 20 条群关键词回复规则。", show_alert=True)
        next_id = max((int(rule["id"]) for rule in rules), default=0) + 1
        context.user_data[GROUP_KEYWORD_REPLY_STAGE_KEY] = {
            "id": next_id,
            "mode": "add",
            "step": "input_label",
        }
        return await query.edit_message_text(
            "请输入输入关键词字段名，例如：艺名。\n"
            "群成员发送“悠悠”时，会先在“艺名”字段中查找“悠悠”。"
        )

    if action == "group_keyword_reply_view":
        try:
            rule_id = int(query.data.split(":", 2)[2])
        except (ValueError, IndexError):
            return await query.answer("规则数据无效。", show_alert=True)
        rule = next((item for item in _keyword_group_reply_rules(config) if item["id"] == rule_id), None)
        if not rule:
            return await query.answer("规则不存在。", show_alert=True)
        return await query.edit_message_text(
            _group_keyword_reply_rule_text(rule),
            reply_markup=_group_keyword_reply_rule_keyboard(rule),
        )

    if action == "group_keyword_reply_field":
        parts = query.data.split(":")
        if len(parts) != 4:
            return await query.answer("规则字段数据无效。", show_alert=True)
        field = parts[2]
        try:
            rule_id = int(parts[3])
        except ValueError:
            return await query.answer("规则数据无效。", show_alert=True)
        rule = next((item for item in _keyword_group_reply_rules(config) if item["id"] == rule_id), None)
        prompts = {
            "input_label": "请输入新的输入关键词字段名，例如：艺名。",
            "reply_label": "请输入新的回复关键词字段名，例如：联系。发送“无”则不回复字段，按钮直接跳转对应帖子。",
            "display_text": (
                "请输入新的机器人显示文案，例如：联系方式：{value}。\n"
                "支持 {keyword}、{value}、{values}；发送“默认”恢复为“回复字段：{value}”。"
            ),
            "default_text": (
                "请输入点击联系方式后，打开对方私聊时的预填文字。\n"
                "支持 {keyword}、{value}、{contacts}；发送“无”清空。"
            ),
            "button_text": "请输入新的联系方式按钮文案，例如：联系 {value}；发送“默认”恢复默认值。",
        }
        if not rule or field not in prompts:
            return await query.answer("规则或字段不存在。", show_alert=True)
        context.user_data[GROUP_KEYWORD_REPLY_STAGE_KEY] = {
            "mode": "field",
            "id": rule_id,
            "field": field,
            "step": "field",
        }
        return await query.edit_message_text(prompts[field])

    if action == "group_keyword_reply_toggle":
        try:
            rule_id = int(query.data.split(":", 2)[2])
        except (ValueError, IndexError):
            return await query.answer("规则数据无效。", show_alert=True)
        rules = _keyword_group_reply_rules(config)
        rule = next((item for item in rules if item["id"] == rule_id), None)
        if not rule:
            return await query.answer("规则不存在。", show_alert=True)
        rule["enabled"] = not bool(rule.get("enabled", True))
        config["keyword_group_reply_rules"] = rules
        save_publish_config(config)
        return await query.edit_message_text(
            _group_keyword_reply_rule_text(rule),
            reply_markup=_group_keyword_reply_rule_keyboard(rule),
        )

    if action == "group_keyword_reply_delete":
        try:
            rule_id = int(query.data.split(":", 2)[2])
        except (ValueError, IndexError):
            return await query.answer("规则数据无效。", show_alert=True)
        rules = [item for item in _keyword_group_reply_rules(config) if item["id"] != rule_id]
        config["keyword_group_reply_rules"] = rules
        save_publish_config(config)
        return await query.edit_message_text(
            "✅ 已删除规则。\n\n" + _group_keyword_reply_settings_text(config),
            reply_markup=_group_keyword_reply_settings_keyboard(config),
        )

    if action == "user_mark_settings":
        return await query.edit_message_text(
            _user_mark_settings_text(config),
            reply_markup=_user_mark_settings_keyboard(config),
        )

    if action == "toggle_user_mark":
        config["user_mark_enabled"] = not bool(config.get("user_mark_enabled", False))
        save_publish_config(config)
        return await query.edit_message_text(
            _user_mark_settings_text(config),
            reply_markup=_user_mark_settings_keyboard(config),
        )

    if action == "user_mark_report_chat":
        context.user_data[USER_MARK_SETTING_KEY] = "report_chat"
        return await query.edit_message_text(
            "请输入接收用户标记查询结果的群 ID，例如：-1001234567890。",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ 返回", callback_data="publish:user_mark_settings")]]),
        )

    if action == "user_mark_labels":
        context.user_data[USER_MARK_SETTING_KEY] = "labels"
        return await query.edit_message_text(
            "请输入可选标记标签，多个用逗号、顿号或换行分隔。\n例如：广告, 骗子, 骚扰",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ 返回", callback_data="publish:user_mark_settings")]]),
        )

    if action == "user_mark_labels_clear":
        config["user_mark_labels"] = []
        save_publish_config(config)
        return await query.edit_message_text(
            "✅ 已清空用户标记标签。\n\n" + _user_mark_settings_text(config),
            reply_markup=_user_mark_settings_keyboard(config),
        )

    if action in {
        "collection_display_settings",
        "toggle_collection_display",
        "toggle_collection_display_channel",
        "collection_display_command_text",
        "collection_display_text",
        "collection_display_label",
        "collection_display_group_label",
        "collection_display_subgroup_label",
    }:
        # if not _is_master_bot_context(context):
        #     return await query.answer("该设置仅主机器人可用。", show_alert=True)
        if not has_admin_permission(context, query.from_user.id, "submission_config"):
            return await query.answer("你没有收录展示配置权限。", show_alert=True)

        if action == "collection_display_settings":
            return await query.edit_message_text(
                _collection_display_settings_text(config),
                reply_markup=_collection_display_settings_keyboard(config),
            )
        if action == "toggle_collection_display":
            config["collection_display_enabled"] = not bool(
                config.get("collection_display_enabled", False)
            )
            save_publish_config(config)
            return await query.edit_message_text(
                _collection_display_settings_text(config),
                reply_markup=_collection_display_settings_keyboard(config),
            )
        if action == "toggle_collection_display_channel":
            config["collection_display_channel"] = (
                "backup"
                if _collection_display_channel_mode(config) == "main"
                else "main"
            )
            save_publish_config(config)
            return await query.edit_message_text(
                _collection_display_settings_text(config),
                reply_markup=_collection_display_settings_keyboard(config),
            )

        field_map = {
            "collection_display_command_text": "collection_display_command_text",
            "collection_display_text": "collection_display_text",
            "collection_display_label": "collection_display_label",
            "collection_display_group_label": "collection_display_group_label",
            "collection_display_subgroup_label": "collection_display_subgroup_label",
        }
        prompt_map = {
            "collection_display_command_text": "请输入群内触发展示的文案，例如：老师。",
            "collection_display_text": "请输入展示标题，例如：收录老师。",
            "collection_display_label": (
                "请输入每条收录的展示字段，多个字段用 + 分隔。\n"
                "例如：艺名+课费，展示效果：雪500p。\n"
                "填写 # 可展示关键词设置中收录的所有 #关键词；"
                "例如帖子含 #成都 #高新区 时，会展示 成都、高新区。"
            ),
            "collection_display_group_label": "请输入一级分组字段，例如：城市。发送“无”表示不分组。",
            "collection_display_subgroup_label": "请输入二级分组字段，例如：区域。可留空；发送“无”表示不使用二级分组。",
        }
        context.user_data[COLLECTION_DISPLAY_SETTING_KEY] = field_map[action]
        return await query.edit_message_text(
            prompt_map[action],
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("⬅️ 返回收录展示设置", callback_data="publish:collection_display_settings")
            ]]),
        )

    if action == "checkin_settings":
        return await query.edit_message_text(
            _checkin_settings_text(config),
            reply_markup=_checkin_settings_keyboard(config),
        )

    if action == "toggle_checkin":
        config["checkin_enabled"] = not bool(config.get("checkin_enabled", False))
        save_publish_config(config)
        _clear_checkin_auto_reaction_cache(context)
        return await query.edit_message_text(
            _checkin_settings_text(config),
            reply_markup=_checkin_settings_keyboard(config),
        )

    if action == "toggle_checkin_auto_reaction":
        config["checkin_auto_reaction_enabled"] = not bool(
            config.get("checkin_auto_reaction_enabled", False)
        )
        save_publish_config(config)
        _clear_checkin_auto_reaction_cache(context)
        return await query.edit_message_text(
            _checkin_settings_text(config),
            reply_markup=_checkin_settings_keyboard(config),
        )

    if action == "checkin_auto_reaction_emoji":
        context.user_data["publish_checkin_setting_field"] = "checkin_auto_reaction_emoji"
        return await query.edit_message_text(
            "请输入榜单人员发言自动点赞使用的一个 Emoji，例如：❤️ 或 🔥。\n"
            "发送“默认”或“无”可恢复默认 👍。",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("⬅️ 返回打卡设置", callback_data="publish:checkin_settings")
            ]]),
        )

    if action == "toggle_checkin_channel":
        config["checkin_channel"] = (
            "backup" if _checkin_channel_mode(config) == "main" else "main"
        )
        save_publish_config(config)
        return await query.edit_message_text(
            _checkin_settings_text(config),
            reply_markup=_checkin_settings_keyboard(config),
        )

    if action in {"checkin_duration", "checkin_user_label", "checkin_display_label", "checkin_group_label", "checkin_subgroup_label", "checkin_command_text", "checkin_cancel_command_text", "checkin_online_command_text", "checkin_online_text"}:
        field_map = {
            "checkin_duration": "checkin_duration_hours",
            "checkin_user_label": "checkin_user_label",
            "checkin_display_label": "checkin_display_label",
            "checkin_group_label": "checkin_group_label",
            "checkin_subgroup_label": "checkin_subgroup_label",
            "checkin_command_text": "checkin_command_text",
            "checkin_cancel_command_text": "checkin_cancel_command_text",
            "checkin_online_command_text": "checkin_online_command_text",
                "checkin_online_text": "checkin_online_text",
        }
        prompt_map = {
            "checkin_duration": "请输入打卡有效时间（小时），例如：8。范围 1-168。",
            "checkin_user_label": "请输入帖子中记录可打卡用户名的字段，例如：联系。",
            "checkin_display_label": (
                "请输入“在线宝宝”展示字段，多个字段用 + 分隔。\n"
                "例如：艺名+课费，展示效果：雪500p。"
            ),
            "checkin_group_label": "请输入“在线宝宝”一级分组字段，例如：城市。发送“无”表示不分组。",
            "checkin_subgroup_label": "请输入“在线宝宝”二级分组字段，例如：区域。可留空；发送“无”表示不使用二级分组。",
            "checkin_command_text": "请输入用户打卡时发送的文案，例如：打卡。",
            "checkin_cancel_command_text": "请输入用户取消打卡时发送的文案，例如：取消打卡。",
            "checkin_online_command_text": "请输入展示在线帖子时发送的文案，例如：在线宝宝。",
            "checkin_online_text": "请输入展示在线帖子时发送的文案，例如：在线宝宝。",
        }
        context.user_data["publish_checkin_setting_field"] = field_map[action]
        return await query.edit_message_text(
            prompt_map[action],
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ 返回打卡设置", callback_data="publish:checkin_settings")]]),
        )

    if action == "keyword_search_display":
        return await query.edit_message_text(
            "🔎 查找收录设置：\n\n"
            "搜索频道决定私聊搜索、群关键词回复和条件搜索从哪个频道的索引取结果。\n"
            "搜索频道设为备用频道时，结果会直接打开备用频道帖子。\n\n"
            "下方展示来源仅在搜索频道为主频道时生效，可选择主频道、镜像备用频道或两者都展示。",
            reply_markup=_keyword_post_search_display_keyboard(config),
        )

    if action == "keyword_search_channel_toggle":
        config["keyword_search_channel"] = (
            "backup"
            if _keyword_search_channel_mode(config) == "main"
            else "main"
        )
        save_publish_config(config)
        return await query.edit_message_text(
            f"✅ 已设置搜索频道：{_keyword_search_channel_label(config)}",
            reply_markup=_keyword_post_search_display_keyboard(config),
        )

    if action == "keyword_search_display_set":
        mode = query.data.split(":", 2)[2] if len(query.data.split(":", 2)) == 3 else ""
        if mode not in KEYWORD_SEARCH_DISPLAY_OPTIONS:
            return await query.answer("展示模式无效。", show_alert=True)
        config["keyword_post_search_display_mode"] = mode
        save_publish_config(config)
        return await query.edit_message_text(
            f"✅ 已设置搜索展示：{KEYWORD_SEARCH_DISPLAY_OPTIONS[mode]}",
            reply_markup=_keyword_post_search_display_keyboard(config),
        )

    if action == "keywords":
        return await query.edit_message_text(
            _keyword_settings_text(config),
            reply_markup=_keyword_settings_keyboard(),
        )

    if action == "keywords_set":
        context.user_data[KEYWORD_LABEL_INPUT_KEY] = True
        return await query.edit_message_text(
            "请输入需要提取的字段标签，多个用逗号或换行分隔。\n"
            "例如：艺名, 联系方式\n"
            "如需收录全文所有 #关键词，请额外输入 #。",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("⬅️ 返回", callback_data="publish:keywords")]
            ]),
        )

    if action == "keywords_clear":
        config["keyword_extract_labels"] = []
        save_publish_config(config)
        return await query.edit_message_text(
            "✅ 已清空关键词提取标签。\n\n" + _keyword_settings_text(config),
            reply_markup=_keyword_settings_keyboard(),
        )

    if action == "forward_channel":
        context.user_data["waiting_forward_channel_id"] = True
        target = config.get("forward_channel_id")
        return await query.edit_message_text(
            f"📨 当前转发频道：{target if target else '未设置'}\n\n"
            "请输入转发频道 ID，例如：-1001234567890",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("⬅️ 返回", callback_data="publish:back")]
            ]),
        )

    if action == "submission_targets":
        return await query.edit_message_text(
            _submission_targets_text(config),
            reply_markup=_submission_targets_keyboard(config),
            parse_mode="HTML",
            disable_web_page_preview=True,
        )

    if action == "submission_target_add":
        targets = _submission_targets(config)
        if len(targets) >= MAX_SUBMISSION_TARGETS:
            return await query.answer(f"最多只能设置 {MAX_SUBMISSION_TARGETS} 个投稿频道。", show_alert=True)
        context.user_data[SUBMISSION_TARGET_INPUT_KEY] = {"mode": "add", "field": "name"}
        return await query.edit_message_text(
            "请输入投稿频道规则名称，例如：福利频道。",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ 返回频道规则", callback_data="publish:submission_targets")]]),
        )

    if action in {
        "submission_target_open",
        "submission_target_toggle",
        "submission_target_edit_name",
        "submission_target_edit_channel",
        "submission_target_delete",
        "submission_target_choose",
    }:
        try:
            target_id = int(parts[2])
        except (IndexError, ValueError):
            return await query.answer("投稿频道参数无效。", show_alert=True)
        target = _find_submission_target(config, target_id)
        if not target:
            return await query.answer("投稿频道不存在或已删除。", show_alert=True)

        if action == "submission_target_choose":
            if not _is_submission_administrator(context, query.from_user.id):
                return await query.answer("只有管理员可以选择投稿频道。", show_alert=True)
            if not target.get("enabled"):
                return await query.answer("该投稿频道已停用。", show_alert=True)
            context.user_data[SUBMISSION_TARGET_SELECTION_KEY] = target_id
            await query.answer(f"已选择：{target['name']}")
            return await publish_message(update, context)

        if action == "submission_target_open":
            return await query.edit_message_text(
                _submission_target_detail_text(target),
                reply_markup=_submission_target_detail_keyboard(target),
                parse_mode="HTML",
                disable_web_page_preview=True,
            )
        if action == "submission_target_toggle":
            targets = _submission_targets(config)
            for item in targets:
                if item["id"] == target_id:
                    item["enabled"] = not item["enabled"]
                    target = item
                    break
            config[SUBMISSION_TARGETS_KEY] = targets
            save_publish_config(config)
            await query.answer("已启用投稿频道。" if target["enabled"] else "已停用投稿频道。")
            return await query.edit_message_text(
                _submission_target_detail_text(target),
                reply_markup=_submission_target_detail_keyboard(target),
                parse_mode="HTML",
                disable_web_page_preview=True,
            )
        if action in {"submission_target_edit_name", "submission_target_edit_channel"}:
            field = "name" if action.endswith("_name") else "channel"
            context.user_data[SUBMISSION_TARGET_INPUT_KEY] = {
                "mode": "edit", "field": field, "target_id": target_id,
            }
            prompt = (
                "请输入新的频道规则名称（最多 50 个字符）。"
                if field == "name"
                else "请输入新的发布频道 ID，例如：-1001234567890"
            )
            return await query.edit_message_text(
                prompt,
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(
                    "⬅️ 返回此频道规则", callback_data=f"publish:submission_target_open:{target_id}"
                )]]),
            )
        targets = [item for item in _submission_targets(config) if item["id"] != target_id]
        config[SUBMISSION_TARGETS_KEY] = targets
        save_publish_config(config)
        if context.user_data.get(SUBMISSION_TARGET_SELECTION_KEY) == target_id:
            context.user_data.pop(SUBMISSION_TARGET_SELECTION_KEY, None)
        await query.answer("已删除投稿频道。")
        return await query.edit_message_text(
            _submission_targets_text(config),
            reply_markup=_submission_targets_keyboard(config),
            parse_mode="HTML",
            disable_web_page_preview=True,
        )

    if action == "bot_publish_rule":
        return await query.edit_message_text(
            _bot_publish_rule_text(config),
            reply_markup=_bot_publish_rule_keyboard(config),
            parse_mode="HTML",
        )

    if action == "bot_publish_rule_toggle":
        config["bot_publish_rule_enabled"] = not bool(config.get("bot_publish_rule_enabled", False))
        save_publish_config(config)
        return await query.edit_message_text(
            _bot_publish_rule_text(config),
            reply_markup=_bot_publish_rule_keyboard(config),
            parse_mode="HTML",
        )

    if action == "bot_publish_rule_fields":
        context.user_data["bot_publish_rule_fields_input"] = True
        return await query.edit_message_text(
            "请输入需要保留的字段，用逗号或换行分隔。\n"
            "例如：<code>名字, 区域, 电报号</code>\n\n"
            "发送“清空”可移除全部字段。",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(
                "⬅️ 返回机器人发布规则", callback_data="publish:bot_publish_rule"
            )]]),
        )

    if action == "channel":
        main_channel_id = _as_int(config.get("channel_id"))
        backup_channel_id = _backup_channel_id(config, main_channel_id)
        backup_channel_2_id = _backup_channel_2_id(config, main_channel_id)
        text = "\n".join([
            "📢 发布频道设置",
            "",
            f"主频道：{main_channel_id if main_channel_id is not None else '未设置'}",
            f"备用频道：{backup_channel_id if backup_channel_id is not None else '未设置'}",
            f"备用频道 2：{backup_channel_2_id if backup_channel_2_id is not None else '未设置'}",
            f"备用同步方式：{_backup_transport_label(config) if backup_channel_id is not None or backup_channel_2_id is not None else '未设置'}",
            "",
            "发布主帖时会先发到主频道，再自动镜像到全部已设置的备用频道。",
            "关键词搜索、评论定位和报告仍只使用主频道。",
        ])
        return await query.edit_message_text(
            text,
            reply_markup=publish_channel_keyboard(config),
        )

    if action == "set_channel":
        context.user_data["waiting_channel_id"] = True
        return await query.edit_message_text(
            "✏️ 设置主发布频道\n\n请输入主频道 ID，例如：\n-1001234567890\n\n"
            "主频道用于关键词搜索、评论定位和报告。",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ 返回频道设置", callback_data="publish:channel")]]),
        )

    if action == "cancel_backup_channel_input":
        context.user_data.pop("waiting_backup_channel_id", None)
        return await query.edit_message_text(
            "已保留新的主频道；暂未设置新的备用频道。",
            reply_markup=publish_channel_keyboard(config),
        )

    if action == "set_backup_channel":
        context.user_data["waiting_backup_channel_id"] = True
        return await query.edit_message_text(
            "✏️ 设置备用频道\n\n请输入备用频道 ID，例如：\n-1001234567890\n\n"
            "之后每条主帖会自动镜像到备用频道；备用频道不会参与关键词搜索或评论定位。",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ 返回频道设置", callback_data="publish:channel")]]),
        )

    if action == "set_backup_channel_2":
        context.user_data["waiting_backup_channel_2_id"] = True
        return await query.edit_message_text(
            "✏️ 设置备用频道 2\n\n请输入备用频道 2 的频道 ID，例如：\n-1001234567890\n\n"
            "主帖会同时镜像到备用频道和备用频道 2；两者共用当前同步方式与协议号设置。",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ 返回频道设置", callback_data="publish:channel")]]),
        )

    if action == "promote_backup_channel":
        old_channel_id = _as_int(config.get("channel_id"))
        backup_channel_id = _backup_channel_id(config, old_channel_id)
        if old_channel_id is None or backup_channel_id is None:
            return await query.answer("请先设置可用的主频道和备用频道。", show_alert=True)
        pair_count = len(_promotable_backup_post_pairs(old_channel_id, backup_channel_id))
        return await query.edit_message_text(
            "🚨 备用频道升为主频道\n\n"
            f"当前主频道：{old_channel_id}\n"
            f"将提升的备用频道：{backup_channel_id}\n"
            f"可直接接管的镜像帖子：{pair_count} 条\n\n"
            "确认后会立即：\n"
            "• 将备用频道设为新的主频道；\n"
            "• 迁移已镜像帖的关键词、搜索、群关键词回复和在线宝宝记录；\n"
            "• 清空当前备用频道，随后请发送一个新的备用频道 ID。\n\n"
            "没有镜像记录的旧帖不会保留为当前搜索结果，避免用户打开已失效频道。",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("✅ 确认提升", callback_data="publish:confirm_promote_backup_channel")],
                [InlineKeyboardButton("⬅️ 取消", callback_data="publish:channel")],
            ]),
        )

    if action == "confirm_promote_backup_channel":
        try:
            result = _promote_backup_channel_to_main(config)
        except ValueError as exc:
            return await query.answer(str(exc), show_alert=True)
        except Exception as exc:
            print(f"备用频道提升失败: {exc}")
            return await query.answer("提升失败，配置未完成切换，请稍后重试。", show_alert=True)

        # The very next message from this administrator becomes the new mirror.
        context.user_data["waiting_backup_channel_id"] = True
        context.user_data.pop("waiting_channel_id", None)
        target_message_ids = [target_id for _source_id, target_id in result["message_pairs"]]
        if target_message_ids:
            notify_chat_id = query.message.chat_id if query.message else query.from_user.id
            context.application.create_task(
                _resolve_promoted_discussions_task(
                    context,
                    result["new_channel_id"],
                    target_message_ids,
                    notify_chat_id,
                ),
                name=f"promoted-backup-discussions:{result['new_channel_id']}",
            )
        return await query.edit_message_text(
            "✅ 已完成主备切换\n\n"
            f"新主频道：{result['new_channel_id']}\n"
            f"已迁移镜像帖子索引：{len(result['message_pairs'])} 条\n"
            f"已迁移报告定位：{result['relinked_reports']} 个\n"
            f"已迁移在线宝宝记录：{result['checkin_posts']} 条\n\n"
            "请现在发送新的备用频道 ID，例如：\n-1001234567890\n\n"
            "新主频道之后发布的帖子会继续自动镜像到它。",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("⬅️ 暂不设置", callback_data="publish:cancel_backup_channel_input")]
            ]),
        )

    if action == "promote_backup_channel_2":
        old_channel_id = _as_int(config.get("channel_id"))
        backup_channel_id = _backup_channel_2_id(config, old_channel_id)
        if old_channel_id is None or backup_channel_id is None:
            return await query.answer("请先设置备用频道 2。", show_alert=True)
        pair_count = len(_promotable_backup_post_pairs(old_channel_id, backup_channel_id))
        return await query.edit_message_text(
            "🚨 备用频道 2 升为主频道\n\n"
            f"当前主频道：{old_channel_id}\n"
            f"将提升的备用频道 2：{backup_channel_id}\n"
            f"可直接接管的镜像帖子：{pair_count} 条\n\n"
            "确认后会将备用频道 2 设为新主频道，并迁移已镜像帖索引。"
            "原备用频道会保留，继续作为新主频道的备用频道。",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("✅ 确认提升", callback_data="publish:confirm_promote_backup_channel_2")],
                [InlineKeyboardButton("⬅️ 取消", callback_data="publish:channel")],
            ]),
        )

    if action == "confirm_promote_backup_channel_2":
        try:
            result = _promote_backup_channel_to_main(config, backup_slot=2)
        except ValueError as exc:
            return await query.answer(str(exc), show_alert=True)
        except Exception as exc:
            print(f"备用频道 2 提升失败: {exc}")
            return await query.answer("提升失败，配置未完成切换，请稍后重试。", show_alert=True)
        target_message_ids = [target_id for _source_id, target_id in result["message_pairs"]]
        if target_message_ids:
            notify_chat_id = query.message.chat_id if query.message else query.from_user.id
            context.application.create_task(
                _resolve_promoted_discussions_task(
                    context, result["new_channel_id"], target_message_ids, notify_chat_id
                ),
                name=f"promoted-backup-2-discussions:{result['new_channel_id']}",
            )
        return await query.edit_message_text(
            "✅ 已完成备用频道 2 升主频道\n\n"
            f"新主频道：{result['new_channel_id']}\n"
            f"已迁移镜像帖子索引：{len(result['message_pairs'])} 条\n\n"
            "原备用频道已保留，会继续同步新主频道内容。",
            reply_markup=publish_channel_keyboard(config),
        )

    if action == "clear_backup_channel":
        _remove_backup_channel_route(config, _as_int(config.get("channel_id")))
        config["backup_channel_id"] = None
        if _backup_channel_2_id(config) is None:
            config["backup_channel_use_telethon"] = False
            config["backup_channel_session"] = ""
            config["backup_channel_listen_session"] = ""
            config["backup_channel_forward_session"] = ""
        save_publish_config(config)
        return await query.edit_message_text(
            "✅ 已清除备用频道。",
            reply_markup=publish_channel_keyboard(config),
        )

    if action == "clear_backup_channel_2":
        config["backup_channel_2_id"] = None
        save_publish_config(config)
        return await query.edit_message_text(
            "✅ 已清除备用频道 2。",
            reply_markup=publish_channel_keyboard(config),
        )

    if action == "backup_transport_toggle":
        if not _backup_channel_ids(config):
            return await query.answer("请先设置备用频道。", show_alert=True)
        enabled = not _backup_channel_use_telethon(config)
        config["backup_channel_use_telethon"] = enabled
        if not enabled:
            save_publish_config(config)
            return await query.edit_message_text(
                "✅ 备用频道同步已切换为机器人发送。",
                reply_markup=publish_channel_keyboard(config),
            )
        try:
            from channel.telethon_login import _list_session_names
            sessions = _list_session_names(context, query.from_user)
        except Exception as exc:
            sessions = []
            print(f"读取备用同步协议号失败: {exc}")
        if not sessions:
            config["backup_channel_use_telethon"] = False
            save_publish_config(config)
            return await query.answer("没有可用协议号，已保持机器人发送。", show_alert=True)
        current = _backup_channel_forward_session(config)
        if current in sessions:
            if not _backup_channel_listen_session(config):
                config["backup_channel_listen_session"] = current
            save_publish_config(config)
            return await query.edit_message_text(
                f"✅ 已启用协议号同步：监听 { _backup_channel_listen_session(config) } → 转发 {current}",
                reply_markup=publish_channel_keyboard(config),
            )
        rows = [[InlineKeyboardButton(
            f"📤 使用 {session_name} 作为转发协议号",
            callback_data=f"publish:backup_transport_session_pick:forward:{session_name}",
        )] for session_name in sessions]
        rows.append([InlineKeyboardButton("⬅️ 使用机器人", callback_data="publish:backup_transport_toggle")])
        return await query.edit_message_text(
            "请选择备用频道的转发协议号。\n"
            "随后可单独设置监听主频道的协议号。",
            reply_markup=InlineKeyboardMarkup(rows),
        )

    if action in {"backup_transport_listen_session", "backup_transport_forward_session", "backup_transport_session"}:
        if not _backup_channel_use_telethon(config):
            return await query.answer("请先开启“协议号同步”。", show_alert=True)
        role = "listen" if action == "backup_transport_listen_session" else "forward"
        try:
            from channel.telethon_login import _list_session_names
            sessions = _list_session_names(context, query.from_user)
        except Exception as exc:
            sessions = []
            print(f"读取备用同步协议号失败: {exc}")
        if not sessions:
            return await query.answer("暂无可用协议号。", show_alert=True)
        role_label = "监听主频道" if role == "listen" else "转发到备用频道"
        rows = [[InlineKeyboardButton(
            f"📱 {session_name}",
            callback_data=f"publish:backup_transport_session_pick:{role}:{session_name}",
        )] for session_name in sessions]
        rows.append([InlineKeyboardButton("⬅️ 返回频道设置", callback_data="publish:channel")])
        return await query.edit_message_text(
            f"请选择用于“{role_label}”的协议号：",
            reply_markup=InlineKeyboardMarkup(rows),
        )

    if action == "backup_transport_session_pick":
        parts = query.data.split(":")
        # Compatibility with the previous callback format: :pick:<session>
        if len(parts) == 3:
            role, session_name = "forward", parts[2]
        elif len(parts) == 4:
            role, session_name = parts[2], parts[3]
        else:
            return await query.answer("协议号参数无效。", show_alert=True)
        if role not in {"listen", "forward"}:
            return await query.answer("协议号角色无效。", show_alert=True)
        try:
            from channel.telethon_login import _list_session_names
            sessions = _list_session_names(context, query.from_user)
        except Exception:
            sessions = []
        if not session_name or session_name not in sessions:
            return await query.answer("协议号无效或无权限。", show_alert=True)
        config["backup_channel_use_telethon"] = True
        if role == "listen":
            config["backup_channel_listen_session"] = session_name
        else:
            config["backup_channel_forward_session"] = session_name
            config["backup_channel_session"] = session_name
            if not _backup_channel_listen_session(config):
                config["backup_channel_listen_session"] = session_name
        save_publish_config(config)
        return await query.edit_message_text(
            f"✅ 已设置备用频道{('监听' if role == 'listen' else '转发')}协议号：{session_name}",
            reply_markup=publish_channel_keyboard(config),
        )

    if action == "review":
        return await query.edit_message_text(
            f"📝 审核状态：{'开启' if config['review_enabled'] else '关闭'}",
            reply_markup=publish_review_keyboard(
                config["review_enabled"]
            )
        )

    if action == "toggle_review":
        config["review_enabled"] = not config["review_enabled"]
        save_publish_config(config)

        return await query.edit_message_text(
            f"📝 审核状态：{'开启' if config['review_enabled'] else '关闭'}",
            reply_markup=publish_review_keyboard(
                config["review_enabled"]
            )
        )

    if action == "limit":
        limit = config["daily_limit"]

        return await query.edit_message_text(
            f"📊 当前每日发布上限：{'♾ 不限制' if limit <= 0 else limit}",
            reply_markup=publish_limit_keyboard(limit)
        )

    if action == "set_limit":
        context.user_data["waiting_limit"] = True

        return await query.edit_message_text(
            "请输入每日发布上限数字"
        )

    if action == "unlimit":
        config["daily_limit"] = 0
        save_publish_config(config)

        return await query.edit_message_text(
            "✅ 已设置为不限制",
            reply_markup=publish_limit_keyboard(0)
        )

    if action == "ads":
        return await query.edit_message_text(
            f"📣 广告状态：{'开启' if config['ads_enabled'] else '关闭'}",
            reply_markup=publish_ads_keyboard(
                config["ads_enabled"]
            )
        )

    if action == "toggle_ads":
        config["ads_enabled"] = not config["ads_enabled"]
        save_publish_config(config)

        return await query.edit_message_text(
            f"📣 广告状态：{'开启' if config['ads_enabled'] else '关闭'}",
            reply_markup=publish_ads_keyboard(
                config["ads_enabled"]
            )
        )

    if action == "add_ad":

        context.user_data["waiting_add_ad"] = True

        return await query.edit_message_text(
            "请输入广告内容：\n\n例如：\n欢迎加入交流群 https://t.me/xxx"
        )
    if action == "list_ad":

        ads = config.get("ads", [])

        if not ads:
            return await query.edit_message_text(
                "暂无广告"
            )

        lines = ["📋 广告列表", ""]
        rows = []

        for ad in ads:
            lines.append(
                f"#{ad['id']} {'✅' if ad['enabled'] else '❌'}"
            )

            rows.append([
                InlineKeyboardButton(
                    f"{'✅' if ad['enabled'] else '❌'} #{ad['id']}",
                    callback_data=f"publish:toggle_ad_{ad['id']}"
                )
            ])

        return await query.edit_message_text(
            "\n".join(lines),
            reply_markup=InlineKeyboardMarkup(rows)
        )

    if action == "delete_ad":

        ads = config.get("ads", [])

        if not ads:
            return await query.edit_message_text("暂无广告")

        rows = []

        for ad in ads:
            rows.append([
                InlineKeyboardButton(
                    f"🗑 删除 #{ad['id']}",
                    callback_data=f"publish:delete_ad_{ad['id']}"
                )
            ])

        rows.append([
            InlineKeyboardButton(
                "⬅️ 返回",
                callback_data="publish:ads"
            )
        ])

        return await query.edit_message_text(
            "请选择要删除的广告",
            reply_markup=InlineKeyboardMarkup(rows)
        )
    if action.startswith("delete_ad_"):

        ad_id = int(action.replace("delete_ad_", ""))

        ads = config.get("ads", [])

        ads = [x for x in ads if x["id"] != ad_id]

        config["ads"] = ads

        save_publish_config(config)

        return await query.edit_message_text(
            "✅ 删除成功"
        )
    if action == "edit_ad":

        ads = config.get("ads", [])

        rows = []

        for ad in ads:
            rows.append([
                InlineKeyboardButton(
                    f"📝 #{ad['id']}",
                    callback_data=f"publish:edit_ad_{ad['id']}"
                )
            ])

        return await query.edit_message_text(
            "选择广告",
            reply_markup=InlineKeyboardMarkup(rows)
        )
    if action.startswith("edit_ad_"):

        ad_id = int(action.replace("edit_ad_", ""))

        context.user_data["edit_ad_id"] = ad_id
        context.user_data["waiting_edit_ad"] = True

        return await query.edit_message_text(
            f"请输入新的广告内容\n广告ID:{ad_id}"
        )

    if action.startswith("toggle_ad_"):

        ad_id = int(action.replace("toggle_ad_", ""))

        for ad in config["ads"]:
            if ad["id"] == ad_id:
                ad["enabled"] = not ad["enabled"]
                break

        save_publish_config(config)

        await query.edit_message_text(
        "📋 广告列表（点击切换启用状态）",
        reply_markup=build_ads_list_keyboard(config["ads"])
    )
        return

    if action == "checkin_buttons":
        _clear_button_input(context)
        context.user_data.pop(CHECKIN_BUTTON_INPUT_KEY, None)
        return await query.edit_message_text(
            _checkin_button_manager_text(config),
            reply_markup=_checkin_button_manager_keyboard(config),
            parse_mode="HTML",
            disable_web_page_preview=True,
        )

    if action.startswith("checkin_button_") and action != "checkin_button_field":
        context.user_data.pop(CHECKIN_BUTTON_INPUT_KEY, None)

    if action == "checkin_button_add":
        buttons = _publish_buttons(config, "checkin_buttons")
        if len(buttons) >= MAX_PUBLISH_BUTTONS:
            return await query.answer(f"最多只能设置 {MAX_PUBLISH_BUTTONS} 个按钮。", show_alert=True)
        buttons.append(new_url_button())
        config["checkin_buttons"] = buttons
        save_publish_config(config)
        index = len(buttons)
        await query.answer("已添加按钮，请继续设置。")
        return await query.edit_message_text(
            _checkin_button_detail_text(index, buttons[-1]),
            reply_markup=_checkin_button_detail_keyboard(index, buttons[-1]),
            parse_mode="HTML",
            disable_web_page_preview=True,
        )

    if action in {
        "checkin_button_open",
        "checkin_button_delete",
        "checkin_button_field",
        "checkin_button_style_menu",
        "checkin_button_style",
    }:
        try:
            button_index = int(parts[2])
        except (IndexError, ValueError):
            return await query.answer("按钮参数无效。", show_alert=True)
        buttons = _publish_buttons(config, "checkin_buttons")
        button = button_at(buttons, button_index)
        if not button:
            return await query.answer("按钮不存在或已删除。", show_alert=True)

        if action == "checkin_button_open":
            return await query.edit_message_text(
                _checkin_button_detail_text(button_index, button),
                reply_markup=_checkin_button_detail_keyboard(button_index, button),
                parse_mode="HTML",
                disable_web_page_preview=True,
            )
        if action == "checkin_button_delete":
            buttons.pop(button_index - 1)
            config["checkin_buttons"] = buttons
            save_publish_config(config)
            await query.answer("已删除按钮。")
            return await query.edit_message_text(
                _checkin_button_manager_text(config),
                reply_markup=_checkin_button_manager_keyboard(config),
                parse_mode="HTML",
                disable_web_page_preview=True,
            )
        if action == "checkin_button_field":
            field = parts[3] if len(parts) > 3 else ""
            if field not in {"text", "url", "emoji"}:
                return await query.answer("按钮设置项无效。", show_alert=True)
            context.user_data[CHECKIN_BUTTON_INPUT_KEY] = {
                "index": button_index,
                "field": field,
            }
            prompt = button_field_prompt(field)
            return await query.edit_message_text(
                prompt,
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton(
                        "⬅️ 返回按钮",
                        callback_data=f"publish:checkin_button_open:{button_index}",
                    )
                ]]),
            )
        if action == "checkin_button_style_menu":
            return await query.edit_message_text(
                "🎨 请选择按钮颜色。",
                reply_markup=_checkin_button_style_keyboard(button_index),
            )
        style = parts[3] if len(parts) > 3 else ""
        if style not in {"default", "primary", "success", "danger"}:
            return await query.answer("按钮颜色无效。", show_alert=True)
        if style == "default":
            button.pop("style", None)
        else:
            button["style"] = style
        config["checkin_buttons"] = buttons
        save_publish_config(config)
        await query.answer("已更新按钮颜色。")
        return await query.edit_message_text(
            _checkin_button_detail_text(button_index, button),
            reply_markup=_checkin_button_detail_keyboard(button_index, button),
            parse_mode="HTML",
            disable_web_page_preview=True,
        )

    if action == "checkin_button_clear":
        config["checkin_buttons"] = []
        save_publish_config(config)
        await query.answer("已清空全部按钮。")
        return await query.edit_message_text(
            _checkin_button_manager_text(config),
            reply_markup=_checkin_button_manager_keyboard(config),
            parse_mode="HTML",
            disable_web_page_preview=True,
        )

    if action in {"buttons", "comment_buttons"}:
        _clear_button_input(context)
        button_key = action
        return await query.edit_message_text(
            _button_settings_text(config, button_key),
            reply_markup=publish_button_settings_keyboard(config, button_key),
        )

    if action == "button_add":
        button_key = _button_config_key(parts[2] if len(parts) > 2 else "buttons")
        buttons = _publish_buttons(config, button_key)
        if len(buttons) >= MAX_PUBLISH_BUTTONS:
            return await query.edit_message_text(
                f"最多只能设置 {MAX_PUBLISH_BUTTONS} 个按钮。",
                reply_markup=publish_button_settings_keyboard(config, button_key),
            )
        context.user_data["waiting_post"] = False
        context.user_data["publish_button_input"] = {
            "mode": "add",
            "step": "text",
            "button_key": button_key,
        }
        return await query.edit_message_text(
            "请输入按钮文字（最多 64 个字符）。\n例如：加入交流群"
        )

    if action == "button_layout":
        button_key = _button_config_key(parts[2] if len(parts) > 2 else "buttons")
        return await query.edit_message_text(
            _publish_button_layout_text(config, button_key),
            reply_markup=_publish_button_layout_keyboard(config, button_key),
            parse_mode="HTML",
            disable_web_page_preview=True,
        )

    if action == "button_layout_preset":
        button_key = _button_config_key(parts[2] if len(parts) > 2 else "buttons")
        try:
            per_row = int(parts[3])
        except (IndexError, ValueError):
            return await query.answer("排版参数无效", show_alert=True)
        buttons = _publish_buttons(config, button_key)
        if not apply_per_row_layout(buttons, per_row):
            return await query.answer("每行按钮数仅支持 1 至 8 个", show_alert=True)
        config[button_key] = buttons
        save_publish_config(config)
        await query.answer(f"已按每行 {per_row} 个按钮排版。")
        return await query.edit_message_text(
            _publish_button_layout_text(config, button_key),
            reply_markup=_publish_button_layout_keyboard(config, button_key),
            parse_mode="HTML",
            disable_web_page_preview=True,
        )

    if action in {
        "button_layout_open",
        "button_layout_move",
        "button_layout_row",
        "button_layout_swap_menu",
        "button_layout_swap",
    }:
        button_key = _button_config_key(parts[2] if len(parts) > 2 else "buttons")
        try:
            button_index = int(parts[3])
        except (IndexError, ValueError):
            return await query.answer("按钮参数无效", show_alert=True)
        buttons = _publish_buttons(config, button_key)
        if not button_at(buttons, button_index):
            return await query.answer("按钮不存在或已删除", show_alert=True)
        if action == "button_layout_open":
            return await query.edit_message_text(
                f"📐 {_button_subject(button_key)}按钮 · #{button_index} 排版设置",
                reply_markup=_publish_button_layout_detail_keyboard(config, button_key, button_index),
            )
        if action == "button_layout_move":
            direction = parts[4] if len(parts) > 4 else ""
            new_index = move_button(buttons, button_index, direction)
            if new_index is None:
                return await query.answer("已经不能再移动了", show_alert=True)
            config[button_key] = buttons
            save_publish_config(config)
            await query.answer("已调整按钮顺序。")
            return await query.edit_message_text(
                f"📐 {_button_subject(button_key)}按钮 · #{new_index} 排版设置",
                reply_markup=_publish_button_layout_detail_keyboard(config, button_key, new_index),
            )
        if action == "button_layout_row":
            mode = parts[4] if len(parts) > 4 else ""
            if mode not in {"same", "new"} or not set_button_row_mode(
                buttons, button_index, same_row=mode == "same"
            ):
                return await query.answer("无法应用该行布局（每行最多 8 个按钮）", show_alert=True)
            config[button_key] = buttons
            save_publish_config(config)
            await query.answer("已更新按钮所在行。")
            return await query.edit_message_text(
                f"📐 {_button_subject(button_key)}按钮 · #{button_index} 排版设置",
                reply_markup=_publish_button_layout_detail_keyboard(config, button_key, button_index),
            )
        if action == "button_layout_swap_menu":
            return await query.edit_message_text(
                f"🔀 选择要与按钮 #{button_index} 交换的位置：",
                reply_markup=_publish_button_layout_swap_keyboard(config, button_key, button_index),
            )
        try:
            target_index = int(parts[4])
        except (IndexError, ValueError):
            return await query.answer("交换位置参数无效", show_alert=True)
        if not swap_buttons(buttons, button_index, target_index):
            return await query.answer("无法交换该按钮位置", show_alert=True)
        config[button_key] = buttons
        save_publish_config(config)
        await query.answer("已交换按钮位置。")
        return await query.edit_message_text(
            _publish_button_layout_text(config, button_key),
            reply_markup=_publish_button_layout_keyboard(config, button_key),
            parse_mode="HTML",
            disable_web_page_preview=True,
        )

    # New callbacks use publish:button_edit:<key>:<id>.  Parse the old
    # underscore form as well, so keyboards sent before this update still work.
    selected_button = None
    if action in {"button_edit", "button_delete"} and len(parts) == 4:
        try:
            selected_button = (
                action.removeprefix("button_"),
                _button_config_key(parts[2]),
                int(parts[3]),
            )
        except ValueError:
            return await query.answer("按钮数据无效", show_alert=True)
    elif len(parts) == 2:
        selected_button = _legacy_button_selection(action)

    if selected_button:
        operation, button_key, button_id = selected_button
        buttons = _publish_buttons(config, button_key)
        if operation == "edit":
            if not any(button.get("id") == button_id for button in buttons):
                return await query.answer("按钮不存在或已删除", show_alert=True)
            context.user_data["waiting_post"] = False
            context.user_data["publish_button_input"] = {
                "mode": "edit",
                "step": "text",
                "button_id": button_id,
                "button_key": button_key,
            }
            return await query.edit_message_text(
                "请输入新的按钮文字（最多 64 个字符）。"
            )

        updated_buttons = [
            button for button in buttons if button.get("id") != button_id
        ]
        if len(updated_buttons) == len(buttons):
            return await query.answer("按钮不存在或已删除", show_alert=True)
        config[button_key] = updated_buttons
        save_publish_config(config)
        return await query.edit_message_text(
            "✅ 按钮已删除。\n\n" + _button_settings_text(config, button_key),
            reply_markup=publish_button_settings_keyboard(config, button_key),
        )

    if action in {"button_edit", "button_delete"}:
        button_key = _button_config_key(parts[2] if len(parts) > 2 else "buttons")
        buttons = _publish_buttons(config, button_key)
        if not buttons:
            return await query.edit_message_text(
                "当前未设置按钮。",
                reply_markup=publish_button_settings_keyboard(config, button_key),
            )
        operation = "edit" if action == "button_edit" else "delete"
        prompt = "请选择要修改的按钮：" if operation == "edit" else "请选择要删除的按钮："
        return await query.edit_message_text(
            prompt,
            reply_markup=_button_selection_keyboard(config, operation, button_key),
        )

    if action == "back":
        if profile_id:
            target = _find_submission_target(root_config, profile_id)
            if target:
                # Every child screen in a selected profile uses publish:back.
                # Keep the profile selected so one tap returns to its settings
                # menu rather than skipping that menu to the channel selector.
                return await query.edit_message_text(
                    f"⚙️ 投稿配置 · {html.escape(target['name'])}",
                    reply_markup=publish_setting_keyboard(config),
                    parse_mode="HTML",
                )
            context.user_data.pop(PUBLISH_SETTINGS_PROFILE_KEY, None)
        return await query.edit_message_text(
            "⚙️ 发布设置",
            reply_markup=publish_setting_keyboard(config)
        )

    if action == "publish":
        return await _start_publish_flow(update, context, config)

    if action == "channel_message":

        context.user_data["reply_bottle"] = True

        user_id = query.from_user.id

        posts = _load_cannel_message()

        history_data = _load_bottle_history()

        user_key = str(user_id)

        if user_key not in history_data:
            history_data[user_key] = {
                "history": [],
                "index": -1
            }

        user_info = history_data[user_key]

        history = user_info["history"]

        available_posts = [
            p for p in posts
            if p["user_id"] != user_id
            and p["channel_message_id"] not in history
        ]

        if not available_posts:
            await query.message.reply_text("没有更多资源了")
            return

        post = random.choice(available_posts)

        history.append(post["channel_message_id"])

        user_info["index"] = len(history) - 1

        _save_bottle_history(history_data)

        await send_bottle(
            context,
            user_id,
            post.get("channel_id") or channel_id,
            post,
        )

    if action == "global_ad_toggle":

        enabled = not context.user_data["post_no_name"]

        await query.answer("✅ 已更新", show_alert=False)


        help_text = "📣 请发送您要的内容。\n\n支持文字、图片、视频等消息。 点击返回停止发送"

        context.user_data["post_no_name"] = enabled

        await query.edit_message_text(
            help_text,
            reply_markup=create_post_keyboard(enabled)
        )

    if action == "bottle_next":
        user_id = query.from_user.id

        posts = _load_cannel_message()

        history_data = _load_bottle_history()

        user_info = history_data.get(str(user_id))

        if not user_info:
            await query.message.reply_text("请先请求一个资源")
            return

        history = user_info["history"]
        index = user_info["index"]

        # 已浏览历史里还有下一条
        if index < len(history) - 1:
            index += 1
            user_info["index"] = index
            _save_bottle_history(history_data)
            message_id = history[index]
            post = next(
                (item for item in posts if item.get("channel_message_id") == message_id),
                None,
            )
        else:
            available_posts = [
                p for p in posts
                if p["user_id"] != user_id
                and p["channel_message_id"] not in history
            ]
            if not available_posts:
                await query.message.reply_text("没有更多资源了")
                return

            post = random.choice(available_posts)
            history.append(post["channel_message_id"])
            user_info["index"] = len(history) - 1
            _save_bottle_history(history_data)
            message_id = post["channel_message_id"]

        await query.message.delete()
        await context.bot.copy_message(
            chat_id=user_id,
            from_chat_id=(post or {}).get("channel_id") or channel_id,
            message_id=message_id,
            reply_markup=query.message.reply_markup,
        )

    if action == "bottle_prev":

        user_id = query.from_user.id

        history_data = _load_bottle_history()

        user_info = history_data.get(str(user_id))

        if not user_info:
            return

        index = user_info["index"]

        if index <= 0:
            await query.message.reply_text(
                "已经是第一条了"
            )
            return

        index -= 1

        user_info["index"] = index

        _save_bottle_history(history_data)

        message_id = user_info["history"][index]
        post = next(
            (item for item in _load_cannel_message() if item.get("channel_message_id") == message_id),
            None,
        )

        await query.message.delete()
        await context.bot.copy_message(
            chat_id=user_id,
            from_chat_id=(post or {}).get("channel_id") or channel_id,
            message_id=message_id,
            reply_markup=query.message.reply_markup,
        )

    if action == "add_friend":

        target_user_id = int(query.data.split(":")[2])
        target_user_id = int(target_user_id)
        from_user_id = query.from_user.id

        history_data = _load_bottle_history()
        user_key = str(from_user_id)
        friend_applied = history_data[user_key].setdefault(
            "friend_applied",
            {}
        )

        if str(target_user_id) in friend_applied:
            await query.message.reply_text(
                "你已经发送过好友申请了"
            )
            return

        accepter = get_user(from_user_id)

        await context.bot.send_message(
            chat_id=target_user_id,
            text= (
                f"@{accepter['username']}  想认识你"
            ),
            reply_markup=InlineKeyboardMarkup([
                [
                    InlineKeyboardButton(
                        "✅ 同意",
                        callback_data=f"publish:accept_friend:{from_user_id}"
                    ),
                    InlineKeyboardButton(
                        "❌ 拒绝",
                        callback_data=f"publish:reject_friend:{from_user_id}"
                    )
                ]
            ])
        )

        await query.message.reply_text(
            "好友申请发送成功"
        )

        friend_applied[str(target_user_id)] = True
        _save_bottle_history(history_data)
    if action == "accept_friend":
        requester_id = int(query.data.split(":")[2])

        accepter_id = query.from_user.id

        print("申请人:", requester_id)
        print("同意人:", accepter_id)

        # 从数据库读取双方信息
        requester = get_user(requester_id)
        accepter = get_user(accepter_id)

        # 通知申请人
        await context.bot.send_message(
            chat_id=requester_id,
            text=(
                "🎉 对方已同意交换联系方式\n\n"
                f"用户名：@{accepter['username']}"
            )
        )

        await query.message.delete()

        # 通知同意人
        await query.message.reply_text(
            f"已向对方发送你的联系方式，对方联系方式：@{requester['username']}"
        )



    if action == "reject_friend":
        requester_id = int(query.data.split(":")[2])

        await context.bot.send_message(
            chat_id=requester_id,
            text="❌ 对方拒绝了你的好友申请"
        )

        await query.message.delete()

        await query.message.reply_text("已拒绝")

def _protocol_auto_submission_permits(user_data: dict, *, now: Optional[float] = None) -> list[float]:
    """Return unexpired automatic-submission permits from *user_data*.

    Older running instances stored this state as a boolean.  Treat that value
    as one newly-created permit so deployments can be upgraded without
    dropping the post that was already armed.
    """
    now = time.time() if now is None else float(now)
    raw = user_data.get(PROTOCOL_AUTO_SUBMISSION_KEY)
    if raw is True:
        return [now]
    if not isinstance(raw, (list, tuple)):
        return []

    permits = []
    for value in raw:
        try:
            created_at = float(value)
        except (TypeError, ValueError):
            continue
        # A future timestamp may result from a clock adjustment.  It is still
        # a fresh permit, rather than a reason to discard an armed post.
        if created_at <= now + PROTOCOL_AUTO_SUBMISSION_TTL_SECONDS and (
            now - created_at <= PROTOCOL_AUTO_SUBMISSION_TTL_SECONDS
        ):
            permits.append(created_at)
    return permits[-PROTOCOL_AUTO_SUBMISSION_MAX_PENDING:]


def _arm_protocol_auto_submission(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Append one short-lived trusted-protocol submission permit."""
    user_data = context.user_data
    now = time.time()
    permits = _protocol_auto_submission_permits(user_data, now=now)
    permits.append(now)
    user_data[PROTOCOL_AUTO_SUBMISSION_KEY] = permits[-PROTOCOL_AUTO_SUBMISSION_MAX_PENDING:]


def _consume_protocol_auto_submission(context: ContextTypes.DEFAULT_TYPE) -> bool:
    """Consume exactly one trusted-protocol submission permit, if available."""
    user_data = context.user_data
    permits = _protocol_auto_submission_permits(user_data)
    if not permits:
        user_data.pop(PROTOCOL_AUTO_SUBMISSION_KEY, None)
        return False
    permits.pop(0)
    if permits:
        user_data[PROTOCOL_AUTO_SUBMISSION_KEY] = permits
    else:
        user_data.pop(PROTOCOL_AUTO_SUBMISSION_KEY, None)
    return True


async def handle_protocol_submission_command(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
) -> None:
    """Arm one trusted protocol-account message for direct automatic 投稿.

    The protocol forwarder invokes this immediately before it forwards a
    channel post.  Ordinary users cannot opt into this path: their Telegram
    user ID has to be present in the active Telethon-rule registry.
    """
    user = update.effective_user
    chat = update.effective_chat
    if not user or not chat or str(getattr(chat, "type", "")) != "private":
        return
    command_args = getattr(context, "args", None) or []
    history_request_id = str(command_args[0] if command_args else "").strip()
    if history_request_id:
        if not is_protocol_history_request_active(history_request_id):
            await update.message.reply_text("⏹ 该历史转发任务已停止，已忽略这条排队投稿。")
            return
        if not is_protocol_history_request_sender(history_request_id, user.id):
            await update.message.reply_text("🚫 该历史转发任务与当前协议号不匹配。")
            return
    elif not is_protocol_submission_sender(user.id):
        await update.message.reply_text("🚫 此命令仅供已启用投稿转发的协议号使用。")
        return

    # A protocol post must not be blocked by a stale keyword/proof flow from a
    # previous manual interaction in the same account.
    for key in (
        KEYWORD_INPUT_KEY,
        KEYWORD_RESULTS_KEY,
        KEYWORD_RESULTS_PAGE_KEY,
        KEYWORD_POST_RESULTS_KEY,
        KEYWORD_POST_RESULTS_PAGE_KEY,
        KEYWORD_POST_SEARCH_INPUT_KEY,
        COMMENT_TARGET_KEY,
        PENDING_PROOF_KEY,
    ):
        context.user_data.pop(key, None)
    context.user_data["post_no_name"] = True
    context.user_data["waiting_post"] = True
    _arm_protocol_auto_submission(context)


async def _start_publish_flow(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    config: Optional[dict] = None,
):
    """Begin a submission, selecting a destination for administrators first."""
    config = config if isinstance(config, dict) else load_publish_config()
    query = update.callback_query
    user = query.from_user if query else update.effective_user
    user_id = user.id if user else 0

    # The normal “我要投稿” entry is a direct publication action for super
    # administrators.  They may previously have opened a comment/search flow;
    # that session state must not silently redirect their next bot publication
    # into a discussion comment or forwarding channel.
    if is_super_admin(user_id):
        for key in (
            COMMENT_TARGET_KEY,
            KEYWORD_INPUT_KEY,
            KEYWORD_RESULTS_KEY,
            KEYWORD_RESULTS_PAGE_KEY,
            KEYWORD_POST_RESULTS_KEY,
            KEYWORD_POST_RESULTS_PAGE_KEY,
            KEYWORD_POST_SEARCH_INPUT_KEY,
            PENDING_PROOF_KEY,
        ):
            context.user_data.pop(key, None)
        context.user_data["waiting_post"] = False

    # The “继续发” action reopens the input prompt for an already selected
    # destination; it must not ask the administrator to select it again.
    if not context.user_data.get("waiting_post") and _is_submission_administrator(context, user_id):
        registry = load_publish_registry()
        targets = [target for target in _submission_targets(registry) if target.get("enabled")]
        if len(targets) > 1:
            context.user_data.pop(SUBMISSION_TARGET_SELECTION_KEY, None)
            text = "📚 请选择本次投稿要发布到的频道：\n\n后续投稿、审核与发送流程保持不变。"
            if query:
                return await query.edit_message_text(
                    text,
                    reply_markup=_submission_target_selection_keyboard(targets),
                )
            return await update.message.reply_text(
                text,
                reply_markup=_submission_target_selection_keyboard(targets),
            )
        if len(targets) == 1:
            context.user_data[SUBMISSION_TARGET_SELECTION_KEY] = targets[0]["id"]
        else:
            context.user_data.pop(SUBMISSION_TARGET_SELECTION_KEY, None)

    owner_id = _owner_id(context)
    if (
        bool(config.get("comment_forward_enabled", False))
        and user_id != owner_id
        and not is_super_admin(user_id)
        and not isinstance(context.user_data.get(COMMENT_TARGET_KEY), dict)
    ):
        if not _keyword_labels(config):
            message = "❗ 当前未配置关键词提取标签，请联系管理员在投稿设置中配置。"
            if query:
                return await query.edit_message_text(message)
            return await update.message.reply_text(message)
        context.user_data[KEYWORD_INPUT_KEY] = True
        context.user_data["waiting_post"] = False
        message = (
            "🔎 请输入需要投稿的收录老师关键词，例如：悠悠 或 @××××（名字或联系方式）\n"
            "找到对应帖子后，再发送投稿内容。"
        )
        if query:
            return await query.edit_message_text(message)
        return await update.message.reply_text(message)

    return await publish_message(update, context)


async def publish_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    context.user_data["waiting_post"] = True

    enabled = context.user_data.get("post_no_name", True)

    selected_target = _selected_submission_target(load_publish_registry(), context)
    target_note = (
        f"\n\n📍 本次发布频道：{selected_target['name']}（{selected_target['channel_id']}）"
        if selected_target else ""
    )
    help_text = (
        "📣 请发送您要投稿的内容。\n\n"
        "支持文字、图片、视频等消息。\n"
        "转发频道消息时，若该来源频道已启用格式输出规则，发布时会自动套用一次。"
        + target_note
    )

    context.user_data["post_no_name"] = enabled

    if query:

        await query.edit_message_text(
            help_text,
            reply_markup=create_post_keyboard(enabled)
        )

    else:
        await update.message.reply_text(
            help_text,
            reply_markup=create_post_keyboard(enabled)
        )

def create_post_keyboard(enabled: bool):
    rows = [
        [
            # InlineKeyboardButton(
            #     f"{'✅' if enabled else '🚫'} 匿名投稿",
            #     callback_data=f"{CALLBACK_PREFIX}:global_ad_toggle",
            # ),
            InlineKeyboardButton(
                "✅ 继续发",
                callback_data="publish:publish",
            ),
            InlineKeyboardButton(
                "⬅️ 返回",
                callback_data="start:back",
            ),
        ]
    ]
    return InlineKeyboardMarkup(rows)


def _finish_submission_if_needed(context: ContextTypes.DEFAULT_TYPE, config: dict) -> None:
    """End the current submission session when continuous submission is off."""
    if bool(config.get("continuous_submission_enabled", True)):
        return
    context.user_data["waiting_post"] = False
    context.user_data.pop(PENDING_PROOF_KEY, None)
    context.user_data.pop(COMMENT_TARGET_KEY, None)
    context.user_data.pop(SUBMISSION_TARGET_SELECTION_KEY, None)


async def _flush_media_group_submission(context: ContextTypes.DEFAULT_TYPE):
    job_data = context.job.data if context.job else {}
    key = str((job_data or {}).get("key") or "")
    revision = int((job_data or {}).get("revision") or 0)
    buffers = context.application.bot_data.get(MEDIA_GROUP_BUFFER_KEY, {})
    entry = buffers.get(key) if isinstance(buffers, dict) else None
    if not isinstance(entry, dict) or int(entry.get("revision") or 0) != revision:
        return

    buffers.pop(key, None)
    message = entry.get("message")
    message_ids = entry.get("message_ids") or []
    if not message or not message_ids:
        return
    try:
        await _handle_wall_publish_message(
            SimpleNamespace(message=message),
            context,
            source_message_ids=message_ids,
        )
    except Exception as exc:
        print(f"投稿相册处理失败: {exc}")
        await context.bot.send_message(
            chat_id=entry["chat_id"],
            text=f"❌ 投稿相册发送失败：{exc}",
        )


async def _queue_media_group_submission(update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.message
    if not msg or not msg.from_user or not getattr(msg, "media_group_id", None):
        return

    key = f"{msg.chat_id}:{msg.from_user.id}:{msg.media_group_id}"
    buffers = context.application.bot_data.setdefault(MEDIA_GROUP_BUFFER_KEY, {})
    entry = buffers.setdefault(
        key,
        {
            "chat_id": msg.chat_id,
            "user_id": msg.from_user.id,
            "message": msg,
            "message_ids": [],
            "revision": 0,
        },
    )
    if msg.message_id not in entry["message_ids"]:
        entry["message_ids"].append(msg.message_id)
    # Keep the first album item as the representative message: it normally
    # carries the caption and is therefore the correct source for keywords.
    entry["message_ids"].sort()
    entry["revision"] = int(entry.get("revision") or 0) + 1

    # Proof albums are review-only and do not go through the clone/upload
    # path that needs the longer debounce for ordinary 投稿 media groups.
    wait_seconds = (
        PROOF_MEDIA_GROUP_WAIT_SECONDS
        if context.user_data.get(PENDING_PROOF_KEY)
        else MEDIA_GROUP_WAIT_SECONDS
    )

    context.job_queue.run_once(
        _flush_media_group_submission,
        when=wait_seconds,
        data={"key": key, "revision": entry["revision"]},
        name=f"publish-media-group:{key}",
        chat_id=msg.chat_id,
        user_id=msg.from_user.id,
    )


async def handle_wall_publish(update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """Handle one active submission and report whether it consumed the message."""
    if not context.user_data.get("waiting_post"):
        return False
    msg = update.message
    if msg and getattr(msg, "media_group_id", None):
        await _queue_media_group_submission(update, context)
        return True
    await _handle_wall_publish_message(update, context)
    return True


async def _handle_wall_publish_message(
    update,
    context: ContextTypes.DEFAULT_TYPE,
    *,
    source_message_ids: Optional[list[int]] = None,
):
    if not context.user_data.get("waiting_post"):
        return

    msg = update.message
    if not msg or not msg.from_user:
        return

    source_message_ids = source_message_ids or [msg.message_id]
    source_message_ids = sorted({int(message_id) for message_id in source_message_ids})

    # The same private update can reach this flow through overlapping routing
    # handlers. Publish it only once; otherwise the second path may copy the
    # original message after the first path has already sent the filtered one.
    source_key = f"{msg.chat_id}:{','.join(str(message_id) for message_id in source_message_ids)}"
    dedup = context.application.bot_data.setdefault(PUBLISH_SOURCE_DEDUP_KEY, {})
    now = time.time()
    if isinstance(dedup, dict):
        for key, timestamp in list(dedup.items()):
            if now - float(timestamp or 0) > PUBLISH_SOURCE_DEDUP_TTL_SECONDS:
                dedup.pop(key, None)
        if source_key in dedup:
            print(f"ℹ️ 已跳过重复投稿处理 source={source_key}")
            return
        dedup[source_key] = now

    root_config = load_publish_registry()
    selected_target = _selected_submission_target(root_config, context)
    config = (
        load_publish_profile(selected_target["id"])
        if selected_target
        else load_default_publish_profile(root_config)
    )
    main_channel_id = _as_int(config.get("channel_id"))
    if main_channel_id is None:
        await msg.reply_text("✅ 暂未配置发布频道，感谢参与！")
        return

    # The next user message is the proof for an already saved submission.
    proof_submission_id = context.user_data.get(PENDING_PROOF_KEY)
    if proof_submission_id:
        pending = _load_pending_submissions()
        submission = pending.get(proof_submission_id)
        if not isinstance(submission, dict) or submission.get("status") != "awaiting_proof":
            context.user_data.pop(PENDING_PROOF_KEY, None)
            return await msg.reply_text("❗ 未找到待上传凭证的投稿，请重新发起投稿。")

        submission["proof_chat_id"] = msg.chat_id
        submission["proof_message_id"] = source_message_ids[0]
        submission["proof_message_ids"] = source_message_ids
        submission["proof_uploaded_at"] = int(time.time())
        submission["status"] = "pending"
        pending[proof_submission_id] = submission
        _save_pending_submissions(pending)
        try:
            await _send_submission_for_review(context, proof_submission_id, submission)
        except Exception as exc:
            submission.pop("proof_chat_id", None)
            submission.pop("proof_message_id", None)
            submission.pop("proof_message_ids", None)
            submission.pop("proof_uploaded_at", None)
            submission["status"] = "awaiting_proof"
            pending[proof_submission_id] = submission
            _save_pending_submissions(pending)
            print("转发投稿及凭证审核失败:", exc)
            await msg.reply_text(f"❌ 提交审核失败：{exc}")
            return

        context.user_data.pop(PENDING_PROOF_KEY, None)
        _finish_submission_if_needed(context, config)
        await msg.reply_text("🕒 凭证已收到，投稿已提交，等待管理员审核。")
        return

    owner_id = _owner_id(context)
    protocol_auto_submission = _consume_protocol_auto_submission(context)
    # A rule-enabled protocol account is an explicit automation source. Treat
    # its next native channel forward as a direct 投稿: it must not get stuck
    # waiting for a manual keyword choice or proof upload.
    is_owner_submission = bool(
        protocol_auto_submission
        or msg.from_user.id == owner_id
        or has_admin_permission(context, msg.from_user.id, "submission_config")
    )
    comment_target = context.user_data.pop(COMMENT_TARGET_KEY, None)
    comment_target = comment_target if isinstance(comment_target, dict) else None
    comment_forward_enabled = bool(config.get("comment_forward_enabled", False))

    submission_kind = "main"
    target_channel_id = main_channel_id
    if comment_forward_enabled and comment_target:
        submission_kind = "comment"
    elif comment_forward_enabled and not is_owner_submission:
        submission_kind = "forward"
        target_channel_id = _as_int(config.get("forward_channel_id"))
        if target_channel_id is None:
            await msg.reply_text("❌ 未设置转发频道，暂时无法提交投稿。")
            return

    bot_publish_rule_text = None
    # The field whitelist replaces the normal formatter output completely.
    # Do it first so we do not spend time resolving a format-output rule whose
    # result would immediately be discarded by this channel rule.
    if submission_kind == "main" and bool(config.get("bot_publish_rule_enabled", False)):
        filtered_text = _apply_bot_publish_rule(
            str(msg.text or msg.caption or ""), config
        )
        if filtered_text is None:
            fields = "、".join(_bot_publish_rule_fields(config)) or "未设置"
            await msg.reply_text(
                f"❌ 机器人发布规则未匹配到可保留字段。当前字段：{fields}。"
            )
            return
        bot_publish_rule_text = filtered_text
        format_output = {
            "text": filtered_text,
            "entities": [],
            "rule_id": "bot_publish_rule",
            "report_id": "",
        }
    else:
        try:
            format_output = await _format_submission_once(context, msg)
        except Exception as exc:
            print("投稿格式化失败:", exc)
            await msg.reply_text(f"❌ 投稿格式化失败：{exc}")
            return

    original_info_token = (
        _store_original_publish_info(msg, channel_id=main_channel_id)
        if bot_publish_rule_text else ""
    )
    if original_info_token:
        original_url = await _original_info_deep_link(context, original_info_token)
        if original_url:
            original_link_line = f"📄 原始信息：{original_url}"
            final_text = f"{str(format_output.get('text') or '').rstrip()}\n\n{original_link_line}"
            max_length = 4096 if msg.text is not None else 1024
            if len(final_text) > max_length:
                await msg.reply_text(
                    "❌ 筛选后的内容加上原始信息链接超出 Telegram 长度限制，请缩短内容。"
                )
                return
            format_output["text"] = final_text

    # Non-owner submissions use review when it is enabled.
    if bool(config.get("review_enabled", False)) and not is_owner_submission:
        if owner_id is None:
            await msg.reply_text("❌ 未配置机器人所有者，暂时无法提交审核。")
            return

        submission_id = uuid.uuid4().hex[:16]
        anonymous_submission = bool(context.user_data.get("post_no_name", False))
        submission = {
            "status": "pending",
            "user_id": msg.from_user.id,
            "user_chat_id": msg.chat_id,
            "username": msg.from_user.username,
            "anonymous": anonymous_submission,
            "author": _submission_author_text(msg),
                # "匿名投稿" if anonymous_submission else _submission_author_text(msg),
            # Anonymous comments reveal only the sender's nickname in the
            # public report; usernames and IDs remain hidden.
            "report_author": "匿名投稿" if anonymous_submission else _comment_author(msg),
                
                # _comment_nickname(msg)
            "report_content": _comment_content(msg),
            "user_message_id": source_message_ids[0],
            "source_message_ids": source_message_ids,
            "submitted_at": int(time.time()),
            "submission_kind": submission_kind,
            "target_channel_id": target_channel_id,
            "format_output": format_output,
            "format_output_is_text": msg.text is not None,
            "publish_profile_id": config.get(PUBLISH_PROFILE_META_KEY),
            "bot_publish_rule_text": bot_publish_rule_text,
            "original_info_token": original_info_token,
        }
        if comment_target:
            submission["comment_target"] = comment_target
            # Persist the recipient at submission time, so review notices keep
            # showing who the user submitted for even if keyword mappings change.
            submission["recipient"] = _comment_target_recipient_text(comment_target)

        pending = _load_pending_submissions()
        if bool(config.get("proof_required", False)):
            submission["status"] = "awaiting_proof"
            pending[submission_id] = submission
            _save_pending_submissions(pending)
            context.user_data[PENDING_PROOF_KEY] = submission_id
            await msg.reply_text(
                "📎 请继续上传审核凭证。\n"
                "支持文字、图片、视频、文件等；凭证仅供审核，不会发布到频道。"
            )
            return

        submission["status"] = "pending"
        pending[submission_id] = submission
        _save_pending_submissions(pending)
        try:
            await _send_submission_for_review(context, submission_id, submission)
        except Exception as exc:
            pending.pop(submission_id, None)
            _save_pending_submissions(pending)
            print("转发投稿审核失败:", exc)
            await msg.reply_text(f"❌ 提交审核失败：{exc}")
            return

        _finish_submission_if_needed(context, config)
        await msg.reply_text("🕒 投稿已提交，等待管理员审核。")
        return

    # Direct publication can also originate from a regular user when review is
    # disabled. Preserve their chosen anonymous/real-name mode for any public
    # report generated from this submission.
    anonymous_submission = bool(context.user_data.get("post_no_name", False))
    submission = {
        "user_chat_id": msg.chat_id,
        "user_message_id": source_message_ids[0],
        "source_message_ids": source_message_ids,
        "anonymous": anonymous_submission,
        "report_author": "匿名投稿" if anonymous_submission else _comment_author(msg),
        "report_content": _comment_content(msg),
        "format_output": format_output,
        "format_output_is_text": msg.text is not None,
        "publish_profile_id": config.get(PUBLISH_PROFILE_META_KEY),
        "bot_publish_rule_text": bot_publish_rule_text,
        "original_info_token": original_info_token,
        "keyword_entries": (
            _extract_routing_keywords(msg, config)
            if (
                (
                    comment_forward_enabled
                    or bool(config.get("checkin_enabled", False))
                    or bool(config.get("collection_display_enabled", False))
                )
                and is_owner_submission
                and submission_kind == "main"
            )
            else []
        ),
    }
    report_id = ""
    report_url = ""
    if (
        bool(config.get("report_link_enabled", False))
        and comment_forward_enabled
        and is_owner_submission
        and submission_kind == "main"
    ):
        formatter_report_id = str((format_output or {}).get("report_id") or "").strip()
        report_id = formatter_report_id or _report_id_from_subject_entries(
            submission.get("keyword_entries", [])
        )
        report_url = await _report_deep_link(context, report_id) or ""

    # A matched format-output rule may already have appended the same report
    # URL. Keep that formatter-owned link and only append the write-report
    # action below; otherwise the published post gets two report links.
    report_link_embedded = _format_output_embeds_report_url(
        format_output, report_url
    )

    try:
        if submission_kind == "comment":
            published = await _publish_comment_and_forward(context, {
                **submission,
                "comment_target": comment_target,
            }, config)
            target_channel_id = _as_int(config.get("forward_channel_id"))
        else:
            add_comment_button = bool(
                comment_forward_enabled
                and is_owner_submission
                and submission_kind == "main"
            )
            published = None
            if bot_publish_rule_text and len(source_message_ids) == 1:
                published = await _send_bot_rule_message_directly(
                    context,
                    msg,
                    int(target_channel_id),
                    str(format_output.get("text") or ""),
                    config,
                    add_comment_button=add_comment_button,
                )
            if published is None:
                published = await _copy_submission_to_channel(
                    context,
                    submission,
                    target_channel_id,
                    config,
                    add_comment_button=add_comment_button,
                )
        if getattr(published, "scheduled", False):
            if submission_kind == "main" and _as_int(target_channel_id) is not None:
                _queue_main_publication_follow_up(
                    target_channel_id=int(target_channel_id),
                    expected_text=_message_publish_text(msg),
                    expected_message_count=len(_submission_message_ids(submission)),
                    report_id=report_id,
                    report_url=report_url,
                    keyword_entries=submission.get("keyword_entries", []),
                    mirror_to_backup=True,
                    report_link_embedded=report_link_embedded,
                    comment_submission_link_enabled=(
                        comment_forward_enabled
                        and is_owner_submission
                        and submission_kind == "main"
                    ),
                    source_chat_id=msg.chat_id,
                    source_message_id=msg.message_id,
                    source_message_ids=_submission_message_ids(submission),
                )
            _finish_submission_if_needed(context, config)
            return await msg.reply_text(
                "✅ Telegram 已接收投稿，正在排队发布；实际发出后会自动收录关键词、打卡和报告链接。"
            )
        if report_id and report_url:
            _create_comment_report(
                int(target_channel_id),
                published.message_id,
                report_id,
                subject_entries=submission.get("keyword_entries", []),
            )

        should_append_comment_link = bool(
            comment_forward_enabled
            and is_owner_submission
            and submission_kind == "main"
        )
        link_source = _published_link_source(context, msg, submission)
        if should_append_comment_link:
            await _append_comment_submission_link_to_original_post(
                context,
                link_source,
                int(target_channel_id),
                published.message_id,
                report_url="" if report_link_embedded else report_url,
            )
        elif report_url and not report_link_embedded:
            await _append_report_link_to_original_post(
                context,
                link_source,
                int(target_channel_id),
                published.message_id,
                report_url,
            )
        if submission_kind == "main":
            # Backup replication is optional and can involve a slow protocol
            # account/entity lookup. Do it in the background so a successful
            # primary-channel publication returns immediately.
            context.application.create_task(
                _mirror_main_post_to_backup(
                    context,
                    config,
                    int(target_channel_id),
                    published.message_id,
                    main_message_ids=getattr(published, "message_ids", None),
                ),
                name=f"publish-backup:{target_channel_id}:{published.message_id}",
            )
        _append_published_submission(msg, published.message_id, target_channel_id)
        _finish_submission_if_needed(context, config)
        await _retry_flood_control(
            lambda: msg.reply_text("✅ 发送成功"),
            action="发送投稿成功通知",
        )
    except Exception as exc:
        print("投稿失败:", exc)
        await msg.reply_text(f"❌ 发送失败：{exc}")

# =========================
# 文本输入处理
# =========================

async def _handle_template_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    msg = update.message
    if not msg or not msg.text:
        return False

    # Keep ``raw_text`` for the body.  ``text`` is only for commands and
    # validation, so leading/trailing newlines in a template are not removed.
    raw_text = msg.text
    text = raw_text.strip()
    draft = context.user_data.get(TEMPLATE_DRAFT_KEY)
    if isinstance(draft, dict):
        if text in {"取消", "返回"}:
            context.user_data.pop(TEMPLATE_DRAFT_KEY, None)
            await msg.reply_text("已取消模板编辑。")
            return True

        step = draft.get("step")
        is_edit = str(step).startswith("edit_")

        if step in {"name", "edit_name"}:
            if not text or len(text) > 50:
                await msg.reply_text("模板名称不能为空且不能超过 50 个字符。")
                return True
            draft["name"] = text
            if is_edit:
                draft["step"] = "edit_menu"
                await msg.reply_text(
                    "模板名称已更新。请选择继续修改的项目，或保存修改：",
                    reply_markup=_template_edit_keyboard(draft),
                )
            else:
                draft["step"] = "text"
                await msg.reply_text(
                    "请输入模板正文。可使用 {键名} 占位符，例如：\n"
                    "【艺名】：{艺名}\n【联系】：{联系方式}\n\n"
                    "如果消息本身带有粗体、斜体、下划线或链接，请在下一步选择 HTML 格式以保留它们。"
                )
            return True

        if step in {"text", "edit_text"}:
            if not text or len(raw_text) > 3500:
                await msg.reply_text("模板正文不能为空且不能超过 3500 个字符。")
                return True

            # ``Message.text_html`` is generated from the entities Telegram
            # received with this message.  Storing both forms lets the user
            # decide *afterwards* whether to use plain text or HTML without
            # losing the original rich formatting.
            rich_text = getattr(msg, "text_html", None)
            draft["body_plain"] = raw_text
            draft["body_html"] = rich_text if isinstance(rich_text, str) else raw_text
            draft["after_format_step"] = "edit_menu" if is_edit else "buttons"
            draft["step"] = "format"
            await msg.reply_text("请选择文本格式：", reply_markup=_template_format_keyboard())
            return True

        if step in {"buttons", "edit_buttons"}:
            if text in {"无", "跳过", "none"}:
                draft["buttons"] = []
            else:
                buttons = []
                for line in raw_text.splitlines():
                    if not line.strip():
                        continue
                    if "|" not in line:
                        await msg.reply_text("❗ 每行格式应为：按钮文字 | https://链接")
                        return True
                    label, url = [part.strip() for part in line.split("|", 1)]
                    test_url = TEMPLATE_KEY_PATTERN.sub("value", url)
                    if not label or not _normalize_button_url(test_url):
                        await msg.reply_text("❗ 按钮文字或链接无效，请重新输入。")
                        return True
                    buttons.append({"text": label[:64], "url": url})
                draft["buttons"] = buttons

            if is_edit:
                draft["step"] = "edit_menu"
                await msg.reply_text(
                    "文本超链接已更新。请选择继续修改的项目，或保存修改：",
                    reply_markup=_template_edit_keyboard(draft),
                )
                return True

            if draft.get("buttons"):
                draft["step"] = "button_columns"
                await msg.reply_text(
                    "每行显示几个文本超链接？请输入 1-8。\n"
                    "同一行的链接会以空格隔开，达到数量后自动换行。"
                )
                return True
            draft["button_columns"] = 1
            draft["step"] = "confirm"
            await msg.reply_text(
                _template_draft_preview(draft),
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("✅ 保存模板", callback_data="publish:template_save")],
                    [InlineKeyboardButton("❌ 取消", callback_data="publish:template_cancel")],
                ]),
            )
            return True

        if step in {"button_columns", "edit_button_columns"}:
            try:
                columns = int(text)
            except (TypeError, ValueError):
                columns = 0
            if not 1 <= columns <= 8:
                await msg.reply_text("❗ 请输入 1 到 8 之间的整数。")
                return True
            draft["button_columns"] = columns
            if is_edit:
                draft["step"] = "edit_menu"
                await msg.reply_text(
                    "每行链接数已更新。请选择继续修改的项目，或保存修改：",
                    reply_markup=_template_edit_keyboard(draft),
                )
            else:
                draft["step"] = "confirm"
                await msg.reply_text(
                    _template_draft_preview(draft),
                    reply_markup=InlineKeyboardMarkup([
                        [InlineKeyboardButton("✅ 保存模板", callback_data="publish:template_save")],
                        [InlineKeyboardButton("❌ 取消", callback_data="publish:template_cancel")],
                    ]),
                )
            return True

    flow = context.user_data.get(TEMPLATE_FLOW_KEY)
    if isinstance(flow, dict) and not flow.get("ready"):
        if text in {"取消", "返回"}:
            context.user_data.pop(TEMPLATE_FLOW_KEY, None)
            config = load_publish_config()
            await msg.reply_text(
                "已取消本次模板发布，请重新选择模板：",
                reply_markup=_template_publish_keyboard(config),
            )
            return True
        keys = flow.get("keys", [])
        index = int(flow.get("index", 0) or 0)
        if index < 0 or index >= len(keys):
            context.user_data.pop(TEMPLATE_FLOW_KEY, None)
            await msg.reply_text("模板填写状态已失效，请重新选择模板。")
            return True
        flow.setdefault("values", {})[keys[index]] = raw_text
        index += 1
        flow["index"] = index
        template = _template_by_id(load_publish_config(), int(flow.get("template_id", 0) or 0))
        if not template:
            context.user_data.pop(TEMPLATE_FLOW_KEY, None)
            await msg.reply_text("模板不存在，请重新选择。")
            return True
        if index < len(keys):
            await msg.reply_text(f"请填写第 {index + 1}/{len(keys)} 项：\n\n{keys[index]}")
            return True
        flow["ready"] = True
        await msg.reply_text(
            _template_flow_preview(template, flow.get("values", {})),
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("✅ 确认发布", callback_data="publish:template_confirm")],
                [InlineKeyboardButton("❌ 取消", callback_data="publish:template_cancel")],
            ]),
            parse_mode=_render_template(template, flow.get("values", {}))[2],
        )
        return True

    return False


async def _handle_keyword_search_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    if not (context.user_data or {}).get(KEYWORD_INPUT_KEY):
        return False
    if (context.user_data or {}).get("waiting_post"):
        return False

    msg = update.message
    if not msg or not msg.text:
        if msg:
            await msg.reply_text("❗ 请发送文字关键词。")
        return True
    query = msg.text.strip()
    if query in {"取消", "返回"}:
        context.user_data.pop(KEYWORD_INPUT_KEY, None)
        context.user_data.pop(KEYWORD_RESULTS_KEY, None)
        context.user_data.pop(KEYWORD_RESULTS_PAGE_KEY, None)
        await msg.reply_text("✅ 已取消关键词搜索。")
        return True
    # Prefer a linked-discussion parent so approved content can become a
    # native comment.  Recovery is best-effort: a missing mapping must not hide
    # an otherwise indexed post, because approval can still forward the content.
    recovered, recovery_failed = await _restore_missing_discussion_mappings_for_keyword(
        context, query
    )
    if recovered:
        print(f"投稿关键词搜索已恢复讨论组映射：{recovered} 条，query={query!r}")

    # A new keyword invalidates buttons generated for the previous one.
    context.user_data.pop(KEYWORD_RESULTS_KEY, None)
    context.user_data.pop(KEYWORD_RESULTS_PAGE_KEY, None)
    # A discussion mapping is preferred, but it is not required to accept a
    # submission. After a main/backup promotion a historical post can retain
    # its keyword index before its linked-discussion parent is recoverable.
    # The approval flow already falls back to the forwarding channel and the
    # report when that parent is missing, so keep this collected post usable.
    routes = _find_keyword_routes(query, require_discussion=False)
    if not routes:
        if recovery_failed:
            await msg.reply_text(
                "❗ 找到了收录帖子，但暂时无法恢复它的评论区映射；"
                "请稍后重试，或联系管理员检查频道讨论组。"
            )
        else:
            await msg.reply_text("❗ 未找到对应收录帖子。请检查关键词，或等待管理员发布带关键词的新帖子后重试。")
        return True
    if len(routes) == 1:
        route = routes[0]
        context.user_data.pop(KEYWORD_INPUT_KEY, None)
        context.user_data[COMMENT_TARGET_KEY] = {
            "channel_id": route["channel_id"],
            "message_id": route["channel_message_id"],
        }
        # Keep this consistent with the multiple-result flow: the user must
        # explicitly choose anonymous or real-name submission before input.
        context.user_data["waiting_post"] = False
        link = await _route_message_link(context, route)
        await msg.reply_text(
            f"✅ 已匹配 {route.get('label', '关键词')}：{route.get('raw', route.get('key'))}。\n"
            "请选择匿名投稿或实名投稿，选择后才会开始输入投稿内容。",
            reply_markup=_keyword_submission_mode_keyboard(route, link),
        )
        return True

    context.user_data[KEYWORD_RESULTS_KEY] = routes
    context.user_data[KEYWORD_RESULTS_PAGE_KEY] = 1
    _visible_routes, page, pages, _start = _keyword_result_page(routes, 1)
    await msg.reply_text(
        f"找到 {len(routes)} 个收录帖子，请选择（第 {page}/{pages} 页）：",
        reply_markup=_keyword_submission_results_keyboard(routes, page),
    )
    return True


async def _handle_reject_reason_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    stage = (context.user_data or {}).get(REJECT_REASON_KEY)
    if not isinstance(stage, dict):
        return False

    msg = update.message
    if not msg:
        return True
    if not update.effective_user or not has_admin_permission(
        context, update.effective_user.id, "submission_review"
    ):
        context.user_data.pop(REJECT_REASON_KEY, None)
        return False
    if not msg.text:
        await msg.reply_text("❗ 请发送文字形式的拒绝原因，或发送“取消”。")
        return True

    submission_id = stage.get("submission_id")
    text = msg.text.strip()
    if text in {"取消", "返回"}:
        context.user_data.pop(REJECT_REASON_KEY, None)
        pending = _load_pending_submissions()
        submission = pending.get(submission_id)
        try:
            if isinstance(submission, dict) and stage.get("review_chat_id"):
                await context.bot.edit_message_text(
                    chat_id=stage["review_chat_id"],
                    message_id=stage["review_message_id"],
                    text=_review_prompt_text({**submission, "id": submission_id}),
                    reply_markup=_review_keyboard(submission_id),
                )
        except Exception as exc:
            print("恢复审核消息失败:", exc)
        await msg.reply_text("✅ 已取消拒绝，投稿仍可继续审核。")
        return True

    if not text:
        await msg.reply_text("❗ 拒绝原因不能为空。")
        return True
    if len(text) > 3000:
        await msg.reply_text("❗ 拒绝原因不能超过 3000 个字符。")
        return True

    pending = _load_pending_submissions()
    submission = pending.get(submission_id)
    if not isinstance(submission, dict) or submission.get("status") != "pending":
        context.user_data.pop(REJECT_REASON_KEY, None)
        await msg.reply_text("❗ 该投稿已处理或不存在。")
        return True

    await _finalize_rejection(context, submission_id, submission, text)
    context.user_data.pop(REJECT_REASON_KEY, None)
    try:
        if stage.get("review_chat_id"):
            await context.bot.edit_message_text(
                chat_id=stage["review_chat_id"],
                message_id=stage["review_message_id"],
                text="❌ 投稿已拒绝，已通知投稿人。",
            )
    except Exception as exc:
        print("更新审核拒绝消息失败:", exc)
    await msg.reply_text("❌ 已拒绝投稿，已通知投稿人拒绝原因。")
    return True

async def _handle_group_keyword_reply_settings_input(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> bool:
    draft = (context.user_data or {}).get(GROUP_KEYWORD_REPLY_STAGE_KEY)
    if not isinstance(draft, dict):
        return False
    msg = update.message
    if not msg or not msg.text:
        return True
    if not update.effective_user or not has_admin_permission(
        context, update.effective_user.id, "submission_config"
    ):
        context.user_data.pop(GROUP_KEYWORD_REPLY_STAGE_KEY, None)
        return False

    text = msg.text.strip()
    if text in {"取消", "返回"}:
        context.user_data.pop(GROUP_KEYWORD_REPLY_STAGE_KEY, None)
        config = load_publish_config()
        await msg.reply_text(
            "已取消群关键词回复规则配置。",
            reply_markup=_group_keyword_reply_settings_keyboard(config),
        )
        return True

    step = str(draft.get("step") or "")
    config = load_publish_config()

    if draft.get("mode") == "field" and step == "field":
        field = str(draft.get("field") or "")
        rule_id = _as_int(draft.get("id"))
        rules = _keyword_group_reply_rules(config)
        rule = next((item for item in rules if item["id"] == rule_id), None)
        if not rule:
            context.user_data.pop(GROUP_KEYWORD_REPLY_STAGE_KEY, None)
            await msg.reply_text("❗ 规则不存在或已删除。")
            return True
        if field == "input_label":
            if not text or len(text) > 30:
                await msg.reply_text("❗ 字段不能为空，且不能超过 30 个字符。")
                return True
            rule[field] = text
        elif field == "reply_label":
            if text in {"无", "-"}:
                rule[field] = ""
                rule["display_text"] = "已找到对应帖子"
                rule["default_text"] = ""
                rule["button_text"] = "查看对应帖子"
            elif len(text) > 30:
                await msg.reply_text("❗ 回复字段不能超过 30 个字符。")
                return True
            else:
                rule[field] = text
        elif field == "display_text":
            if text == "默认":
                rule[field] = (
                    f"{rule.get('reply_label')}：{{value}}"
                    if rule.get("reply_label") else "已找到对应帖子"
                )
            elif not text or len(text) > 500:
                await msg.reply_text("❗ 显示文案不能为空，且不能超过 500 个字符。")
                return True
            else:
                rule[field] = msg.text[:500]
        elif field == "default_text":
            rule[field] = "" if text in {"无", "-"} else msg.text[:500]
        elif field == "button_text":
            value = (
                "联系 {value}" if rule.get("reply_label") else "查看对应帖子"
            ) if text in {"默认", "-"} else text
            if not value or len(value) > 64:
                await msg.reply_text("❗ 按钮文案不能为空，且不能超过 64 个字符。")
                return True
            rule[field] = value
        else:
            context.user_data.pop(GROUP_KEYWORD_REPLY_STAGE_KEY, None)
            return False

        config["keyword_group_reply_rules"] = rules
        save_publish_config(config)
        context.user_data.pop(GROUP_KEYWORD_REPLY_STAGE_KEY, None)
        await msg.reply_text(
            "✅ 字段已更新。\n\n" + _group_keyword_reply_rule_text(rule),
            reply_markup=_group_keyword_reply_rule_keyboard(rule),
        )
        return True

    if step == "input_label":
        if not text or len(text) > 30:
            await msg.reply_text("❗ 输入关键词字段不能为空，且不能超过 30 个字符。")
            return True
        draft["input_label"] = text
        draft["step"] = "reply_label"
        await msg.reply_text(
            "请输入回复关键词字段名，例如：联系方式。\n"
            "发送“无”则不配置回复字段，按钮将直接跳转到对应帖子。"
        )
        return True

    if step == "reply_label":
        if text in {"无", "-"}:
            draft["reply_label"] = ""
            draft["display_text"] = "已找到对应帖子"
            draft["default_text"] = ""
            draft["step"] = "button_text"
            await msg.reply_text(
                "未配置回复字段，按钮将直接跳转对应帖子。\n"
                "请输入按钮文案，例如：查看对应帖子；发送“默认”使用默认文案。"
            )
            return True
        if len(text) > 30:
            await msg.reply_text("❗ 回复关键词字段不能超过 30 个字符。")
            return True
        draft["reply_label"] = text
        draft["step"] = "display_text"
        await msg.reply_text(
            "请输入机器人在群里回复用户的显示文案，例如：联系方式：{value}。\n"
            "可使用 {keyword}（用户输入）、{value}（第一个联系方式）、{values}（全部联系方式）。"
        )
        return True

    if step == "display_text":
        if not text or len(text) > 500:
            await msg.reply_text("❗ 显示文案不能为空，且不能超过 500 个字符。")
            return True
        draft["display_text"] = msg.text[:500]
        draft["step"] = "default_text"
        await msg.reply_text(
            "请输入用户点击联系方式后，打开对方私聊时自动带入的默认文字。\n"
            "可使用 {keyword}、{value}、{contacts} 占位符；发送“无”可跳过。"
        )
        return True

    if step == "default_text":
        draft["default_text"] = "" if text in {"无", "-"} else msg.text[:500]
        draft["step"] = "button_text"
        await msg.reply_text(
            "请输入联系方式按钮文案，例如：联系 {value}。\n"
            "可使用 {value}（@用户名）和 {keyword}（用户输入的艺名）；发送“默认”使用“联系 {value}”。"
        )
        return True

    if step == "button_text":
        button_text = (
            "联系 {value}" if draft.get("reply_label") else "查看对应帖子"
        ) if text in {"默认", "-"} else text
        if not button_text or len(button_text) > 64:
            await msg.reply_text("❗ 按钮文案不能为空，且不能超过 64 个字符。")
            return True
        draft["button_text"] = button_text
        rule = {
            "id": int(draft["id"]),
            "input_label": str(draft["input_label"]),
            "reply_label": str(draft["reply_label"]),
            "display_text": str(draft.get("display_text") or "{value}"),
            "default_text": str(draft.get("default_text") or ""),
            "button_text": button_text,
            "enabled": bool(draft.get("enabled", True)),
        }
        rules = [item for item in _keyword_group_reply_rules(config) if item["id"] != rule["id"]]
        rules.append(rule)
        rules.sort(key=lambda item: item["id"])
        config["keyword_group_reply_rules"] = rules
        save_publish_config(config)
        context.user_data.pop(GROUP_KEYWORD_REPLY_STAGE_KEY, None)
        await msg.reply_text(
            "✅ 群关键词回复规则已保存。\n\n" + _group_keyword_reply_rule_text(rule),
            reply_markup=_group_keyword_reply_rule_keyboard(rule),
        )
        return True

    context.user_data.pop(GROUP_KEYWORD_REPLY_STAGE_KEY, None)
    return False

async def _group_keyword_reply_interceptor(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if await _handle_group_keyword_reply(update, context):
        raise ApplicationHandlerStop


async def _keyword_search_interceptor(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Give active keyword search first chance to consume private text.

    If there is no active search/template flow, processing returns normally and
    the bidirectional private-forward handlers can continue.
    """
    if await _handle_user_mark_settings_input(update, context):
        raise ApplicationHandlerStop
    if await _handle_collection_display_settings_input(update, context):
        raise ApplicationHandlerStop
    if await _handle_checkin_settings_input(update, context):
        raise ApplicationHandlerStop
    if await _handle_report_comment_edit_input(update, context):
        raise ApplicationHandlerStop
    if await _handle_report_username_migration_input(update, context):
        raise ApplicationHandlerStop
    if await _handle_group_keyword_reply_settings_input(update, context):
        raise ApplicationHandlerStop
    if await _handle_template_input(update, context):
        raise ApplicationHandlerStop
    # Publish/channel configuration prompts must be consumed before bot.py's
    # private-forward handler.  Otherwise always-on input search would yield,
    # but the channel ID could still be forwarded before group=10 saves it.
    if _has_active_publish_text_input_state(context.user_data):
        await _handle_text_input(update, context)
        raise ApplicationHandlerStop
    if await _handle_keyword_search_input(update, context):
        raise ApplicationHandlerStop
    if await _handle_keyword_post_search_input(update, context):
        raise ApplicationHandlerStop
    if await _handle_username_report_lookup(update, context):
        raise ApplicationHandlerStop


async def _handle_collection_display_settings_input(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> bool:
    field = context.user_data.get(COLLECTION_DISPLAY_SETTING_KEY)
    if not field:
        return False
    if not update.message or not update.message.text or not update.effective_user:
        return True
    # The settings panel is available to bots that expose this management
    # entry, so its follow-up text input must use the same permission rule as
    # the callback instead of silently rejecting non-master bot contexts.
    if not has_admin_permission(context, update.effective_user.id, "submission_config"):
        context.user_data.pop(COLLECTION_DISPLAY_SETTING_KEY, None)
        await update.message.reply_text("❗ 你没有收录展示配置权限。")
        return True

    value = update.message.text.strip()
    config = load_publish_config()
    if value in {"取消", "返回"}:
        context.user_data.pop(COLLECTION_DISPLAY_SETTING_KEY, None)
        await update.message.reply_text(
            "已取消收录展示设置修改。",
            reply_markup=_collection_display_settings_keyboard(config),
        )
        return True

    if field in {"collection_display_command_text", "collection_display_text"}:
        if not value or len(value) > 30:
            await update.message.reply_text("❗ 文案不能为空且不能超过 30 个字符。")
            return True
        if field == "collection_display_command_text":
            reserved = {
                _checkin_command_text(config, "checkin_command_text", "打卡"),
                _checkin_command_text(config, "checkin_cancel_command_text", "取消打卡"),
                _checkin_command_text(config, "checkin_online_command_text", "在线宝宝"),
            }
            if value in reserved:
                await update.message.reply_text("❗ 触发文案不能与在线打卡文案重复，请换一个。")
                return True
        config[field] = value
    elif field == "collection_display_label":
        labels = _collection_display_labels({"collection_display_label": value})
        if not value or not labels or len("+".join(labels)) > 30:
            await update.message.reply_text(
                "❗ 展示字段不能为空且不能超过 30 个字符。多个字段请用 + 分隔。"
            )
            return True
        config[field] = "+".join(labels)
    elif field in {"collection_display_group_label", "collection_display_subgroup_label"}:
        config[field] = "" if value in {"无", "-"} else value[:30]
    else:
        context.user_data.pop(COLLECTION_DISPLAY_SETTING_KEY, None)
        return False

    save_publish_config(config)
    context.user_data.pop(COLLECTION_DISPLAY_SETTING_KEY, None)
    await update.message.reply_text(
        "✅ 已保存收录展示设置。\n\n" + _collection_display_settings_text(config),
        reply_markup=_collection_display_settings_keyboard(config),
    )
    return True


async def _handle_checkin_settings_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    button_input = context.user_data.get(CHECKIN_BUTTON_INPUT_KEY)
    if isinstance(button_input, dict):
        message = update.message
        if not message:
            return True
        try:
            button_index = int(button_input.get("index"))
        except (TypeError, ValueError):
            context.user_data.pop(CHECKIN_BUTTON_INPUT_KEY, None)
            return True
        field = str(button_input.get("field") or "")
        config = load_publish_config()
        buttons = _publish_buttons(config, "checkin_buttons")
        button = button_at(buttons, button_index)
        if not button:
            context.user_data.pop(CHECKIN_BUTTON_INPUT_KEY, None)
            await message.reply_text("❗ 按钮不存在或已删除。")
            return True

        value = str(getattr(message, "text", "") or "").strip()
        if value in {"取消", "返回"}:
            context.user_data.pop(CHECKIN_BUTTON_INPUT_KEY, None)
            await message.reply_text(
                "已取消按钮修改。",
                reply_markup=_checkin_button_detail_keyboard(button_index, button),
            )
            return True

        if field == "text":
            if not value or len(value) > BUTTON_TEXT_MAX_LENGTH:
                await message.reply_text(
                    f"❗ 按钮文字不能为空且不能超过 {BUTTON_TEXT_MAX_LENGTH} 个字符。"
                )
                return True
            button["text"] = value
        elif field == "url":
            url = _normalize_button_url(value)
            if not url:
                await message.reply_text(
                    "❗ 链接格式不正确，请输入 https://、http://、tg:// 或 t.me/ 链接。"
                )
                return True
            button["url"] = url
        elif field == "emoji":
            if value in {"清空", "无", "-"}:
                button.pop("icon_custom_emoji_id", None)
            else:
                emoji_id = custom_emoji_id_from_message(message)
                if not emoji_id:
                    await message.reply_text(
                        "❗ 请发送一个 Telegram 会员表情；普通 Emoji 不能作为按钮会员标识。"
                    )
                    return True
                button["icon_custom_emoji_id"] = emoji_id
        else:
            context.user_data.pop(CHECKIN_BUTTON_INPUT_KEY, None)
            return True

        config["checkin_buttons"] = buttons
        save_publish_config(config)
        context.user_data.pop(CHECKIN_BUTTON_INPUT_KEY, None)
        await message.reply_text(
            "✅ 已保存按钮设置。",
            reply_markup=_checkin_button_detail_keyboard(button_index, button),
        )
        return True

    if context.user_data.get("publish_checkin_setting_field"):
        field = context.user_data.pop("publish_checkin_setting_field")
        if not update.message or not update.message.text:
            return
        value = update.message.text.strip()
        config = load_publish_config()
        if value in {"取消", "返回"}:
            return await update.message.reply_text(
                "已取消打卡设置修改。",
                reply_markup=_checkin_settings_keyboard(config),
            )
        if field == "checkin_duration_hours":
            try:
                hours = int(value)
            except ValueError:
                hours = 0
            if not 1 <= hours <= 168:
                return await update.message.reply_text("❗ 请输入 1 到 168 之间的小时数。")
            config[field] = hours
        elif field == "checkin_user_label":
            if not value or len(value) > 30:
                return await update.message.reply_text("❗ 字段不能为空且不能超过 30 个字符。")
            config[field] = value
        elif field == "checkin_display_label":
            labels = _checkin_display_labels({"checkin_display_label": value})
            if not value or not labels or len("+".join(labels)) > 30:
                return await update.message.reply_text(
                    "❗ 展示字段不能为空且不能超过 30 个字符。多个字段请用 + 分隔。"
                )
            config[field] = "+".join(labels)
        elif field in {"checkin_group_label", "checkin_subgroup_label"}:
            config[field] = "" if value in {"无", "-"} else value[:30]
        elif field == "checkin_auto_reaction_emoji":
            if value in {"默认", "无", "-"}:
                config[field] = ""
            elif not value or any(char.isspace() for char in value) or len(value) > 16:
                return await update.message.reply_text(
                    "❗ 请输入一个不含空格的 Emoji；发送“默认”或“无”可恢复 👍。"
                )
            else:
                config[field] = value
        elif field in {"checkin_command_text", "checkin_cancel_command_text", "checkin_online_command_text", "checkin_online_text"}:
            if not value or len(value) > 30:
                return await update.message.reply_text("❗ 文案不能为空且不能超过 30 个字符。")
            other_values = {
                _checkin_command_text(config, "checkin_command_text", "打卡"),
                _checkin_command_text(config, "checkin_cancel_command_text", "取消打卡"),
                _checkin_command_text(config, "checkin_online_command_text", "在线宝宝"),
                _checkin_command_text(config, "checkin_online_text", "在线宝宝"),
                _collection_display_command_text(config),
            }
            other_values.discard(_checkin_command_text(config, field, ""))
            if value in other_values:
                return await update.message.reply_text("❗ 三个打卡文案不能重复，请换一个。")
            config[field] = value
        else:
            return
        save_publish_config(config)
        _clear_checkin_auto_reaction_cache(context)
        return await update.message.reply_text(
            "✅ 已保存打卡设置。\n\n" + _checkin_settings_text(config),
            reply_markup=_checkin_settings_keyboard(config),
        )
    return False


async def _handle_submission_reward_settings_input(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
) -> bool:
    """Handle reward amounts and target group input from 评论奖励设置."""
    if not update.message or not update.message.text:
        return False

    points_field = context.user_data.get("submission_reward_points_field")
    if points_field in {
        "submission_reward_anonymous_points",
        "submission_reward_real_points",
    }:
        try:
            amount = int(update.message.text.strip())
        except (TypeError, ValueError):
            return await update.message.reply_text(
                f"❗ 请输入 0 到 {SUBMISSION_REWARD_POINTS_MAX} 的整数。"
            )
        if not 0 <= amount <= SUBMISSION_REWARD_POINTS_MAX:
            return await update.message.reply_text(
                f"❗ 积分必须在 0 到 {SUBMISSION_REWARD_POINTS_MAX} 之间。"
            )
        context.user_data.pop("submission_reward_points_field", None)
        config = load_publish_config()
        config[points_field] = amount
        save_publish_config(config)
        return await update.message.reply_text(
            "✅ 评论奖励积分已保存。\n\n" + _submission_reward_settings_text(config),
            reply_markup=_submission_reward_settings_keyboard(config),
        )

    if context.user_data.get("waiting_submission_reward_group_id"):
        try:
            group_id = int(update.message.text.strip())
        except (TypeError, ValueError):
            return await update.message.reply_text(
                "❗ 群 ID 格式错误，例如：-1001234567890"
            )

        try:
            group = await context.bot.get_chat(group_id)
        except (BadRequest, Forbidden) as exc:
            return await update.message.reply_text(
                f"❗ 无法访问该群：{str(exc)[:120]}。请确认群 ID 正确且机器人已在群内。"
            )
        except Exception as exc:
            return await update.message.reply_text(
                f"❗ 读取群信息失败：{str(exc)[:120]}"
            )

        if str(getattr(group, "type", "")) not in {"group", "supergroup"}:
            return await update.message.reply_text("❗ 积分添加目标必须是群组或超级群。")

        title = str(getattr(group, "title", "") or "").strip()
        context.user_data.pop("waiting_submission_reward_group_id", None)
        config = load_publish_config()
        config["submission_reward_group_id"] = group_id
        config["submission_reward_group_title"] = title
        save_publish_config(config)
        return await update.message.reply_text(
            "✅ 已保存积分添加群："
            f"{title or '未命名群'} ({group_id})\n\n"
            + _submission_reward_settings_text(config),
            reply_markup=_submission_reward_settings_keyboard(config),
        )

    return False


async def _handle_text_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if await _handle_submission_reward_settings_input(update, context):
        raise ApplicationHandlerStop
    if await _handle_user_mark_settings_input(update, context):
        raise ApplicationHandlerStop
    if await _handle_collection_display_settings_input(update, context):
        raise ApplicationHandlerStop
    if await _handle_checkin_settings_input(update, context):
        raise ApplicationHandlerStop
    if await _handle_report_comment_edit_input(update, context):
        raise ApplicationHandlerStop
    if await _handle_report_username_migration_input(update, context):
        raise ApplicationHandlerStop

    if await _handle_group_keyword_reply_settings_input(update, context):
        raise ApplicationHandlerStop
    if await _handle_template_input(update, context):
        raise ApplicationHandlerStop
    if await _handle_keyword_search_input(update, context):
        # Stop group=999 message_router and any later handler from sending the
        # search text into the bidirectional/private bot flow.
        raise ApplicationHandlerStop
    if await _handle_keyword_post_search_input(update, context):
        raise ApplicationHandlerStop
    if await _handle_reject_reason_input(update, context):
        return

    if await handle_wall_publish(update, context):
        # Submission content must not continue into private forwarding or the
        # generic text router after it has been accepted for review/publishing.
        raise ApplicationHandlerStop

    if  not update.message or not update.message.text:
        return

    root_config = load_publish_registry()
    target_input = context.user_data.get(SUBMISSION_TARGET_INPUT_KEY)
    config = root_config if isinstance(target_input, dict) else (
        load_publish_profile(context.user_data.get(PUBLISH_SETTINGS_PROFILE_KEY))
        if context.user_data.get(PUBLISH_SETTINGS_PROFILE_KEY)
        else load_default_publish_profile(root_config)
    )

    if isinstance(target_input, dict):
        value = (update.message.text or "").strip()
        if value in {"取消", "返回"}:
            context.user_data.pop(SUBMISSION_TARGET_INPUT_KEY, None)
            return await update.message.reply_text(
                "✅ 已取消投稿频道编辑。",
                reply_markup=_submission_targets_keyboard(config),
            )
        mode = str(target_input.get("mode") or "")
        field = str(target_input.get("field") or "")
        if mode == "add" and field == "name":
            if not value:
                return await update.message.reply_text("❗ 频道规则名称不能为空。")
            target_input["name"] = value[:50]
            target_input["field"] = "channel"
            return await update.message.reply_text(
                "请输入该规则的发布频道 ID，例如：-1001234567890"
            )
        if field == "channel":
            try:
                channel_id = int(value)
            except (TypeError, ValueError):
                return await update.message.reply_text("❗ 频道 ID 格式错误，例如：-1001234567890")
            targets = _submission_targets(config)
            if mode == "add":
                if len(targets) >= MAX_SUBMISSION_TARGETS:
                    context.user_data.pop(SUBMISSION_TARGET_INPUT_KEY, None)
                    return await update.message.reply_text(f"❗ 最多只能设置 {MAX_SUBMISSION_TARGETS} 个投稿频道。")
                try:
                    target_id = int(config.get(SUBMISSION_TARGET_NEXT_ID_KEY, 1) or 1)
                except (TypeError, ValueError):
                    target_id = 1
                used_ids = {target["id"] for target in targets}
                while target_id in used_ids or target_id <= 0:
                    target_id += 1
                targets.append({
                    "id": target_id,
                    "name": str(target_input.get("name") or f"频道 {target_id}")[:50],
                    "channel_id": channel_id,
                    "enabled": True,
                })
                # A separate target needs an isolated settings file now,
                # rather than lazily cloning the root profile (which could
                # bring along the root profile's backup channel).
                save_json(
                    _publish_profile_path(target_id),
                    _new_publish_profile(config, channel_id),
                )
                config[SUBMISSION_TARGET_NEXT_ID_KEY] = target_id + 1
                notice = "✅ 已新增投稿频道规则。"
            else:
                target = next((item for item in targets if item["id"] == target_input.get("target_id")), None)
                if not target:
                    context.user_data.pop(SUBMISSION_TARGET_INPUT_KEY, None)
                    return await update.message.reply_text("❗ 投稿频道不存在或已删除。")
                target["channel_id"] = channel_id
                notice = "✅ 已更新发布频道。"
            config[SUBMISSION_TARGETS_KEY] = targets
            save_publish_config(config)
            context.user_data.pop(SUBMISSION_TARGET_INPUT_KEY, None)
            return await update.message.reply_text(
                notice + "\n\n" + _submission_targets_text(config),
                reply_markup=_submission_targets_keyboard(config),
                parse_mode="HTML",
                disable_web_page_preview=True,
            )
        if mode == "edit" and field == "name":
            if not value:
                return await update.message.reply_text("❗ 频道规则名称不能为空。")
            targets = _submission_targets(config)
            target = next((item for item in targets if item["id"] == target_input.get("target_id")), None)
            if not target:
                context.user_data.pop(SUBMISSION_TARGET_INPUT_KEY, None)
                return await update.message.reply_text("❗ 投稿频道不存在或已删除。")
            target["name"] = value[:50]
            config[SUBMISSION_TARGETS_KEY] = targets
            save_publish_config(config)
            context.user_data.pop(SUBMISSION_TARGET_INPUT_KEY, None)
            return await update.message.reply_text(
                _submission_target_detail_text(target),
                reply_markup=_submission_target_detail_keyboard(target),
                parse_mode="HTML",
                disable_web_page_preview=True,
            )
        context.user_data.pop(SUBMISSION_TARGET_INPUT_KEY, None)
        return await update.message.reply_text("❌ 投稿频道编辑状态无效。")

    if context.user_data.get("bot_publish_rule_fields_input"):
        value = (update.message.text or "").strip()
        if value in {"清空", "关闭", "无"}:
            fields = []
        else:
            fields = _bot_publish_rule_fields({"bot_publish_rule_fields": value})
            if not fields:
                return await update.message.reply_text("❗ 请至少输入一个字段名称。")
        config["bot_publish_rule_fields"] = fields
        context.user_data.pop("bot_publish_rule_fields_input", None)
        save_publish_config(config)
        return await update.message.reply_text(
            _bot_publish_rule_text(config),
            reply_markup=_bot_publish_rule_keyboard(config),
            parse_mode="HTML",
        )

    if context.user_data.get(KEYWORD_LABEL_INPUT_KEY):
        labels = [
            value.strip()[:30]
            for value in re.split(r"[,，、\n.。]+", update.message.text or "")
            if value.strip()
        ]
        if not labels:
            return await update.message.reply_text("❗ 请至少输入一个标签，例如：艺名")
        context.user_data.pop(KEYWORD_LABEL_INPUT_KEY, None)
        config["keyword_extract_labels"] = list(dict.fromkeys(labels))[:20]
        save_publish_config(config)
        return await update.message.reply_text(
            "✅ 关键词提取标签已保存。\n\n" + _keyword_settings_text(config),
            reply_markup=_keyword_settings_keyboard(),
        )

    button_input = context.user_data.get("publish_button_input")
    if isinstance(button_input, dict):
        button_key = _button_config_key(button_input.get("button_key", "buttons"))
        value = update.message.text.strip()
        if button_input.get("step") == "text":
            if not value:
                return await update.message.reply_text("❗ 按钮文字不能为空，请重新输入。")
            if len(value) > BUTTON_TEXT_MAX_LENGTH:
                return await update.message.reply_text(
                    f"❗ 按钮文字不能超过 {BUTTON_TEXT_MAX_LENGTH} 个字符，请重新输入。"
                )
            button_input["text"] = value
            button_input["step"] = "url"
            return await update.message.reply_text(
                "请输入按钮链接。\n支持 https://、http://、tg:// 或 t.me/ 开头的链接。"
            )

        if button_input.get("step") == "url":
            url = _normalize_button_url(value)
            if not url:
                return await update.message.reply_text(
                    "❗ 链接格式不正确，请输入完整链接，例如：https://t.me/example"
                )

            buttons = _publish_buttons(config, button_key)
            if button_input.get("mode") == "edit":
                button_id = button_input.get("button_id")
                for button in buttons:
                    if button.get("id") == button_id:
                        button["text"] = button_input["text"]
                        button["url"] = url
                        break
                else:
                    _clear_button_input(context)
                    return await update.message.reply_text("❗ 按钮不存在或已删除。")
                result_text = "✅ 按钮修改成功。"
            else:
                if len(buttons) >= MAX_PUBLISH_BUTTONS:
                    _clear_button_input(context)
                    return await update.message.reply_text(
                        f"❗ 最多只能设置 {MAX_PUBLISH_BUTTONS} 个{_button_subject(button_key)}按钮。"
                    )
                button_id = max(
                    (int(button.get("id", 0) or 0) for button in buttons), default=0
                ) + 1
                buttons.append({"id": button_id, "text": button_input["text"], "url": url})
                config[button_key] = buttons
                result_text = "✅ 按钮添加成功。"

            # _publish_buttons() filters malformed entries, so persist the
            # normalized list for both additions and edits.
            config[button_key] = buttons
            save_publish_config(config)
            _clear_button_input(context)
            return await update.message.reply_text(
                result_text + "\n\n" + _button_settings_text(config, button_key),
                reply_markup=publish_button_settings_keyboard(config, button_key),
            )

    if context.user_data.get("waiting_forward_channel_id"):
        context.user_data["waiting_forward_channel_id"] = False
        try:
            forward_channel_id = int(update.message.text.strip())
        except (TypeError, ValueError):
            return await update.message.reply_text(
                "❗ 频道 ID 格式错误，例如：-1001234567890"
            )
        config["forward_channel_id"] = forward_channel_id
        save_publish_config(config)
        return await update.message.reply_text(
            f"✅ 已保存转发频道：{forward_channel_id}",
            reply_markup=publish_setting_keyboard(config),
        )

    if context.user_data.get("waiting_backup_channel_id"):
        context.user_data["waiting_backup_channel_id"] = False
        try:
            backup_channel_id = int(update.message.text.strip())
        except (TypeError, ValueError):
            return await update.message.reply_text("❗ 频道 ID 格式错误，例如：-1001234567890")
        main_channel_id = _as_int(config.get("channel_id"))
        if main_channel_id is not None and backup_channel_id == main_channel_id:
            return await update.message.reply_text("❗ 备用频道不能与主频道相同，请重新输入。")
        config["backup_channel_id"] = backup_channel_id
        _set_backup_channel_route(config, main_channel_id, backup_channel_id)
        save_publish_config(config)
        return await update.message.reply_text(
            f"✅ 已保存备用频道：{backup_channel_id}\n主帖将同步镜像到该频道。",
            reply_markup=publish_channel_keyboard(config),
        )

    if context.user_data.get("waiting_backup_channel_2_id"):
        context.user_data["waiting_backup_channel_2_id"] = False
        try:
            backup_channel_id = int(update.message.text.strip())
        except (TypeError, ValueError):
            return await update.message.reply_text("❗ 频道 ID 格式错误，例如：-1001234567890")
        main_channel_id = _as_int(config.get("channel_id"))
        backup_channel_1_id = _backup_channel_id(config, main_channel_id)
        if backup_channel_id in {main_channel_id, backup_channel_1_id}:
            return await update.message.reply_text("❗ 备用频道 2 不能与主频道或备用频道相同，请重新输入。")
        config["backup_channel_2_id"] = backup_channel_id
        save_publish_config(config)
        return await update.message.reply_text(
            f"✅ 已保存备用频道 2：{backup_channel_id}\n主帖将同时镜像到两个备用频道。",
            reply_markup=publish_channel_keyboard(config),
        )

    if context.user_data.get("waiting_channel_id"):
        context.user_data["waiting_channel_id"] = False
        try:
            new_channel_id = int(update.message.text.strip())
        except (TypeError, ValueError):
            return await update.message.reply_text(
                "❗ 频道 ID 格式错误，例如：-1001234567890"
            )

        old_channel_id = _as_int(config.get("channel_id"))
        _record_publish_channel_change(config, old_channel_id, new_channel_id)
        _change_main_channel_without_inheriting_backup(
            config, old_channel_id, new_channel_id
        )
        profile_id = config.get(PUBLISH_PROFILE_META_KEY)
        if profile_id is not None:
            root_config = load_publish_registry()
            targets = _submission_targets(root_config)
            for target in targets:
                if target["id"] == profile_id:
                    target["channel_id"] = new_channel_id
                    break
            root_config[SUBMISSION_TARGETS_KEY] = targets
            save_publish_config(root_config)
        else:
            # Keep the automatically migrated legacy/default rule pointing at
            # the edited main channel. Explicitly added rules are unchanged.
            targets = _submission_targets(config)
            for target in targets:
                if target["name"] == "默认频道" and target["channel_id"] == old_channel_id:
                    target["channel_id"] = new_channel_id
                    config[SUBMISSION_TARGETS_KEY] = targets
                    break
        save_publish_config(config)

        note = ""
        if old_channel_id is not None and old_channel_id != new_channel_id:
            note = (
                f"\n已记录频道变更：{old_channel_id} → {new_channel_id}。"
                "请在投稿配置中点击“关联已克隆历史主帖到当前发布频道”，"
                "即可同步修复历史报告和在线宝宝的跳转地址。"
                "\n备用频道已清空，请在当前频道设置中自行设置。"
            )
        return await update.message.reply_text(
            f"✅ 已保存频道：{new_channel_id}{note}"
        )

    if context.user_data.get("waiting_limit"):
        context.user_data["waiting_limit"] = False

        limit = int(update.message.text.strip())


        config["daily_limit"] = limit

        save_publish_config(config)

        return await update.message.reply_text(
            f"✅ 已设置每日上限：{limit}"
        )
    if context.user_data.get("waiting_add_ad"):

        context.user_data["waiting_add_ad"] = False


        ads = config.get("ads", [])

        ad_id = max([x["id"] for x in ads], default=0) + 1

        ads.append({
            "id": ad_id,
            "title": f"广告{ad_id}",
            "content": update.message.text,
            "enabled": True
        })

        config["ads"] = ads
        save_publish_config(config)

        return await update.message.reply_text(
            f"✅ 广告添加成功\nID: {ad_id}"
        )
    if context.user_data.get("waiting_edit_ad"):

        context.user_data["waiting_edit_ad"] = False

        ad_id = context.user_data.pop("edit_ad_id")



        for ad in config["ads"]:
            if ad["id"] == ad_id:
                ad["content"] = update.message.text
                break

        save_publish_config(config)

        return await update.message.reply_text(
            "✅ 广告修改成功"
        )

def build_ads_list_keyboard(ads):
    rows = []

    for ad in ads:
        rows.append([
            InlineKeyboardButton(
                f"{'✅' if ad['enabled'] else '❌'} #{ad['id']} {ad['content'][:20]}",
                callback_data=f"publish:toggle_ad_{ad['id']}"
            )
        ])

    rows.append([
        InlineKeyboardButton("⬅️ 返回", callback_data="publish:ads")
    ])

    return InlineKeyboardMarkup(rows)

def get_user(user_id):
    users = load_json(BOT_USER_FILE)
    return users.get(str(user_id))

def _load_bottle_history():
    data = load_json(BOTTLE_HISTORY_FILE)
    return data if isinstance(data, dict) else {}

def _save_bottle_history(data):
    save_json(BOTTLE_HISTORY_FILE, data)

def get_user_bottle_data(user_id):
    data = _load_bottle_history()

    user_key = str(user_id)

    if user_key not in data:
        data[user_key] = {
            "history": [],
            "index": -1
        }

    return data

async def send_bottle(
    context,
    chat_id,
    channel_id,
    post
):

    keyboard = [
        [
            InlineKeyboardButton(
                "⬅️ 上一条",
                callback_data="publish:bottle_prev"
            ),
            # InlineKeyboardButton(
            #     "👤 添加好友",
            #     callback_data=f"publish:add_friend:{post['user_id']}"
            # ),
            InlineKeyboardButton(
                "➡️ 下一条",
                callback_data="publish:bottle_next"
            ),
        ]
    ]

    await context.bot.copy_message(
        chat_id=chat_id,
        from_chat_id=channel_id,
        message_id=post["channel_message_id"],
        reply_markup=InlineKeyboardMarkup(keyboard)
    )

def _load_cannel_message() -> list:
    data = load_json(USER_MESSAGE_FILE)
    return data if isinstance(data, list) else []

@register_command("报告链接")
async def handle_report_link_command(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    if not update.message:
        return

    # 获取命令参数
    if not context.args:
        await update.message.reply_text(
            "请输入报告 ID。\n\n"
            "使用方法：\n"
            "/报告链接 xilin718"
        )
        return

    report_id = context.args[0].strip().lstrip("@").lower()

    if not report_id:
        await update.message.reply_text("报告 ID 不能为空。")
        return

    # 调用现有方法生成链接
    link = await _report_deep_link(context, report_id)

    if not link:
        await update.message.reply_text(
            "❌ 无法生成报告链接，请检查机器人用户名配置。"
        )
        return

    await update.message.reply_text(
        f"📋 报告链接：\n\n"
        f"{link}",
        disable_web_page_preview=True,
    ) 
    
async def _handle_publish_action(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    action: str,
):
    config = load_publish_config()
    channel_id = config.get("channel_id")

    query = update.callback_query

    # 当前操作用户
    user = query.from_user if query else update.effective_user
    user_id = user.id if user else 0

    # =========================================================
    # 我要投稿
    # =========================================================
    if action == "publish":
        return await _start_publish_flow(update, context, config)

    # =========================================================
    # 查找收录标签
    # =========================================================
    elif action == "keyword_post_search":
        context.user_data[KEYWORD_POST_SEARCH_INPUT_KEY] = True
        context.user_data.pop(KEYWORD_POST_RESULTS_KEY, None)
        context.user_data.pop(KEYWORD_POST_RESULTS_PAGE_KEY, None)

        keyboard = InlineKeyboardMarkup([
            [
                InlineKeyboardButton(
                    "❌ 取消查询",
                    callback_data="publish:keyword_post_search_cancel",
                )
            ]
        ])

        msg = (
            "🔎 请输入需要查询的收录老师 联系方式 标签 区域 类型 关键词，"
            "例如：悠悠 或 @×××× 以及 普陀 嫩妹之类的关键词\n"
            "发送“取消”或点击下方按钮可退出查询。"
        )

        if query:
            await query.answer()
            return await query.message.reply_text(
                msg,
                reply_markup=keyboard,
            )
        else:
            return await update.message.reply_text(
                msg,
                reply_markup=keyboard,
            )
# =========================
# 老师列表兼容 facade
# =========================
# Keep legacy imports (and callback registration below) stable while the roster
# implementation lives in its own cohesive module.
from channel import publish_roster as _publish_roster


def _sync_publish_roster_runtime() -> None:
    _publish_roster.bind_runtime(globals())


def _teacher_list_catalog(*args, **kwargs):
    _sync_publish_roster_runtime()
    return _publish_roster._teacher_list_catalog(*args, **kwargs)


async def show_teacher_list(*args, **kwargs):
    _sync_publish_roster_runtime()
    return await _publish_roster.show_teacher_list(*args, **kwargs)


async def handle_teacher_list_callback(*args, **kwargs):
    _sync_publish_roster_runtime()
    return await _publish_roster.handle_teacher_list_callback(*args, **kwargs)


async def _reply_collection_display(*args, **kwargs):
    _sync_publish_roster_runtime()
    return await _publish_roster._reply_collection_display(*args, **kwargs)


for _roster_name in _publish_roster._EXPORTS:
    if _roster_name not in {
        "_teacher_list_catalog",
        "show_teacher_list",
        "handle_teacher_list_callback",
        "_reply_collection_display",
    }:
        globals()[_roster_name] = getattr(_publish_roster, _roster_name)

# Dependencies defined later in this facade are now all available to the
# extracted roster implementation.
_sync_publish_roster_runtime()


# =========================
# 注册
# =========================

def register_publish_setting_handlers(app):
    app.add_handler(CommandHandler("protocol_submit", handle_protocol_submission_command))
    app.add_handler(CallbackQueryHandler(_handle_callback, pattern=r"^publish:.+"))
    # Linked discussion groups receive main-channel posts as automatic forwards.
    # Keep the correspondence so approved user comments can reply below the post.
    # Use TypeHandler instead of MessageHandler: Telegram can deliver a linked
    # discussion copy as message, edited_message, channel_post or
    # edited_channel_post. MessageHandler filters may skip one of those shapes.
    # The callback returns immediately for all unrelated updates.
    app.add_handler(
        TypeHandler(Update, _capture_comment_source_message),
        # Must run before generic group handlers that may stop processing.
        group=-940,
    )
    # Collection/category aliases and check-in commands run before keyword
    # replies, so ``浦东`` returns the same roster as ``老师 浦东``.
    app.add_handler(
        MessageHandler(
            filters.ChatType.GROUPS
            & filters.TEXT
            & (~filters.COMMAND)
            & ~filters.UpdateType.BUSINESS_MESSAGE,
            _checkin_group_interceptor,
        ),
        group=-23,
    )
    # Run after the check-in command handler so the “取消打卡” command itself
    # is not auto-reacted to after it has removed the member from the roster.
    app.add_handler(
        MessageHandler(
            filters.ChatType.GROUPS & ~filters.UpdateType.BUSINESS_MESSAGE,
            _auto_react_to_online_checkin_member,
        ),
        group=-22,
    )
    # The private bottom keyboard uses Telegram's native user picker. It must
    # run before generic text/update handlers consume the service message.
    app.add_handler(
        MessageHandler(
            filters.StatusUpdate.USERS_SHARED,
            _user_mark_users_shared_interceptor,
        ),
        group=-21,
    )
    # User marking is triggered by replying “标记” to a group member's message.
    app.add_handler(
        MessageHandler(
            filters.ChatType.GROUPS
            & filters.TEXT
            & (~filters.COMMAND)
            & ~filters.UpdateType.BUSINESS_MESSAGE,
            _user_mark_interceptor,
        ),
        group=-20,
    )
    # Group keyword replies run before generic group dispatch/AI handlers.
    app.add_handler(
        MessageHandler(
            filters.ChatType.GROUPS
            & filters.TEXT
            & (~filters.COMMAND)
            & ~filters.UpdateType.BUSINESS_MESSAGE,
            _group_keyword_reply_interceptor,
        ),
        group=-16,
    )
    # Keyword/report lookup must run before bot.py's group=0 private-forward
    # handlers.  Do not share group=-20 with relay_forwarded_content: PTB runs
    # at most one matching handler per group, and the broad relay filter would
    # otherwise prevent every username report lookup from being reached.
    app.add_handler(
        MessageHandler(
            filters.ChatType.PRIVATE
            & (~filters.COMMAND)
            & ~filters.UpdateType.BUSINESS_MESSAGE,
            _keyword_search_interceptor,
        ),
        group=-21,
    )
    app.add_handler(
        MessageHandler(
            filters.ChatType.PRIVATE
            & (~filters.COMMAND)
            & ~filters.UpdateType.BUSINESS_MESSAGE,
            _handle_text_input,
        ),
        # Claim active submission input before bot.py's group=0 private-forward
        # handler, while allowing unrelated messages to fall through normally.
        group=-17,
    )
    
    app.add_handler(
        CommandHandler("handle_report_link_command", handle_report_link_command)
    )

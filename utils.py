import asyncio
import os
import json
import time
from functools import wraps
from typing import Optional
from contextvars import ContextVar
from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from telegram import Bot, Message, Update, User
import telegram
from telegram.ext import ContextTypes
from telegram.constants import ParseMode
from pypinyin import lazy_pinyin
from threading import Lock
from telegram.ext import Application
import shutil

BOT_ID = None
ADMIN_CACHE = {}  # {chat_id: {"admins": set(), "timestamp": float}}
# 机器人自身管理员身份缓存。my_chat_member 状态变化时会即时更新；TTL 是兜底，
# 避免因极少数漏收 update 导致永久使用过期状态。
BOT_ADMIN_CACHE = {}  # {(bot_id, chat_id): {"is_admin": bool, "timestamp": float}}
BOT_ADMIN_CACHE_TTL = 6 * 60 * 60

bot_reply = False

# ===== 文件路径 =====
DATA_DIR = "data"
CON_DATA_DIR = "config_data"

GROUP_LIST_FILE = os.path.join(DATA_DIR, "groups.json")
INVITE_BOT_USERS_FILE = os.path.join(DATA_DIR, "invite_bot_users.json")
ADMIN_WHITELIST_FILE = os.path.join(CON_DATA_DIR, "admin_whitelist.txt")
QA_FILE = os.path.join(DATA_DIR, "qa.json")


INFO_FILE = os.path.join(DATA_DIR, "info.json")
MARRY_FILE = os.path.join(DATA_DIR, "marriages.json")
PET_FILE = os.path.join(DATA_DIR, "pet.json")
SLAVE_FILE = os.path.join(DATA_DIR, "slaves.json")
BAG_DATA_FILE = os.path.join(DATA_DIR, "bag.json")

BANK_FILE = os.path.join(DATA_DIR, "bank.json")
INTEREST_LOG_FILE = os.path.join(DATA_DIR, "bank_interest_log.json")

INVENTORY_DATA_FILE = os.path.join(DATA_DIR, "inventory.json")
LOTTERY_FILE = os.path.join(DATA_DIR, "lottery.json")
POINTS_LOTTERY_FILE = os.path.join(DATA_DIR, "points_lottery.json")
TALk_LOTTERY_FILE = os.path.join(DATA_DIR, "talk_lottery.json")

COOLDOWN_FILE = os.path.join(DATA_DIR, "cooldown.json")

COOLDOWN_FILE = os.path.join(DATA_DIR, "action_cooldowns.json")

ACTIONS_FILE = "config_data/action_config.json"
WARNINGS_FILE = os.path.join(DATA_DIR, "warnings.json")


RED_PACKET_FILE = os.path.join(DATA_DIR, "red_packet.json")

COMPANY_FILE = os.path.join(DATA_DIR, "company.json")
RECRUIT_FILE = os.path.join(DATA_DIR, "recruit.json")

CHECKIN_FILE = os.path.join(DATA_DIR, "checkin.json")

GARDEN_DATA_FILE = os.path.join(DATA_DIR, "garden_info.json")

MANAGER_FILE = os.path.join(DATA_DIR, "manager.json")
FARM_DATA_FILE = os.path.join(DATA_DIR, "farm_info.json")

ANIMALS_DATA_FILE = os.path.join(DATA_DIR, "animals_info.json")

# JSON 文件路径
AD_KEYWORDS_FILE = os.path.join(CON_DATA_DIR, "ad_keywords.json")

WHITELIST_FILE = os.path.join(CON_DATA_DIR, "ad_whitelist.json")

QA_FILE = os.path.join(DATA_DIR, "qa.json")
RE_FILE = os.path.join(DATA_DIR, "reply.json")

ACTIVITY_FILE = os.path.join(DATA_DIR, "economy_activity.json")

SYSTEM_SHOP_FILE = os.path.join(DATA_DIR, "system_shop.json")

ORDERS_FILE = os.path.join(DATA_DIR, "orders.json")

INSULT_FILE = os.path.join(DATA_DIR, "insult_words.json")
PRAISE_FILE = os.path.join(DATA_DIR, "praise_words.json")

FORWARD_MAP_FILE = os.path.join(DATA_DIR, "forward_map.json")

JOKE_FILE = os.path.join(CON_DATA_DIR, "joke_file.json")

WORD_FILE = os.path.join(CON_DATA_DIR, "word.txt")

# 私聊机器人用户
BOT_USER_FILE = os.path.join(CON_DATA_DIR, "bot_user.json")

IDIOM_TEXT = os.path.join(CON_DATA_DIR, "chengyu_words.txt")

# 群特别关心
SPECIAL_FOLLOW_FILE = os.path.join(DATA_DIR, "special_follow.json")
POINTS_REWARD_LOG_FILE = os.path.join(DATA_DIR, "points_reward_log.json")

GAME_FILE = os.path.join(DATA_DIR, "virus_game.json")
CONFIG_FILE = os.path.join(CON_DATA_DIR, "virus_config.json")  

_cache_data = {}
_cache_timestamp = {}
_cache_file_signatures = {}
_cache_lock = Lock()
CACHE_TTL = 300  # 缓存有效时间（秒）

BOT_OWNER_ID = 6085551760  # 默认主人ID（各机器人可在 TOKEN_CONFIG 中覆盖）
BOT_RUNTIME_NAME: ContextVar[str] = ContextVar("BOT_RUNTIME_NAME", default="")
BOT_OWNER_MAP = {}
DEFAULT_BOT_TIMEZONE = "Asia/Shanghai"
BOT_TIMEZONE_MAP = {}

SHARED_SESSION_NAME = "main"

ALLOWED_ADMINS = {
    "-1003648060909": [6247279560],  # 允许的管理员 user_id
}

def set_runtime_bot_name(bot_name: str):
    BOT_RUNTIME_NAME.set((bot_name or "").strip())


def get_runtime_bot_name() -> str:
    return (BOT_RUNTIME_NAME.get() or "").strip()


def set_bot_owner(bot_name: str, owner_id: int):
    if not bot_name:
        return
    try:
        BOT_OWNER_MAP[str(bot_name).strip()] = int(owner_id)
    except Exception:
        pass


def normalize_bot_timezone(value: str) -> str:
    """Return a valid IANA timezone, defaulting to Beijing time."""
    candidate = str(value or "").strip() or DEFAULT_BOT_TIMEZONE
    try:
        ZoneInfo(candidate)
    except (ZoneInfoNotFoundError, ValueError):
        return DEFAULT_BOT_TIMEZONE
    return candidate


def set_bot_timezone(bot_name: str, timezone_name: str) -> None:
    if bot_name:
        BOT_TIMEZONE_MAP[str(bot_name).strip()] = normalize_bot_timezone(timezone_name)


def get_runtime_timezone() -> str:
    return BOT_TIMEZONE_MAP.get(get_runtime_bot_name(), DEFAULT_BOT_TIMEZONE)


def get_bot_timezone(context: Optional[ContextTypes.DEFAULT_TYPE] = None) -> str:
    if context and getattr(context, "application", None):
        return normalize_bot_timezone(context.application.bot_data.get("timezone"))
    return get_runtime_timezone()


def bot_now(context: Optional[ContextTypes.DEFAULT_TYPE] = None) -> datetime:
    """Current wall-clock time in the selected bot timezone."""
    return datetime.now(ZoneInfo(get_bot_timezone(context)))


def bot_datetime_from_timestamp(timestamp, context: Optional[ContextTypes.DEFAULT_TYPE] = None) -> datetime:
    """Format a Unix timestamp in the selected bot timezone."""
    return datetime.fromtimestamp(float(timestamp), ZoneInfo(get_bot_timezone(context)))


def get_runtime_owner_id() -> int:
    bot_name = get_runtime_bot_name()
    if bot_name and bot_name in BOT_OWNER_MAP:
        return int(BOT_OWNER_MAP[bot_name])
    return int(BOT_OWNER_ID)


def get_bot_path(context: ContextTypes.DEFAULT_TYPE, path: str) -> str:
    """
    按当前机器人名构造隔离路径。
    支持传入:
    - data/xxx.json
    - config_data/xxx.json
    """
    if not context or not getattr(context, "application", None):
        return path

    bot_name = (context.application.bot_data.get("name") or "").strip()
    if not bot_name:
        return path

    norm = str(path).replace("\\", "/")
    if norm.startswith(f"{DATA_DIR}/{bot_name}/") or norm.startswith(
        f"{CON_DATA_DIR}/{bot_name}/"
    ):
        return path

    if norm.startswith(f"{DATA_DIR}/"):
        rel = norm[len(f"{DATA_DIR}/") :]
        return os.path.join(DATA_DIR, bot_name, rel)

    if norm.startswith(f"{CON_DATA_DIR}/"):
        rel = norm[len(f"{CON_DATA_DIR}/") :]
        return os.path.join(CON_DATA_DIR, bot_name, rel)

    return path


def _normalize_session_name(session_name: Optional[str]) -> str:
    return (session_name or "").strip().lower()


def is_shared_session_name(session_name: Optional[str]) -> bool:
    return _normalize_session_name(session_name) == SHARED_SESSION_NAME


def get_sessions_dir_by_bot(bot_name: str, session_name: Optional[str] = None) -> str:
    """
    生成 session 目录：
    - shared main -> sessions/
    - others      -> sessions/<bot_name>/
    """
    if is_shared_session_name(session_name):
        return "sessions"
    if not bot_name:
        return "sessions"
    return os.path.join("sessions", str(bot_name).strip())


def get_sessions_dir(
    context: ContextTypes.DEFAULT_TYPE, session_name: Optional[str] = None
) -> str:
    if not context or not getattr(context, "application", None):
        return get_sessions_dir_by_bot("", session_name)
    bot_name = (context.application.bot_data.get("name") or "").strip()
    return get_sessions_dir_by_bot(bot_name, session_name)


def get_session_path(context: ContextTypes.DEFAULT_TYPE, session_name: str) -> str:
    base = get_sessions_dir(context, session_name)
    os.makedirs(base, exist_ok=True)
    return os.path.join(base, session_name)


def _resolve_json_path(path: str) -> str:
    """
    将 JSON 路径按机器人隔离:
    - data/xxx.json        -> data/<bot_name>/xxx.json
    - config_data/xxx.json -> config_data/<bot_name>/xxx.json
    仅对 .json 文件生效。
    """
    if not isinstance(path, str) or not path.endswith(".json"):
        return path

    if os.path.normpath(path) == os.path.normpath(JOKE_FILE):
        return path

    bot_name = get_runtime_bot_name()
    if not bot_name:
        return path

    norm = path.replace("\\", "/")
    if norm.startswith(f"{DATA_DIR}/{bot_name}/") or norm.startswith(
        f"{CON_DATA_DIR}/{bot_name}/"
    ):
        return path

    if norm.startswith(f"{DATA_DIR}/"):
        rel = norm[len(f"{DATA_DIR}/") :]
        return os.path.join(DATA_DIR, bot_name, rel)

    if norm.startswith(f"{CON_DATA_DIR}/"):
        rel = norm[len(f"{CON_DATA_DIR}/") :]
        return os.path.join(CON_DATA_DIR, bot_name, rel)

    return path


# ===== 通用加载函数 =====
def safe_load_file(filepath):
    if not os.path.exists(filepath):
        return []
    with open(filepath, encoding="utf-8") as f:
        return [line.strip() for line in f if line.strip()]


def _is_expired(path: str) -> bool:
    return (time.time() - _cache_timestamp.get(path, 0)) > CACHE_TTL


def _file_signature(path: str):
    """Small stat signature used to detect manual JSON edits without reparsing each call."""
    try:
        stat = os.stat(path)
        return stat.st_mtime_ns, stat.st_size
    except OSError:
        return None


def refresh_json_cache_if_changed(path: str) -> bool:
    """Invalidate one cached JSON file when it was edited outside save_json().

    Scheduled jobs call this once per run so direct edits to groups.json / timed
    message configuration take effect on the next job tick instead of waiting for
    the normal five-minute cache TTL.  Regular message paths keep their fast cache.
    """
    resolved_path = _resolve_json_path(path)
    current_signature = _file_signature(resolved_path)
    with _cache_lock:
        if resolved_path not in _cache_data:
            return False
        cached_signature = _cache_file_signatures.get(resolved_path)
        if cached_signature is None:
            _cache_file_signatures[resolved_path] = current_signature
            return False
        if cached_signature == current_signature:
            return False
        _cache_data.pop(resolved_path, None)
        _cache_timestamp.pop(resolved_path, None)
        _cache_file_signatures.pop(resolved_path, None)
        return True


def load_json(path: str):
    """带缓存的 JSON 加载，支持 list 和 dict，自动隔离+自动复制默认配置"""

    original_path = path
    path = _resolve_json_path(path)
    # print(path)
    with _cache_lock:
        cache_reloaded = False
        if path not in _cache_data or _is_expired(path):
            cache_reloaded = True

            # ===== 如果隔离路径不存在 =====
            if not os.path.exists(path):

                # 判断是不是 config_data 下的文件
                bot_name = get_runtime_bot_name()
                norm = original_path.replace("\\", "/")

                if (
                    bot_name
                    and norm.startswith(f"{CON_DATA_DIR}/")
                    and not norm.startswith(f"{CON_DATA_DIR}/{bot_name}/")
                ):
                    # 原始文件路径
                    base_path = original_path

                    if os.path.exists(base_path):
                        os.makedirs(os.path.dirname(path), exist_ok=True)
                        shutil.copy2(base_path, path)
                        print(f"✅ 已为机器人复制默认配置: {path}")

                # 再次检查是否存在
                if not os.path.exists(path):
                    _cache_data[path] = {}
                    _cache_timestamp[path] = time.time()
                    _cache_file_signatures[path] = None
                    return _cache_data[path]

            # ===== 正常读取 =====
            try:
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    if isinstance(data, (dict, list)):
                        _cache_data[path] = data
                    else:
                        _cache_data[path] = {}
            except:
                _cache_data[path] = {}

            _cache_timestamp[path] = time.time()
            _cache_file_signatures[path] = _file_signature(path)

        # groups.json 默认 bot_in_group=false（避免误判在群内）。
        # 只在缓存重载时补一次，避免每条消息读取配置时重复遍历全部群组。
        if (
            cache_reloaded
            and isinstance(_cache_data.get(path), dict)
            and isinstance(original_path, str)
            and original_path.replace("\\", "/").endswith("groups.json")
        ):
            for _, cfg in _cache_data[path].items():
                if isinstance(cfg, dict) and "bot_in_group" not in cfg:
                    cfg["bot_in_group"] = False

        return _cache_data[path]


def save_json(path: str, data):
    """保存 JSON（支持 list 和 dict），并更新缓存"""
    if not isinstance(data, (dict, list)):
        raise ValueError("save_json 只支持保存 dict 或 list")

    path = _resolve_json_path(path)
    with _cache_lock:
        dir_path = os.path.dirname(path) or "."
        os.makedirs(dir_path, exist_ok=True)
        norm_path = str(path).replace("\\", "/")
        use_pretty_indent = not (
            norm_path.endswith("learned_pairs.json") or "/user_logs/" in norm_path
        )
        tmp_path = os.path.join(
            dir_path,
            f".{os.path.basename(path)}.{os.getpid()}.{int(time.time() * 1000)}.tmp",
        )
        try:
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(
                    data,
                    f,
                    ensure_ascii=False,
                    indent=4 if use_pretty_indent else None,
                    separators=None if use_pretty_indent else (",", ":"),
                )
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_path, path)
        except Exception:
            try:
                if os.path.exists(tmp_path):
                    os.remove(tmp_path)
            except Exception:
                pass
            raise
        _cache_data[path] = data
        _cache_timestamp[path] = time.time()
        _cache_file_signatures[path] = _file_signature(path)


def invalidate_cache(path: str):
    """手动使缓存失效"""
    path = _resolve_json_path(path)
    with _cache_lock:
        _cache_data.pop(path, None)
        _cache_timestamp.pop(path, None)
        _cache_file_signatures.pop(path, None)


# ===== 拼音处理 =====
def get_last_pinyin(word):
    return lazy_pinyin(word)[-1]


def get_first_pinyin(word):
    return lazy_pinyin(word)[0]


def load_qa():
    data = load_json(QA_FILE)
    return data if isinstance(data, dict) else {}


def save_qa(data):
    save_json(QA_FILE, data)

def sort_idioms_by_first_letter(words):
    return sorted(words, key=lambda w: lazy_pinyin(w)[0])


def load_chengyu_words():
    """
    加载成语词表（每行一个成语）
    返回: set[str]
    """
    if not os.path.exists(IDIOM_TEXT):
        print(f"成语词表不存在: {IDIOM_TEXT}")
        return set()

    words = set()
    try:
        with open(IDIOM_TEXT, "r", encoding="utf-8") as f:
            for line in f:
                word = line.strip()
                if word:
                    words.add(word)
        print(f"已加载成语数量: {len(words)}")
        return words
    except Exception as e:
        print(f"加载成语词表出错: {e}")
        return set()


from pypinyin import lazy_pinyin


def save_chengyu_words(words, path=IDIOM_TEXT):
    """
    保存成语词表（支持拼音顺序排序）
    words: set 或 list
    path: 保存文件路径
    """
    if not words:
        print("没有需要保存的成语")
        return

    try:
        # 先去重，再按拼音排序
        sorted_words = sorted(
            set(words), key=lambda w: lazy_pinyin(w)  # 按拼音列表排序
        )

        with open(path, "w", encoding="utf-8") as f:
            for w in sorted_words:
                f.write(w + "\n")

        print(f"已保存成语数量: {len(sorted_words)} （按拼音顺序排序）")
    except Exception as e:
        print(f"保存成语词表出错: {e}")


def find_idioms_by_first_char(char, idioms_data):
    return [i for i in idioms_data if i["word"].startswith(char)]


def is_valid_idiom(word, idioms_data):
    return any(i["word"] == word for i in idioms_data)


# ===== 白名单判断 =====
# 保留兼容变量，实际使用请走 get_group_whitelist()（支持多机器人隔离）
GROUP_WHITELIST = {}
# Keep the list object for compatibility with legacy imports, but refresh its
# contents when the whitelist file is edited.  Previously this list was built
# only at module import, so adding a super administrator required restarting
# every running bot before the start-panel permission check could see it.
SUPER_ADMINS: list[int] = []
_SUPER_ADMINS_FILE_SIGNATURE = None


def _super_admin_file_signature():
    try:
        stat = os.stat(ADMIN_WHITELIST_FILE)
        return stat.st_mtime_ns, stat.st_size
    except OSError:
        return None


def refresh_super_admins() -> list[int]:
    """Refresh the global super-admin whitelist after an on-disk change."""
    global _SUPER_ADMINS_FILE_SIGNATURE
    signature = _super_admin_file_signature()
    if signature == _SUPER_ADMINS_FILE_SIGNATURE:
        return SUPER_ADMINS

    parsed: list[int] = []
    for raw_user_id in safe_load_file(ADMIN_WHITELIST_FILE):
        try:
            parsed.append(int(raw_user_id))
        except (TypeError, ValueError):
            print(f"⚠️ 忽略 admin_whitelist.txt 中无效的用户 ID：{raw_user_id!r}")
    # Mutate rather than rebind: any legacy code that imported SUPER_ADMINS
    # continues to observe the updated values.
    SUPER_ADMINS[:] = parsed
    _SUPER_ADMINS_FILE_SIGNATURE = signature
    return SUPER_ADMINS


refresh_super_admins()

# 群配置默认字段不应在每条消息中重复创建和遍历。
GROUP_CONFIG_DEFAULTS = {
    "enabled": True,
    "bot_enabled": True,
    "bot_in_group": False,
    "recommend": False,
    "exposure": 0,
    "recommend_last_ts": 0,
    "verify": False,
    # Require a 100-within addition/subtraction answer after opening the verification link.
    "verify_math": False,
    # Handle Telegram join requests only when this per-group switch is enabled.
    "join_request_enabled": False,
    "silent": False,
    # When the managed-bot relay is enabled, replace group photos/videos with
    # a deep link that delivers the original media in the visitor's private chat.
    "media_private_view_enabled": False,
    "ad_filter": False,
    # Advertisement-filter behavior.  A group can limit detection to visitor
    # bot messages, use delete-only mode, or kick repeat offenders.
    "ad_filter_delete_only": False,
    "ad_filter_guest_only": False,
    "ad_filter_kick_enabled": False,
    "ad_filter_kick_limit": 3,
    "ad_push_enabled": False,
    "ad_push_mode": "interval",
    "ad_push_interval_min": 120,
    "ad_push_text": "",
    "ad_push_times": "",
    "business_coop_link": "",
    "manor": False,
    "niuniu_game": False,
    "welcome": False,
    "voice_reply_enabled": False,
    "online_baby_auto_enabled": False,
    "online_baby_interval_min": 30,
    "teacher_auto_enabled": False,
    "teacher_interval_min": 30,
    "ai_reply_enabled": True,
    "ai_reply_probability": 50,
    "ai_reply_max_per_hour": 100,
    "ai_reply_min_interval_sec": 60,
    "points_lottery_enabled": False,
    "talk_lottery_enabled": False,
    "points_lottery_cost": 100,
    "points_lottery_display_text": "奖池丰厚，祝您好运。",
    "force_subscribe_new_only": False,
    "force_subscribe_set_ts": 0,
    "talk_points_enabled": False,
    "talk_lottery_trigger_rate": 100,
    "talk_points_amount": 1,
    "talk_points_daily_limit": 20,
    "talk_points_min_length": 5,
    # Per-message point drops. Fixed reward probabilities must total 100.
    "points_drop_enabled": False,
    "points_drop_probability": 10,
    "points_drop_mode": "random",
    "points_drop_min": 1,
    "points_drop_max": 10,
    "points_drop_fixed_values": [],
    "checkin_points_enabled": True,
    
    "checkin_points_amount": 10,
    # Optional plain-text alias that opens the user's points balance, e.g. 比特币.
    "points_alias": "",
    "invite_points_enabled": False,
    "invite_username_enabled": False,
    "invite_points_amount": 100,
    "invite_points_daily_limit": 500,
    "force_subscribe": False,
    "name_change_notice": False,
    "invite_approval_enabled": False,
    "points_enabled": True,
    # Native Telegram member tags awarded from group point ranges.
    "points_custom_titles_enabled": False,
    "points_custom_title_levels": [],

}
# key -> (loaded dict identity, group count). Group count lets newly-created groups be initialized.
_GROUP_CONFIG_NORMALIZATION_STATE = {}


def get_group_whitelist(context: ContextTypes.DEFAULT_TYPE = None) -> dict:
    data = load_json(GROUP_LIST_FILE)
    if not isinstance(data, dict):
        return {}

    cache_key = get_bot_path(context, GROUP_LIST_FILE)
    state = (id(data), len(data))
    if _GROUP_CONFIG_NORMALIZATION_STATE.get(cache_key) == state:
        return data

    changed = False
    for cfg in data.values():
        if not isinstance(cfg, dict):
            continue
        for key, val in GROUP_CONFIG_DEFAULTS.items():
            if key not in cfg:
                cfg[key] = val
                changed = True

    if changed:
        save_json(GROUP_LIST_FILE, data)
    _GROUP_CONFIG_NORMALIZATION_STATE[cache_key] = (id(data), len(data))
    return data


def group_allowed(func):
    @wraps(func)
    async def wrapper(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if update.effective_chat.type not in ["group", "supergroup"]:
            return

        chat_id = str(update.effective_chat.id)
        group_config = get_group_whitelist(context).get(chat_id)

        # 空值或类型不是 dict 时，直接跳过
        if not isinstance(group_config, dict):
            return

        if group_config.get("enabled", True) and group_config.get("bot_enabled", True):
            return await func(update, context)
        else:
            return

    return wrapper


def group_only(func):
    @wraps(func)
    async def wrapper(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if update.effective_chat.type not in ["group", "supergroup"]:
            # await update.message.reply_text("❌ 此命令只能在群组中使用。")
            return
        return await func(update, context)

    return wrapper


# 高级管理员
def is_super_admin(user_id):
    try:
        return int(user_id) in refresh_super_admins()
    except (TypeError, ValueError):
        return False


def _owner_id(context: ContextTypes.DEFAULT_TYPE):
    """Read the owner from this app instead of a process-global multi-bot value."""
    try:
        return int(context.application.bot_data.get("owner_id"))
    except (TypeError, ValueError):
        return None
    
# 判断是否可以操作
def _can_manage(update, context) -> bool:
    """判断当前用户是否有机器人管理权限"""
    user = update.effective_user
    if not user:
        return False

    user_id = user.id
    owner_id = _owner_id(context)

    try:
        owner_id = int(owner_id)
    except (TypeError, ValueError):
        owner_id = None

    # 机器人所有者
    if owner_id is not None and user_id == owner_id:
        return True

    # 超级管理员
    if is_super_admin(user_id):
        return True
    
    # 机器人所有者设置的管理员
    

    return False

def is_bot_owner(user_id):
    return int(user_id) == get_runtime_owner_id()


delete_queue = asyncio.Queue()
_CHAT_SEND_BLOCKED_UNTIL: dict[int, float] = {}


async def delete_worker(bot: Bot):
    while True:
        msg = await delete_queue.get()
        try:
            await msg.delete()
        except Exception:
            pass
        await asyncio.sleep(0.1)  # 控制删除频率


# 安全回复
async def safe_reply(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    text: str,
    html: bool = False,
    reply_markup=None,
    auto_delete_seconds: int = 30,
    bot_reply: bool = False,
    disable_web_page_preview: bool = True,
):
    try:
        chat_id = int(update.effective_chat.id) if update and update.effective_chat else None
        if chat_id is not None:
            blocked_until = _CHAT_SEND_BLOCKED_UNTIL.get(chat_id, 0.0)
            if blocked_until and time.time() < blocked_until:
                return None

        parse_mode = ParseMode.HTML if html else None
        if update.message and bot_reply:
            msg = await update.message.reply_text(
                text, parse_mode=parse_mode, reply_markup=reply_markup,
                disable_web_page_preview=disable_web_page_preview,
            )
        else:
            msg = await context.bot.send_message(
                chat_id=chat_id,
                text=text,
                parse_mode=parse_mode,
                reply_markup=reply_markup,
                disable_web_page_preview=disable_web_page_preview,
            )
        # 后台启动删除任务，不阻塞 safe_reply
        if msg and auto_delete_seconds and auto_delete_seconds > 0:
            delay = int(auto_delete_seconds)
            context.job_queue.run_once(
                delete_message_job,
                delay,
                chat_id=update.effective_chat.id,
                data=msg.message_id,
            )

            asyncio.create_task(delete_later(msg, delay=delay))
        #     # await delete_queue.put(msg)  # 放入删除队列，不直接创建任务

        return msg  # 方便外部需要消息对象时用

    except telegram.error.TimedOut:
        print("[Warning] 回复消息时超时：", text)
    except telegram.error.Forbidden as e:
        # 常见原因：机器人被禁言/无发送权限/被踢出群等。避免刷屏反复尝试导致“看起来很卡”。
        try:
            chat_id = int(update.effective_chat.id) if update and update.effective_chat else None
        except Exception:
            chat_id = None
        if chat_id is not None:
            _CHAT_SEND_BLOCKED_UNTIL[chat_id] = time.time() + 600  # 10 分钟内不再尝试发消息
        print("[Error] 发送消息失败(Forbidden)：", e)
    except Exception as e:
        print("[Error] 发送消息失败：", e)


async def delete_message_job(context: ContextTypes.DEFAULT_TYPE):
    job = context.job
    await context.bot.delete_message(chat_id=job.chat_id, message_id=job.data)


async def delete_later(msg: Message, delay: int):
    """后台延时删除消息"""
    try:
        await asyncio.sleep(delay)
        await msg.delete()
    except asyncio.CancelledError:
        pass
    except Exception as e:
        msg_text = str(e).lower()
        if "message to delete not found" in msg_text:
            return
        print("[Warning] 删除消息失败：", e)


def format_reward_text(reward: dict) -> str:
    text = reward.get("text", "你获得了未知奖励")

    # 收集所有支持字段（仅用于格式化）
    format_values = {
        "balance": reward.get("balance", 0),
        "points": reward.get("points", 0),
        "luck": reward.get("luck", 0),
        "energy": reward.get("energy", 0),
        "charm": reward.get("charm", 0),
        "mood": reward.get("mood", 0),
        "stamina": reward.get("stamina", 0),
    }

    try:
        return text.format(**format_values)
    except KeyError as e:
        # 如果字段不匹配，显示原文
        return text


def apply_reward(user_data: dict, reward: dict):

    for key in ["balance", "points", "luck", "mood", "stamina", "charm", "hunger"]:
        if key in reward:
            user_data[key] = user_data.get(key, 0) + reward[key]

    return user_data





# 判断当前用户是否是管理员（含超级管理员）
@group_allowed
async def is_admin(update, context):
    user_id = update.effective_user.id

    if is_super_admin(user_id):
        return True

    admin_ids = await get_admin_ids(update.effective_chat.id, context)
    return user_id in admin_ids


@group_allowed
async def is_owner(update, context):
    user_id = update.effective_user.id
    chat_id = update.effective_chat.id

    member = await context.bot.get_chat_member(chat_id, user_id)
    return member.status == "creator"

# 可以操作的人
async def can_use_command(context, user_id, chat_id):
    # ⭐ 超级管理员
    if is_super_admin(user_id):
        return True

    # 🤖 当前机器人的所有者。每个多开机器人都在 app.bot_data 中保存自己
    # 的 owner_id；所有者不需要额外出现在“多管理员”列表里。
    try:
        if int(user_id) == _owner_id(context):
            return True
    except (TypeError, ValueError):
        pass

    # 👥 机器人“多管理员”面板中配置的管理员。  This is deliberately
    # independent of Telegram group-admin status: these are trusted per-bot
    # operators and may be granted management access without making them a
    # group administrator.  Import lazily because admin_permissions imports
    # helpers from this module.
    try:
        from admin_permissions import get_delegated_admin
        if get_delegated_admin(context, user_id) is not None:
            return True
    except Exception as exc:
        print(f"读取机器人多管理员配置失败 user={user_id}: {exc}")

    try:
        member = await context.bot.get_chat_member(chat_id, user_id)
    except Exception:
        return False

    # 👑 群主
    if member.status == "creator":
        return True

    # 🛡 在白名单里的管理员
    if member.status == "administrator":
        allowed = ALLOWED_ADMINS.get(str(chat_id), [])
        return user_id in allowed

    return False

def format_duration(seconds):
    hours = seconds // 3600
    minutes = (seconds % 3600) // 60
    return f"{hours}小时{minutes}分" if hours else f"{minutes}分"


# 中文排序
def sort_shop(shop: dict) -> dict:
    """按中文拼音排序，安全兜底"""

    def safe_pinyin(word):
        try:
            # 转成字符串并去掉前后空格和不可见字符
            s = str(word).strip()
            s = "".join(c for c in s if not c.isspace())  # 去掉所有空白字符
            if not s:
                return ["zzz"]  # 空字符串排最后
            return lazy_pinyin(s)
        except Exception as e:
            print(f"safe_pinyin error: {word} -> {e}")
            return [str(word)]

    sorted_items = sorted(shop.items(), key=lambda x: safe_pinyin(x[0]))
    return dict(sorted_items)


# 通用操作


async def get_target_user(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> Optional[User]:
    # 1️⃣ 回复消息优先
    if update.message.reply_to_message:
        return update.message.reply_to_message.from_user

    # 2️⃣ 命令参数解析
    text = update.message.text or ""
    parts = text.split(maxsplit=1)
    if len(parts) < 2:
        return None

    target = parts[1].strip()

    # 3️⃣ 如果是纯数字 ID
    if target.isdigit():
        try:
            member = await context.bot.get_chat_member(
                update.effective_chat.id, int(target)
            )
            return member.user
        except:
            return None

    # 4️⃣ 如果是 @username
    if target.startswith("@"):
        username = target[1:]
        try:
            # 遍历群成员（Telegram API 限制，这里只能尝试 get_chat_member）
            member = await context.bot.get_chat_member(
                update.effective_chat.id, username
            )
            return member.user
        except:
            return None

    return None


def update_bot_admin_cache(bot_id: int, chat_id: int, is_admin: bool) -> None:
    """由 my_chat_member 更新机器人自身的管理员身份缓存。"""
    try:
        cache_key = (int(bot_id), int(chat_id))
    except (TypeError, ValueError):
        return
    BOT_ADMIN_CACHE[cache_key] = {
        "is_admin": bool(is_admin),
        "timestamp": time.time(),
    }
    # 机器人身份变化也会影响完整管理员列表，顺带清掉旧缓存。
    ADMIN_CACHE.pop(cache_key, None)


def invalidate_bot_admin_cache(bot_id: int, chat_id: int) -> None:
    try:
        BOT_ADMIN_CACHE.pop((int(bot_id), int(chat_id)), None)
    except (TypeError, ValueError):
        return


async def is_bot_admin(update, context):
    """检查机器人是否管理员，正常情况下不请求 get_chat_administrators。"""
    chat = getattr(update, "effective_chat", None)
    if not chat:
        return False

    bot_id = context.bot.id
    chat_id = chat.id
    cache_key = (bot_id, chat_id)
    now = time.time()
    cached = BOT_ADMIN_CACHE.get(cache_key)
    if cached and now - cached.get("timestamp", 0) < BOT_ADMIN_CACHE_TTL:
        return bool(cached.get("is_admin", False))

    try:
        member = await context.bot.get_chat_member(chat_id, bot_id)
        status = str(getattr(member, "status", "") or "").lower()
        is_admin = status in {"administrator", "creator", "owner"}
        update_bot_admin_cache(bot_id, chat_id, is_admin)
        return is_admin
    except Exception as exc:
        # 网络短暂异常时优先使用已有状态，避免一次超时关闭广告过滤。
        if cached:
            return bool(cached.get("is_admin", False))
        print(f"⚠️ 获取机器人管理员状态失败: {exc}")
        return False


# 缓存版获取管理员 ID 集合
async def get_admin_ids(chat_id, context):
    now = time.time()

    bot_id = context.bot.id
    cache_key = (bot_id, chat_id)

    if (
        cache_key in ADMIN_CACHE
        and now - ADMIN_CACHE[cache_key]["timestamp"] < CACHE_TTL
    ):
        return ADMIN_CACHE[cache_key]["admins"]

    try:
        admins = await context.bot.get_chat_administrators(chat_id)
        admin_ids = {admin.user.id for admin in admins}

        ADMIN_CACHE[cache_key] = {"admins": admin_ids, "timestamp": now}

        return admin_ids

    except Exception as e:
        print(f"⚠️ 获取管理员列表失败: {e}")
        if cache_key in ADMIN_CACHE:
            return ADMIN_CACHE[cache_key]["admins"]
        return set()

def save_chat_message(log_dir: str, chat_id: str, msg):
    date_str = msg.date.strftime("%Y-%m-%d")
    file_path = os.path.join(log_dir, str(chat_id), f"{date_str}.json")
    os.makedirs(os.path.dirname(file_path), exist_ok=True)

    data = load_json(file_path) or {}
    data.setdefault("messages", [])

    content = {
        "text": msg.text or msg.caption or "",
        "file_id": None,
    }

    msg_type = "text"

    # -------- media 统一处理 --------
    if msg.photo:
        msg_type = "photo"
        content["file_id"] = msg.photo[-1].file_id

    elif msg.video:
        msg_type = "video"
        content["file_id"] = msg.video.file_id

    elif msg.voice:
        msg_type = "voice"
        content["file_id"] = msg.voice.file_id

    elif msg.document:
        msg_type = "document"
        content["file_id"] = msg.document.file_id

    elif msg.sticker:
        msg_type = "sticker"
        content["file_id"] = msg.sticker.file_id

    elif msg.animation:
        msg_type = "animation"
        content["file_id"] = msg.animation.file_id

    elif msg.video_note:
        msg_type = "video_note"
        content["file_id"] = msg.video_note.file_id

    data["messages"].append({
        "message_id": msg.message_id,
        "user_id": msg.from_user.id,
        "user_name": msg.from_user.full_name,
        "type": msg_type,
        "content": content,
        "timestamp": int(msg.date.timestamp()),
        "datetime": msg.date.strftime("%Y-%m-%d %H:%M:%S"),
    })

    save_json(file_path, data)

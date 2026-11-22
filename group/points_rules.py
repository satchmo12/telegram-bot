import random
from typing import Optional

from info.economy import change_points
from utils import POINTS_REWARD_LOG_FILE, bot_now, load_json, save_json

TALK_POINTS_AMOUNT_MIN = 1
TALK_POINTS_AMOUNT_MAX = 100
TALK_POINTS_DAILY_LIMIT_MIN = 1
TALK_POINTS_DAILY_LIMIT_MAX = 10000
TALK_POINTS_MIN_LENGTH_MIN = 1
TALK_POINTS_MIN_LENGTH_MAX = 200
INVITE_POINTS_AMOUNT_MIN = 1
INVITE_POINTS_AMOUNT_MAX = 500
INVITE_POINTS_DAILY_LIMIT_MIN = 1
INVITE_POINTS_DAILY_LIMIT_MAX = 10000
CHECKIN_POINTS_AMOUNT_MIN = 1
CHECKIN_POINTS_AMOUNT_MAX = 500
POINTS_DROP_PROBABILITY_MIN = 0
POINTS_DROP_PROBABILITY_MAX = 100
POINTS_DROP_AMOUNT_MIN = 1
POINTS_DROP_AMOUNT_MAX = 10000
POINTS_DROP_FIXED_ITEMS_MAX = 10


def _today_key() -> str:
    return bot_now().strftime("%Y-%m-%d")


def _clamp(value, min_value: int, max_value: int, default: int) -> int:
    try:
        value = int(value)
    except Exception:
        value = default
    return max(min_value, min(max_value, value))


def get_talk_points_config(cfg: dict) -> dict:
    cfg = cfg if isinstance(cfg, dict) else {}
    return {
        "enabled": bool(cfg.get("talk_points_enabled", False)),
        "amount": _clamp(cfg.get("talk_points_amount", 1), TALK_POINTS_AMOUNT_MIN, TALK_POINTS_AMOUNT_MAX, 1),
        "daily_limit": _clamp(
            cfg.get("talk_points_daily_limit", 20),
            TALK_POINTS_DAILY_LIMIT_MIN,
            TALK_POINTS_DAILY_LIMIT_MAX,
            20,
        ),
        "min_length": _clamp(
            cfg.get("talk_points_min_length", 5),
            TALK_POINTS_MIN_LENGTH_MIN,
            TALK_POINTS_MIN_LENGTH_MAX,
            5,
        ),
    }


def _normalize_fixed_point_drops(raw_values) -> list[dict]:
    """Return a safe, bounded list of fixed point-drop rewards."""
    if not isinstance(raw_values, list):
        return []

    normalized = []
    for item in raw_values[:POINTS_DROP_FIXED_ITEMS_MAX]:
        if not isinstance(item, dict):
            continue
        try:
            amount = int(item.get("amount"))
            probability = int(item.get("probability"))
        except (TypeError, ValueError):
            continue
        if not (
            POINTS_DROP_AMOUNT_MIN <= amount <= POINTS_DROP_AMOUNT_MAX
            and 1 <= probability <= POINTS_DROP_PROBABILITY_MAX
        ):
            continue
        normalized.append({"amount": amount, "probability": probability})
    return normalized


def get_points_drop_config(cfg: dict) -> dict:
    """Read the per-message points-drop settings from a group configuration."""
    cfg = cfg if isinstance(cfg, dict) else {}
    min_amount = _clamp(
        cfg.get("points_drop_min", 1),
        POINTS_DROP_AMOUNT_MIN,
        POINTS_DROP_AMOUNT_MAX,
        1,
    )
    max_amount = _clamp(
        cfg.get("points_drop_max", 10),
        POINTS_DROP_AMOUNT_MIN,
        POINTS_DROP_AMOUNT_MAX,
        10,
    )
    if min_amount > max_amount:
        min_amount, max_amount = max_amount, min_amount

    mode = str(cfg.get("points_drop_mode", "random") or "random").lower()
    if mode not in {"random", "fixed"}:
        mode = "random"

    fixed_drops = _normalize_fixed_point_drops(cfg.get("points_drop_fixed_values", []))
    return {
        "enabled": bool(cfg.get("points_drop_enabled", False)),
        "probability": _clamp(
            cfg.get("points_drop_probability", 10),
            POINTS_DROP_PROBABILITY_MIN,
            POINTS_DROP_PROBABILITY_MAX,
            10,
        ),
        "mode": mode,
        "min_amount": min_amount,
        "max_amount": max_amount,
        "fixed_drops": fixed_drops,
        "fixed_probability_total": sum(item["probability"] for item in fixed_drops),
    }


def get_checkin_points_config(cfg: dict) -> dict:
    cfg = cfg if isinstance(cfg, dict) else {}
    return {
        # Preserve the historical behavior (签到默认获得 10 分) until a group
        # explicitly turns the new switch off.
        "enabled": bool(cfg.get("checkin_points_enabled", True)),
        "amount": _clamp(
            cfg.get("checkin_points_amount", 10),
            CHECKIN_POINTS_AMOUNT_MIN,
            CHECKIN_POINTS_AMOUNT_MAX,
            10,
        ),
    }


def get_invite_points_config(cfg: dict) -> dict:
    cfg = cfg if isinstance(cfg, dict) else {}
    return {
        "enabled": bool(cfg.get("invite_points_enabled", False)),
        "amount": _clamp(
            cfg.get("invite_points_amount", 100),
            INVITE_POINTS_AMOUNT_MIN,
            INVITE_POINTS_AMOUNT_MAX,
            100,
        ),
        "daily_limit": _clamp(
            cfg.get("invite_points_daily_limit", 500),
            INVITE_POINTS_DAILY_LIMIT_MIN,
            INVITE_POINTS_DAILY_LIMIT_MAX,
            500,
        ),
    }


def _load_reward_log() -> dict:
    data = load_json(POINTS_REWARD_LOG_FILE)
    return data if isinstance(data, dict) else {}


def _save_reward_log(data: dict):
    save_json(POINTS_REWARD_LOG_FILE, data)


def _get_user_day_log(data: dict, chat_id: str, user_id: str) -> dict:
    today = _today_key()
    return (
        data.setdefault(str(chat_id), {})
        .setdefault(today, {})
        .setdefault(str(user_id), {"talk": 0, "invite": 0})
    )


def award_talk_points(
    chat_id: str,
    user_id: str,
    text: str,
    cfg: dict,
    *,
    name: Optional[str] = None,
    username: Optional[str] = None,
) -> int:
    settings = get_talk_points_config(cfg)
    if not settings["enabled"]:
        return 0
    text = (text or "").strip()
    if not text or text.startswith("/"):
        return 0
    if len(text) < settings["min_length"]:
        return 0

    data = _load_reward_log()
    day_log = _get_user_day_log(data, str(chat_id), str(user_id))
    awarded_today = int(day_log.get("talk", 0) or 0)
    remaining = settings["daily_limit"] - awarded_today
    if remaining <= 0:
        return 0

    awarded = min(settings["amount"], remaining)
    if awarded <= 0:
        return 0
    change_points(
        chat_id,
        user_id,
        awarded,
        reason="发言积分",
        name=name,
        telegram_username=username,
    )
    day_log["talk"] = awarded_today + awarded
    _save_reward_log(data)
    return awarded


def award_points_drop(
    chat_id: str,
    user_id: str,
    text: str,
    cfg: dict,
    *,
    name: Optional[str] = None,
    username: Optional[str] = None,
) -> int:
    """Award a configured point drop after a normal user message.

    A message must first pass the group's drop-trigger probability. Random mode
    then picks an integer in the configured range. Fixed mode makes a second
    weighted roll across values; its value probabilities must add up to 100.
    """
    settings = get_points_drop_config(cfg)
    text = (text or "").strip()
    if not settings["enabled"] or not text or text.startswith("/"):
        return 0
    if settings["probability"] <= 0:
        return 0
    if random.randint(1, 100) > settings["probability"]:
        return 0

    if settings["mode"] == "random":
        awarded = random.randint(settings["min_amount"], settings["max_amount"])
    else:
        fixed_drops = settings["fixed_drops"]
        if not fixed_drops or settings["fixed_probability_total"] != 100:
            return 0
        roll = random.randint(1, 100)
        awarded = 0
        cursor = 0
        for item in fixed_drops:
            cursor += item["probability"]
            if roll <= cursor:
                awarded = item["amount"]
                break
        if awarded <= 0:
            return 0

    change_points(
        chat_id,
        user_id,
        awarded,
        reason="发言积分掉落",
        name=name,
        telegram_username=username,
    )
    return awarded


def award_invite_points(chat_id: str, inviter_id: int, invitee_ids: list[int], cfg: dict) -> int:
    settings = get_invite_points_config(cfg)
    if not settings["enabled"]:
        return 0
    if not invitee_ids:
        return 0

    valid_invitees = [uid for uid in invitee_ids if int(uid) != int(inviter_id)]
    if not valid_invitees:
        return 0

    data = _load_reward_log()
    day_log = _get_user_day_log(data, str(chat_id), str(inviter_id))
    awarded_today = int(day_log.get("invite", 0) or 0)
    remaining = settings["daily_limit"] - awarded_today
    if remaining <= 0:
        return 0

    max_rewarded_invites = remaining // settings["amount"]
    if max_rewarded_invites <= 0:
        return 0

    rewarded_invites = min(len(valid_invitees), max_rewarded_invites)
    awarded = rewarded_invites * settings["amount"]
    if awarded <= 0:
        return 0
    change_points(chat_id, inviter_id, awarded, reason="邀请奖励")
    day_log["invite"] = awarded_today + awarded
    _save_reward_log(data)
    return awarded

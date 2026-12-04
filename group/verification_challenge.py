"""Reusable button challenges for private verification flows."""

import random
import secrets
from collections.abc import Callable

from telegram import InlineKeyboardButton, InlineKeyboardMarkup


EMOJI_ORDER_OPTIONS = ("😀", "😎", "🤖", "🍀", "🎯", "🚀")
EMOJI_ORDER_LENGTH = 3


def create_emoji_order_challenge() -> tuple[list[str], list[str], str]:
    """Return a randomized three-step emoji-order challenge and its token."""
    options = list(EMOJI_ORDER_OPTIONS)
    sequence = random.sample(options, EMOJI_ORDER_LENGTH)
    random.shuffle(options)
    return sequence, options, secrets.token_hex(4)


def emoji_order_question(sequence: list[str], selected: list[str]) -> str:
    """Render the prompt and progress for an emoji-order challenge."""
    progress = " ".join(selected) if selected else "尚未开始"
    return (
        f"请按以下顺序点击表情（共 {len(sequence)} 步）：\n"
        f"{' → '.join(sequence)}\n\n"
        f"当前进度：{progress}（{len(selected)}/{len(sequence)}）"
    )


def emoji_order_keyboard(
    options: list[str],
    callback_data_for_index: Callable[[int], str],
) -> InlineKeyboardMarkup:
    """Build the standard six-emoji, two-row keyboard for a challenge."""
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton(
                emoji,
                callback_data=callback_data_for_index(index),
            )
            for index, emoji in enumerate(options[row_start : row_start + 3], start=row_start)
        ]
        for row_start in range(0, len(options), 3)
    ])

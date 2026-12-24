"""
Minimal no-op notifier stub for bcs-media-renderer.
Actual Telegram delivery is handled directly by render_batch_video_runner and render_weekly_review_runner.
"""

from __future__ import annotations


def send_telegram_single(*_args, **_kwargs) -> bool:
    return False


def send_telegram_photo_with_caption(*_args, **_kwargs) -> bool:
    return False

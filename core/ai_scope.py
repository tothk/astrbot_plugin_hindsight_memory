"""Resolve the robot identity that owns a memory bank."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

from ..hindsight.ids import robot_ai_id
from .recorder import resolve_bot_id

_QQ_OFFICIAL_PLATFORMS = {"qq_official", "qq_official_webhook"}


def _clean(value: object) -> str:
    return str(value or "").strip()


@dataclass(frozen=True)
class AIScope:
    """One robot account, the unit that owns a memory bank."""

    ai_id: str
    platform_id: str
    platform_name: str
    bot_id: str


def build_ai_scope(
    platform_id: object,
    platform_name: object,
    bot_id: object,
) -> AIScope:
    """Build a stable AI identity from event identity fields.

    Args:
        platform_id: Unique AstrBot platform adapter instance ID.
        platform_name: Platform adapter type, used for display.
        bot_id: Robot account ID, or platform ID when the adapter lacks one.
            QQ official adapters derive ``self_id`` from message content, so
            their instance ID is the only stable per-bot identity.

    Returns:
        A deterministic AI scope whose ``ai_id`` is stable across restarts.
    """
    platform = _clean(platform_id) or "unknown-platform"
    name = _clean(platform_name) or platform
    if name in _QQ_OFFICIAL_PLATFORMS:
        bot = platform
    else:
        bot = _clean(bot_id) or platform
    return AIScope(
        ai_id=robot_ai_id(platform, bot),
        platform_id=platform,
        platform_name=name,
        bot_id=bot,
    )


def scope_from_event(event) -> AIScope:
    """Resolve the AI scope of the event currently being handled."""
    get_platform_id = getattr(event, "get_platform_id", None)
    platform_id = get_platform_id() if callable(get_platform_id) else ""
    get_platform_name = getattr(event, "get_platform_name", None)
    platform_name = get_platform_name() if callable(get_platform_name) else ""
    message_obj = getattr(event, "message_obj", None)
    self_id = getattr(message_obj, "self_id", "") or ""
    bot_id = resolve_bot_id(str(self_id), str(platform_id or ""))
    return build_ai_scope(platform_id, platform_name, bot_id)


class AIScopeRegistry:
    """Ensure every seen robot account has an AI profile and bank."""

    def __init__(self, store) -> None:
        self._store = store

    async def ensure(self, scope: AIScope):
        """Return the persisted AI profile, creating a UUIDv7 bank on first use."""
        return await asyncio.to_thread(
            self._store.ensure_ai_profile,
            scope.ai_id,
            scope.platform_id,
            scope.platform_name,
            scope.bot_id,
        )

    async def ensure_for_event(self, event):
        """Resolve and ensure the AI profile for an AstrBot event."""
        return await self.ensure(scope_from_event(event))

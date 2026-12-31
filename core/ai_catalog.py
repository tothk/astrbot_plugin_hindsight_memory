"""Discover every robot account available for memory-bank settings."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from .ai_scope import build_ai_scope

_SUPPORTED_PLATFORMS = {"qq_official", "qq_official_webhook", "aiocqhttp"}


def _text(value: object) -> str:
    return str(value or "").strip()


def _platform_identity(inst: Any) -> tuple[str, str, dict]:
    config = getattr(inst, "config", None)
    config = config if isinstance(config, dict) else {}
    meta = None
    try:
        meta = inst.meta()
    except Exception:
        pass
    platform_id = _text(
        getattr(meta, "id", "") or config.get("id") or getattr(inst, "id", "")
    )
    platform_name = _text(
        getattr(meta, "name", "") or config.get("type") or getattr(inst, "name", "")
    )
    return platform_id, platform_name, config


def _aiocqhttp_bot_ids(inst: Any) -> set[str]:
    """Read currently connected OneBot account IDs from aiocqhttp's client."""
    client = None
    get_client = getattr(inst, "get_client", None)
    if callable(get_client):
        try:
            client = get_client()
        except Exception:
            client = None
    client = client or getattr(inst, "bot", None)
    mapping = getattr(client, "_wsr_api_clients", None)
    if not isinstance(mapping, Mapping):
        return set()
    return {_text(value) for value in mapping if _text(value)}


def _robot_accounts(context: Any, profiles: Sequence[Any]) -> list[dict[str, str]]:
    """Collect active platform accounts plus already observed profiles."""
    robots: dict[tuple[str, str], dict[str, str]] = {}
    observed_by_platform: dict[str, set[str]] = {}
    for profile in profiles:
        platform_id = _text(getattr(profile, "platform_id", ""))
        bot_id = _text(getattr(profile, "bot_id", ""))
        if platform_id and bot_id:
            observed_by_platform.setdefault(platform_id, set()).add(bot_id)

    platform_hints: dict[str, str] = {}
    manager = getattr(context, "platform_manager", None)
    insts = getattr(manager, "platform_insts", None) or ()
    for inst in insts:
        platform_id, platform_name, config = _platform_identity(inst)
        if not platform_id or not platform_name:
            continue
        account_hint = _text(
            config.get("appid")
            or config.get("bot_id")
            or config.get("self_id")
            or config.get("uin")
        )
        if account_hint:
            platform_hints[platform_id] = account_hint
        if platform_name not in _SUPPORTED_PLATFORMS:
            continue
        if platform_name in ("qq_official", "qq_official_webhook"):
            # Private QQ messages can omit a stable adapter self_id; capture
            # then falls back to the platform instance ID. Use the same value
            # before the first message so pre-created profiles match later ones.
            bot_ids = observed_by_platform.get(platform_id) or {platform_id}
        else:
            bot_ids = set(observed_by_platform.get(platform_id, set()))
            bot_ids.update(_aiocqhttp_bot_ids(inst))
        for bot_id in bot_ids:
            robots[(platform_id, bot_id)] = {
                "platform_id": platform_id,
                "platform_name": platform_name,
                "bot_id": bot_id,
                "account_hint": account_hint,
            }

    for profile in profiles:
        platform_id = _text(getattr(profile, "platform_id", ""))
        bot_id = _text(getattr(profile, "bot_id", ""))
        if not platform_id or not bot_id:
            continue
        key = (platform_id, bot_id)
        if key not in robots:
            robots[key] = {
                "platform_id": platform_id,
                "platform_name": _text(
                    getattr(profile, "platform_name", "") or platform_id
                ),
                "bot_id": bot_id,
                "account_hint": platform_hints.get(platform_id, ""),
            }

    return [
        robots[key]
        for key in sorted(
            robots,
            key=lambda item: (
                robots[item]["platform_name"],
                item[0],
                item[1],
            ),
        )
    ]


def list_ai_candidates(context: Any, profiles: Sequence[Any]) -> list[dict[str, Any]]:
    """Return every robot account known to AstrBot.

    Args:
        context: AstrBot plugin context providing the platform manager.
        profiles: Existing robot profiles, used to keep observed accounts visible.

    Returns:
        Candidate dictionaries keyed by the same ``ai_id`` used by capture and
        recall. Missing profiles are intentionally included without bank data.
    """
    candidates: dict[str, dict[str, Any]] = {}
    for robot in _robot_accounts(context, profiles):
        scope = build_ai_scope(
            robot["platform_id"], robot["platform_name"], robot["bot_id"]
        )
        candidates[scope.ai_id] = {
            "ai_id": scope.ai_id,
            "platform_id": scope.platform_id,
            "platform_name": scope.platform_name,
            "bot_id": scope.bot_id,
            "account_hint": robot["account_hint"],
        }

    for profile in profiles:
        ai_id = _text(getattr(profile, "ai_id", ""))
        if not ai_id or ai_id in candidates:
            continue
        # Keep the persisted robot ID authoritative if its platform fields
        # cannot be rediscovered in the current AstrBot process.
        candidates[ai_id] = {
            "ai_id": ai_id,
            "platform_id": _text(getattr(profile, "platform_id", "")),
            "platform_name": _text(
                getattr(profile, "platform_name", "")
                or getattr(profile, "platform_id", "")
            ),
            "bot_id": _text(getattr(profile, "bot_id", "")),
            "account_hint": "",
        }

    return [
        candidates[key]
        for key in sorted(
            candidates,
            key=lambda ai_id: (
                candidates[ai_id]["platform_name"],
                candidates[ai_id]["platform_id"],
                candidates[ai_id]["bot_id"],
            ),
        )
    ]

"""插件控制台的数据聚合与操作。

本模块只做两件事：把本地数据库里的记录整理成控制台需要的统计与分页数据，
以及把控制台上的操作转交给 ``MemoryService``。它不 import astrbot，HTTP
请求与响应的适配放在 ``core/web_console.py``，便于在没有宿主的环境里测试。
"""

from __future__ import annotations

import asyncio
import math
import time
from collections.abc import Awaitable, Callable
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

from ..hindsight.client import HindsightError
from ..hindsight.plugin_config import clean_nickname
from ..hindsight.sync import speaker_of
from .ai_scope import build_ai_scope
from .config_check import check_astrbot_platform_config
from .memory_service import format_sync_result

if TYPE_CHECKING:
    from .memory_service import MemoryService

# 最近记录列表里每条消息最多展示多少个字符。控制台是速览面板，不承担完整
# 导出职责；截断可以避免单条超长消息把返回体和页面同时撑爆。
_PREVIEW_CHARS = 500

# 测试 Hindsight 连接的超时。HTTP 客户端默认 30 秒不适合网页按钮上的等待，
# 但比召回热路径的 2.5 秒宽松一些，用来容纳服务冷启动。
_HEALTH_TIMEOUT = 5.0

# 记录投递状态只有这三态，控制台查询允许不传（表示全部）。
_VALID_STATUSES = (0, 1, 2)


class MemoryConsole:
    """为插件 WebUI 提供状态、记录、连接测试与同步操作。"""

    def __init__(
        self,
        memory: MemoryService,
        store,
        *,
        persona_name_resolver: Callable[[str], str] | None = None,
        settings=None,
        reload_plugin: Callable[[], Awaitable[tuple[bool, str | None]]] | None = None,
        ai_candidates: Callable[[list], list[dict]] | None = None,
        astrbot_config_path: str | Path | None = None,
    ) -> None:
        """初始化。

        Args:
            memory: 插件运行中的记忆服务。
            store: 提供只读统计与分页查询的数据库管理器。
            persona_name_resolver: 可选的人格显示名解析器；取不到时回退到
                persona_id，再回退到空串。
            settings: 提供 ``config`` 与 ``update_from_form`` 的自定义配置管理器。
            reload_plugin: 保存设置后触发插件重载的异步回调，返回是否成功与错误。
            ai_candidates: 返回所有机器人账号候选的回调。
            astrbot_config_path: AstrBot 的 ``cmd_config.json`` 路径；提供后刷新时可
                检查平台配置是否正确。
        """
        self._memory = memory
        self._store = store
        self._persona_name_resolver = persona_name_resolver
        self._settings = settings
        self._reload_plugin = reload_plugin
        self._ai_candidates = ai_candidates
        self._astrbot_config_path = (
            Path(astrbot_config_path) if astrbot_config_path is not None else None
        )

    def _persona_name(self, persona_id: str) -> str:
        """取人格显示名；解析失败不影响统计本身。"""
        if not persona_id or self._persona_name_resolver is None:
            return persona_id
        try:
            return str(self._persona_name_resolver(persona_id) or persona_id)
        except Exception:
            return persona_id

    @staticmethod
    def _status_counts(status: int) -> str:
        """把数据库里的投递状态映射为稳定的字段名。"""
        return {0: "pending", 1: "enqueued", 2: "done"}.get(status, "other")

    def _profile_dict(self, profile) -> dict:
        """Serialize an AI profile without exposing internal row IDs."""
        return {
            "ai_id": profile.ai_id,
            "platform_id": profile.platform_id,
            "platform_name": profile.platform_name or profile.platform_id,
            "bot_id": profile.bot_id,
            "bank_id": profile.bank_id,
            "bank_confirmed": bool(getattr(profile, "bank_confirmed", False)),
            "user_nickname": getattr(profile, "user_nickname", "") or "",
            "llm_nickname": getattr(profile, "llm_nickname", "") or "",
        }

    async def overview(self) -> dict:
        """汇总服务配置、记录状态、同步批次与各 AI 的统计。

        Returns:
            可直接序列化为 JSON 的控制台总览。
        """
        status_rows, operation_counts, profiles = await asyncio.gather(
            asyncio.to_thread(self._store.counts_by_ai_and_status),
            asyncio.to_thread(self._store.count_operations_by_status),
            asyncio.to_thread(self._store.list_ai_profiles),
        )
        config = self._memory.config
        client = self._memory.client

        def empty_counts() -> dict:
            return {"total": 0, "pending": 0, "enqueued": 0, "done": 0, "other": 0}

        totals = empty_counts()
        by_ai: dict[str, dict] = {}
        for ai_id, status, count in status_rows:
            key = self._status_counts(status)
            totals[key] += count
            bucket = by_ai.setdefault(ai_id, empty_counts())
            bucket[key] += count
            bucket["total"] += count
        totals["total"] = sum(
            totals[key] for key in ("pending", "enqueued", "done", "other")
        )

        ai_profiles = []
        for profile in profiles:
            item = self._profile_dict(profile)
            item.update(by_ai.pop(profile.ai_id, empty_counts()))
            ai_profiles.append(item)
        legacy = empty_counts()
        legacy.update(by_ai.pop("", empty_counts()))
        legacy["bank_id"] = config.bank_id
        inherited = next(
            (item for item in ai_profiles if item["bank_id"] == config.bank_id),
            None,
        )
        if inherited is not None:
            for key in ("total", "pending", "enqueued", "done", "other"):
                inherited[key] += legacy[key]
            legacy = empty_counts()
            legacy["bank_id"] = config.bank_id

        operations = {
            "pending": int(operation_counts.get("pending", 0)),
            "failed": int(operation_counts.get("failed", 0)),
            "other": 0,
        }
        for status, count in operation_counts.items():
            if status not in operations:
                operations["other"] += int(count)
        operations["total"] = sum(operations.values())

        return {
            "server": {
                "base_url": client.base_url,
                "legacy_bank_id": config.bank_id,
                "token_configured": bool(client.token_present),
            },
            "settings": {
                "batch_chars": config.batch_chars,
                "recall_quantity": config.recall_quantity,
                "recall_max_tokens": config.recall_max_tokens,
                "daily_time": config.daily_time,
            },
            "totals": totals,
            "operations": operations,
            "ai_profiles": ai_profiles,
            "legacy": legacy,
            "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        }

    async def records(
        self,
        *,
        page: int = 1,
        page_size: int = 20,
        ai_id: str | None = None,
        persona_id: str | None = None,
        status: int | None = None,
    ) -> dict:
        """读取最近的原始对话记录，支持按 AI 与投递状态筛选。

        Args:
            page: 从 1 开始的页码。
            page_size: 每页条数，会被夹到 1..100。
            ai_id: 仅看该机器人当前的记忆库；None 表示全部，空串表示旧记录。
            persona_id: 仅看该人格；None 表示全部。
            status: 仅看该投递状态；None 表示全部。

        Returns:
            包含 ``items`` 与分页信息的字典。

        Raises:
            ValueError: 投递状态不是 0 / 1 / 2。
        """
        if status is not None and status not in _VALID_STATUSES:
            raise ValueError(f"不支持的投递状态：{status}")

        page = max(1, int(page))
        page_size = max(1, min(100, int(page_size)))
        profiles = []
        lister = getattr(self._store, "list_ai_profiles", None)
        if callable(lister):
            profiles = await asyncio.to_thread(lister)
        store_ai_id = ai_id
        bank_id: str | None = None
        if ai_id:
            profile = next(
                (item for item in profiles if item.ai_id == ai_id),
                None,
            )
            if profile is not None and profile.bank_id:
                # 机器人拥有的是记忆库，不是历史 ai_id。继承旧库后，
                # 旧记录的 ai_id 仍为空，但同样属于这个机器人。
                store_ai_id = None
                bank_id = profile.bank_id
        total = await asyncio.to_thread(
            self._store.count_messages,
            ai_id=store_ai_id,
            bank_id=bank_id,
            persona_id=persona_id,
            status=status,
        )
        pages = max(1, math.ceil(total / page_size))
        page = min(page, pages)
        offset = (page - 1) * page_size
        rows = await asyncio.to_thread(
            self._store.list_recent_messages,
            limit=page_size,
            offset=offset,
            ai_id=store_ai_id,
            bank_id=bank_id,
            persona_id=persona_id,
            status=status,
        )

        config = self._memory.config
        profiles_by_ai = {item.ai_id: item for item in profiles}
        profiles_by_bank = {
            item.bank_id: item for item in profiles if getattr(item, "bank_id", "")
        }
        items = []
        for row in rows:
            text = row.raw_message or ""
            truncated = len(text) > _PREVIEW_CHARS
            if truncated:
                text = text[:_PREVIEW_CHARS].rstrip() + "…"
            profile = None
            if row.ai_id:
                profile = profiles_by_ai.get(row.ai_id)
            if profile is None:
                profile = profiles_by_bank.get(row.bank_id)
            if profile is not None:
                user_name = getattr(profile, "user_nickname", "") or ""
                bot_name = getattr(profile, "llm_nickname", "") or ""
            elif row.ai_id:
                # 已归属过机器人的历史记录，不回落成全局限定称呼。
                user_name = bot_name = ""
            else:
                # 还没有机器人接管的旧共享库记录，沿用升级前的全局称呼。
                user_name = config.user_nickname
                bot_name = config.llm_nickname
            items.append(
                {
                    "id": row.id,
                    "record_date": row.record_date,
                    "message_sent_time": row.message_sent_time,
                    "ai_id": row.ai_id,
                    "platform_id": row.platform_id,
                    "bot_id": row.bot_id,
                    "persona_id": row.persona_id,
                    "persona_name": self._persona_name(row.persona_id),
                    "bank_id": row.bank_id,
                    "role": row.role,
                    "speaker": speaker_of(
                        row,
                        user_name=user_name,
                        bot_name=bot_name,
                    ),
                    "content": text,
                    "truncated": truncated,
                    "status": row.flushed,
                }
            )

        return {
            "items": items,
            "page": page,
            "page_size": page_size,
            "total": total,
            "pages": pages,
            "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        }

    async def sync(self) -> dict:
        """立即执行一轮完整同步，并返回结构化结果。

        Returns:
            包含成功标记、可读摘要与计数明细的字典。
        """
        outcome = await self._memory.sync_once(trigger="Web 控制台")
        return {
            "ok": outcome.ok,
            "message": format_sync_result(outcome),
            "outcome": {
                "messages": outcome.messages,
                "batches": outcome.batches,
                "documents": outcome.documents,
                "flushed": outcome.flushed,
                "completed": outcome.completed,
                "retried": outcome.retried,
                "released": outcome.released,
                "error": outcome.error,
            },
        }

    async def health(self) -> dict:
        """探测 Hindsight 服务是否可达。

        Returns:
            包含是否成功、耗时、错误信息与服务端原始健康响应的字典。
        """
        started = time.perf_counter()
        error = ""
        detail: dict = {}
        try:
            data = await asyncio.wait_for(
                self._memory.client.health(), timeout=_HEALTH_TIMEOUT
            )
            detail = data if isinstance(data, dict) else {}
            ok = True
        except TimeoutError:
            ok = False
            error = f"连接超时（{_HEALTH_TIMEOUT:g}s）"
        except HindsightError as exc:
            ok = False
            error = str(exc)
        except Exception as exc:
            ok = False
            error = str(exc)
        return {
            "ok": ok,
            "latency_ms": round((time.perf_counter() - started) * 1000),
            "error": error,
            "detail": detail,
        }

    async def config_check(self) -> dict:
        """检查 AstrBot 平台配置文件中影响机器人识别的部分。"""
        if self._astrbot_config_path is None:
            return {"ok": True, "issues": []}
        return await asyncio.to_thread(
            check_astrbot_platform_config, self._astrbot_config_path
        )

    @staticmethod
    def _settings_snapshot(config) -> dict:
        """把配置整理成设置面板可编辑的数据，永不返回 Token 明文。"""
        return {
            "available": True,
            "token_configured": bool(config.token),
            "values": {
                "hindsight_host": config.host,
                "hindsight_port": config.port,
                "hindsight_bank_id": config.bank_id,
                "sync_batch_chars": config.batch_chars,
                "sync_daily_time": config.daily_time,
                "recall_memory_quantity": config.recall_quantity,
                "recall_max_tokens": config.recall_max_tokens,
            },
        }

    async def settings(self) -> dict:
        """读取自定义配置文件中的当前设置。

        Returns:
            设置表单数据；没有自定义配置管理器时返回 ``available=False``。
        """
        if self._settings is None:
            return {
                "available": False,
                "token_configured": False,
                "values": {},
                "legacy_bank_id": "",
                "ai_profiles": [],
            }
        data = self._settings_snapshot(self._settings.config)
        data["legacy_bank_id"] = self._settings.config.bank_id
        data["ai_profiles"] = await self._ai_profiles_payload()
        return data

    async def _ai_profiles_payload(self) -> list[dict]:
        """Read the editable AI-to-bank mapping list."""
        profiles = await asyncio.to_thread(self._store.list_ai_profiles)
        return [self._profile_dict(profile) for profile in profiles]

    async def list_ai_profiles(self) -> list[dict]:
        """Return all registered AI profiles and their current memory banks."""
        return await self._ai_profiles_payload()

    @staticmethod
    def _catalog_profile(profile) -> dict:
        """Build a catalog entry for a profile missing from platform discovery."""
        return {
            "ai_id": profile.ai_id,
            "platform_id": profile.platform_id,
            "platform_name": profile.platform_name or profile.platform_id,
            "bot_id": profile.bot_id,
            "account_hint": "",
            "user_nickname": getattr(profile, "user_nickname", "") or "",
            "llm_nickname": getattr(profile, "llm_nickname", "") or "",
        }

    async def ai_catalog(self) -> list[dict]:
        """Return every robot account enriched with its memory-bank state."""
        profiles = await asyncio.to_thread(self._store.list_ai_profiles)
        candidates: list[dict] = []
        if callable(self._ai_candidates):
            try:
                candidates = list(self._ai_candidates(profiles) or [])
            except Exception:
                candidates = []
        items: dict[str, dict] = {}
        for candidate in candidates:
            if not isinstance(candidate, dict) or not candidate.get("ai_id"):
                continue
            items[str(candidate["ai_id"])] = dict(candidate)

        profiles_by_id = {profile.ai_id: profile for profile in profiles}
        for profile in profiles:
            item = items.get(profile.ai_id)
            if item is None:
                item = self._catalog_profile(profile)
                items[profile.ai_id] = item
            item["platform_id"] = profile.platform_id
            item["platform_name"] = profile.platform_name or item.get(
                "platform_name", profile.platform_id
            )
            item["bot_id"] = profile.bot_id
            item["has_profile"] = True
            item["bank_id"] = profile.bank_id
            item["bank_confirmed"] = bool(getattr(profile, "bank_confirmed", False))
            item["user_nickname"] = getattr(profile, "user_nickname", "") or ""
            item["llm_nickname"] = getattr(profile, "llm_nickname", "") or ""

        for ai_id, item in items.items():
            if ai_id not in profiles_by_id:
                item["has_profile"] = False
                item["bank_id"] = ""
                item["bank_confirmed"] = False
                item["user_nickname"] = ""
                item["llm_nickname"] = ""

        ordered = [profile.ai_id for profile in profiles if profile.ai_id in items]
        ordered.extend(sorted(ai_id for ai_id in items if ai_id not in profiles_by_id))
        return [items[ai_id] for ai_id in ordered]

    async def create_ai_profile(self, payload) -> dict:
        """Register an AI identity and give it a UUIDv7 bank by default.

        Args:
            payload: Robot identity and optional custom ``bank_id``.

        Returns:
            The newly created AI profile and bank mapping.

        Raises:
            ValueError: Missing/invalid fields, or duplicate AI/bank.
        """
        if not isinstance(payload, dict):
            raise ValueError("AI 配置内容必须是对象")
        allowed = {
            "platform_id",
            "platform_name",
            "bot_id",
            "bank_id",
            "user_nickname",
            "llm_nickname",
        }
        unknown = sorted(set(payload) - allowed)
        if unknown:
            raise ValueError(f"未知配置项：{', '.join(unknown)}")

        def text(key: str) -> str:
            value = payload.get(key, "")
            if value is None:
                return ""
            if not isinstance(value, str):
                raise ValueError(f"{key} 必须是文本")
            return value.strip()

        platform_id = text("platform_id")
        bot_id = text("bot_id")
        if not platform_id:
            raise ValueError("平台实例 ID 不能为空")
        if not bot_id:
            raise ValueError("机器人 ID 不能为空")
        scope = build_ai_scope(
            platform_id,
            text("platform_name"),
            bot_id,
        )
        profile = await asyncio.to_thread(
            self._store.create_ai_profile,
            scope.ai_id,
            scope.platform_id,
            scope.platform_name,
            scope.bot_id,
            text("bank_id"),
            clean_nickname(text("user_nickname")),
            clean_nickname(text("llm_nickname")),
        )
        return self._profile_dict(profile)

    async def update_ai_bank(
        self,
        ai_id: str,
        bank_id: str,
        *,
        user_nickname: str | None = None,
        llm_nickname: str | None = None,
    ) -> dict:
        """Update a robot's memory bank and optionally its display nicknames.

        Pending local rows move immediately; already synced rows stay in the
        old bank, which is why the UI warns that history does not move.

        Args:
            ai_id: AI profile ID.
            bank_id: New non-empty Hindsight bank ID.
            user_nickname: New user display name, or ``None`` to keep it.
            llm_nickname: New AI display name, or ``None`` to keep it.

        Returns:
            Updated AI profile data.

        Raises:
            ValueError: Unknown AI, empty bank, or bank already used by another AI.
        """
        if user_nickname is not None and not isinstance(user_nickname, str):
            raise ValueError("用户称呼必须是文本")
        if llm_nickname is not None and not isinstance(llm_nickname, str):
            raise ValueError("AI 称呼必须是文本")
        profile = await asyncio.to_thread(
            self._store.update_ai_bank,
            str(ai_id or "").strip(),
            str(bank_id or ""),
            user_nickname=(
                clean_nickname(user_nickname) if user_nickname is not None else None
            ),
            llm_nickname=(
                clean_nickname(llm_nickname) if llm_nickname is not None else None
            ),
        )
        # 配置已落库，立即尝试投递该 AI 此前的本地积压；同步失败由服务层
        # 转成结果摘要并记日志，不能让已保存的配置看起来像保存失败。
        try:
            await self._memory.sync_once(trigger="AI 记忆库配置")
        except Exception:
            pass
        return self._profile_dict(profile)

    async def save_settings(self, payload) -> dict:
        """校验、保存设置，并尝试在线重载插件使其立即生效。

        Args:
            payload: 设置面板提交的键值对象。

        Returns:
            保存结果：是否已保存、是否已重载、是否需要手动重载及更新后的设置。

        Raises:
            ValueError: 设置字段非法。
            RuntimeError: 当前没有可用的自定义配置管理器。
        """
        if self._settings is None:
            raise RuntimeError("当前没有可用的自定义配置管理器")
        updated = await asyncio.to_thread(self._settings.update_from_form, payload)

        reloaded = False
        reload_error = ""
        if self._reload_plugin is not None:
            try:
                reloaded, error = await self._reload_plugin()
                reload_error = error or ""
            except Exception as exc:
                reload_error = str(exc)
        return {
            "ok": True,
            "saved": True,
            "reloaded": bool(reloaded),
            "restart_required": not bool(reloaded),
            "reload_error": reload_error,
            "settings": self._settings_snapshot(updated),
        }

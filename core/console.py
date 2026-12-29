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
from typing import TYPE_CHECKING

from ..hindsight.client import HindsightError
from ..hindsight.sync import speaker_of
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
    ) -> None:
        """初始化。

        Args:
            memory: 插件运行中的记忆服务。
            store: 提供只读统计与分页查询的数据库管理器。
            persona_name_resolver: 可选的人格显示名解析器；取不到时回退到
                persona_id，再回退到空串。
            settings: 提供 ``config`` 与 ``update_from_form`` 的自定义配置管理器。
            reload_plugin: 保存设置后触发插件重载的异步回调，返回是否成功与错误。
        """
        self._memory = memory
        self._store = store
        self._persona_name_resolver = persona_name_resolver
        self._settings = settings
        self._reload_plugin = reload_plugin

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

    async def overview(self) -> dict:
        """汇总服务配置、记录状态、同步批次与各 AI 的统计。

        Returns:
            可直接序列化为 JSON 的控制台总览。
        """
        persona_rows, operation_counts = await asyncio.gather(
            asyncio.to_thread(self._store.counts_by_persona_and_status),
            asyncio.to_thread(self._store.count_operations_by_status),
        )
        config = self._memory.config
        client = self._memory.client

        totals = {"pending": 0, "enqueued": 0, "done": 0, "other": 0}
        personas: dict[str, dict] = {}
        for persona_id, status, count in persona_rows:
            key = self._status_counts(status)
            totals[key] += count
            bucket = personas.setdefault(
                persona_id,
                {
                    "persona_id": persona_id,
                    "persona_name": self._persona_name(persona_id),
                    "total": 0,
                    "pending": 0,
                    "enqueued": 0,
                    "done": 0,
                    "other": 0,
                },
            )
            bucket[key] += count
            bucket["total"] += count

        ordered_personas = sorted(
            personas.values(),
            key=lambda item: (-item["total"], item["persona_id"]),
        )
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
                "bank_id": config.bank_id,
                "token_configured": bool(client.token_present),
            },
            "settings": {
                "batch_chars": config.batch_chars,
                "recall_quantity": config.recall_quantity,
                "recall_max_tokens": config.recall_max_tokens,
                "daily_time": config.daily_time,
            },
            "totals": {
                "total": sum(totals.values()),
                "pending": totals["pending"],
                "enqueued": totals["enqueued"],
                "done": totals["done"],
                "other": totals["other"],
            },
            "operations": operations,
            "personas": ordered_personas,
            "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        }

    async def records(
        self,
        *,
        page: int = 1,
        page_size: int = 20,
        persona_id: str | None = None,
        status: int | None = None,
    ) -> dict:
        """读取最近的原始对话记录，支持按 AI 与投递状态筛选。

        Args:
            page: 从 1 开始的页码。
            page_size: 每页条数，会被夹到 1..100。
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
        total = await asyncio.to_thread(
            self._store.count_messages, persona_id=persona_id, status=status
        )
        pages = max(1, math.ceil(total / page_size))
        page = min(page, pages)
        offset = (page - 1) * page_size
        rows = await asyncio.to_thread(
            self._store.list_recent_messages,
            limit=page_size,
            offset=offset,
            persona_id=persona_id,
            status=status,
        )

        config = self._memory.config
        items = []
        for row in rows:
            text = row.raw_message or ""
            truncated = len(text) > _PREVIEW_CHARS
            if truncated:
                text = text[:_PREVIEW_CHARS].rstrip() + "…"
            items.append(
                {
                    "id": row.id,
                    "record_date": row.record_date,
                    "message_sent_time": row.message_sent_time,
                    "persona_id": row.persona_id,
                    "persona_name": self._persona_name(row.persona_id),
                    "role": row.role,
                    "speaker": speaker_of(
                        row,
                        user_name=config.user_nickname,
                        bot_name=config.llm_nickname,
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
                "user_nickname": config.user_nickname,
                "llm_nickname": config.llm_nickname,
            },
        }

    async def settings(self) -> dict:
        """读取自定义配置文件中的当前设置。

        Returns:
            设置表单数据；没有自定义配置管理器时返回 ``available=False``。
        """
        if self._settings is None:
            return {"available": False, "token_configured": False, "values": {}}
        return self._settings_snapshot(self._settings.config)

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

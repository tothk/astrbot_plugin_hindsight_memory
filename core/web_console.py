"""插件 WebUI 的后端接口。

这里只负责把 HTTP 请求转成 ``MemoryConsole`` 调用，并处理参数校验与异常
文案；统计口径和业务逻辑都在 ``core/console.py``，方便脱离 AstrBot 单测。

插件仍声明兼容 AstrBot 4.29，而插件 Web API 是 4.30 才有的公开能力，所以
相关导入和注册都要能优雅降级，不能因为旧宿主没有这个模块而让插件加载失败。
"""

from __future__ import annotations

try:
    from astrbot.api.web import error_response, json_response, request
except ImportError:  # pragma: no cover - only hit on AstrBot < 4.30
    error_response = json_response = request = None  # type: ignore[assignment]

PLUGIN_NAME = "astrbot_plugin_hindsight_memory"


class ConsoleWebAPI:
    """向 AstrBot Dashboard 注册记忆控制台使用的路由。"""

    def __init__(self, console, log) -> None:
        """初始化。

        Args:
            console: 提供状态与操作的数据聚合对象。
            log: 插件专属日志对象。
        """
        self._console = console
        self._log = log

    def register(self, context) -> None:
        """注册控制台路由；旧宿主没有该能力时直接跳过。

        Args:
            context: AstrBot 注入的插件上下文。
        """
        if request is None or not hasattr(context, "register_web_api"):
            self._log.info("当前 AstrBot 版本不支持插件 Web API，跳过记忆控制台注册")
            return

        routes = (
            ("overview", self.overview, ["GET"], "Hindsight memory overview"),
            ("records", self.records, ["GET"], "Hindsight recent records"),
            ("health", self.health, ["GET"], "Hindsight service health"),
            ("sync", self.sync, ["POST"], "Run Hindsight sync now"),
            ("settings", self.get_settings, ["GET"], "Read plugin settings"),
            ("settings", self.save_settings, ["POST"], "Save plugin settings"),
            ("ai-profiles", self.list_ai_profiles, ["GET"], "List AI banks"),
            ("ai-profiles", self.create_ai_profile, ["POST"], "Create AI bank"),
            (
                "ai-catalog",
                self.list_ai_catalog,
                ["GET"],
                "List robot and persona settings",
            ),
            (
                "ai-profiles/update",
                self.update_ai_profile,
                ["POST"],
                "Update an AI memory bank",
            ),
        )
        for name, handler, methods, description in routes:
            context.register_web_api(
                f"/{PLUGIN_NAME}/{name}",
                handler,
                methods,
                description,
            )

    def _error(self, label: str, exc: Exception):
        """记录异常并返回不泄露内部细节的错误响应。"""
        self._log.error(f"{label}: {exc}")
        return error_response(f"{label}，详情见 AstrBot 日志。", status_code=500)

    async def overview(self):
        """Return service status, totals, and per-AI statistics."""
        try:
            return json_response(await self._console.overview())
        except Exception as exc:
            return self._error("读取记忆状态失败", exc)

    async def records(self):
        """Return a filtered page of recent raw records."""
        raw_status = request.query.get("status")
        if raw_status in (None, ""):
            status = None
        else:
            try:
                status = int(raw_status)
            except (TypeError, ValueError):
                return error_response("无效的投递状态", status_code=400)
            if status not in (0, 1, 2):
                return error_response("无效的投递状态", status_code=400)

        # 省略 ai_id/persona 表示不筛选；显式传空串表示筛选旧记录。
        ai_id = request.query.get("ai_id")
        persona = request.query.get("persona")
        page = request.query.get("page", 1, type=int)
        page_size = request.query.get("page_size", 20, type=int)
        try:
            data = await self._console.records(
                page=page,
                page_size=page_size,
                ai_id=ai_id,
                persona_id=persona,
                status=status,
            )
        except ValueError as exc:
            return error_response(str(exc), status_code=400)
        except Exception as exc:
            return self._error("读取最近记录失败", exc)
        return json_response(data)

    async def health(self):
        """Probe the configured Hindsight service."""
        try:
            return json_response(await self._console.health())
        except Exception as exc:
            return self._error("测试 Hindsight 连接失败", exc)

    async def sync(self):
        """Trigger one full synchronization round."""
        try:
            return json_response(await self._console.sync())
        except Exception as exc:
            return self._error("同步失败", exc)

    async def get_settings(self):
        """Return editable settings without exposing the token."""
        try:
            return json_response(await self._console.settings())
        except Exception as exc:
            return self._error("读取设置失败", exc)

    async def save_settings(self):
        """Validate and save submitted settings, then reload the plugin."""
        payload = await request.json(default=None)
        if not isinstance(payload, dict):
            return error_response("设置内容必须是 JSON 对象", status_code=400)
        try:
            data = await self._console.save_settings(payload)
        except ValueError as exc:
            return error_response(str(exc), status_code=400)
        except Exception as exc:
            return self._error("保存设置失败", exc)
        return json_response(data)

    async def list_ai_profiles(self):
        """Return all registered AI profiles."""
        try:
            items = await self._console.list_ai_profiles()
        except Exception as exc:
            return self._error("读取 AI 记忆库失败", exc)
        return json_response({"items": items})

    async def list_ai_catalog(self):
        """Return every robot/persona pair with its memory-bank state."""
        try:
            items = await self._console.ai_catalog()
        except Exception as exc:
            return self._error("读取 AI 设置目录失败", exc)
        return json_response({"items": items})

    async def create_ai_profile(self):
        """Register a new AI identity with a UUIDv7 bank by default."""
        payload = await request.json(default=None)
        if not isinstance(payload, dict):
            return error_response("设置内容必须是 JSON 对象", status_code=400)
        try:
            profile = await self._console.create_ai_profile(payload)
        except ValueError as exc:
            return error_response(str(exc), status_code=400)
        except Exception as exc:
            return self._error("创建 AI 记忆库失败", exc)
        return json_response({"ok": True, "profile": profile})

    async def update_ai_profile(self):
        """Change the memory bank used by one AI."""
        payload = await request.json(default=None)
        if not isinstance(payload, dict):
            return error_response("设置内容必须是 JSON 对象", status_code=400)
        try:
            profile = await self._console.update_ai_bank(
                payload.get("ai_id", ""), payload.get("bank_id", "")
            )
        except ValueError as exc:
            return error_response(str(exc), status_code=400)
        except Exception as exc:
            return self._error("更新 AI 记忆库失败", exc)
        return json_response({"ok": True, "profile": profile})

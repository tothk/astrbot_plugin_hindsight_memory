"""插件 WebUI 控制台的聚合逻辑与 HTTP 适配测试。"""

import json
from dataclasses import replace
from types import SimpleNamespace

import pytest
from astrbot_plugin_hindsight_memory.core.ai_scope import build_ai_scope
from astrbot_plugin_hindsight_memory.core.console import MemoryConsole
from astrbot_plugin_hindsight_memory.core.web_console import (
    PLUGIN_NAME,
    ConsoleWebAPI,
)
from astrbot_plugin_hindsight_memory.db.models.models import (
    FLUSHED_DONE,
    FLUSHED_ENQUEUED,
    FLUSHED_PENDING,
    RawMessage,
)
from astrbot_plugin_hindsight_memory.hindsight.client import HindsightConnectionError
from astrbot_plugin_hindsight_memory.hindsight.plugin_config import HindsightConfig
from astrbot_plugin_hindsight_memory.hindsight.sync import SyncOutcome
from conftest import ListLog
from starlette.requests import Request

from astrbot.api.web import PluginRequest, bind_request_context


def make_raw(
    row_id: int,
    *,
    persona_id: str = "fish",
    status: int = FLUSHED_PENDING,
    role: str = "user",
    text: str = "今天有点累",
    sender_name: str = "原昵称",
    ai_id: str = "",
    platform_id: str = "",
    bot_id: str = "",
    bank_id: str = "",
) -> RawMessage:
    return RawMessage(
        id=row_id,
        record_date="2026-12-30",
        document_id=f"2026-12-30:umo:{row_id}",
        sender_id="10001",
        sender_name=sender_name,
        persona_id=persona_id,
        ai_id=ai_id,
        platform_id=platform_id,
        bot_id=bot_id,
        bank_id=bank_id,
        role=role,
        raw_message=text,
        message_sent_time="2026-12-30T10:00:00+08:00",
        content_hash=f"hash-{row_id}",
        flushed=status,
    )


class FakeStore:
    """按控制台需要的查询语义过滤内存中的记录。"""

    def __init__(self, rows, operations=None) -> None:
        self.rows = rows
        self.operations = operations or {}
        self.list_calls: list[dict] = []
        self.profiles: list = []

    def counts_by_ai_and_status(self):
        counts: dict[tuple[str, int], int] = {}
        for row in self.rows:
            key = (row.ai_id, row.flushed)
            counts[key] = counts.get(key, 0) + 1
        return [(ai_id, status, count) for (ai_id, status), count in counts.items()]

    def list_ai_profiles(self):
        return list(self.profiles)

    def create_ai_profile(
        self,
        ai_id,
        platform_id,
        platform_name,
        bot_id,
        bank_id="",
        user_nickname="",
        llm_nickname="",
    ):
        if any(profile.ai_id == ai_id for profile in self.profiles):
            raise ValueError("该 AI 记忆库已存在")
        profile = make_profile(
            ai_id,
            platform_id=platform_id,
            platform_name=platform_name,
            bot_id=bot_id,
            bank_id=bank_id or "bank-created",
            user_nickname=user_nickname,
            llm_nickname=llm_nickname,
        )
        self.profiles.append(profile)
        return profile

    def update_ai_bank(self, ai_id, bank_id, *, user_nickname=None, llm_nickname=None):
        profile = next((item for item in self.profiles if item.ai_id == ai_id), None)
        if profile is None:
            raise ValueError("AI 记忆库不存在")
        wanted = bank_id.strip()
        if not wanted:
            raise ValueError("记忆库 ID 不能为空")
        if any(
            item.bank_id == wanted and item.ai_id != ai_id for item in self.profiles
        ):
            raise ValueError("该记忆库 ID 已被其他 AI 使用")
        profile.bank_id = wanted
        profile.bank_confirmed = True
        if user_nickname is not None:
            profile.user_nickname = user_nickname
        if llm_nickname is not None:
            profile.llm_nickname = llm_nickname
        return profile

    def count_operations_by_status(self):
        return dict(self.operations)

    def _filtered(self, ai_id=None, persona_id=None, status=None, bank_id=None):
        rows = self.rows
        if ai_id is not None:
            rows = [row for row in rows if row.ai_id == ai_id]
        if bank_id is not None:
            rows = [row for row in rows if row.bank_id == bank_id]
        if persona_id is not None:
            rows = [row for row in rows if row.persona_id == persona_id]
        if status is not None:
            rows = [row for row in rows if row.flushed == status]
        return sorted(rows, key=lambda row: row.id, reverse=True)

    def count_messages(self, *, ai_id=None, bank_id=None, persona_id=None, status=None):
        return len(self._filtered(ai_id, persona_id, status, bank_id))

    def list_recent_messages(
        self,
        *,
        limit=20,
        offset=0,
        ai_id=None,
        bank_id=None,
        persona_id=None,
        status=None,
    ):
        self.list_calls.append(
            {
                "limit": limit,
                "offset": offset,
                "ai_id": ai_id,
                "bank_id": bank_id,
                "persona_id": persona_id,
                "status": status,
            }
        )
        return self._filtered(ai_id, persona_id, status, bank_id)[
            offset : offset + limit
        ]


class FakeClient:
    base_url = "http://fake-hindsight:8888"

    def __init__(self, *, result=None, error=None) -> None:
        self.token_present = True
        self.result = result or {"status": "ok"}
        self.error = error

    async def health(self):
        if self.error is not None:
            raise self.error
        return self.result


class FakeMemory:
    def __init__(self, *, client=None, outcome=None) -> None:
        self.config = HindsightConfig(
            bank_id="bank-primary",
            batch_chars=1234,
            recall_quantity=7,
            recall_max_tokens=900,
            daily_time="01:02",
            user_nickname="小满",
            llm_nickname="鱼",
        )
        self.client = client or FakeClient()
        self.outcome = outcome or SyncOutcome(
            messages=3, batches=1, documents=1, flushed=3
        )
        self.sync_triggers: list[str] = []

    async def sync_once(self, *, trigger: str = "手动") -> SyncOutcome:
        self.sync_triggers.append(trigger)
        return self.outcome


class FakeSettings:
    """记录表单提交并按简单规则更新配置。"""

    def __init__(self, config: HindsightConfig) -> None:
        self.config = config
        self.payloads: list[dict] = []

    def update_from_form(self, payload):
        self.payloads.append(dict(payload))
        self.config = replace(
            self.config,
            host=payload.get("hindsight_host", self.config.host),
            token="" if payload.get("clear_token") else self.config.token,
        )
        return self.config


def make_request(query: str = "") -> PluginRequest:
    scope = {
        "type": "http",
        "method": "GET",
        "path": f"/api/v1/plugins/extensions/{PLUGIN_NAME}/records",
        "query_string": query.encode(),
        "headers": [],
        "client": ("127.0.0.1", 12345),
        "server": ("testserver", 80),
        "scheme": "http",
        "root_path": "",
    }
    return PluginRequest(
        Request(scope),
        plugin_name=PLUGIN_NAME,
        username="admin",
    )


def make_profile(
    ai_id: str,
    *,
    platform_id: str = "qq-instance",
    platform_name: str = "QQ",
    bot_id: str = "bot-1",
    bank_id: str = "bank-1",
    bank_confirmed: bool = True,
    user_nickname: str = "",
    llm_nickname: str = "",
):
    return SimpleNamespace(
        ai_id=ai_id,
        platform_id=platform_id,
        platform_name=platform_name,
        bot_id=bot_id,
        bank_id=bank_id,
        bank_confirmed=bank_confirmed,
        user_nickname=user_nickname,
        llm_nickname=llm_nickname,
    )


async def test_overview_aggregates_totals_ai_profiles_and_operations() -> None:
    rows = [
        make_raw(
            1,
            ai_id="fish-ai",
            persona_id="fish",
            bank_id="bank-fish",
            status=FLUSHED_PENDING,
        ),
        make_raw(
            2,
            ai_id="fish-ai",
            persona_id="fish",
            bank_id="bank-fish",
            status=FLUSHED_DONE,
        ),
        make_raw(
            3,
            ai_id="cat-ai",
            persona_id="cat",
            bank_id="bank-cat",
            status=FLUSHED_PENDING,
        ),
        make_raw(
            4,
            ai_id="cat-ai",
            persona_id="cat",
            bank_id="bank-cat",
            status=FLUSHED_ENQUEUED,
        ),
        make_raw(5, persona_id="fish", bank_id="bank-primary", status=FLUSHED_PENDING),
    ]
    store = FakeStore(rows, {"pending": 1, "failed": 2})
    store.profiles = [
        make_profile(
            "fish-ai",
            platform_id="qq-1",
            bot_id="bot-fish",
            bank_id="bank-fish",
        ),
        make_profile(
            "cat-ai",
            platform_id="qq-1",
            bot_id="bot-cat",
            bank_id="bank-cat",
            bank_confirmed=False,
        ),
    ]
    console = MemoryConsole(
        FakeMemory(),
        store,
        persona_name_resolver=lambda persona: {"fish": "鱼", "cat": "猫猫"}.get(
            persona, persona
        ),
    )

    data = await console.overview()

    assert data["server"] == {
        "base_url": "http://fake-hindsight:8888",
        "legacy_bank_id": "bank-primary",
        "token_configured": True,
    }
    assert data["settings"]["batch_chars"] == 1234
    assert data["settings"]["recall_max_tokens"] == 900
    assert data["totals"] == {
        "total": 5,
        "pending": 3,
        "enqueued": 1,
        "done": 1,
        "other": 0,
    }
    assert data["operations"]["pending"] == 1
    assert data["operations"]["failed"] == 2
    assert data["operations"]["total"] == 3
    assert [item["ai_id"] for item in data["ai_profiles"]] == ["fish-ai", "cat-ai"]
    assert all("persona_id" not in item for item in data["ai_profiles"])
    assert data["ai_profiles"][0]["bank_id"] == "bank-fish"
    assert [item["bank_confirmed"] for item in data["ai_profiles"]] == [True, False]
    assert data["ai_profiles"][0]["total"] == 2
    assert data["legacy"] == {
        "total": 1,
        "pending": 1,
        "enqueued": 0,
        "done": 0,
        "other": 0,
        "bank_id": "bank-primary",
    }


async def test_inherited_legacy_bank_merges_into_owner_profile() -> None:
    rows = [
        make_raw(1, bank_id="bank-primary", status=FLUSHED_PENDING),
        make_raw(
            2,
            ai_id="fish-ai",
            bank_id="bank-primary",
            status=FLUSHED_DONE,
        ),
        make_raw(3, ai_id="cat-ai", bank_id="bank-cat"),
    ]
    store = FakeStore(rows)
    store.profiles = [
        make_profile("fish-ai", bank_id="bank-primary"),
        make_profile("cat-ai", bank_id="bank-cat"),
    ]
    console = MemoryConsole(FakeMemory(), store)

    data = await console.overview()

    fish = next(item for item in data["ai_profiles"] if item["ai_id"] == "fish-ai")
    cat = next(item for item in data["ai_profiles"] if item["ai_id"] == "cat-ai")
    assert fish["total"] == 2
    assert fish["pending"] == 1
    assert fish["done"] == 1
    assert cat["total"] == 1
    assert data["legacy"] == {
        "total": 0,
        "pending": 0,
        "enqueued": 0,
        "done": 0,
        "other": 0,
        "bank_id": "bank-primary",
    }


async def test_records_for_robot_with_inherited_bank_include_legacy_rows() -> None:
    rows = [
        make_raw(1, bank_id="bank-primary", text="旧记录"),
        make_raw(2, ai_id="fish-ai", bank_id="bank-primary", text="新记录"),
        make_raw(3, ai_id="cat-ai", bank_id="bank-cat", text="别的机器人"),
    ]
    store = FakeStore(rows)
    store.profiles = [
        make_profile("fish-ai", bank_id="bank-primary"),
        make_profile("cat-ai", bank_id="bank-cat"),
    ]
    console = MemoryConsole(FakeMemory(), store)

    page = await console.records(ai_id="fish-ai")

    assert [item["id"] for item in page["items"]] == [2, 1]
    assert store.list_calls[-1]["ai_id"] is None
    assert store.list_calls[-1]["bank_id"] == "bank-primary"


async def test_records_use_each_robots_nicknames() -> None:
    rows = [
        make_raw(1, ai_id="fish-ai", bank_id="bank-fish", text="鱼的用户"),
        make_raw(
            2,
            ai_id="fish-ai",
            bank_id="bank-fish",
            role="llm",
            text="鱼的回复",
        ),
        make_raw(3, ai_id="cat-ai", bank_id="bank-cat", text="猫的用户"),
        make_raw(
            4,
            ai_id="cat-ai",
            bank_id="bank-cat",
            role="llm",
            text="猫的回复",
        ),
    ]
    store = FakeStore(rows)
    store.profiles = [
        make_profile(
            "fish-ai",
            bank_id="bank-fish",
            user_nickname="鱼主人",
            llm_nickname="鱼助手",
        ),
        make_profile(
            "cat-ai",
            bank_id="bank-cat",
            user_nickname="猫主人",
            llm_nickname="猫助手",
        ),
    ]
    console = MemoryConsole(FakeMemory(), store)

    page = await console.records()

    speakers = {
        (item["bank_id"], item["role"]): item["speaker"] for item in page["items"]
    }
    assert speakers == {
        ("bank-fish", "user"): "鱼主人",
        ("bank-fish", "llm"): "鱼助手",
        ("bank-cat", "user"): "猫主人",
        ("bank-cat", "llm"): "猫助手",
    }


async def test_create_and_update_ai_bank_api() -> None:
    store = FakeStore([])
    memory = FakeMemory()
    console = MemoryConsole(memory, store)

    created = await console.create_ai_profile(
        {
            "platform_id": "qq-1",
            "platform_name": "QQ",
            "bot_id": "bot-1",
            "user_nickname": "鱼主人",
            "llm_nickname": "鱼助手",
        }
    )

    scope = build_ai_scope("qq-1", "QQ", "bot-1")
    assert created["ai_id"] == scope.ai_id
    assert created["bank_id"] == "bank-created"
    assert created["bank_confirmed"] is True
    assert created["user_nickname"] == "鱼主人"
    assert created["llm_nickname"] == "鱼助手"
    updated = await console.update_ai_bank(
        created["ai_id"],
        "custom-bank",
        user_nickname="新主人",
        llm_nickname="新助手",
    )
    assert updated["bank_id"] == "custom-bank"
    assert updated["bank_confirmed"] is True
    assert updated["user_nickname"] == "新主人"
    assert updated["llm_nickname"] == "新助手"
    assert memory.sync_triggers == ["AI 记忆库配置"]
    profiles = await console.list_ai_profiles()
    assert profiles[0]["bank_id"] == "custom-bank"
    assert profiles[0]["user_nickname"] == "新主人"
    assert profiles[0]["llm_nickname"] == "新助手"

    with pytest.raises(ValueError, match="不能为空"):
        await console.create_ai_profile({"platform_id": "qq-1", "bot_id": ""})
    with pytest.raises(ValueError, match="必须是文本"):
        await console.create_ai_profile({"platform_id": 1, "bot_id": "bot-1"})
    with pytest.raises(ValueError, match="不存在"):
        await console.update_ai_bank("missing-ai", "custom-bank")


async def test_records_paginates_filters_and_truncates_preview() -> None:
    rows = [
        make_raw(
            1,
            ai_id="fish-ai",
            persona_id="fish",
            bank_id="bank-fish",
            status=FLUSHED_DONE,
            text="最早",
        ),
        make_raw(
            2,
            ai_id="cat-ai",
            persona_id="cat",
            bank_id="bank-cat",
            status=FLUSHED_PENDING,
            text="长" * 600,
        ),
        make_raw(
            3,
            ai_id="cat-ai",
            persona_id="cat",
            bank_id="bank-cat",
            status=FLUSHED_ENQUEUED,
            role="llm",
            text="我答应明天提醒你",
            sender_name="猫猫",
        ),
        make_raw(
            4,
            ai_id="fish-ai",
            persona_id="fish",
            bank_id="bank-fish",
            status=FLUSHED_PENDING,
            text="今天",
        ),
        make_raw(
            5,
            ai_id="cat-ai",
            persona_id="cat",
            bank_id="bank-cat",
            status=FLUSHED_PENDING,
            text="最新",
        ),
    ]
    store = FakeStore(rows)
    console = MemoryConsole(FakeMemory(), store)

    page = await console.records(page=1, page_size=2)
    filtered = await console.records(
        page=1, page_size=1000, ai_id="cat-ai", status=FLUSHED_PENDING
    )
    llm_rows = await console.records(status=FLUSHED_ENQUEUED)
    beyond = await console.records(page=99, page_size=2)

    assert page["total"] == 5
    assert page["pages"] == 3
    assert [item["id"] for item in page["items"]] == [5, 4]
    assert store.list_calls[1] == {
        "limit": 100,
        "offset": 0,
        "ai_id": "cat-ai",
        "bank_id": None,
        "persona_id": None,
        "status": FLUSHED_PENDING,
    }
    assert [item["id"] for item in filtered["items"]] == [5, 2]
    assert filtered["items"][1]["truncated"] is True
    assert len(filtered["items"][1]["content"]) == 501
    assert filtered["items"][1]["content"].endswith("…")
    assert filtered["items"][1]["speaker"] == "原昵称"
    # 没有机器人档案时，AI 行使用记录里的昵称，不再由全局配置覆盖。
    assert llm_rows["items"][0]["speaker"] == "猫猫"
    assert beyond["page"] == 3
    assert [item["id"] for item in beyond["items"]] == [1]


async def test_health_reports_success_and_failure_without_raising() -> None:
    console = MemoryConsole(FakeMemory(), FakeStore([]))

    healthy = await console.health()
    assert healthy["ok"] is True
    assert healthy["detail"] == {"status": "ok"}
    assert healthy["latency_ms"] >= 0

    console._memory.client = FakeClient(
        error=HindsightConnectionError("无法连接 Hindsight")
    )
    unhealthy = await console.health()
    assert unhealthy["ok"] is False
    assert "无法连接" in unhealthy["error"]


async def test_sync_returns_structured_summary_and_uses_console_trigger() -> None:
    memory = FakeMemory()
    console = MemoryConsole(memory, FakeStore([]))

    data = await console.sync()

    assert memory.sync_triggers == ["Web 控制台"]
    assert data["ok"] is True
    assert "3/3" in data["message"]
    assert data["outcome"]["flushed"] == 3
    assert data["outcome"]["batches"] == 1


async def test_settings_never_expose_token_and_trigger_plugin_reload() -> None:
    memory = FakeMemory()
    settings = FakeSettings(replace(memory.config, token="secret-token"))
    reloads = 0

    async def reload_plugin():
        nonlocal reloads
        reloads += 1
        return True, None

    console = MemoryConsole(
        memory,
        FakeStore([]),
        settings=settings,
        reload_plugin=reload_plugin,
    )

    snapshot = await console.settings()
    assert snapshot["available"] is True
    assert snapshot["token_configured"] is True
    assert snapshot["values"]["hindsight_host"] == "localhost"
    assert "user_nickname" not in snapshot["values"]
    assert "llm_nickname" not in snapshot["values"]
    assert snapshot["legacy_bank_id"] == "bank-primary"
    assert snapshot["ai_profiles"] == []
    assert "secret-token" not in json.dumps(snapshot)

    result = await console.save_settings({"hindsight_host": "new-host"})

    assert result["saved"] is True
    assert result["reloaded"] is True
    assert result["restart_required"] is False
    assert result["settings"]["values"]["hindsight_host"] == "new-host"
    assert settings.payloads == [{"hindsight_host": "new-host"}]
    assert reloads == 1


async def test_settings_save_without_reload_reports_manual_restart() -> None:
    memory = FakeMemory()
    settings = FakeSettings(memory.config)

    async def reload_plugin():
        return False, "旧版 AstrBot 不支持"

    console = MemoryConsole(
        memory,
        FakeStore([]),
        settings=settings,
        reload_plugin=reload_plugin,
    )

    result = await console.save_settings({})

    assert result["saved"] is True
    assert result["reloaded"] is False
    assert result["restart_required"] is True
    assert result["reload_error"] == "旧版 AstrBot 不支持"


async def test_web_api_registers_routes_and_validates_record_filters() -> None:
    class RecordingContext:
        def __init__(self) -> None:
            self.calls = []

        def register_web_api(self, route, handler, methods, desc) -> None:
            self.calls.append((route, methods))

    console = MemoryConsole(
        FakeMemory(),
        FakeStore([make_raw(1, ai_id="cat-ai", persona_id="cat")]),
    )
    api = ConsoleWebAPI(console, ListLog())
    context = RecordingContext()
    api.register(context)

    assert context.calls == [
        (f"/{PLUGIN_NAME}/overview", ["GET"]),
        (f"/{PLUGIN_NAME}/records", ["GET"]),
        (f"/{PLUGIN_NAME}/health", ["GET"]),
        (f"/{PLUGIN_NAME}/config-check", ["GET"]),
        (f"/{PLUGIN_NAME}/sync", ["POST"]),
        (f"/{PLUGIN_NAME}/settings", ["GET"]),
        (f"/{PLUGIN_NAME}/settings", ["POST"]),
        (f"/{PLUGIN_NAME}/ai-profiles", ["GET"]),
        (f"/{PLUGIN_NAME}/ai-profiles", ["POST"]),
        (f"/{PLUGIN_NAME}/ai-catalog", ["GET"]),
        (f"/{PLUGIN_NAME}/ai-profiles/update", ["POST"]),
    ]

    with bind_request_context(make_request("status=9")):
        invalid = await api.records()
    assert invalid.status_code == 400
    assert json.loads(invalid.body)["status"] == "error"

    with bind_request_context(make_request("ai_id=cat-ai&status=0&page=1&page_size=5")):
        valid = await api.records()
    assert valid.status_code == 200
    assert json.loads(valid.body)["items"][0]["ai_id"] == "cat-ai"


async def test_config_check_api_reports_duplicate_robot_config(tmp_path) -> None:
    path = tmp_path / "cmd_config.json"
    path.write_text(
        json.dumps(
            {
                "platform": [
                    {
                        "id": "qq-1",
                        "type": "qq_official",
                        "enable": True,
                        "appid": "1905994772",
                    },
                    {
                        "id": "qq-2",
                        "type": "qq_official",
                        "enable": True,
                        "appid": "1905994772",
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    console = MemoryConsole(
        FakeMemory(),
        FakeStore([]),
        astrbot_config_path=path,
    )
    api = ConsoleWebAPI(console, ListLog())

    response = await api.check_config()

    assert response.status_code == 200
    data = json.loads(response.body)
    assert data["ok"] is False
    assert [issue["code"] for issue in data["issues"]] == ["duplicate_account"]
    assert (await MemoryConsole(FakeMemory(), FakeStore([])).config_check()) == {
        "ok": True,
        "issues": [],
    }

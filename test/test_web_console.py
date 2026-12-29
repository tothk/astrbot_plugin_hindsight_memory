"""插件 WebUI 控制台的聚合逻辑与 HTTP 适配测试。"""

import json
from dataclasses import replace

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
) -> RawMessage:
    return RawMessage(
        id=row_id,
        record_date="2026-12-30",
        document_id=f"2026-12-30:umo:{row_id}",
        sender_id="10001",
        sender_name=sender_name,
        persona_id=persona_id,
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

    def counts_by_persona_and_status(self):
        counts: dict[tuple[str, int], int] = {}
        for row in self.rows:
            key = (row.persona_id, row.flushed)
            counts[key] = counts.get(key, 0) + 1
        return [(persona, status, count) for (persona, status), count in counts.items()]

    def count_operations_by_status(self):
        return dict(self.operations)

    def _filtered(self, persona_id=None, status=None):
        rows = self.rows
        if persona_id is not None:
            rows = [row for row in rows if row.persona_id == persona_id]
        if status is not None:
            rows = [row for row in rows if row.flushed == status]
        return sorted(rows, key=lambda row: row.id, reverse=True)

    def count_messages(self, *, persona_id=None, status=None):
        return len(self._filtered(persona_id, status))

    def list_recent_messages(self, *, limit=20, offset=0, persona_id=None, status=None):
        self.list_calls.append(
            {
                "limit": limit,
                "offset": offset,
                "persona_id": persona_id,
                "status": status,
            }
        )
        return self._filtered(persona_id, status)[offset : offset + limit]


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


async def test_overview_aggregates_totals_personas_and_operations() -> None:
    rows = [
        make_raw(1, persona_id="fish", status=FLUSHED_PENDING),
        make_raw(2, persona_id="fish", status=FLUSHED_DONE),
        make_raw(3, persona_id="cat", status=FLUSHED_PENDING),
        make_raw(4, persona_id="cat", status=FLUSHED_ENQUEUED),
    ]
    store = FakeStore(rows, {"pending": 1, "failed": 2})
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
        "bank_id": "bank-primary",
        "token_configured": True,
    }
    assert data["settings"]["batch_chars"] == 1234
    assert data["settings"]["recall_max_tokens"] == 900
    assert data["totals"] == {
        "total": 4,
        "pending": 2,
        "enqueued": 1,
        "done": 1,
        "other": 0,
    }
    assert data["operations"]["pending"] == 1
    assert data["operations"]["failed"] == 2
    assert data["operations"]["total"] == 3
    assert [item["persona_id"] for item in data["personas"]] == ["cat", "fish"]
    assert [item["persona_name"] for item in data["personas"]] == ["猫猫", "鱼"]
    assert data["personas"][0]["total"] == 2


async def test_records_paginates_filters_and_truncates_preview() -> None:
    rows = [
        make_raw(1, persona_id="fish", status=FLUSHED_DONE, text="最早"),
        make_raw(
            2,
            persona_id="cat",
            status=FLUSHED_PENDING,
            text="长" * 600,
        ),
        make_raw(
            3,
            persona_id="cat",
            status=FLUSHED_ENQUEUED,
            role="llm",
            text="我答应明天提醒你",
        ),
        make_raw(4, persona_id="fish", status=FLUSHED_PENDING, text="今天"),
        make_raw(5, persona_id="cat", status=FLUSHED_PENDING, text="最新"),
    ]
    store = FakeStore(rows)
    console = MemoryConsole(FakeMemory(), store)

    page = await console.records(page=1, page_size=2)
    filtered = await console.records(
        page=1, page_size=1000, persona_id="cat", status=FLUSHED_PENDING
    )
    llm_rows = await console.records(status=FLUSHED_ENQUEUED)
    beyond = await console.records(page=99, page_size=2)

    assert page["total"] == 5
    assert page["pages"] == 3
    assert [item["id"] for item in page["items"]] == [5, 4]
    assert store.list_calls[1] == {
        "limit": 100,
        "offset": 0,
        "persona_id": "cat",
        "status": FLUSHED_PENDING,
    }
    assert [item["id"] for item in filtered["items"]] == [5, 2]
    assert filtered["items"][1]["truncated"] is True
    assert len(filtered["items"][1]["content"]) == 501
    assert filtered["items"][1]["content"].endswith("…")
    assert filtered["items"][1]["speaker"] == "小满"
    assert llm_rows["items"][0]["speaker"] == "鱼"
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
        FakeStore([make_raw(1, persona_id="cat")]),
    )
    api = ConsoleWebAPI(console, ListLog())
    context = RecordingContext()
    api.register(context)

    assert context.calls == [
        (f"/{PLUGIN_NAME}/overview", ["GET"]),
        (f"/{PLUGIN_NAME}/records", ["GET"]),
        (f"/{PLUGIN_NAME}/health", ["GET"]),
        (f"/{PLUGIN_NAME}/sync", ["POST"]),
        (f"/{PLUGIN_NAME}/settings", ["GET"]),
        (f"/{PLUGIN_NAME}/settings", ["POST"]),
    ]

    with bind_request_context(make_request("status=9")):
        invalid = await api.records()
    assert invalid.status_code == 400
    assert json.loads(invalid.body)["status"] == "error"

    with bind_request_context(make_request("persona=cat&status=0&page=1&page_size=5")):
        valid = await api.records()
    assert valid.status_code == 200
    assert json.loads(valid.body)["items"][0]["persona_id"] == "cat"

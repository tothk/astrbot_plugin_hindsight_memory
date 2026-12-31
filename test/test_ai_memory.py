"""多 AI 记忆库的身份、迁移、分库投递与记录归属测试。"""

from __future__ import annotations

import asyncio
import threading
import uuid
from datetime import datetime
from types import SimpleNamespace

import pytest
from astrbot_plugin_hindsight_memory.core import capture
from astrbot_plugin_hindsight_memory.core.ai_scope import (
    AIScopeRegistry,
    build_ai_scope,
    scope_from_event,
)
from astrbot_plugin_hindsight_memory.core.capture import MessageCapture
from astrbot_plugin_hindsight_memory.core.recorder import build_raw_message
from astrbot_plugin_hindsight_memory.db.models.models import (
    FLUSHED_DONE,
    FLUSHED_ENQUEUED,
    FLUSHED_PENDING,
)
from astrbot_plugin_hindsight_memory.db.models.sql_model_manager import (
    SqlModelManager,
)
from astrbot_plugin_hindsight_memory.hindsight.client import RetainResult
from astrbot_plugin_hindsight_memory.hindsight.ids import content_hash, new_uuid7
from astrbot_plugin_hindsight_memory.hindsight.multi_sync import (
    BankScopedStore,
    MultiBankSync,
)
from astrbot_plugin_hindsight_memory.hindsight.plugin_config import DEFAULT_BANK_ID
from astrbot_plugin_hindsight_memory.hindsight.sync import HindsightSync

from astrbot.core.platform import MessageType


class FakeRegistry:
    """只返回固定 profile，并记录被问到的身份。"""

    def __init__(self, profile) -> None:
        self.profile = profile
        self.calls: list[object] = []

    async def ensure_for_event(self, event):
        self.calls.append(event)
        return self.profile


class RecordingRecorder:
    def __init__(self) -> None:
        self.rows = []

    async def save(self, raw, notify) -> bool:
        self.rows.append(raw)
        return True


class FakeEvent:
    """覆盖消息记录路径需要的最小事件接口。"""

    unified_msg_origin = "qq-instance:FriendMessage:10001"

    def __init__(self) -> None:
        self.message_obj = SimpleNamespace(self_id="bot-1")

    def get_message_type(self):
        return MessageType.FRIEND_MESSAGE

    def get_platform_id(self) -> str:
        return "qq-instance"

    def get_platform_name(self) -> str:
        return "qq_official"

    def get_message_outline(self) -> str:
        return "今天好累"

    def get_extra(self, key: str):
        return []

    def get_sender_id(self) -> str:
        return "10001"

    def get_sender_name(self) -> str:
        return "小满"


class RecordingClient:
    """记录每次投递与对账所用记忆库的假 Hindsight 客户端。"""

    def __init__(self) -> None:
        self.retain_calls: list[tuple[str, str]] = []
        self.retain_items: list[tuple[str, list[dict]]] = []
        self.status_calls: list[tuple[str, str]] = []
        self._bank_by_operation: dict[str, str] = {}

    async def retain(
        self,
        bank_id: str,
        items: list[dict],
        *,
        is_async: bool = True,
        operation_id: str | None = None,
        **_: object,
    ) -> RetainResult:
        self.retain_calls.append((bank_id, operation_id or ""))
        self.retain_items.append((bank_id, list(items)))
        assert operation_id
        self._bank_by_operation[operation_id] = bank_id
        return RetainResult(
            success=True,
            bank_id=bank_id,
            items_count=len(items),
            is_async=is_async,
            operation_id=operation_id,
        )

    async def get_operation(
        self, bank_id: str, operation_id: str, *, timeout=None
    ) -> dict:
        self.status_calls.append((bank_id, operation_id))
        assert self._bank_by_operation[operation_id] == bank_id
        return {"status": "completed"}

    async def retry_operation(self, bank_id: str, operation_id: str, **_: object):
        return {"success": True}


def make_raw(
    text: str,
    *,
    bank_id: str,
    ai_id: str = "",
    role: str = "user",
    status: int = FLUSHED_PENDING,
    platform_id: str = "",
    bot_id: str = "",
):
    raw = build_raw_message(
        role=role,
        sender_id="10001" if role == "user" else "bot-1",
        text=text,
        umo="qq-instance:FriendMessage:10001",
        persona_id="fish",
        now=datetime(2026, 12, 30, 10, 0, 0),
        sender_name="小满" if role == "user" else "阿鱼",
        ai_id=ai_id,
        platform_id=platform_id,
        bot_id=bot_id,
        bank_id=bank_id,
    )
    raw.flushed = status
    return raw


def test_new_uuid7_has_version_variant_and_is_unique() -> None:
    values = [new_uuid7() for _ in range(20)]

    assert len(set(values)) == len(values)
    for value in values:
        parsed = uuid.UUID(value)
        assert parsed.version == 7
        assert parsed.variant == uuid.RFC_4122


def test_build_ai_scope_identifies_robot_by_platform_and_account() -> None:
    base = build_ai_scope("qq-1", "QQ", "bot-1")

    assert base == build_ai_scope(" qq-1 ", "QQ", "bot-1")
    assert base.ai_id == build_ai_scope("qq-1", "另一个显示名", "bot-1").ai_id
    assert (
        len(
            {
                base.ai_id,
                build_ai_scope("qq-1", "QQ", "bot-2").ai_id,
                build_ai_scope("qq-2", "QQ", "bot-1").ai_id,
            }
        )
        == 3
    )
    assert build_ai_scope("qq-1", "QQ", "").bot_id == "qq-1"


def test_scope_from_event_reads_platform_and_bot_identity() -> None:
    event = FakeEvent()

    scope = scope_from_event(event)

    assert scope.platform_id == "qq-instance"
    assert scope.platform_name == "qq_official"
    assert scope.bot_id == "qq-instance"


def test_qq_official_scope_uses_only_the_platform_instance_identity() -> None:
    private = build_ai_scope("qq-1", "qq_official", "qq-1")
    group = build_ai_scope("qq-1", "qq_official", "mention-id")
    webhook = build_ai_scope("qq-1", "qq_official_webhook", "qq_official")

    assert private.bot_id == "qq-1"
    assert group == private
    assert webhook.bot_id == "qq-1"
    assert webhook.ai_id == private.ai_id


def test_onebot_scope_keeps_the_connected_account_id() -> None:
    scope = build_ai_scope("onebot-1", "aiocqhttp", "999")

    assert scope.bot_id == "999"


async def test_registry_reuses_profile_for_same_ai(sql) -> None:
    registry = AIScopeRegistry(sql)
    scope = build_ai_scope("qq-1", "QQ", "bot-1")

    first = await registry.ensure(scope)
    second = await registry.ensure(scope)

    assert first.ai_id == scope.ai_id
    assert first.bank_id == second.bank_id
    assert first.bank_confirmed is False
    assert uuid.UUID(first.bank_id).version == 7
    assert [profile.ai_id for profile in sql.list_ai_profiles()] == [scope.ai_id]


def test_update_ai_bank_only_reroutes_pending_rows(sql) -> None:
    first = sql.ensure_ai_profile("ai-a", "qq-1", "QQ", "bot-a")
    second = sql.ensure_ai_profile("ai-b", "qq-2", "QQ", "bot-b")
    old_bank = first.bank_id
    sql.insert_many(
        [
            make_raw("待投递", bank_id=old_bank, ai_id="ai-a", status=FLUSHED_PENDING),
            make_raw("已入队", bank_id=old_bank, ai_id="ai-a", status=FLUSHED_ENQUEUED),
            make_raw("已完成", bank_id=old_bank, ai_id="ai-a", status=FLUSHED_DONE),
        ]
    )

    updated = sql.update_ai_bank("ai-a", "custom-bank-a")

    assert updated.bank_id == "custom-bank-a"
    assert updated.bank_confirmed is True
    rows = {row.raw_message: row for row in sql.list_recent_messages(limit=10)}
    assert rows["待投递"].bank_id == "custom-bank-a"
    assert rows["已入队"].bank_id == old_bank
    assert rows["已完成"].bank_id == old_bank
    assert rows["待投递"].content_hash == content_hash(
        rows["待投递"].document_id,
        rows["待投递"].role,
        rows["待投递"].raw_message,
        "custom-bank-a",
    )
    assert rows["已入队"].content_hash == content_hash(
        rows["已入队"].document_id,
        rows["已入队"].role,
        rows["已入队"].raw_message,
        old_bank,
    )
    assert {row.ai_id for row in rows.values()} == {"ai-a"}

    with pytest.raises(ValueError, match="其他 AI"):
        sql.update_ai_bank("ai-a", second.bank_id)
    with pytest.raises(ValueError, match="不能为空"):
        sql.update_ai_bank("ai-a", "   ")
    assert sql.update_ai_bank("ai-a", "custom-bank-a").bank_id == "custom-bank-a"


def test_explicit_profile_creation_is_confirmed(sql) -> None:
    profile = sql.create_ai_profile("ai-explicit", "qq-1", "QQ", "bot-1")

    assert profile.bank_confirmed is True
    assert sql.list_sync_bank_ids() == [profile.bank_id]


def test_bank_update_preserves_nicknames_when_not_provided(sql) -> None:
    profile = sql.ensure_ai_profile("ai-a", "qq-1", "QQ", "bot-a")
    sql.update_ai_bank(
        profile.ai_id,
        profile.bank_id,
        user_nickname="甲主人",
        llm_nickname="甲助手",
    )

    updated = sql.update_ai_bank(profile.ai_id, profile.bank_id)

    assert updated.user_nickname == "甲主人"
    assert updated.llm_nickname == "甲助手"


def test_update_to_bank_with_same_message_drops_duplicate_pending(sql) -> None:
    profile = sql.ensure_ai_profile("ai-a", "qq-1", "QQ", "bot-a")
    sql.insert_many(
        [
            make_raw("同一句话", bank_id=profile.bank_id, ai_id="ai-a"),
            make_raw("同一句话", bank_id=DEFAULT_BANK_ID),
        ]
    )

    updated = sql.update_ai_bank("ai-a", DEFAULT_BANK_ID)

    assert updated.bank_confirmed is True
    rows = sql.list_recent_messages(limit=10)
    assert [(row.bank_id, row.ai_id) for row in rows] == [(DEFAULT_BANK_ID, "")]


def test_legacy_bank_can_only_be_inherited_by_one_robot(sql) -> None:
    first = sql.ensure_ai_profile("ai-a", "qq-1", "QQ", "bot-a")
    second = sql.ensure_ai_profile("ai-b", "qq-2", "QQ", "bot-b")

    inherited = sql.update_ai_bank(first.ai_id, DEFAULT_BANK_ID)

    assert inherited.bank_id == DEFAULT_BANK_ID
    with pytest.raises(ValueError, match="其他 AI"):
        sql.update_ai_bank(second.ai_id, DEFAULT_BANK_ID)
    assert sql.update_ai_bank(first.ai_id, DEFAULT_BANK_ID).bank_id == DEFAULT_BANK_ID


def test_same_text_in_different_banks_is_not_deduplicated(sql) -> None:
    first = sql.ensure_ai_profile("ai-a", "qq-1", "QQ", "bot-a")
    second = sql.ensure_ai_profile("ai-b", "qq-2", "QQ", "bot-b")

    saved = sql.insert_many(
        [
            make_raw("同一句话", bank_id=first.bank_id, ai_id="ai-a"),
            make_raw("同一句话", bank_id=second.bank_id, ai_id="ai-b"),
        ]
    )

    assert len(saved) == 2
    assert {row.bank_id for row in saved} == {first.bank_id, second.bank_id}


def test_reopening_store_backfills_legacy_operation_bank(paths, log) -> None:
    manager = SqlModelManager(paths, log, legacy_bank_id="bank-legacy")
    try:
        saved = manager.insert_many([make_raw("升级前在途批次", bank_id="bank-legacy")])
        manager.mark_enqueued(
            [saved[0].id],
            operation_id="op-legacy",
            bank_id="",
        )
    finally:
        manager.close()

    reopened = SqlModelManager(paths, log, legacy_bank_id="bank-legacy")
    try:
        operations = reopened.pending_operations(limit=10)
    finally:
        reopened.close()

    assert [(op.operation_id, op.bank_id) for op in operations] == [
        ("op-legacy", "bank-legacy")
    ]


async def test_unconfigured_ai_holds_records_until_confirmed(sql, log) -> None:
    profile = sql.ensure_ai_profile("ai-a", "qq-1", "QQ", "bot-a")
    sql.insert_many([make_raw("等待配置", bank_id=profile.bank_id, ai_id="ai-a")])
    client = RecordingClient()
    sync = MultiBankSync(
        sql,
        client,
        primary_bank_id=DEFAULT_BANK_ID,
        max_chars=5000,
        log=log,
    )

    held = await sync.run(limit=100)

    assert held.flushed == 0
    assert client.retain_calls == []
    assert sql.list_unflushed(limit=10) == []
    assert sql.count_by_flushed() == {FLUSHED_PENDING: 1}
    assert profile.bank_id not in sql.list_sync_bank_ids()

    confirmed = sql.update_ai_bank("ai-a", profile.bank_id)

    assert confirmed.bank_id == profile.bank_id
    assert confirmed.bank_confirmed is True
    assert sql.list_sync_bank_ids() == [profile.bank_id]
    delivered = await sync.run(limit=100)
    assert delivered.flushed == 1
    assert [bank for bank, _ in client.retain_calls] == [profile.bank_id]
    assert sql.count_by_flushed() == {FLUSHED_ENQUEUED: 1}


async def test_multi_bank_sync_routes_records_and_reconciles_each_bank(
    sql, log
) -> None:
    first = sql.ensure_ai_profile("ai-a", "qq-1", "QQ", "bot-a")
    second = sql.ensure_ai_profile("ai-b", "qq-2", "QQ", "bot-b")
    sql.update_ai_bank("ai-a", first.bank_id)
    sql.update_ai_bank("ai-b", second.bank_id)
    sql.insert_many(
        [
            make_raw("甲的记忆", bank_id=first.bank_id, ai_id="ai-a"),
            make_raw("乙的记忆", bank_id=second.bank_id, ai_id="ai-b"),
            make_raw("旧共享记忆", bank_id=DEFAULT_BANK_ID),
        ]
    )
    client = RecordingClient()
    sync = MultiBankSync(
        sql,
        client,
        primary_bank_id=DEFAULT_BANK_ID,
        max_chars=5000,
        log=log,
    )

    submitted = await sync.run(limit=100)

    expected_banks = {first.bank_id, second.bank_id, DEFAULT_BANK_ID}
    assert submitted.ok
    assert submitted.flushed == 3
    assert {bank for bank, _ in client.retain_calls} == expected_banks
    operations = sql.pending_operations(limit=10)
    assert {operation.bank_id for operation in operations} == expected_banks

    reconciled = await sync.run(limit=100)

    assert reconciled.completed == 3
    assert {bank for bank, _ in client.status_calls} == expected_banks
    assert not sql.list_unflushed(limit=10)
    assert sql.count_by_flushed() == {FLUSHED_DONE: 3}


async def test_multi_bank_sync_uses_each_robots_nicknames(sql, log) -> None:
    first = sql.ensure_ai_profile("ai-a", "qq-1", "QQ", "bot-a")
    second = sql.ensure_ai_profile("ai-b", "qq-2", "QQ", "bot-b")
    sql.update_ai_bank(
        first.ai_id,
        first.bank_id,
        user_nickname="甲主人",
        llm_nickname="甲助手",
    )
    sql.update_ai_bank(
        second.ai_id,
        second.bank_id,
        user_nickname="乙主人",
        llm_nickname="乙助手",
    )
    sql.insert_many(
        [
            make_raw("甲问", bank_id=first.bank_id, ai_id=first.ai_id, role="user"),
            make_raw("甲答", bank_id=first.bank_id, ai_id=first.ai_id, role="llm"),
            make_raw("乙问", bank_id=second.bank_id, ai_id=second.ai_id, role="user"),
            make_raw("乙答", bank_id=second.bank_id, ai_id=second.ai_id, role="llm"),
        ]
    )
    client = RecordingClient()
    sync = MultiBankSync(
        sql,
        client,
        primary_bank_id=DEFAULT_BANK_ID,
        max_chars=5000,
        log=log,
    )

    outcome = await sync.run(limit=100)

    assert outcome.ok
    contents = {
        bank: "\n".join(item["content"] for item in items)
        for bank, items in client.retain_items
    }
    assert "甲主人 (" in contents[first.bank_id]
    assert "甲助手 (" in contents[first.bank_id]
    assert "乙主人 (" in contents[second.bank_id]
    assert "乙助手 (" in contents[second.bank_id]


async def test_bank_switch_between_read_and_claim_keeps_record_in_new_bank(
    sql, log
) -> None:
    """同步读出旧库后、认领前切换记忆库，不能把记录提交到旧库。"""
    profile = sql.ensure_ai_profile("ai-a", "qq-1", "QQ", "bot-a")
    old_bank = profile.bank_id
    sql.update_ai_bank("ai-a", old_bank)
    new_bank = "bank-switched"
    [row] = sql.insert_many(
        [make_raw("切换前读到的消息", bank_id=old_bank, ai_id="ai-a")]
    )

    entered = threading.Event()
    release = threading.Event()

    class PausingStore(BankScopedStore):
        def mark_enqueued(self, ids, **kwargs):
            entered.set()
            if not release.wait(timeout=5):
                raise TimeoutError("test timed out waiting to release claim")
            return super().mark_enqueued(ids, **kwargs)

    client = RecordingClient()
    sync = HindsightSync(
        PausingStore(sql, old_bank),
        client,
        bank_id=old_bank,
        max_chars=5000,
        log=log,
    )

    task = asyncio.create_task(sync.submit(limit=100))
    try:
        # 读取已经完成，mark_enqueued 尚未进入真正的认领。
        assert await asyncio.to_thread(entered.wait, 5)
        sql.update_ai_bank("ai-a", new_bank)
        release.set()
        outcome = await task
    finally:
        release.set()
        if not task.done():
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

    assert outcome.ok
    assert outcome.messages == 1
    assert outcome.flushed == 0
    assert client.retain_calls == []
    assert sql.pending_operations() == []
    rows = sql.list_recent_messages(limit=10)
    assert len(rows) == 1
    assert rows[0].id == row.id
    assert rows[0].bank_id == new_bank
    assert rows[0].flushed == FLUSHED_PENDING


async def test_multi_bank_submit_records_groups_explicit_rows_by_bank(sql, log) -> None:
    first = sql.ensure_ai_profile("ai-a", "qq-1", "QQ", "bot-a")
    second = sql.ensure_ai_profile("ai-b", "qq-2", "QQ", "bot-b")
    sql.update_ai_bank("ai-a", first.bank_id)
    sql.update_ai_bank("ai-b", second.bank_id)
    rows = sql.insert_many(
        [
            make_raw("甲刚刚说的话", bank_id=first.bank_id, ai_id="ai-a"),
            make_raw("乙刚刚说的话", bank_id=second.bank_id, ai_id="ai-b"),
        ]
    )
    client = RecordingClient()
    sync = MultiBankSync(
        sql,
        client,
        primary_bank_id=DEFAULT_BANK_ID,
        max_chars=5000,
        log=log,
    )

    outcome = await sync.submit_records(rows)

    assert outcome.ok
    assert outcome.flushed == 2
    assert {bank for bank, _ in client.retain_calls} == {
        first.bank_id,
        second.bank_id,
    }
    assert sql.count_by_flushed() == {FLUSHED_ENQUEUED: 2}


async def test_capture_writes_profile_identity_to_both_sides(monkeypatch, log) -> None:
    async def fake_persona_from_conversation(context, event) -> str:
        return "fish"

    async def fake_persona_for_reply(context, event) -> str:
        return "fish"

    monkeypatch.setattr(
        capture, "persona_from_conversation", fake_persona_from_conversation
    )
    monkeypatch.setattr(capture, "persona_for_reply", fake_persona_for_reply)
    monkeypatch.setattr(capture, "bot_display_name", lambda context, persona_id: "阿鱼")
    profile = SimpleNamespace(
        ai_id="ai-1",
        platform_id="qq-instance",
        platform_name="qq_official",
        bot_id="bot-1",
        bank_id="bank-fish",
    )
    registry = FakeRegistry(profile)
    recorder = RecordingRecorder()
    messages = MessageCapture(
        context=SimpleNamespace(
            get_config=lambda umo: {"wake_prefix": ["/"]},
        ),
        recorder=recorder,
        notify_failed=None,
        log=log,
        ai_registry=registry,
    )
    event = FakeEvent()
    reply = SimpleNamespace(
        role="assistant",
        result_chain=None,
        completion_text="早点休息",
    )

    await messages.capture_user(event)
    await messages.capture_reply(event, reply)

    assert len(registry.calls) == 2
    assert [row.role for row in recorder.rows] == ["user", "llm"]
    for row in recorder.rows:
        assert row.ai_id == "ai-1"
        assert row.platform_id == "qq-instance"
        assert row.bot_id == "bot-1"
        assert row.bank_id == "bank-fish"
        assert row.persona_id == "fish"
    assert [row.raw_message for row in recorder.rows] == ["今天好累", "早点休息"]

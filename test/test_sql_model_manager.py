"""SqlModelManager 里投递相关的读写方法。

用真实 sqlite（临时目录里的库），不 mock 数据库行为——这些方法的语义
（按 id 升序、只取待投递、三态转换、按归属回写）正是要靠真实 SQL 才能验证的。
"""

from astrbot_plugin_hindsight_memory.db.models.models import (
    FLUSHED_DONE,
    FLUSHED_ENQUEUED,
    FLUSHED_PENDING,
    RawMessage,
)
from astrbot_plugin_hindsight_memory.hindsight.client import RetainResult
from sqlmodel import Session, select


def make_raw(
    *,
    text: str = "今天有点累",
    flushed: int = FLUSHED_PENDING,
    persona_id: str = "",
    bank_id: str = "",
) -> RawMessage:
    """造一条可插入的记录。content_hash 必须唯一，否则会撞唯一索引。"""
    return RawMessage(
        record_date="2026-11-10",
        document_id=f"2026-11-10:{text}",  # 用 text 保证 document_id 与 hash 都不重复
        sender_id="10001",
        persona_id=persona_id,
        role="user",
        raw_message=text,
        message_sent_time="2026-11-10T10:30:00+08:00",
        content_hash=f"hash-{text}",
        flushed=flushed,
        bank_id=bank_id,
    )


class TestListUnflushed:
    """取出待提交记录。"""

    def test_empty_database(self, sql) -> None:
        assert sql.list_unflushed() == []

    def test_returns_only_unflushed(self, sql) -> None:
        sql.insert_raw(make_raw(text="已提交", flushed=FLUSHED_DONE))
        sql.insert_raw(make_raw(text="待提交"))
        rows = sql.list_unflushed()
        assert [row.raw_message for row in rows] == ["待提交"]

    def test_skips_enqueued(self, sql) -> None:
        """已入队但未确认的记录不能再取出来：再投一次会在文档末尾重复追加。"""
        sql.insert_raw(make_raw(text="已入队", flushed=FLUSHED_ENQUEUED))
        sql.insert_raw(make_raw(text="待提交"))
        rows = sql.list_unflushed()
        assert [row.raw_message for row in rows] == ["待提交"]

    def test_ordered_by_id(self, sql) -> None:
        for text in ("一", "二", "三"):
            sql.insert_raw(make_raw(text=text))
        rows = sql.list_unflushed()
        assert [row.raw_message for row in rows] == ["一", "二", "三"]
        assert [row.id for row in rows] == sorted(row.id for row in rows)

    def test_respects_limit(self, sql) -> None:
        for text in ("一", "二", "三"):
            sql.insert_raw(make_raw(text=text))
        assert len(sql.list_unflushed(limit=2)) == 2


class TestMarkFlushed:
    """标记已提交。"""

    def test_marks_given_ids(self, sql) -> None:
        first = sql.insert_raw(make_raw(text="一"))
        sql.insert_raw(make_raw(text="二"))
        assert sql.mark_flushed([first.id]) == 1
        assert [row.raw_message for row in sql.list_unflushed()] == ["二"]

    def test_empty_ids_is_noop(self, sql) -> None:
        sql.insert_raw(make_raw(text="一"))
        assert sql.mark_flushed([]) == 0
        assert len(sql.list_unflushed()) == 1

    def test_unknown_id_updates_nothing(self, sql) -> None:
        sql.insert_raw(make_raw(text="一"))
        assert sql.mark_flushed([99999]) == 0
        assert len(sql.list_unflushed()) == 1

    def test_idempotent(self, sql) -> None:
        """重复标记不会报错，也不会把已标记的行再算一次。"""
        row = sql.insert_raw(make_raw(text="一"))
        assert sql.mark_flushed([row.id]) == 1
        assert sql.mark_flushed([row.id]) == 1
        assert sql.list_unflushed() == []

    def test_can_mark_enqueued(self, sql) -> None:
        """value 参数可以直接把记录标成「已入队」。"""
        row = sql.insert_raw(make_raw(text="一"))
        assert sql.mark_flushed([row.id], FLUSHED_ENQUEUED) == 1
        assert sql.list_unflushed() == []


class TestCountByFlushed:
    """三态计数，用于日志与状态展示。"""

    def test_counts_each_state(self, sql) -> None:
        sql.insert_raw(make_raw(text="一"))
        sql.insert_raw(make_raw(text="二"))
        sql.insert_raw(make_raw(text="三", flushed=FLUSHED_ENQUEUED))
        sql.insert_raw(make_raw(text="四", flushed=FLUSHED_DONE))
        assert sql.count_by_flushed() == {0: 2, 1: 1, 2: 1}

    def test_empty_database(self, sql) -> None:
        assert sql.count_by_flushed() == {}


class TestConsoleQueries:
    """控制台使用的统计、筛选与分页查询。"""

    def test_counts_group_by_persona_and_status(self, sql) -> None:
        sql.insert_raw(make_raw(text="鱼-待投递", persona_id="fish"))
        sql.insert_raw(
            make_raw(text="鱼-已完成", persona_id="fish", flushed=FLUSHED_DONE)
        )
        sql.insert_raw(make_raw(text="猫-待投递", persona_id="cat"))
        sql.insert_raw(
            make_raw(text="猫-已入队", persona_id="cat", flushed=FLUSHED_ENQUEUED)
        )

        grouped = {
            (persona_id, status): count
            for persona_id, status, count in sql.counts_by_persona_and_status()
        }

        assert grouped == {
            ("fish", FLUSHED_PENDING): 1,
            ("fish", FLUSHED_DONE): 1,
            ("cat", FLUSHED_PENDING): 1,
            ("cat", FLUSHED_ENQUEUED): 1,
        }

    def test_recent_messages_are_newest_first_and_filtered(self, sql) -> None:
        for index, persona_id in enumerate(("fish", "cat", "fish", "cat")):
            sql.insert_raw(
                make_raw(
                    text=f"记录-{index}",
                    persona_id=persona_id,
                    flushed=FLUSHED_DONE if index == 3 else FLUSHED_PENDING,
                )
            )

        newest = sql.list_recent_messages(limit=2, offset=0)
        only_cat = sql.list_recent_messages(persona_id="cat")
        only_done = sql.list_recent_messages(status=FLUSHED_DONE)
        empty_persona = sql.list_recent_messages(persona_id="")

        assert [row.raw_message for row in newest] == ["记录-3", "记录-2"]
        assert [row.raw_message for row in only_cat] == ["记录-3", "记录-1"]
        assert [row.raw_message for row in only_done] == ["记录-3"]
        assert empty_persona == []
        assert sql.count_messages(persona_id="fish") == 2
        assert sql.count_messages(persona_id="cat", status=FLUSHED_PENDING) == 1
        assert sql.count_messages() == 4

    def test_recent_messages_filter_by_bank(self, sql) -> None:
        sql.insert_raw(make_raw(text="旧库", bank_id="legacy-bank"))
        sql.insert_raw(make_raw(text="新库", bank_id="new-bank"))

        legacy = sql.list_recent_messages(bank_id="legacy-bank")

        assert [row.raw_message for row in legacy] == ["旧库"]
        assert sql.count_messages(bank_id="legacy-bank") == 1
        assert sql.count_messages(bank_id="new-bank") == 1

    def test_operation_counts_include_pending_and_failed(self, sql) -> None:
        first = sql.insert_raw(make_raw(text="一批"))
        second = sql.insert_raw(make_raw(text="两批"))
        sql.mark_enqueued([first.id], operation_id="op-pending")
        sql.mark_enqueued([second.id], operation_id="op-failed")
        sql.resolve_operation("op-failed", status="failed", error="boom")

        assert sql.count_operations_by_status() == {"pending": 1, "failed": 1}


class TestEnqueueAndResolve:
    """入队 → 对账 → 完成／失败／撤回 的完整链路。"""

    def test_mark_enqueued_writes_batch_record(self, sql) -> None:
        first = sql.insert_raw(make_raw(text="一"))
        second = sql.insert_raw(make_raw(text="二"))
        claimed = sql.mark_enqueued([first.id, second.id], operation_id="op-1")
        # 返回值是「认领到的主键」而不是行数：调用方要据此过滤原批次，
        # 只把真正属于这一次的行交给服务端。
        assert claimed == [first.id, second.id]
        # 记录变成「已入队」，不再出现在待投递里
        assert sql.list_unflushed() == []
        # 批次凭据被写了下来，巡检才知道该问哪个 operation
        pending = sql.pending_operations()
        assert len(pending) == 1
        assert pending[0].operation_id == "op-1"
        assert pending[0].first_row_id == first.id
        assert pending[0].last_row_id == second.id

    def test_mark_enqueued_empty_ids_is_noop(self, sql) -> None:
        assert sql.mark_enqueued([], operation_id="op-1") == []
        assert sql.pending_operations() == []

    def test_mark_enqueued_skips_rows_claimed_elsewhere(self, sql) -> None:
        """已被别的同步轮次取走的行不再认领，否则会被投第二次。"""
        first = sql.insert_raw(make_raw(text="一"))
        second = sql.insert_raw(make_raw(text="二"))
        # 模拟另一路已经把这批行标成「已入队」并提交
        assert sql.mark_enqueued([first.id], operation_id="op-other") == [first.id]

        # 后到的一路拿着同一批 id 来认领：第一行不该被它拿走
        claimed = sql.mark_enqueued([first.id, second.id], operation_id="op-late")
        assert claimed == [second.id]
        # 凭据表的行号区间也只覆盖真正认领到的那一段
        late = [op for op in sql.pending_operations() if op.operation_id == "op-late"]
        assert len(late) == 1
        assert late[0].first_row_id == second.id
        assert late[0].last_row_id == second.id

    def test_mark_enqueued_returns_empty_when_all_claimed(self, sql) -> None:
        """一条都没认领到时不写凭据——没提交就不该留痕。"""
        first = sql.insert_raw(make_raw(text="一"))
        sql.mark_enqueued([first.id], operation_id="op-other")

        assert sql.mark_enqueued([first.id], operation_id="op-late") == []
        # 仍然只有先到那一路的凭据
        assert [op.operation_id for op in sql.pending_operations()] == ["op-other"]

    def test_mark_enqueued_never_revives_done_rows(self, sql) -> None:
        """已完成的行不能被后到的认领改回「已入队」中间态。"""
        first = sql.insert_raw(make_raw(text="一"))
        sql.mark_enqueued([first.id], operation_id="op-1")
        sql.resolve_operation("op-1", status="completed")
        assert sql.count_by_flushed() == {FLUSHED_DONE: 1}

        assert sql.mark_enqueued([first.id], operation_id="op-2") == []
        assert sql.count_by_flushed() == {FLUSHED_DONE: 1}

    def test_resolve_completed_marks_rows_done(self, sql) -> None:
        first = sql.insert_raw(make_raw(text="一"))
        second = sql.insert_raw(make_raw(text="二"))
        sql.mark_enqueued([first.id, second.id], operation_id="op-1")
        assert sql.resolve_operation("op-1", status="completed") == 2
        # 批次记录已删除（对账完成就不必再查）
        assert sql.pending_operations() == []
        assert sql.count_by_flushed() == {FLUSHED_DONE: 2}

    def test_resolve_completed_leaves_pending_rows_alone(self, sql) -> None:
        """区间里后来补插的行仍停在 PENDING，不能被顺手标成完成。"""
        first = sql.insert_raw(make_raw(text="一"))
        last = sql.insert_raw(make_raw(text="二"))
        sql.mark_enqueued([first.id, last.id], operation_id="op-1")
        gap = sql.insert_raw(make_raw(text="夹在中间的新行"))
        sql.resolve_operation("op-1", status="completed")
        assert gap.id is not None
        pending = sql.list_unflushed()
        assert [row.raw_message for row in pending] == ["夹在中间的新行"]

    def test_resolve_completed_does_not_touch_other_ops_enqueued_rows(
        self, sql
    ) -> None:
        """认领带洞时，闭区间会盖住别的批次仍在途的行。

        这是「区间式回写」最致命的一种：op-y 的行被 op-z 的完成顺手标成
        DONE，服务端若最终判定 op-y 失败，那几条记忆就永久丢了——绕过了
        retry，也没人再会去重投。
        """
        # op-x 认领 [1,2,3] 后失败被退回，1,2,3 回到待投递
        rows = [sql.insert_raw(make_raw(text=f"第{i}句")) for i in range(3)]
        x_ids = [row.id for row in rows]
        assert sql.mark_enqueued(x_ids, operation_id="op-x") == x_ids
        sql.resolve_operation("op-x", status="failed", error="boom", attempts=3)
        assert sql.release_operation("op-x") == 3

        # op-y 认领 [4,5,6]，仍在服务端处理中
        y_rows = [sql.insert_raw(make_raw(text=f"y{i}句")) for i in range(3)]
        y_ids = [row.id for row in y_rows]
        assert sql.mark_enqueued(y_ids, operation_id="op-y") == y_ids

        # 新消息 7,8,9 到来，和重回待投递的 1,2,3 一起被 op-z 认领。
        # 它的 id 集合是 {1,2,3,7,8,9}，min/max 区间恰好是 [1,9]，把 op-y 的
        # 4,5,6 裹在中间。
        z_rows = [sql.insert_raw(make_raw(text=f"z{i}句")) for i in range(3)]
        z_ids = [row.id for row in z_rows]
        claimed = sql.mark_enqueued(x_ids + z_ids, operation_id="op-z")
        assert claimed == x_ids + z_ids
        z_op = [op for op in sql.pending_operations() if op.operation_id == "op-z"][0]
        assert z_op.first_row_id == x_ids[0]
        assert z_op.last_row_id == z_ids[-1]

        # op-z 完成：只能动它自己认领的 6 行
        assert sql.resolve_operation("op-z", status="completed") == 6

        # op-y 的三行必须仍是「已入队」，它的凭据也还在，等着下一轮对账
        with Session(sql._engine) as session:
            for row_id in y_ids:
                row = session.get(RawMessage, row_id)
                assert row is not None
                assert row.flushed == FLUSHED_ENQUEUED, f"{row_id} 被别的批次改写了"
                assert row.operation_id == "op-y", f"{row_id} 的归属被改写"
        assert [op.operation_id for op in sql.pending_operations()] == ["op-y"]

    def test_release_does_not_touch_other_ops_enqueued_rows(self, sql) -> None:
        """撤回的对称面：区间同样会盖住别人的行，退回待投递就是重复投递。"""
        rows = [sql.insert_raw(make_raw(text=f"第{i}句")) for i in range(3)]
        x_ids = [row.id for row in rows]
        sql.mark_enqueued(x_ids, operation_id="op-x")
        sql.resolve_operation("op-x", status="failed", error="boom", attempts=3)
        sql.release_operation("op-x")

        y_rows = [sql.insert_raw(make_raw(text=f"y{i}句")) for i in range(3)]
        y_ids = [row.id for row in y_rows]
        sql.mark_enqueued(y_ids, operation_id="op-y")

        z_rows = [sql.insert_raw(make_raw(text=f"z{i}句")) for i in range(3)]
        z_ids = [row.id for row in z_rows]
        sql.mark_enqueued(x_ids + z_ids, operation_id="op-z")

        # 撤回 op-z：只能退回它自己的 6 行，op-y 的 3 行必须原样留在「已入队」
        assert sql.release_operation("op-z") == 6
        with Session(sql._engine) as session:
            for row_id in y_ids:
                row = session.get(RawMessage, row_id)
                assert row is not None
                assert row.flushed == FLUSHED_ENQUEUED, f"{row_id} 被误退回待投递"
                assert row.operation_id == "op-y"
        assert sql.count_by_flushed() == {FLUSHED_PENDING: 6, FLUSHED_ENQUEUED: 3}

    def test_resolve_failed_keeps_rows_enqueued(self, sql) -> None:
        row = sql.insert_raw(make_raw(text="一"))
        sql.mark_enqueued([row.id], operation_id="op-1")
        assert (
            sql.resolve_operation("op-1", status="failed", error="boom", attempts=1)
            == 1
        )
        pending = sql.pending_operations()
        assert len(pending) == 1
        assert pending[0].status == "failed"
        assert pending[0].error == "boom"
        assert pending[0].attempts == 1
        # 记录仍停在「已入队」，等 retry 或最终撤回
        assert sql.count_by_flushed() == {FLUSHED_ENQUEUED: 1}

    def test_resolve_unknown_operation_returns_zero(self, sql) -> None:
        assert sql.resolve_operation("nope", status="completed") == 0

    def test_release_operation_returns_rows_to_pending(self, sql) -> None:
        first = sql.insert_raw(make_raw(text="一"))
        second = sql.insert_raw(make_raw(text="二"))
        sql.mark_enqueued([first.id, second.id], operation_id="op-1")
        sql.resolve_operation("op-1", status="failed", attempts=3)
        assert sql.release_operation("op-1") == 2
        # 批次凭据已删除，记录退回待投递
        assert sql.pending_operations() == []
        assert len(sql.list_unflushed()) == 2

    def test_release_unknown_operation_returns_zero(self, sql) -> None:
        assert sql.release_operation("nope") == 0

    def test_pending_operations_ordered_by_id(self, sql) -> None:
        for text in ("一", "二", "三"):
            row = sql.insert_raw(make_raw(text=text))
            sql.mark_enqueued([row.id], operation_id=f"op-{text}")
        assert [op.operation_id for op in sql.pending_operations()] == [
            "op-一",
            "op-二",
            "op-三",
        ]

    def test_pending_operations_pagination(self, sql) -> None:
        for i in range(105):
            row = sql.insert_raw(make_raw(text=f"消息{i}"))
            sql.mark_enqueued([row.id], operation_id=f"op-{i}")

        first = sql.pending_operations(limit=100)
        assert len(first) == 100

        rest = sql.pending_operations(limit=100, after_id=first[-1].id)
        assert [op.operation_id for op in rest] == [f"op-{i}" for i in range(100, 105)]


class TestInsertMany:
    """批量写入：一次事务写多行，并把判重结果如实报出来。"""

    def test_writes_all_rows(self, sql) -> None:
        rows = [make_raw(text="一"), make_raw(text="二"), make_raw(text="三")]

        inserted = sql.insert_many(rows)

        assert [row.raw_message for row in inserted] == ["一", "二", "三"]
        assert all(row.id is not None for row in inserted)
        assert len(sql.list_unflushed()) == 3

    def test_empty_input_writes_nothing(self, sql) -> None:
        assert sql.insert_many([]) == []
        assert sql.list_unflushed() == []

    def test_duplicate_in_database_is_filtered_out(self, sql) -> None:
        # 库里已有的内容不该再写一遍，也不该算成失败。
        sql.insert_raw(make_raw(text="已经记过"))

        inserted = sql.insert_many([make_raw(text="已经记过"), make_raw(text="新的")])

        assert [row.raw_message for row in inserted] == ["新的"]
        with Session(sql._engine) as session:
            assert len(session.exec(select(RawMessage)).all()) == 2

    def test_duplicate_inside_the_batch_is_filtered_out(self, sql) -> None:
        # 同一批里重复的内容也只能进一行：走的是同一条唯一索引。
        inserted = sql.insert_many([make_raw(text="同一句"), make_raw(text="同一句")])

        assert [row.raw_message for row in inserted] == ["同一句"]

    def test_all_duplicates_returns_empty_list(self, sql) -> None:
        sql.insert_raw(make_raw(text="旧的"))

        inserted = sql.insert_many([make_raw(text="旧的"), make_raw(text="旧的")])

        assert inserted == []

    def test_committed_rows_keep_their_attributes(self, sql) -> None:
        # expire_on_commit=False 的理由：commit 后对象还要被调用方拿去投递，
        # 过期了就得为每个字段重新查库（而且是隐式 IO）。
        inserted = sql.insert_many([make_raw(text="别过期")])

        row = inserted[0]
        assert row.raw_message == "别过期"
        assert row.sender_id == "10001"
        assert row.content_hash == "hash-别过期"

    def test_integrity_error_falls_back_to_single_inserts(
        self, sql, monkeypatch
    ) -> None:
        # 竞态：筛选之后、commit 之前，别人抢先插入了同样的内容。
        # 这里把「查重」屏蔽掉来复现那个窗口，再让真实唯一索引把 commit 打回来。
        sql.insert_raw(make_raw(text="抢先一步"))
        monkeypatch.setattr(sql, "_existing_hashes", lambda hashes: set())

        inserted = sql.insert_many([make_raw(text="抢先一步"), make_raw(text="新的")])

        # 整批没有丢：撞上的当作重复丢弃，其余照常写入。
        assert [row.raw_message for row in inserted] == ["新的"]
        with Session(sql._engine) as session:
            assert len(session.exec(select(RawMessage)).all()) == 2


class TestRoundTripWithSync:
    """插入 → 取未提交 → 标记，走完一整圈。"""

    def test_pipeline(self, sql) -> None:
        for text in ("一", "二"):
            sql.insert_raw(make_raw(text=text))
        pending = sql.list_unflushed()
        assert len(pending) == 2
        sql.mark_flushed([row.id for row in pending])
        assert sql.list_unflushed() == []


class TestCrashRecovery:
    """崩在「凭据已落库、请求没到」的那个窗口里，下一轮能自愈。"""

    async def test_lost_submission_is_released_then_retried(self, sql, log) -> None:
        from astrbot_plugin_hindsight_memory.db.models.models import SyncOperation
        from astrbot_plugin_hindsight_memory.hindsight.client import (
            HindsightConnectionError,
            HindsightOperationNotFoundError,
        )
        from astrbot_plugin_hindsight_memory.hindsight.sync import HindsightSync
        from sqlmodel import Session, select

        class FlakyClient:
            """第一次提交「丢包」，之后恢复正常。"""

            def __init__(self) -> None:
                self.operation_ids: list[str] = []
                self.submitted: set[str] = set()

            async def retain(
                self, bank_id, items, *, is_async=True, operation_id=None, **_
            ):
                self.operation_ids.append(operation_id)
                if len(self.operation_ids) == 1:
                    # 请求发出后进程就没了：服务端从没收到过这个 id
                    raise HindsightConnectionError("进程被卸载")
                self.submitted.add(operation_id)
                return RetainResult(
                    success=True,
                    bank_id=bank_id,
                    items_count=len(items),
                    is_async=is_async,
                    usage={},
                    operation_id=operation_id,
                )

            async def get_operation(self, bank_id, operation_id, *, timeout=None):
                if operation_id in self.submitted:
                    return {"status": "completed"}
                raise HindsightOperationNotFoundError("查无此操作")

            async def retry_operation(self, bank_id, operation_id, *, timeout=None):
                raise AssertionError("操作不存在，retry 无从谈起")

        sql.insert_raw(make_raw(text="崩前的记录"))
        client = FlakyClient()
        sync = HindsightSync(sql, client, bank_id="dev", max_chars=10_000, log=log)

        first = await sync.run()
        assert first.ok is False
        assert first.flushed == 0
        # 凭据已落库、记录停在「已入队」——这正是需要自愈的状态
        assert sql.count_by_flushed() == {FLUSHED_ENQUEUED: 1}
        lost_id = client.operation_ids[0]

        # 下一轮：对账查无此 id → 退回待投递 → 用新 id 重投成功
        second = await sync.run()
        assert second.released == 1
        assert sql.count_by_flushed() == {FLUSHED_ENQUEUED: 1}
        # 重投用的是新 id，旧 id 不会被复用
        assert client.operation_ids[1] != lost_id
        assert len(client.operation_ids) == 2
        # 旧凭据记录已被清掉，只剩新的一条
        with Session(sql._engine) as session:
            records = session.exec(select(SyncOperation)).all()
        assert [r.operation_id for r in records] == [client.operation_ids[1]]

"""跨记忆库同步的失败隔离与错误聚合测试。"""

from types import SimpleNamespace

from astrbot_plugin_hindsight_memory.hindsight.multi_sync import MultiBankSync
from astrbot_plugin_hindsight_memory.hindsight.sync import SyncOutcome


class FakeBankStore:
    def __init__(self, banks):
        self.banks = banks

    def list_sync_bank_ids(self):
        return list(self.banks)


class FakeBankSync:
    def __init__(self, outcome):
        self.outcome = outcome
        self.run_calls = 0
        self.submit_calls = 0
        self.records = []

    async def run(self, *, limit=1000):
        self.run_calls += 1
        return self.outcome

    async def submit_records(self, records):
        self.submit_calls += 1
        self.records = list(records)
        return self.outcome


def make_multi_sync(log, outcomes):
    per_bank = {bank_id: FakeBankSync(outcome) for bank_id, outcome in outcomes.items()}
    sync = MultiBankSync(
        FakeBankStore(list(per_bank)),
        object(),
        primary_bank_id="bank-a",
        max_chars=100,
        log=log,
    )
    sync._sync_for_bank = lambda bank_id: per_bank[bank_id]
    return sync, per_bank


async def test_run_attempts_every_bank_and_aggregates_errors(log) -> None:
    """一个库失败不能让后面的库跳过，所有错误都要带回来。"""
    outcomes = {
        "bank-a": SyncOutcome(messages=1, batches=1, error="bank-a 失败"),
        "bank-b": SyncOutcome(messages=2, batches=1, error="bank-b 鉴权失败"),
        "bank-c": SyncOutcome(messages=3, batches=1, documents=3, flushed=3),
    }
    sync, per_bank = make_multi_sync(log, outcomes)

    result = await sync.run(limit=10)

    assert [per_bank[bank].run_calls for bank in ("bank-a", "bank-b", "bank-c")] == [
        1,
        1,
        1,
    ]
    assert result.messages == 6
    assert result.flushed == 3
    assert result.documents == 3
    assert result.error == "bank-a 失败; bank-b 鉴权失败"


async def test_submit_records_attempts_every_bank_and_aggregates_errors(log) -> None:
    """显式投递同样按库继续执行，并汇总每个库的错误。"""
    outcomes = {
        "bank-a": SyncOutcome(messages=1, batches=1, error="bank-a 失败"),
        "bank-b": SyncOutcome(messages=1, batches=1, error="bank-b 鉴权失败"),
        "bank-c": SyncOutcome(messages=1, batches=1, documents=1, flushed=1),
    }
    sync, per_bank = make_multi_sync(log, outcomes)
    records = [
        SimpleNamespace(bank_id=bank_id, ai_id="")
        for bank_id in ("bank-a", "bank-b", "bank-c")
    ]

    result = await sync.submit_records(records)

    assert [per_bank[bank].submit_calls for bank in ("bank-a", "bank-b", "bank-c")] == [
        1,
        1,
        1,
    ]
    assert [len(per_bank[bank].records) for bank in ("bank-a", "bank-b", "bank-c")] == [
        1,
        1,
        1,
    ]
    assert result.flushed == 1
    assert result.error == "bank-a 失败; bank-b 鉴权失败"

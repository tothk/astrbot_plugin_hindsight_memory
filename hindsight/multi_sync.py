"""Route local records to the separate Hindsight bank of each AI."""

from __future__ import annotations

import asyncio

from .sync import HindsightSync, SyncOutcome


class BankScopedStore:
    """Expose the regular sync store API restricted to one bank."""

    def __init__(self, store, bank_id: str) -> None:
        self._store = store
        self._bank_id = bank_id

    def list_unflushed(self, limit: int):
        return self._store.list_unflushed(limit, bank_id=self._bank_id)

    def mark_flushed(self, ids, value: int = 2) -> int:
        return self._store.mark_flushed(ids, value)

    def mark_enqueued(
        self,
        ids,
        *,
        operation_id: str,
        batch_key: str = "",
        error: str = "",
    ):
        return self._store.mark_enqueued(
            ids,
            operation_id=operation_id,
            bank_id=self._bank_id,
            batch_key=batch_key,
            error=error,
        )

    def pending_operations(self, limit: int = 100, *, after_id: int = 0):
        return self._store.pending_operations(
            limit, after_id=after_id, bank_id=self._bank_id
        )

    def resolve_operation(self, operation_id: str, **kwargs) -> int:
        return self._store.resolve_operation(operation_id, **kwargs)

    def release_operation(self, operation_id: str) -> int:
        return self._store.release_operation(operation_id)


def _aggregate(total: SyncOutcome, part: SyncOutcome) -> SyncOutcome:
    """Combine two sync outcomes into one summary."""
    return SyncOutcome(
        messages=total.messages + part.messages,
        batches=total.batches + part.batches,
        documents=total.documents + part.documents,
        flushed=total.flushed + part.flushed,
        completed=total.completed + part.completed,
        retried=total.retried + part.retried,
        released=total.released + part.released,
        error=total.error or part.error,
    )


class MultiBankSync:
    """Coordinate one ``HindsightSync`` per known memory bank."""

    def __init__(
        self,
        store,
        client,
        *,
        primary_bank_id: str,
        max_chars: int,
        log,
        user_name: str = "",
        primary_bot_name: str = "",
    ) -> None:
        self._store = store
        self._client = client
        self._primary_bank_id = primary_bank_id
        self._max_chars = max_chars
        self._log = log
        self._user_name = user_name
        self._primary_bot_name = primary_bot_name

    async def _bank_ids(self) -> list[str]:
        banks = {self._primary_bank_id}
        list_banks = getattr(self._store, "list_sync_bank_ids", None)
        if not callable(list_banks):
            list_banks = getattr(self._store, "list_bank_ids", None)
        if callable(list_banks):
            try:
                values = await asyncio.to_thread(list_banks)
                banks.update(str(value) for value in values if value)
            except Exception as exc:
                self._log.warning(f"读取可同步 AI 记忆库列表失败，仅同步主库: {exc}")
        return sorted(banks)

    async def _confirmed_ai_ids(self) -> set[str] | None:
        """Return explicitly configured AI IDs, or None if unavailable."""
        lister = getattr(self._store, "list_ai_profiles", None)
        if not callable(lister):
            return None
        try:
            profiles = await asyncio.to_thread(lister)
        except Exception as exc:
            self._log.warning(f"读取 AI 配置状态失败，跳过显式投递检查: {exc}")
            return None
        return {
            profile.ai_id
            for profile in profiles
            if getattr(profile, "bank_confirmed", False)
        }

    def _sync_for_bank(self, bank_id: str) -> HindsightSync:
        return HindsightSync(
            BankScopedStore(self._store, bank_id),
            self._client,
            bank_id=bank_id,
            max_chars=self._max_chars,
            log=self._log,
            user_name=self._user_name,
            # llm_nickname 是升级前单 AI 的兜底称呼；新 AI 用各自的人格名。
            bot_name=self._primary_bot_name if bank_id == self._primary_bank_id else "",
        )

    async def run(self, *, limit: int = 1000) -> SyncOutcome:
        """Reconcile and submit every bank; stop after the first failure."""
        total = SyncOutcome()
        for bank_id in await self._bank_ids():
            outcome = await self._sync_for_bank(bank_id).run(limit=limit)
            total = _aggregate(total, outcome)
            if not outcome.ok:
                break
        return total

    async def reconcile(self) -> SyncOutcome:
        """Reconcile pending operations in every bank."""
        total = SyncOutcome()
        for bank_id in await self._bank_ids():
            outcome = await self._sync_for_bank(bank_id).reconcile()
            total = _aggregate(total, outcome)
        return total

    async def submit_records(self, records) -> SyncOutcome:
        """Submit explicitly supplied records, grouped by their bank."""
        records = list(records)
        confirmed_ai_ids = await self._confirmed_ai_ids()
        if confirmed_ai_ids is not None:
            records = [
                record
                for record in records
                if not getattr(record, "ai_id", "") or record.ai_id in confirmed_ai_ids
            ]
        if not records:
            return SyncOutcome()

        groups: dict[str, list] = {}
        for record in records:
            bank_id = getattr(record, "bank_id", "") or self._primary_bank_id
            groups.setdefault(bank_id, []).append(record)

        total = SyncOutcome()
        for bank_id in sorted(groups):
            outcome = await self._sync_for_bank(bank_id).submit_records(groups[bank_id])
            total = _aggregate(total, outcome)
            if not outcome.ok:
                break
        return total

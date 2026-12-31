"""v4 → v5：合并同一 QQ 官方机器人的重复档案。"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime

from sqlalchemy.engine import Connection

from ...hindsight.ids import content_hash, robot_ai_id
from .sql_utils import columns_of, table_exists

_QQ_OFFICIAL_PLATFORMS = {"qq_official", "qq_official_webhook"}


def _ownership_filter(ai_id: str, bank_id: str) -> tuple[str, tuple[str, ...]] | None:
    """Build the predicate matching rows owned by one profile."""
    clauses: list[str] = []
    params: list[str] = []
    if ai_id:
        clauses.append("ai_id = ?")
        params.append(ai_id)
    if bank_id:
        # Legacy rows have no ai_id and belong to whichever profile owns the
        # bank they were written to.
        clauses.append("(ai_id = '' AND bank_id = ?)")
        params.append(bank_id)
    if not clauses:
        return None
    return " OR ".join(clauses), tuple(params)


def _owned_rows(conn: Connection, ai_id: str, bank_id: str) -> list[dict]:
    ownership = _ownership_filter(ai_id, bank_id)
    if ownership is None:
        return []
    where, params = ownership
    statement = (
        f"SELECT id, document_id, role, raw_message FROM rawmessage WHERE {where}"
    )
    return [dict(row) for row in conn.exec_driver_sql(statement, params).mappings()]


def _owned_count(conn: Connection, ai_id: str, bank_id: str) -> int:
    ownership = _ownership_filter(ai_id, bank_id)
    if ownership is None:
        return 0
    where, params = ownership
    row = conn.exec_driver_sql(
        f"SELECT COUNT(*) FROM rawmessage WHERE {where}",
        params,
    ).first()
    return int(row[0] or 0) if row else 0


def sql_v4_to_v5(conn: Connection) -> None:
    """Merge duplicate QQ official profiles after canonicalising identity.

    QQ official messages carry several different ``self_id`` values depending
    on message type, which used to create several profiles and memory banks
    for one adapter instance. Keep the most useful profile (confirmed first,
    then the one owning more rows), give it the canonical instance identity,
    and move every other profile's rows into its bank.

    Rows from merged-away banks are set back to pending so the keeper bank
    receives their content; rows already present in the keeper bank by
    content hash are dropped as duplicates. Old ``SyncOperation`` records are
    left in place for normal reconciliation to finish.

    Args:
        conn: Open connection; the caller owns the transaction.
    """
    if not table_exists(conn, "aiprofile") or not table_exists(conn, "rawmessage"):
        return

    profile_columns = columns_of(conn, "aiprofile")
    has_nicknames = {"user_nickname", "llm_nickname"} <= profile_columns
    columns = [
        "id",
        "ai_id",
        "platform_id",
        "platform_name",
        "bot_id",
        "bank_id",
        "bank_confirmed",
        "created_at",
        "updated_at",
    ]
    if has_nicknames:
        columns.extend(["user_nickname", "llm_nickname"])

    rows = (
        conn.exec_driver_sql(
            f"SELECT {', '.join(columns)} FROM aiprofile WHERE platform_id != ''"
        )
        .mappings()
        .all()
    )
    groups: dict[str, list[dict]] = defaultdict(list)
    for row in rows:
        item = dict(row)
        if not has_nicknames:
            item["user_nickname"] = ""
            item["llm_nickname"] = ""
        if str(item.get("platform_name") or "") not in _QQ_OFFICIAL_PLATFORMS:
            continue
        groups[str(item["platform_id"])].append(item)

    for platform_id, group in groups.items():
        canonical_ai_id = robot_ai_id(platform_id, platform_id)
        keeper = max(
            group,
            key=lambda item: (
                1 if item.get("bank_confirmed") else 0,
                _owned_count(
                    conn,
                    str(item.get("ai_id") or ""),
                    str(item.get("bank_id") or ""),
                ),
                1 if item.get("ai_id") == canonical_ai_id else 0,
                -int(item["id"]),
            ),
        )
        keeper_bank = str(keeper.get("bank_id") or "")
        if not keeper_bank:
            continue
        if (
            len(group) == 1
            and keeper.get("ai_id") == canonical_ai_id
            and keeper.get("bot_id") == platform_id
        ):
            continue

        losers = [item for item in group if item["id"] != keeper["id"]]
        # Snapshot the rows before any update. Moving rows writes the
        # canonical ai_id, so querying a later loser (for example the old
        # canonical profile) by ai_id could otherwise pick up those rows.
        loser_rows = [
            (
                loser,
                _owned_rows(
                    conn,
                    str(loser.get("ai_id") or ""),
                    str(loser.get("bank_id") or ""),
                ),
            )
            for loser in losers
        ]

        keeper_confirmed = bool(keeper.get("bank_confirmed"))
        keeper_user = str(keeper.get("user_nickname") or "")
        keeper_llm = str(keeper.get("llm_nickname") or "")
        target_hashes = {
            content_hash(
                row["document_id"],
                row["role"],
                row["raw_message"],
                keeper_bank,
            )
            for row in conn.exec_driver_sql(
                "SELECT document_id, role, raw_message FROM rawmessage "
                "WHERE bank_id = ?",
                (keeper_bank,),
            ).mappings()
        }

        for loser, owned in loser_rows:
            if loser.get("bank_confirmed"):
                keeper_confirmed = True
            if not keeper_user:
                keeper_user = str(loser.get("user_nickname") or "")
            if not keeper_llm:
                keeper_llm = str(loser.get("llm_nickname") or "")

            for row in owned:
                new_hash = content_hash(
                    row["document_id"],
                    row["role"],
                    row["raw_message"],
                    keeper_bank,
                )
                if new_hash in target_hashes:
                    conn.exec_driver_sql(
                        "DELETE FROM rawmessage WHERE id = ?",
                        (row["id"],),
                    )
                    continue
                conn.exec_driver_sql(
                    "UPDATE rawmessage SET ai_id = ?, platform_id = ?, bot_id = ?, "
                    "bank_id = ?, flushed = 0, operation_id = '', content_hash = ? "
                    "WHERE id = ?",
                    (
                        canonical_ai_id,
                        platform_id,
                        platform_id,
                        keeper_bank,
                        new_hash,
                        row["id"],
                    ),
                )
                target_hashes.add(new_hash)
            conn.exec_driver_sql(
                "DELETE FROM aiprofile WHERE id = ?",
                (loser["id"],),
            )

        keeper_ai_id = str(keeper.get("ai_id") or "")
        if keeper_ai_id and keeper_ai_id != canonical_ai_id:
            conn.exec_driver_sql(
                "UPDATE rawmessage SET ai_id = ?, platform_id = ?, bot_id = ? "
                "WHERE ai_id = ?",
                (canonical_ai_id, platform_id, platform_id, keeper_ai_id),
            )
        elif keeper_ai_id:
            conn.exec_driver_sql(
                "UPDATE rawmessage SET platform_id = ?, bot_id = ? WHERE ai_id = ?",
                (platform_id, platform_id, canonical_ai_id),
            )

        now = datetime.now().astimezone().isoformat(timespec="seconds")
        if has_nicknames:
            conn.exec_driver_sql(
                "UPDATE aiprofile SET ai_id = ?, platform_id = ?, bot_id = ?, "
                "bank_confirmed = ?, user_nickname = ?, llm_nickname = ?, "
                "updated_at = ? WHERE id = ?",
                (
                    canonical_ai_id,
                    platform_id,
                    platform_id,
                    int(keeper_confirmed),
                    keeper_user,
                    keeper_llm,
                    now,
                    keeper["id"],
                ),
            )
        else:
            conn.exec_driver_sql(
                "UPDATE aiprofile SET ai_id = ?, platform_id = ?, bot_id = ?, "
                "bank_confirmed = ?, updated_at = ? WHERE id = ?",
                (
                    canonical_ai_id,
                    platform_id,
                    platform_id,
                    int(keeper_confirmed),
                    now,
                    keeper["id"],
                ),
            )

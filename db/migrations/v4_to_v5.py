"""v4 → v5：记忆归属从「机器人 + 人格」收敛为「机器人账号」。"""

from __future__ import annotations

from collections import defaultdict

from sqlalchemy.engine import Connection

from ...hindsight.ids import content_hash, robot_ai_id
from .sql_utils import columns_of, export_rows, table_exists


def _selected_profiles(
    profiles: list[dict],
) -> tuple[dict[str, list[dict]], list[dict]]:
    """Group profiles by robot account and choose one canonical bank per robot."""
    groups: dict[str, list[dict]] = defaultdict(list)
    for profile in profiles:
        groups[robot_ai_id(profile.get("platform_id"), profile.get("bot_id"))].append(
            profile
        )

    selected: list[dict] = []
    for ai_id, group in groups.items():
        group.sort(
            key=lambda profile: (
                0 if int(profile.get("bank_confirmed") or 0) else 1,
                int(profile.get("id") or 0),
            )
        )
        chosen = group[0]
        platform_id = str(chosen.get("platform_id") or "")
        selected.append(
            {
                "id": int(chosen["id"]),
                "ai_id": ai_id,
                "platform_id": platform_id,
                "platform_name": str(chosen.get("platform_name") or platform_id),
                "bot_id": str(chosen.get("bot_id") or ""),
                "bank_id": str(chosen.get("bank_id") or ""),
                "bank_confirmed": 1 if int(chosen.get("bank_confirmed") or 0) else 0,
                "created_at": str(chosen.get("created_at") or ""),
                "updated_at": str(chosen.get("updated_at") or ""),
            }
        )
    selected.sort(key=lambda profile: profile["id"])
    return dict(groups), selected


def _move_pending_records(conn: Connection, groups: dict[str, list[dict]]) -> None:
    """Move pending rows of every merged profile to the canonical bank."""
    if not table_exists(conn, "rawmessage"):
        return
    rows = list(
        conn.exec_driver_sql(
            "SELECT id, ai_id, document_id, role, raw_message, flushed, bank_id "
            "FROM rawmessage"
        ).mappings()
    )
    for new_ai_id, group in groups.items():
        old_ids = {str(profile.get("ai_id") or "") for profile in group}
        old_ids.discard("")
        canonical_bank = str(group[0].get("bank_id") or "")
        for row in rows:
            if row["ai_id"] in old_ids and int(row["flushed"] or 0) == 0:
                conn.exec_driver_sql(
                    "UPDATE rawmessage SET ai_id = ?, bank_id = ?, "
                    "content_hash = ? WHERE id = ?",
                    (
                        new_ai_id,
                        canonical_bank,
                        content_hash(
                            row["document_id"],
                            row["role"],
                            row["raw_message"],
                            canonical_bank,
                        ),
                        row["id"],
                    ),
                )
        for old_id in old_ids:
            conn.exec_driver_sql(
                "UPDATE rawmessage SET ai_id = ? WHERE ai_id = ?",
                (new_ai_id, old_id),
            )


def _drop_duplicate_hashes(conn: Connection) -> None:
    """Keep one row per content hash, preferring the most delivered copy."""
    duplicates = [
        row[0]
        for row in conn.exec_driver_sql(
            "SELECT content_hash FROM rawmessage "
            "GROUP BY content_hash HAVING COUNT(*) > 1"
        )
    ]
    for digest in duplicates:
        row_ids = [
            row[0]
            for row in conn.exec_driver_sql(
                "SELECT id FROM rawmessage WHERE content_hash = ? "
                "ORDER BY flushed DESC, id ASC",
                (digest,),
            )
        ]
        for row_id in row_ids[1:]:
            conn.exec_driver_sql("DELETE FROM rawmessage WHERE id = ?", (row_id,))


def _rewrite_profiles(conn: Connection, selected: list[dict]) -> None:
    """Replace the per-persona profile table with one row per robot account."""
    backup = "aiprofile_v4_backup"
    conn.exec_driver_sql(f"ALTER TABLE aiprofile RENAME TO {backup}")
    conn.exec_driver_sql(
        "CREATE TABLE aiprofile ("
        "id INTEGER NOT NULL PRIMARY KEY, "
        "ai_id TEXT NOT NULL DEFAULT '', "
        "platform_id TEXT NOT NULL DEFAULT '', "
        "platform_name TEXT NOT NULL DEFAULT '', "
        "bot_id TEXT NOT NULL DEFAULT '', "
        "bank_id TEXT NOT NULL DEFAULT '', "
        "bank_confirmed BOOLEAN NOT NULL DEFAULT 0, "
        "created_at TEXT NOT NULL DEFAULT '', "
        "updated_at TEXT NOT NULL DEFAULT ''"
        ")"
    )
    for profile in selected:
        conn.exec_driver_sql(
            "INSERT INTO aiprofile "
            "(id, ai_id, platform_id, platform_name, bot_id, bank_id, "
            "bank_confirmed, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                profile["id"],
                profile["ai_id"],
                profile["platform_id"],
                profile["platform_name"],
                profile["bot_id"],
                profile["bank_id"],
                profile["bank_confirmed"],
                profile["created_at"],
                profile["updated_at"],
            ),
        )
    conn.exec_driver_sql(f"DROP TABLE {backup}")
    conn.exec_driver_sql("CREATE UNIQUE INDEX ix_aiprofile_ai_id ON aiprofile (ai_id)")
    conn.exec_driver_sql(
        "CREATE UNIQUE INDEX ix_aiprofile_bank_id ON aiprofile (bank_id)"
    )


def sql_v4_to_v5(conn: Connection) -> None:
    """Merge persona-scoped profiles into one robot-scoped profile per account.

    Pending rows of merged profiles move to the canonical bank. Enqueued and
    completed rows stay in their original banks so their delivery state is not
    rewritten; only their ``ai_id`` changes to the robot-scoped identity.
    """
    if not table_exists(conn, "aiprofile"):
        return
    if "persona_id" not in columns_of(conn, "aiprofile"):
        # Already migrated; rerunning an older step registry must not fail.
        return

    profiles = export_rows(conn, "aiprofile")
    groups, selected = _selected_profiles(profiles)

    if table_exists(conn, "rawmessage"):
        # The unique content index includes the bank ID. Dropping it temporarily
        # lets moved rows be rewritten and deduplicated before it is recreated.
        conn.exec_driver_sql("DROP INDEX IF EXISTS ix_rawmessage_content_hash")
        _move_pending_records(conn, groups)
        _drop_duplicate_hashes(conn)
        conn.exec_driver_sql(
            "CREATE UNIQUE INDEX ix_rawmessage_content_hash "
            "ON rawmessage (content_hash)"
        )

    _rewrite_profiles(conn, selected)

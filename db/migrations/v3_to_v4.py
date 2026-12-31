"""v3 → v4：把用户与 AI 称呼改为按机器人记忆库保存。"""

from sqlalchemy.engine import Connection

from .sql_utils import columns_of, table_exists


def sql_v3_to_v4(conn: Connection) -> None:
    """Add per-robot nickname columns to ``aiprofile``.

    Args:
        conn: Open connection; the caller owns the transaction.

    Note:
        The columns start empty. ``SqlModelManager`` seeds existing profiles
        from the legacy global configuration once, when it detects that these
        columns were just added.
    """
    if not table_exists(conn, "aiprofile"):
        return

    existing = columns_of(conn, "aiprofile")
    for column in ("user_nickname", "llm_nickname"):
        if column not in existing:
            conn.exec_driver_sql(
                f"ALTER TABLE aiprofile ADD COLUMN {column} TEXT NOT NULL DEFAULT ''"
            )

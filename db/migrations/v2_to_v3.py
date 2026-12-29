"""v2 → v3：记录 AI 身份与记忆库，并为每个机器人+人格建立独立记忆库。"""

from sqlalchemy.engine import Connection

from .sql_utils import columns_of, table_exists


def _add_column(conn: Connection, table: str, column: str) -> None:
    if table_exists(conn, table) and column not in columns_of(conn, table):
        conn.exec_driver_sql(
            f"ALTER TABLE {table} ADD COLUMN {column} TEXT NOT NULL DEFAULT ''"
        )


def sql_v2_to_v3(conn: Connection) -> None:
    """Add AI/bank ownership columns and the AI profile table.

    Args:
        conn: Open connection; the caller owns the transaction.

    Note:
        Existing rows keep empty AI fields. ``SqlModelManager`` backfills their
        ``bank_id`` from the configured legacy bank once the config is known.
        This migration never guesses which new AI owns legacy memories.
    """
    if table_exists(conn, "rawmessage"):
        for column in ("ai_id", "platform_id", "bot_id", "bank_id"):
            _add_column(conn, "rawmessage", column)
        conn.exec_driver_sql(
            "CREATE INDEX IF NOT EXISTS ix_rawmessage_ai_id ON rawmessage (ai_id)"
        )
        conn.exec_driver_sql(
            "CREATE INDEX IF NOT EXISTS ix_rawmessage_bank_id ON rawmessage (bank_id)"
        )

    if table_exists(conn, "syncoperation"):
        _add_column(conn, "syncoperation", "bank_id")
        conn.exec_driver_sql(
            "CREATE INDEX IF NOT EXISTS ix_syncoperation_bank_id "
            "ON syncoperation (bank_id)"
        )

    conn.exec_driver_sql(
        "CREATE TABLE IF NOT EXISTS aiprofile ("
        "id INTEGER NOT NULL PRIMARY KEY, "
        "ai_id TEXT NOT NULL DEFAULT '', "
        "platform_id TEXT NOT NULL DEFAULT '', "
        "platform_name TEXT NOT NULL DEFAULT '', "
        "bot_id TEXT NOT NULL DEFAULT '', "
        "persona_id TEXT NOT NULL DEFAULT 'default', "
        "bank_id TEXT NOT NULL DEFAULT '', "
        "created_at TEXT NOT NULL DEFAULT '', "
        "updated_at TEXT NOT NULL DEFAULT ''"
        ")"
    )
    conn.exec_driver_sql(
        "CREATE UNIQUE INDEX IF NOT EXISTS ix_aiprofile_ai_id ON aiprofile (ai_id)"
    )
    conn.exec_driver_sql(
        "CREATE UNIQUE INDEX IF NOT EXISTS ix_aiprofile_bank_id ON aiprofile (bank_id)"
    )

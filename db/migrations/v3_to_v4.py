"""v3 → v4：增加 AI 记忆库是否已配置的状态。"""

from sqlalchemy.engine import Connection

from .sql_utils import columns_of, table_exists


def sql_v3_to_v4(conn: Connection) -> None:
    """Mark existing AI profiles as unconfirmed until the user saves a bank.

    Args:
        conn: Open connection; the caller owns the transaction.

    Note:
        v3 had no explicit confirmation state, so no existing profile can be
        assumed to have been configured by the user. New profiles created by
        automatic discovery share the same default and wait for confirmation.
    """
    if not table_exists(conn, "aiprofile"):
        return
    if "bank_confirmed" in columns_of(conn, "aiprofile"):
        return
    conn.exec_driver_sql(
        "ALTER TABLE aiprofile ADD COLUMN bank_confirmed BOOLEAN NOT NULL DEFAULT 0"
    )

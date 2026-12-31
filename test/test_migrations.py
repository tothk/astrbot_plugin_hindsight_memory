"""数据库版本迁移的测试。

这里的「老库」都用裸 SQL 现场造：迁移要处理的是历史结构，用当前模型建库只会
造出最新版、测不到任何东西。

守的边界：全新库怎么标版本、v1/v2 老库怎么爬到最终版本、在途批次怎么被退回、
降级怎么被拒、认不出的库怎么报错。
"""

from __future__ import annotations

import hashlib
import sqlite3

import pytest
from astrbot_plugin_hindsight_memory.config.plugin_paths import PluginPaths
from astrbot_plugin_hindsight_memory.db.migrations import (
    BASELINE_VERSION,
    CURRENT_VERSION,
    MIGRATIONS,
    run_migrations,
)
from astrbot_plugin_hindsight_memory.db.models.sql_model_manager import SqlModelManager
from astrbot_plugin_hindsight_memory.hindsight.ids import content_hash, robot_ai_id
from sqlalchemy import create_engine, text

# v1 的形状：有 content_hash、没有 operation_id，批次归属靠 id 区间。
# v0.0.1 发出去的就是这个结构。
LEGACY_DDL = """
CREATE TABLE rawmessage (
    id INTEGER NOT NULL PRIMARY KEY,
    record_date VARCHAR NOT NULL,
    document_id VARCHAR NOT NULL,
    sender_id VARCHAR NOT NULL,
    persona_id VARCHAR NOT NULL,
    role VARCHAR NOT NULL,
    raw_message VARCHAR NOT NULL,
    message_sent_time VARCHAR NOT NULL,
    content_hash VARCHAR NOT NULL,
    flushed INTEGER NOT NULL
);
CREATE UNIQUE INDEX ix_rawmessage_content_hash
    ON rawmessage (content_hash);
CREATE TABLE syncoperation (
    id INTEGER NOT NULL PRIMARY KEY,
    operation_id VARCHAR NOT NULL,
    first_row_id INTEGER NOT NULL,
    last_row_id INTEGER NOT NULL,
    items_count INTEGER NOT NULL,
    status VARCHAR NOT NULL,
    attempts INTEGER NOT NULL,
    error VARCHAR NOT NULL,
    created_at VARCHAR NOT NULL,
    updated_at VARCHAR NOT NULL
);
"""

# v2 的形状：已有 operation_id 和 sender_name，但没有 AI 归属列与 aiprofile。
V2_DDL = """
CREATE TABLE rawmessage (
    id INTEGER NOT NULL PRIMARY KEY,
    record_date VARCHAR NOT NULL,
    document_id VARCHAR NOT NULL,
    sender_id VARCHAR NOT NULL,
    sender_name VARCHAR NOT NULL,
    persona_id VARCHAR NOT NULL,
    role VARCHAR NOT NULL,
    raw_message VARCHAR NOT NULL,
    message_sent_time VARCHAR NOT NULL,
    content_hash VARCHAR NOT NULL,
    flushed INTEGER NOT NULL,
    operation_id VARCHAR NOT NULL DEFAULT ''
);
CREATE UNIQUE INDEX ix_rawmessage_content_hash
    ON rawmessage (content_hash);
CREATE INDEX ix_rawmessage_operation_id
    ON rawmessage (operation_id);
CREATE TABLE syncoperation (
    id INTEGER NOT NULL PRIMARY KEY,
    operation_id VARCHAR NOT NULL,
    first_row_id INTEGER NOT NULL,
    last_row_id INTEGER NOT NULL,
    items_count INTEGER NOT NULL,
    status VARCHAR NOT NULL,
    attempts INTEGER NOT NULL,
    error VARCHAR NOT NULL,
    created_at VARCHAR NOT NULL,
    updated_at VARCHAR NOT NULL
);
PRAGMA user_version = 2;
"""

# 迁移会加出来的列。比对「数据没被改写」时要把它排除掉，否则会误报。
_ADDED_COLUMNS = {"operation_id", "ai_id", "platform_id", "bot_id", "bank_id"}

_FINAL_PROFILE_COLUMNS = {
    "id",
    "ai_id",
    "platform_id",
    "platform_name",
    "bot_id",
    "bank_id",
    "bank_confirmed",
    "user_nickname",
    "llm_nickname",
    "created_at",
    "updated_at",
}


def _make_engine(db_file):
    return create_engine(f"sqlite:///{db_file.as_posix()}")


def _make_legacy(db_file, rows=2, *, flushed=0, with_operation=False):
    """造一个 v1 的库，返回写入的行数。

    Args:
        db_file: 库文件路径。
        rows: 写入几条记录。
        flushed: 这些记录的投递状态。
        with_operation: 是否同时写一条批次凭据（模拟「升级时还有批在途」）。
    """
    engine = _make_engine(db_file)
    with engine.begin() as conn:
        for statement in LEGACY_DDL.strip().split(";"):
            if statement.strip():
                conn.exec_driver_sql(statement)
        for index in range(rows):
            conn.execute(
                text(
                    "INSERT INTO rawmessage (record_date, document_id, sender_id,"
                    " persona_id, role, raw_message, message_sent_time,"
                    " content_hash, flushed)"
                    " VALUES (:d, :doc, :s, :p, :r, :m, :t, :h, :f)"
                ),
                {
                    "d": "2026-11-01",
                    "doc": f"2026-11-01:umo:{index}",
                    "s": f"sender-{index}",
                    "p": "default",
                    "r": "user",
                    "m": f"第 {index} 句话",
                    "t": "2026-11-01T10:00:00+08:00",
                    "h": f"hash-{index}",
                    "f": flushed,
                },
            )
        if with_operation:
            conn.exec_driver_sql(
                "INSERT INTO syncoperation (operation_id, first_row_id, last_row_id,"
                " items_count, status, attempts, error, created_at, updated_at)"
                " VALUES ('op-inflight', 1, 2, 2, 'pending', 0, '',"
                " '2026-11-01T10:00:00+08:00', '2026-11-01T10:00:00+08:00')"
            )
    engine.dispose()
    return rows


def _make_v2(db_file, rows=2, *, flushed=0):
    """造一个已发布的 v2 库，返回写入的行数。"""
    engine = _make_engine(db_file)
    with engine.begin() as conn:
        for statement in V2_DDL.strip().split(";"):
            if statement.strip():
                conn.exec_driver_sql(statement)
        for index in range(rows):
            conn.execute(
                text(
                    "INSERT INTO rawmessage (record_date, document_id, sender_id,"
                    " sender_name, persona_id, role, raw_message, message_sent_time,"
                    " content_hash, flushed, operation_id)"
                    " VALUES (:d, :doc, :s, :sn, :p, :r, :m, :t, :h, :f, :op)"
                ),
                {
                    "d": "2026-11-01",
                    "doc": f"2026-11-01:umo:{index}",
                    "s": f"sender-{index}",
                    "sn": f"昵称-{index}",
                    "p": "default",
                    "r": "user",
                    "m": f"第 {index} 句话",
                    "t": "2026-11-01T10:00:00+08:00",
                    "h": f"hash-{index}",
                    "f": flushed,
                    "op": "",
                },
            )
    engine.dispose()
    return rows


def _make_v4(db_file, profiles, rows):
    """造一个停在 v4、已有机器人档案与原始记录的库。"""
    _make_v2(db_file, rows=0)
    engine = _make_engine(db_file)
    with engine.begin() as conn:
        MIGRATIONS[3](conn)
        MIGRATIONS[4](conn)
        conn.exec_driver_sql("PRAGMA user_version = 4")
        for profile in profiles:
            conn.execute(
                text(
                    "INSERT INTO aiprofile (ai_id, platform_id, platform_name,"
                    " bot_id, bank_id, bank_confirmed, user_nickname, llm_nickname,"
                    " created_at, updated_at)"
                    " VALUES (:ai_id, :platform_id, :platform_name, :bot_id,"
                    " :bank_id, :bank_confirmed, :user_nickname, :llm_nickname,"
                    " '2026-11-01T00:00:00+08:00', '2026-11-01T00:00:00+08:00')"
                ),
                profile,
            )
        for row in rows:
            conn.execute(
                text(
                    "INSERT INTO rawmessage (record_date, document_id, sender_id,"
                    " sender_name, persona_id, role, raw_message, message_sent_time,"
                    " content_hash, flushed, operation_id, ai_id, platform_id,"
                    " bot_id, bank_id)"
                    " VALUES ('2026-11-01', :document_id, 'u', '用户', 'default',"
                    " :role, :raw_message, '2026-11-01T10:00:00+08:00', :hash,"
                    " :flushed, :operation_id, :ai_id, :platform_id, :bot_id,"
                    " :bank_id)"
                ),
                row,
            )
    engine.dispose()


def _raw_row(
    document_id,
    role,
    text,
    *,
    bank_id,
    ai_id,
    platform_id,
    bot_id,
    flushed,
    operation_id="",
):
    return {
        "document_id": document_id,
        "role": role,
        "raw_message": text,
        "hash": content_hash(document_id, role, text, bank_id),
        "flushed": flushed,
        "operation_id": operation_id,
        "ai_id": ai_id,
        "platform_id": platform_id,
        "bot_id": bot_id,
        "bank_id": bank_id,
    }


def _read_version(db_file):
    engine = _make_engine(db_file)
    with engine.connect() as conn:
        version = conn.exec_driver_sql("PRAGMA user_version").scalar_one()
    engine.dispose()
    return version


def _read_rows(db_file):
    engine = _make_engine(db_file)
    with engine.connect() as conn:
        rows = [
            dict(row)
            for row in conn.exec_driver_sql("SELECT * FROM rawmessage").mappings()
        ]
    engine.dispose()
    return rows


def _read_columns(db_file, table="rawmessage"):
    engine = _make_engine(db_file)
    with engine.connect() as conn:
        columns = {
            row[1] for row in conn.exec_driver_sql(f"PRAGMA table_info({table})")
        }
    engine.dispose()
    return columns


def _read_tables(db_file):
    engine = _make_engine(db_file)
    with engine.connect() as conn:
        tables = {
            row[0]
            for row in conn.exec_driver_sql(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
    engine.dispose()
    return tables


def _count_operations(db_file):
    engine = _make_engine(db_file)
    with engine.connect() as conn:
        count = conn.exec_driver_sql("SELECT COUNT(*) FROM syncoperation").scalar_one()
    engine.dispose()
    return count


def test_fresh_db_gets_current_version(workdir):
    """全新库没有表，直接按当前模型建最终结构，不必走迁移链。"""
    paths = PluginPaths(workdir / "plugin_data")
    db_file = paths.sqlitedb_dir / SqlModelManager._DB_FILENAME
    engine = _make_engine(db_file)
    assert run_migrations(engine) == CURRENT_VERSION
    engine.dispose()
    assert _read_version(db_file) == CURRENT_VERSION

    manager = SqlModelManager(paths)
    manager.close()
    assert _read_columns(db_file, "aiprofile") == _FINAL_PROFILE_COLUMNS


def test_v2_database_upgrades_directly_to_final_structure(workdir, log):
    """已发布 v2 通过唯一的 v2→v3 步骤直达最终结构，旧记录保留旧库归属。"""
    paths = PluginPaths(workdir / "plugin_data")
    db_file = paths.sqlitedb_dir / SqlModelManager._DB_FILENAME
    _make_v2(db_file, rows=2)

    engine = _make_engine(db_file)
    assert run_migrations(engine) == CURRENT_VERSION
    engine.dispose()

    assert _read_version(db_file) == CURRENT_VERSION
    assert {"ai_id", "platform_id", "bot_id", "bank_id"} <= _read_columns(db_file)
    assert "bank_id" in _read_columns(db_file, "syncoperation")
    assert _read_columns(db_file, "aiprofile") == _FINAL_PROFILE_COLUMNS
    rows = _read_rows(db_file)
    assert [row["raw_message"] for row in rows] == ["第 0 句话", "第 1 句话"]
    assert [row["sender_name"] for row in rows] == ["昵称-0", "昵称-1"]
    assert {row["ai_id"] for row in rows} == {""}

    conn = sqlite3.connect(db_file)
    try:
        profile_indexes = {
            row[1] for row in conn.execute("PRAGMA index_list(aiprofile)")
        }
    finally:
        conn.close()
    assert {"ix_aiprofile_ai_id", "ix_aiprofile_bank_id"} <= profile_indexes

    manager = SqlModelManager(paths, log, legacy_bank_id="bank-legacy")
    try:
        pending = manager.list_unflushed(limit=100)
        assert len(pending) == 2
        assert {row.bank_id for row in pending} == {"bank-legacy"}
        assert {row.ai_id for row in pending} == {""}
    finally:
        manager.close()


def test_migration_creates_backup_and_sha3_checksum(workdir):
    """升级前必须留下旧库快照，并附 SHA3-256 校验文件。"""
    db_file = workdir / "legacy.db"
    _make_legacy(db_file, rows=2)

    engine = _make_engine(db_file)
    assert run_migrations(engine) == CURRENT_VERSION
    engine.dispose()

    backup_dir = workdir / "backups"
    backups = list(backup_dir.glob("*.db"))
    checksums = list(backup_dir.glob("*.sha3-256"))
    assert len(backups) == 1
    assert len(checksums) == 1
    backup = backups[0]
    checksum = checksums[0]
    assert backup.name.startswith(f"legacy.v{BASELINE_VERSION}.")
    assert checksum.name == f"{backup.name}.sha3-256"
    expected = hashlib.sha3_256(backup.read_bytes()).hexdigest()
    assert checksum.read_text(encoding="utf-8").strip() == expected

    conn = sqlite3.connect(backup)
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == BASELINE_VERSION
        assert conn.execute("SELECT COUNT(*) FROM rawmessage").fetchone()[0] == 2
        columns = {row[1] for row in conn.execute("PRAGMA table_info(rawmessage)")}
        assert "operation_id" not in columns
    finally:
        conn.close()

    # 已是最新版本的库再次启动时，不应重复制造备份。
    engine = _make_engine(db_file)
    assert run_migrations(engine) == CURRENT_VERSION
    engine.dispose()
    assert len(list(backup_dir.glob("*.db"))) == 1


def test_fresh_db_does_not_create_backup(workdir):
    """全新库没有需要保护的历史数据，不生成备份。"""
    db_file = workdir / "new.db"
    engine = _make_engine(db_file)
    assert run_migrations(engine) == CURRENT_VERSION
    engine.dispose()
    assert not (workdir / "backups").exists()


def test_backup_includes_wal_content(workdir):
    """备份通过 SQLite backup API 完成，必须包含尚未 checkpoint 的 WAL 数据。"""
    db_file = workdir / "wal.db"
    conn = sqlite3.connect(db_file)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA wal_autocheckpoint=0")
        for statement in LEGACY_DDL.strip().split(";"):
            if statement.strip():
                conn.execute(statement)
        conn.execute(
            "INSERT INTO rawmessage (record_date, document_id, sender_id,"
            " persona_id, role, raw_message, message_sent_time,"
            " content_hash, flushed)"
            " VALUES ('2026-11-01', 'doc', 'sender', 'default', 'user',"
            " 'wal-only', '2026-11-01T10:00:00+08:00', 'hash-wal', 0)"
        )
        conn.commit()
        wal = db_file.with_name(f"{db_file.name}-wal")
        assert wal.exists() and wal.stat().st_size > 0

        engine = _make_engine(db_file)
        try:
            assert run_migrations(engine) == CURRENT_VERSION
        finally:
            engine.dispose()
    finally:
        conn.close()

    backups = list((workdir / "backups").glob("*.db"))
    assert len(backups) == 1
    check = sqlite3.connect(backups[0])
    try:
        assert check.execute("PRAGMA user_version").fetchone()[0] == BASELINE_VERSION
        assert check.execute("SELECT raw_message FROM rawmessage").fetchall() == [
            ("wal-only",)
        ]
    finally:
        check.close()


def test_backup_failure_aborts_migration(workdir):
    """备份写不出来时不能继续改结构。"""
    db_file = workdir / "blocked.db"
    _make_legacy(db_file, rows=1)
    (workdir / "backups").write_text("not a directory", encoding="utf-8")

    engine = _make_engine(db_file)
    try:
        with pytest.raises(RuntimeError, match="迁移前备份失败"):
            run_migrations(engine)
    finally:
        engine.dispose()

    assert _read_version(db_file) == BASELINE_VERSION
    assert "operation_id" not in _read_columns(db_file)
    assert _read_rows(db_file)[0]["raw_message"] == "第 0 句话"


def test_legacy_db_is_upgraded_without_losing_data(workdir):
    """版本化之前的库：爬到当前版本，补齐新列，其余数据逐字段不变。"""
    db_file = workdir / "legacy.db"
    _make_legacy(db_file, rows=2)
    before = _read_rows(db_file)

    engine = _make_engine(db_file)
    assert run_migrations(engine) == CURRENT_VERSION
    engine.dispose()

    assert _read_version(db_file) == CURRENT_VERSION
    assert "operation_id" in _read_columns(db_file)

    after = _read_rows(db_file)
    assert len(after) == len(before)
    for old, new in zip(before, after):
        # 只允许新增列，原有列一个都不许改
        assert {k: v for k, v in new.items() if k not in _ADDED_COLUMNS} == old
    assert [row["raw_message"] for row in after] == ["第 0 句话", "第 1 句话"]


def test_legacy_inflight_batches_are_released(workdir):
    """升级时在途的批次退回待投递，凭据清空。

    这些行在 v1 里的归属只存在 id 区间中，加列之后区间不再参与回写。若让它们
    继续停在「已入队」，对账会删掉凭据、行却永远等不到结论——比原 bug 更糟。
    """
    db_file = workdir / "inflight.db"
    _make_legacy(db_file, rows=2, flushed=1, with_operation=True)
    assert _count_operations(db_file) == 1

    engine = _make_engine(db_file)
    run_migrations(engine)
    engine.dispose()

    rows = _read_rows(db_file)
    assert all(row["flushed"] == 0 for row in rows), rows
    assert all(row["operation_id"] == "" for row in rows), rows
    assert _count_operations(db_file) == 0


def test_stamping_is_idempotent(workdir):
    """连跑三次，版本号不变、数据不变。"""
    db_file = workdir / "twice.db"
    _make_legacy(db_file, rows=1)

    engine = _make_engine(db_file)
    for _ in range(3):
        assert run_migrations(engine) == CURRENT_VERSION
    engine.dispose()

    assert len(_read_rows(db_file)) == 1
    assert _read_version(db_file) == CURRENT_VERSION


def test_migration_step_is_idempotent(workdir):
    """v1→v2 本身能重跑：跑两遍不该报 duplicate column。"""
    db_file = workdir / "rerun.db"
    _make_legacy(db_file, rows=1)

    engine = _make_engine(db_file)
    assert run_migrations(engine) == CURRENT_VERSION
    # 把版本号退回 v1，再爬一次；列已经在了，函数必须靠「列存在就跳过」活下来
    with engine.begin() as conn:
        conn.exec_driver_sql(f"PRAGMA user_version = {BASELINE_VERSION}")
    assert run_migrations(engine) == CURRENT_VERSION
    engine.dispose()


def test_downgrade_is_refused(workdir):
    """库版本比插件新时直接报错，而不是拿旧代码去读新结构。"""
    db_file = workdir / "future.db"
    engine = _make_engine(db_file)
    with engine.begin() as conn:
        conn.exec_driver_sql(f"PRAGMA user_version = {CURRENT_VERSION + 1}")

    with pytest.raises(RuntimeError, match="高于插件支持"):
        run_migrations(engine)
    engine.dispose()


def test_unrecognized_baseline_raises(workdir):
    """有 rawmessage 但没有 content_hash，说明比 v1 还老，不能猜着补。"""
    db_file = workdir / "ancient.db"
    engine = _make_engine(db_file)
    with engine.begin() as conn:
        conn.exec_driver_sql(
            "CREATE TABLE rawmessage (id INTEGER PRIMARY KEY, raw_message VARCHAR)"
        )

    with pytest.raises(RuntimeError, match="无法识别"):
        run_migrations(engine)
    engine.dispose()


def test_legacy_is_stamped_as_baseline_not_latest(workdir):
    """老库必须先被认成 v1，再爬到最新版。

    直接盖成 CURRENT_VERSION 会让 v1→v2 被跳过：列没加、索引没建，
    启动时才炸在「no such column」。这条断言守的就是那个岔路。
    """
    assert BASELINE_VERSION < CURRENT_VERSION

    db_file = workdir / "baseline.db"
    _make_legacy(db_file, rows=1)

    engine = _make_engine(db_file)
    from astrbot_plugin_hindsight_memory.db.migrations import _detect_baseline

    with engine.begin() as conn:
        assert _detect_baseline(conn) == BASELINE_VERSION
        # 且这次只写版本号，还没动结构
        assert "operation_id" not in _read_columns(db_file)
    engine.dispose()

    engine = _make_engine(db_file)
    assert run_migrations(engine) == CURRENT_VERSION
    engine.dispose()
    assert "operation_id" in _read_columns(db_file)
    assert "ai_id" in _read_columns(db_file)
    assert "bank_id" in _read_columns(db_file)
    assert "bank_id" in _read_columns(db_file, "syncoperation")
    assert "aiprofile" in _read_tables(db_file)
    assert "bank_confirmed" in _read_columns(db_file, "aiprofile")
    assert "persona_id" not in _read_columns(db_file, "aiprofile")


def test_registry_covers_every_version():
    """MIGRATIONS 的 key 必须是从 2 开始连续递增到 CURRENT_VERSION。

    少一个 key 会让爬升在 ``MIGRATIONS[target]`` 处抛 KeyError；多一个用不上的
    key 则是永远不会执行的死代码。两种都只有断言能发现。
    """
    assert sorted(MIGRATIONS) == list(range(2, CURRENT_VERSION + 1))


def test_manager_upgrades_on_startup(workdir, log):
    """走一遍真实入口：SqlModelManager 打开老库时先迁到 v2 再建表。"""
    plugin_data = workdir / "plugin_data"
    paths = PluginPaths(plugin_data)
    db_file = paths.sqlitedb_dir / SqlModelManager._DB_FILENAME
    _make_legacy(db_file, rows=2)

    manager = SqlModelManager(paths, log, legacy_bank_id="bank-legacy")
    try:
        # 老库的两行都还是待投递
        pending_rows = manager.list_unflushed(limit=100)
        assert len(pending_rows) == 2
        # 旧记录不归给任何新 AI，继续投递到升级前的共享记忆库。
        assert {row.bank_id for row in pending_rows} == {"bank-legacy"}
        assert {row.ai_id for row in pending_rows} == {""}
        assert manager.count_by_flushed() == {0: 2}
    finally:
        manager.close()

    assert _read_version(db_file) == CURRENT_VERSION
    assert "operation_id" in _read_columns(db_file)
    # 启动日志里应该看得到「按 v1 处理」和迁移步骤，便于排查
    assert any("标记为 v" in msg for msg in log.text_of("warning")), log.messages
    assert any("v1 → v2" in msg for msg in log.text_of("info")), log.messages


def test_v3_profiles_get_legacy_nicknames_once(workdir, log):
    """v3 升级到 v4 时，已有机器人档案一次性继承全局称呼。"""
    paths = PluginPaths(workdir / "plugin_data")
    db_file = paths.sqlitedb_dir / SqlModelManager._DB_FILENAME
    _make_v2(db_file, rows=1)
    engine = _make_engine(db_file)
    try:
        with engine.begin() as conn:
            MIGRATIONS[3](conn)
            conn.exec_driver_sql("PRAGMA user_version = 3")
            conn.execute(
                text(
                    "INSERT INTO aiprofile (ai_id, platform_id, platform_name,"
                    " bot_id, bank_id, bank_confirmed, created_at, updated_at)"
                    " VALUES (:ai_id, :platform_id, :platform_name, :bot_id,"
                    " :bank_id, 1, '', '')"
                ),
                {
                    "ai_id": "ai-a",
                    "platform_id": "qq-1",
                    "platform_name": "QQ",
                    "bot_id": "bot-a",
                    "bank_id": "bank-a",
                },
            )
    finally:
        engine.dispose()

    manager = SqlModelManager(
        paths,
        log,
        legacy_user_nickname="小满",
        legacy_llm_nickname="鱼",
    )
    try:
        profiles = manager.list_ai_profiles()
    finally:
        manager.close()

    assert [(item.user_nickname, item.llm_nickname) for item in profiles] == [
        ("小满", "鱼")
    ]
    assert _read_version(db_file) == CURRENT_VERSION
    assert any("v3 → v4" in msg for msg in log.text_of("info")), log.messages

    reopened = SqlModelManager(
        paths,
        log,
        legacy_user_nickname="别人",
        legacy_llm_nickname="别的 AI",
    )
    try:
        again = reopened.list_ai_profiles()
    finally:
        reopened.close()

    assert [(item.user_nickname, item.llm_nickname) for item in again] == [
        ("小满", "鱼")
    ]


def test_v4_merges_duplicate_qq_official_profiles(workdir, log):
    paths = PluginPaths(workdir / "plugin_data")
    db_file = paths.sqlitedb_dir / SqlModelManager._DB_FILENAME
    canonical = robot_ai_id("qq-1", "qq-1")
    alias = robot_ai_id("qq-1", "qq_official")
    _make_v4(
        db_file,
        profiles=[
            {
                "ai_id": canonical,
                "platform_id": "qq-1",
                "platform_name": "qq_official",
                "bot_id": "qq-1",
                "bank_id": "bank-a",
                "bank_confirmed": 0,
                "user_nickname": "",
                "llm_nickname": "",
            },
            {
                "ai_id": alias,
                "platform_id": "qq-1",
                "platform_name": "qq_official",
                "bot_id": "qq_official",
                "bank_id": "bank-b",
                "bank_confirmed": 1,
                "user_nickname": "甲用户",
                "llm_nickname": "甲助手",
            },
        ],
        rows=[
            _raw_row(
                "doc-1",
                "user",
                "旧问题",
                bank_id="bank-a",
                ai_id=canonical,
                platform_id="qq-1",
                bot_id="qq-1",
                flushed=2,
            ),
            _raw_row(
                "doc-1",
                "user",
                "旧问题",
                bank_id="bank-b",
                ai_id=alias,
                platform_id="qq-1",
                bot_id="qq_official",
                flushed=0,
            ),
            _raw_row(
                "doc-2",
                "llm",
                "在途",
                bank_id="bank-a",
                ai_id=canonical,
                platform_id="qq-1",
                bot_id="qq-1",
                flushed=1,
                operation_id="op-1",
            ),
            _raw_row(
                "doc-3",
                "user",
                "已完成的保留",
                bank_id="bank-b",
                ai_id=alias,
                platform_id="qq-1",
                bot_id="qq_official",
                flushed=2,
            ),
        ],
    )

    manager = SqlModelManager(paths, log)
    try:
        profiles = manager.list_ai_profiles()
        rows = {
            f"{row.document_id}:{row.raw_message}": row
            for row in manager.list_recent_messages(limit=100)
        }
    finally:
        manager.close()

    assert len(profiles) == 1
    profile = profiles[0]
    assert profile.ai_id == canonical
    assert profile.platform_id == "qq-1"
    assert profile.bot_id == "qq-1"
    # 已确认的群聊档案数据更多，应被选为保留方。
    assert profile.bank_id == "bank-b"
    assert profile.bank_confirmed is True
    assert profile.user_nickname == "甲用户"
    assert profile.llm_nickname == "甲助手"

    assert set(rows) == {
        "doc-1:旧问题",
        "doc-2:在途",
        "doc-3:已完成的保留",
    }
    for row in rows.values():
        assert row.ai_id == canonical
        assert row.platform_id == "qq-1"
        assert row.bot_id == "qq-1"
        assert row.bank_id == "bank-b"

    # 另一个库里的同内容待办行保留；原在途行改为待投递到保留库。
    assert rows["doc-1:旧问题"].flushed == 0
    assert rows["doc-1:旧问题"].operation_id == ""
    assert rows["doc-2:在途"].flushed == 0
    assert rows["doc-2:在途"].operation_id == ""
    # 保留库自己的已完成记录不被重投。
    assert rows["doc-3:已完成的保留"].flushed == 2
    assert rows["doc-2:在途"].content_hash == content_hash(
        "doc-2", "llm", "在途", "bank-b"
    )

    assert _read_version(db_file) == CURRENT_VERSION
    backups = list((paths.sqlitedb_dir / "backups").glob("raw_message.v4.*.db"))
    assert len(backups) == 1


def test_v4_promotes_sole_qq_official_alias_without_resend(workdir, log):
    paths = PluginPaths(workdir / "plugin_data")
    db_file = paths.sqlitedb_dir / SqlModelManager._DB_FILENAME
    alias = robot_ai_id("qq-2", "qq_official")
    canonical = robot_ai_id("qq-2", "qq-2")
    other_ai = robot_ai_id("onebot-1", "999")
    _make_v4(
        db_file,
        profiles=[
            {
                "ai_id": alias,
                "platform_id": "qq-2",
                "platform_name": "qq_official",
                "bot_id": "qq_official",
                "bank_id": "bank-c",
                "bank_confirmed": 0,
                "user_nickname": "乙用户",
                "llm_nickname": "乙助手",
            },
            {
                "ai_id": other_ai,
                "platform_id": "onebot-1",
                "platform_name": "aiocqhttp",
                "bot_id": "999",
                "bank_id": "bank-d",
                "bank_confirmed": 1,
                "user_nickname": "丙用户",
                "llm_nickname": "丙助手",
            },
        ],
        rows=[
            _raw_row(
                "doc-qq",
                "user",
                "私聊记录",
                bank_id="bank-c",
                ai_id=alias,
                platform_id="qq-2",
                bot_id="qq_official",
                flushed=2,
            ),
            _raw_row(
                "doc-onebot",
                "user",
                "OneBot 记录",
                bank_id="bank-d",
                ai_id=other_ai,
                platform_id="onebot-1",
                bot_id="999",
                flushed=2,
            ),
        ],
    )

    manager = SqlModelManager(paths, log)
    try:
        profiles = {item.ai_id: item for item in manager.list_ai_profiles()}
        rows = {row.document_id: row for row in manager.list_recent_messages(limit=100)}
    finally:
        manager.close()

    assert set(profiles) == {canonical, other_ai}
    qq = profiles[canonical]
    assert qq.platform_id == "qq-2"
    assert qq.bot_id == "qq-2"
    assert qq.bank_id == "bank-c"
    assert qq.bank_confirmed is False
    assert (qq.user_nickname, qq.llm_nickname) == ("乙用户", "乙助手")
    assert rows["doc-qq"].ai_id == canonical
    assert rows["doc-qq"].bot_id == "qq-2"
    assert rows["doc-qq"].flushed == 2
    assert rows["doc-qq"].bank_id == "bank-c"

    # 非 QQ 官方平台的身份与记录保持原样。
    other = profiles[other_ai]
    assert other.bot_id == "999"
    assert other.bank_id == "bank-d"
    assert rows["doc-onebot"].ai_id == other_ai
    assert rows["doc-onebot"].bot_id == "999"

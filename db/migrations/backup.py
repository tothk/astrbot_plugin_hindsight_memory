"""数据库迁移前的 SQLite 备份与 SHA3-256 校验文件。"""

from __future__ import annotations

import hashlib
import sqlite3
from datetime import datetime
from pathlib import Path

from sqlalchemy import Engine

_BACKUP_DIR_NAME = "backups"
_HASH_SUFFIX = ".sha3-256"
_CHUNK_SIZE = 1024 * 1024


def _sha3_256(path: Path) -> str:
    """计算文件的 SHA3-256 摘要。"""
    digest = hashlib.sha3_256()
    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(_CHUNK_SIZE), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _next_backup_paths(
    backup_dir: Path, db_file: Path, version: int
) -> tuple[Path, Path]:
    """生成本次备份及校验文件的唯一路径。"""
    stamp = datetime.now().strftime("%Y%m%dT%H%M%S%f")
    base_name = f"{db_file.stem}.v{version}.{stamp}"
    counter = 0
    while True:
        suffix = f"-{counter}" if counter else ""
        backup_file = backup_dir / f"{base_name}{suffix}.db"
        hash_file = backup_file.with_name(f"{backup_file.name}{_HASH_SUFFIX}")
        if not backup_file.exists() and not hash_file.exists():
            return backup_file, hash_file
        counter += 1


def backup_database_before_migration(
    engine: Engine, version: int, log=None
) -> tuple[Path, Path] | None:
    """在迁移前备份数据库，并写入记录 SHA3-256 摘要的校验文件。

    Args:
        engine: 指向待迁移 SQLite 数据库的引擎。
        version: 备份前检测到的数据库版本。
        log: 可选日志对象，用于记录备份文件位置。

    Returns:
        备份文件与校验文件路径；内存库或数据库文件不存在时返回 ``None``。

    Raises:
        RuntimeError: 备份或校验文件写入失败。
    """
    database = engine.url.database
    if not database or database == ":memory:":
        return None
    db_file = Path(database)
    if not db_file.is_file():
        return None

    backup_file = hash_file = temp_backup = temp_hash = None
    try:
        backup_dir = db_file.parent / _BACKUP_DIR_NAME
        backup_dir.mkdir(parents=True, exist_ok=True)
        backup_file, hash_file = _next_backup_paths(backup_dir, db_file, version)
        temp_backup = backup_file.with_name(f".{backup_file.name}.tmp")
        temp_hash = hash_file.with_name(f".{hash_file.name}.tmp")
        temp_backup.unlink(missing_ok=True)
        temp_hash.unlink(missing_ok=True)

        # 走 SQLite 的在线备份 API，WAL 中尚未 checkpoint 的内容也会进入备份。
        source = sqlite3.connect(db_file, timeout=10)
        try:
            destination = sqlite3.connect(temp_backup)
            try:
                source.backup(destination)
                destination.execute("PRAGMA journal_mode=DELETE").fetchone()
                destination.commit()
            finally:
                destination.close()
        finally:
            source.close()

        digest = _sha3_256(temp_backup)
        with temp_hash.open("w", encoding="utf-8", newline="\n") as file:
            file.write(f"{digest}\n")
        temp_backup.replace(backup_file)
        temp_hash.replace(hash_file)
    except Exception as exc:
        for path in (temp_backup, temp_hash, backup_file, hash_file):
            if path is not None:
                path.unlink(missing_ok=True)
        raise RuntimeError("数据库迁移前备份失败，已中止升级") from exc

    if log is not None:
        log.info(f"数据库迁移前备份: {backup_file}")
        log.info(f"备份 SHA3-256 校验文件: {hash_file}")
    return backup_file, hash_file

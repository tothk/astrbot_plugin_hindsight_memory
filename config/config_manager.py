"""插件自定义配置文件的加载、首次迁移、校验与原子保存。

自定义文件固定为 ``<插件数据目录>/config/config.json``，此后它是唯一的配置
来源。首次启动（自定义文件还不存在时）按以下顺序迁移：

1. 旧的 AstrBot 插件配置 ``data/config/<插件名>_config.json``；
2. 两者都不存在时使用默认值并生成自定义文件。

自定义文件已存在时永远以它为准，不再读取旧 AstrBot 配置。旧版自定义配置的
``hindsight_api_key`` 键会在读取时映射为 ``hindsight_token``。旧 AstrBot 配置
迁移完成后会原地替换成保留完整 schema 结构的停用提示：所有旧字段隐藏并
恢复默认值，只有 ``migration_notice`` 字段可见，引导用户改用 WebUI 的设置面板。
但如果现有配置损坏、无法安全读取，则保留两份文件并抛出 ``ConfigLoadError``，
不会用默认值覆盖原文件，也不会静默回退到默认地址或默认记忆库。
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from collections.abc import Mapping
from pathlib import Path

from ..hindsight.plugin_config import HindsightConfig, clean_nickname
from .plugin_paths import PluginPaths

_DAILY_TIME_RE = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")

# 旧 AstrBot 配置文件迁移后留下的提示内容。
LEGACY_CONFIG_NOTICE_KEY = "migration_notice"
LEGACY_CONFIG_NOTICE = (
    "旧配置已迁移到插件自定义配置文件，此文件不再生效。"
    "请前往 AstrBot WebUI → 插件 → Hindsight 记忆储存 → 记忆控制台 → 设置 修改配置。"
)


class ConfigLoadError(RuntimeError):
    """配置损坏或无法读取，插件不能安全启动。"""


# 表单可提交的键。token 单独处理：留空表示保持原值，clear_token 才清空。
_ALLOWED_FIELDS = {
    "hindsight_host",
    "hindsight_port",
    "hindsight_token",
    "clear_token",
    "hindsight_bank_id",
    "sync_batch_chars",
    "sync_daily_time",
    "recall_memory_quantity",
    "recall_max_tokens",
    "user_nickname",
    "llm_nickname",
}

# 键 -> (中文名, 最小值, 最大值)
_INT_FIELDS = {
    "hindsight_port": ("端口", 1, 65535),
    "sync_batch_chars": ("单批字符上限", 500, 50000),
    "recall_memory_quantity": ("召回条数上限", 1, 30),
    "recall_max_tokens": ("召回 token 预算", 200, 4000),
}


def _normalize_legacy_keys(raw: Mapping) -> dict:
    """把旧版自定义配置的键名映射到当前键名。"""
    data = dict(raw)
    if "hindsight_token" not in data and "hindsight_api_key" in data:
        data["hindsight_token"] = data["hindsight_api_key"]
    data.pop("hindsight_api_key", None)
    return data


def _require_int(value: object, label: str, minimum: int, maximum: int) -> int:
    """严格解析整数配置项，避免 HTML 表单的非法输入被静默钳位。"""
    if isinstance(value, bool):
        raise ValueError(f"{label}必须是整数")
    if isinstance(value, int):
        number = value
    elif isinstance(value, str) and value.strip():
        try:
            number = int(value.strip())
        except ValueError as exc:
            raise ValueError(f"{label}必须是整数") from exc
    else:
        raise ValueError(f"{label}必须是整数")
    if not minimum <= number <= maximum:
        raise ValueError(f"{label}必须在 {minimum}–{maximum} 之间")
    return number


def _require_text(value: object, label: str) -> str:
    """严格读取必填文本配置项。"""
    if not isinstance(value, str):
        raise ValueError(f"{label}必须是文本")
    text = value.strip()
    if not text:
        raise ValueError(f"{label}不能为空")
    return text


def _legacy_notice_payload() -> dict:
    """返回符合旧 schema 的停用配置对象。

    隐藏字段保留 schema 要求的全部键并使用默认值；AstrBot 仍会按旧 schema
    正常渲染这个文件，只显示迁移提示字段。
    """
    return {
        LEGACY_CONFIG_NOTICE_KEY: LEGACY_CONFIG_NOTICE,
        **HindsightConfig().to_mapping(),
    }


def _is_legacy_notice(raw: Mapping) -> bool:
    """判断旧配置文件是否已经被替换成迁移提示。"""
    return dict(raw) == _legacy_notice_payload()


def _write_json_atomic(target: Path, payload: dict) -> None:
    """把 JSON 对象原子写入目标文件。"""
    fd, tmp_name = tempfile.mkstemp(dir=str(target.parent), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            json.dump(payload, file, ensure_ascii=False, indent=2)
            file.flush()
            os.fsync(file.fileno())
        os.replace(tmp_name, target)
    except BaseException:
        Path(tmp_name).unlink(missing_ok=True)
        raise


class ConfigManager:
    """自定义 config.json 的加载、迁移、表单更新与原子落盘。

    职责边界：只管配置对象和磁盘文件，不碰数据库与业务对象。
    """

    def __init__(
        self,
        plugin_paths: PluginPaths,
        *,
        legacy_config_path: Path | None = None,
        log=None,
    ) -> None:
        """加载配置；首次启动时从旧 AstrBot 配置迁移或写入默认值。

        Args:
            plugin_paths: 插件数据路径对象。
            legacy_config_path: 历史 AstrBot 插件配置文件路径；不存在则用默认值。
            log: 可选日志对象，提供 info/warning。
        """
        self._plugin_paths = plugin_paths
        self._legacy_config_path = (
            Path(legacy_config_path) if legacy_config_path is not None else None
        )
        self._log = log
        try:
            self._config, needs_write, source = self._load()
        except ConfigLoadError as exc:
            if self._log is not None:
                self._log.error(str(exc))
            raise
        if needs_write:
            self.save()
            self._log_write_result(source)
        elif self._log is not None:
            self._log.info(f"已加载自定义配置文件: {self.config_file}")
        self._retire_legacy_config()

    @property
    def config(self) -> HindsightConfig:
        """当前生效的配置对象；修改请走 update 或 update_from_form。"""
        return self._config

    @property
    def config_file(self) -> Path:
        """自定义配置文件路径。"""
        return self._plugin_paths.config_file

    def _warn(self, message: str) -> None:
        if self._log is not None:
            self._log.warning(message)

    def _config_error(self, path: Path, kind: str, reason: str) -> ConfigLoadError:
        """构造包含恢复指引的配置错误。"""
        message = (
            f"{kind}损坏，插件已停止加载：{path}（{reason}）。"
            "已保留原文件，不会回退到默认地址或默认记忆库。"
        )
        legacy = self._legacy_config_path
        if legacy is not None and legacy.exists():
            message += f"旧 AstrBot 配置也保持原样：{legacy}。"
        message += "请修复或恢复配置后重启插件。"
        return ConfigLoadError(message)

    def _read_mapping(
        self, path: Path, *, required: bool = False, kind: str = "配置"
    ) -> dict | None:
        """读取 JSON 对象；``required`` 为真时损坏会直接报错。"""
        try:
            with path.open("r", encoding="utf-8-sig") as file:
                raw = json.load(file)
        except FileNotFoundError:
            return None
        except (json.JSONDecodeError, UnicodeDecodeError, OSError) as exc:
            if required:
                raise self._config_error(path, kind, str(exc)) from exc
            self._warn(f"配置文件读取失败，已保留原文件：{path} ({exc})")
            return None
        if not isinstance(raw, dict):
            if required:
                raise self._config_error(path, kind, "根节点不是 JSON 对象")
            self._warn(f"配置文件根节点不是对象，已保留原文件：{path}")
            return None
        return raw

    def _load(self) -> tuple[HindsightConfig, bool, str]:
        """返回 (配置, 是否需要回写, 来源标记)。"""
        if self.config_file.exists():
            raw = self._read_mapping(self.config_file, required=True, kind="自定义配置")
            if raw is None:
                # 文件在存在性检查后消失：没有旧内容可保护，按全新安装处理。
                return HindsightConfig.from_mapping(None), True, "defaults"
            normalized = _normalize_legacy_keys(raw)
            config = HindsightConfig.from_mapping(normalized)
            return config, config.to_mapping() != raw, "custom"

        raw = None
        if self._legacy_config_path is not None and self._legacy_config_path.exists():
            legacy_raw = self._read_mapping(
                self._legacy_config_path,
                required=True,
                kind="旧 AstrBot 配置",
            )
            if legacy_raw is not None and not _is_legacy_notice(legacy_raw):
                config = HindsightConfig.from_mapping(
                    _normalize_legacy_keys(legacy_raw)
                )
                return config, True, "migrated"
        return HindsightConfig.from_mapping(raw), True, "defaults"

    def _log_write_result(self, source: str) -> None:
        if self._log is None:
            return
        if source == "migrated":
            self._log.info(
                f"已将 AstrBot 插件配置迁移到自定义配置："
                f"{self._legacy_config_path} → {self.config_file}"
            )
        elif source == "defaults":
            self._log.info(f"未找到历史配置，已创建默认自定义配置：{self.config_file}")
        else:
            self._log.info(f"已规范化自定义配置文件：{self.config_file}")

    def save(self) -> None:
        """把当前配置原子写入自定义配置文件。"""
        _write_json_atomic(self.config_file, self._config.to_mapping())

    def _retire_legacy_config(self) -> None:
        """把旧 AstrBot 配置文件替换成引导用户使用 WebUI 的提示。

        自定义配置是唯一来源；旧文件即使还存在也不再读取。旧文件读不出来时
        保留原样并告警，避免覆盖可能用于恢复的历史配置。
        """
        legacy = self._legacy_config_path
        if (
            legacy is None
            or not legacy.exists()
            or legacy.resolve(strict=False) == self.config_file.resolve(strict=False)
        ):
            return

        raw = self._read_mapping(legacy)
        if raw is None or _is_legacy_notice(raw):
            return
        try:
            _write_json_atomic(legacy, _legacy_notice_payload())
        except OSError as exc:
            self._warn(f"无法将旧配置文件替换为停用提示：{legacy} ({exc})")
            return
        if self._log is not None:
            self._log.info(f"旧 AstrBot 插件配置已停用并替换为提示：{legacy}")

    def update(self, **changes: object) -> None:
        """合并配置项、重新解析并立即保存。

        Args:
            changes: 使用规范键名的配置项。
        """
        merged = {**self._config.to_mapping(), **changes}
        self._config = HindsightConfig.from_mapping(merged)
        self.save()

    def update_from_form(self, payload: Mapping) -> HindsightConfig:
        """校验并保存设置面板提交的完整或部分配置。

        ``hindsight_token`` 留空表示保持原值；设置 ``clear_token`` 为真才会清空。

        Args:
            payload: 设置表单字段。

        Returns:
            更新后并已落盘的配置。

        Raises:
            ValueError: 字段未知、类型错误或取值越界。
        """
        if not isinstance(payload, Mapping):
            raise ValueError("配置内容必须是对象")
        unknown = sorted(set(payload) - _ALLOWED_FIELDS)
        if unknown:
            raise ValueError(f"未知配置项：{', '.join(unknown)}")

        current = self._config.to_mapping()
        updates = dict(current)

        for key, (label, minimum, maximum) in _INT_FIELDS.items():
            if key in payload:
                updates[key] = _require_int(payload[key], label, minimum, maximum)

        if "hindsight_host" in payload:
            updates["hindsight_host"] = _require_text(
                payload["hindsight_host"], "Hindsight 地址"
            )
        if "hindsight_bank_id" in payload:
            updates["hindsight_bank_id"] = _require_text(
                payload["hindsight_bank_id"], "记忆库标识"
            )
        if "sync_daily_time" in payload:
            daily_time = _require_text(payload["sync_daily_time"], "每日补投时间")
            if not _DAILY_TIME_RE.fullmatch(daily_time):
                raise ValueError("每日补投时间格式必须为 HH:MM")
            updates["sync_daily_time"] = daily_time
        for key, label in (
            ("user_nickname", "用户称呼"),
            ("llm_nickname", "AI 称呼"),
        ):
            if key in payload:
                value = payload[key]
                if not isinstance(value, str):
                    raise ValueError(f"{label}必须是文本")
                updates[key] = clean_nickname(value)

        clear_token = payload.get("clear_token", False)
        if not isinstance(clear_token, bool):
            raise ValueError("clear_token 必须是布尔值")
        if clear_token:
            updates["hindsight_token"] = ""
        elif "hindsight_token" in payload:
            token = payload["hindsight_token"]
            if not isinstance(token, str):
                raise ValueError("Token 必须是文本")
            if token.strip():
                updates["hindsight_token"] = token.strip()

        self._config = HindsightConfig.from_mapping(updates)
        self.save()
        return self._config

    def reload(self) -> None:
        """从磁盘重新加载；手工改配置后调用。"""
        self._config, needs_write, source = self._load()
        if needs_write:
            self.save()
            self._log_write_result(source)

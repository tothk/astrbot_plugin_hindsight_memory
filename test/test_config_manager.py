"""自定义配置文件的首次迁移、加载、更新与校验测试。"""

import json
from pathlib import Path

import pytest
from astrbot_plugin_hindsight_memory.config.config_manager import (
    LEGACY_CONFIG_NOTICE,
    LEGACY_CONFIG_NOTICE_KEY,
    ConfigManager,
)
from astrbot_plugin_hindsight_memory.config.plugin_paths import PluginPaths
from astrbot_plugin_hindsight_memory.hindsight.plugin_config import HindsightConfig
from conftest import ListLog


def make_paths(workdir):
    return PluginPaths(workdir / "plugin_data")


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def legacy_notice():
    return {
        LEGACY_CONFIG_NOTICE_KEY: LEGACY_CONFIG_NOTICE,
        **HindsightConfig().to_mapping(),
    }


def test_first_start_migrates_legacy_astrbot_config(workdir, log: ListLog):
    paths = make_paths(workdir)
    legacy = workdir / "astrbot_config.json"
    write_json(
        legacy,
        {
            "hindsight_host": "192.168.100.102",
            "hindsight_port": 9000,
            "hindsight_token": "secret",
            "hindsight_bank_id": "bank-legacy",
            "sync_batch_chars": 2000,
            "sync_daily_time": "03:30",
            "recall_memory_quantity": 8,
            "recall_max_tokens": 1200,
            "user_nickname": "小满",
            "llm_nickname": "鱼",
        },
    )

    manager = ConfigManager(paths, legacy_config_path=legacy, log=log)

    assert manager.config.host == "192.168.100.102"
    assert manager.config.port == 9000
    assert manager.config.token == "secret"
    assert manager.config.bank_id == "bank-legacy"
    assert manager.config.batch_chars == 2000
    assert manager.config.daily_time == "03:30"
    assert manager.config.recall_quantity == 8
    assert manager.config.recall_max_tokens == 1200
    assert manager.config.user_nickname == "小满"
    assert manager.config.llm_nickname == "鱼"
    assert json.loads(paths.config_file.read_text(encoding="utf-8")) == (
        manager.config.to_mapping()
    )
    assert json.loads(legacy.read_text(encoding="utf-8")) == legacy_notice()
    assert any("迁移到自定义配置" in msg for msg in log.text_of("info"))


def test_existing_custom_config_wins_and_normalizes_legacy_key(workdir):
    paths = make_paths(workdir)
    legacy = workdir / "astrbot_config.json"
    write_json(legacy, {"hindsight_host": "from-astrbot"})
    write_json(
        paths.config_file,
        {
            "hindsight_host": "from-custom",
            "hindsight_api_key": "old-token",
            "recall_memory_quantity": 4,
        },
    )

    manager = ConfigManager(paths, legacy_config_path=legacy)

    assert manager.config.host == "from-custom"
    assert manager.config.token == "old-token"
    assert manager.config.recall_quantity == 4
    assert manager.config.bank_id == HindsightConfig().bank_id
    saved = json.loads(paths.config_file.read_text(encoding="utf-8"))
    assert saved["hindsight_token"] == "old-token"
    assert "hindsight_api_key" not in saved
    assert json.loads(legacy.read_text(encoding="utf-8")) == legacy_notice()


def test_legacy_notice_file_is_not_treated_as_config(workdir):
    paths = make_paths(workdir)
    legacy = workdir / "astrbot_config.json"
    write_json(legacy, legacy_notice())

    manager = ConfigManager(paths, legacy_config_path=legacy)

    assert manager.config == HindsightConfig()
    assert json.loads(legacy.read_text(encoding="utf-8")) == legacy_notice()


def test_legacy_config_with_notice_added_by_schema_still_migrates(workdir):
    paths = make_paths(workdir)
    legacy = workdir / "astrbot_config.json"
    write_json(
        legacy,
        {
            **legacy_notice(),
            "hindsight_host": "old-host",
        },
    )

    manager = ConfigManager(paths, legacy_config_path=legacy)

    assert manager.config.host == "old-host"
    assert (
        json.loads(paths.config_file.read_text(encoding="utf-8"))["hindsight_host"]
        == "old-host"
    )
    assert json.loads(legacy.read_text(encoding="utf-8")) == legacy_notice()


def test_legacy_notice_matches_schema_contract():
    schema_path = Path(__file__).resolve().parents[1] / "_conf_schema.json"
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    payload = legacy_notice()

    assert set(schema) == set(payload)
    for key, item in schema.items():
        assert payload[key] == item["default"], key
    assert schema[LEGACY_CONFIG_NOTICE_KEY].get("invisible") is not True
    assert schema[LEGACY_CONFIG_NOTICE_KEY]["type"] == "text"
    for key in HindsightConfig().to_mapping():
        assert schema[key].get("invisible") is True, key


def test_first_start_without_legacy_creates_default_custom_config(workdir, log):
    paths = make_paths(workdir)
    missing = workdir / "missing_astrbot_config.json"

    manager = ConfigManager(paths, legacy_config_path=missing, log=log)

    assert manager.config == HindsightConfig()
    assert paths.config_file.exists()
    assert json.loads(paths.config_file.read_text(encoding="utf-8")) == (
        manager.config.to_mapping()
    )
    assert any("创建默认自定义配置" in msg for msg in log.text_of("info"))


def test_corrupt_custom_config_is_rebuilt_without_falling_back_to_legacy(workdir):
    paths = make_paths(workdir)
    legacy = workdir / "astrbot_config.json"
    write_json(legacy, {"hindsight_host": "from-astrbot"})
    paths.config_file.write_text("{broken", encoding="utf-8")

    manager = ConfigManager(paths, legacy_config_path=legacy)

    assert manager.config.host == "localhost"
    assert (
        json.loads(paths.config_file.read_text(encoding="utf-8"))["hindsight_host"]
        == "localhost"
    )


def test_form_update_validates_preserves_token_and_can_clear_it(workdir):
    paths = make_paths(workdir)
    write_json(
        paths.config_file,
        {
            **HindsightConfig(token="secret").to_mapping(),
            "hindsight_host": "old-host",
        },
    )
    manager = ConfigManager(paths)

    updated = manager.update_from_form(
        {"hindsight_host": "new-host", "hindsight_token": ""}
    )
    assert updated.host == "new-host"
    assert updated.token == "secret"

    cleared = manager.update_from_form({"clear_token": True, "hindsight_port": "9000"})
    assert cleared.token == ""
    assert cleared.port == 9000

    with pytest.raises(ValueError, match="每日补投时间"):
        manager.update_from_form({"sync_daily_time": "25:00"})
    with pytest.raises(ValueError, match="召回条数上限"):
        manager.update_from_form({"recall_memory_quantity": 31})
    with pytest.raises(ValueError, match="未知配置项"):
        manager.update_from_form({"unknown_field": 1})

"""AstrBot 平台配置检查测试。"""

import json

from astrbot_plugin_hindsight_memory.core.config_check import (
    check_astrbot_platform_config,
)


def _write(path, payload, *, bom=False):
    text = (
        payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
    )
    path.write_text(("\ufeff" if bom else "") + text, encoding="utf-8")
    return path


def _codes(result):
    return [issue["code"] for issue in result["issues"]]


def test_valid_config_with_bom_passes(tmp_path):
    path = _write(
        tmp_path / "cmd_config.json",
        {
            "platform": [
                {
                    "id": "qq-1",
                    "type": "qq_official",
                    "enable": True,
                    "appid": "1905994772",
                },
                {"id": "onebot-1", "type": "aiocqhttp", "enable": False},
                {"id": "lark-1", "type": "lark", "enable": True},
            ]
        },
        bom=True,
    )

    result = check_astrbot_platform_config(path)

    assert result == {"ok": True, "issues": []}


def test_unreadable_or_structurally_invalid_files_are_reported(tmp_path):
    missing = check_astrbot_platform_config(tmp_path / "missing.json")
    assert missing["ok"] is False
    assert _codes(missing) == ["file_missing"]

    invalid_json = _write(tmp_path / "invalid.json", "{")
    assert _codes(check_astrbot_platform_config(invalid_json)) == ["invalid_json"]

    root_list = _write(tmp_path / "root.json", [])
    assert _codes(check_astrbot_platform_config(root_list)) == ["root_not_object"]

    no_platform = _write(tmp_path / "empty.json", {})
    assert _codes(check_astrbot_platform_config(no_platform)) == ["platform_missing"]

    wrong_platform = _write(tmp_path / "platform.json", {"platform": {}})
    assert _codes(check_astrbot_platform_config(wrong_platform)) == [
        "platform_not_list"
    ]


def test_invalid_platform_entries_are_reported(tmp_path):
    path = _write(
        tmp_path / "cmd_config.json",
        {
            "platform": [
                "not-an-object",
                {"type": "qq_official", "enable": True, "appid": "1"},
                {"id": "a", "enable": True, "appid": "1"},
                {"id": "b", "type": "aiocqhttp"},
                {"id": "c:d", "type": "aiocqhttp", "enable": "yes"},
                {"id": "e", "type": "qq_official", "enable": True},
            ]
        },
    )

    codes = _codes(check_astrbot_platform_config(path))

    assert codes == [
        "entry_not_object",
        "missing_id",
        "missing_type",
        "missing_enable",
        "invalid_id",
        "invalid_enable",
        "missing_appid",
    ]


def test_duplicate_ids_and_duplicate_bot_accounts_are_reported(tmp_path):
    path = _write(
        tmp_path / "cmd_config.json",
        {
            "platform": [
                {
                    "id": "qq-1",
                    "type": "qq_official",
                    "enable": True,
                    "appid": "1905994772",
                    "secret": "must-not-leak",
                },
                {
                    "id": "qq-1",
                    "type": "qq_official_webhook",
                    "enable": True,
                    "appid": "1905994772",
                },
                {
                    "id": "qq-disabled",
                    "type": "qq_official",
                    "enable": False,
                    "appid": "1905994772",
                },
            ]
        },
    )

    result = check_astrbot_platform_config(path)
    codes = _codes(result)

    assert result["ok"] is False
    assert codes == ["duplicate_id", "duplicate_account"]
    duplicate = result["issues"][1]
    assert duplicate["params"] == {
        "appid": "1905994772",
        "instances": "qq-1 (qq_official), qq-1 (qq_official_webhook)",
    }
    assert "must-not-leak" not in json.dumps(result, ensure_ascii=False)


def test_disabled_duplicate_account_is_not_an_error(tmp_path):
    path = _write(
        tmp_path / "cmd_config.json",
        {
            "platform": [
                {
                    "id": "qq-1",
                    "type": "qq_official",
                    "enable": True,
                    "appid": "1905994772",
                },
                {
                    "id": "qq-2",
                    "type": "qq_official",
                    "enable": False,
                    "appid": "1905994772",
                },
            ]
        },
    )

    assert check_astrbot_platform_config(path) == {"ok": True, "issues": []}

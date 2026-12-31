"""检查 AstrBot 平台配置文件中影响机器人识别的部分。

这里的检查只读取配置文件，不会修改它。检查结果里的 ``code`` 和 ``params``
供前端按语言渲染；``message`` 是后端日志与未知语言环境下的兜底文案。
"""

from __future__ import annotations

import json
from pathlib import Path

_QQ_OFFICIAL_PLATFORMS = {"qq_official", "qq_official_webhook"}


def _issue(code: str, message: str, **params: object) -> dict:
    """构造一条可翻译的配置检查问题。"""
    return {"code": code, "message": message, "params": params}


def check_astrbot_platform_config(path: str | Path) -> dict:
    """检查 AstrBot 的平台配置，返回 ``{"ok": bool, "issues": [...]}``。

    Args:
        path: AstrBot 的 ``cmd_config.json`` 路径。

    Returns:
        检查结果。``issues`` 中每一项包含 ``code``、``message`` 和 ``params``；
        问题均为会导致平台无法加载、机器人身份不稳定或同一机器人重复配置的
        情况。不会返回 token、secret 等敏感字段的值。
    """
    config_file = Path(path)
    issues: list[dict] = []
    try:
        raw = json.loads(config_file.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {
            "ok": False,
            "issues": [
                _issue(
                    "file_missing",
                    f"找不到 AstrBot 配置文件：{config_file.name}",
                    file=config_file.name,
                )
            ],
        }
    except json.JSONDecodeError as exc:
        return {
            "ok": False,
            "issues": [
                _issue(
                    "invalid_json",
                    "AstrBot 配置文件 JSON 格式错误"
                    f"（第 {exc.lineno} 行第 {exc.colno} 列）：{exc.msg}",
                    line=exc.lineno,
                    column=exc.colno,
                )
            ],
        }
    except (OSError, UnicodeDecodeError):
        return {
            "ok": False,
            "issues": [
                _issue(
                    "file_unreadable",
                    f"无法读取 AstrBot 配置文件：{config_file.name}",
                    file=config_file.name,
                )
            ],
        }

    if not isinstance(raw, dict):
        issues.append(_issue("root_not_object", "AstrBot 配置文件根节点不是对象"))
        return {"ok": False, "issues": issues}

    platforms = raw.get("platform")
    if platforms is None:
        issues.append(_issue("platform_missing", "配置文件中缺少 platform 配置段"))
        return {"ok": False, "issues": issues}
    if not isinstance(platforms, list):
        issues.append(_issue("platform_not_list", "配置文件的 platform 必须是数组"))
        return {"ok": False, "issues": issues}

    seen_ids: dict[str, list[int]] = {}
    enabled_accounts: dict[str, list[tuple[str, str]]] = {}
    for index, entry in enumerate(platforms, 1):
        if not isinstance(entry, dict):
            issues.append(
                _issue(
                    "entry_not_object",
                    f"第 {index} 个平台配置不是对象",
                    index=index,
                )
            )
            continue

        raw_id = entry.get("id")
        platform_id = raw_id.strip() if isinstance(raw_id, str) else ""
        if not platform_id:
            issues.append(
                _issue(
                    "missing_id",
                    f"第 {index} 个平台配置缺少 id",
                    index=index,
                )
            )
        else:
            seen_ids.setdefault(platform_id, []).append(index)
            if ":" in platform_id or "!" in platform_id:
                issues.append(
                    _issue(
                        "invalid_id",
                        f"平台实例 id 含非法字符：{platform_id}",
                        id=platform_id,
                    )
                )

        raw_type = entry.get("type")
        platform_type = raw_type.strip() if isinstance(raw_type, str) else ""
        if not platform_type:
            issues.append(
                _issue(
                    "missing_type",
                    f"第 {index} 个平台配置缺少 type",
                    index=index,
                )
            )

        label = platform_id or f"#{index}"
        if "enable" not in entry:
            issues.append(
                _issue(
                    "missing_enable",
                    f"平台 {label} 缺少 enable 字段",
                    id=label,
                )
            )
            enabled = False
        elif not isinstance(entry["enable"], bool):
            issues.append(
                _issue(
                    "invalid_enable",
                    f"平台 {label} 的 enable 必须是布尔值",
                    id=label,
                )
            )
            enabled = False
        else:
            enabled = entry["enable"]

        if not platform_id or not platform_type or not enabled:
            continue
        if platform_type not in _QQ_OFFICIAL_PLATFORMS:
            continue

        raw_appid = entry.get("appid")
        appid = (
            str(raw_appid).strip()
            if isinstance(raw_appid, (str, int)) and not isinstance(raw_appid, bool)
            else ""
        )
        if not appid:
            issues.append(
                _issue(
                    "missing_appid",
                    f"平台 {platform_id}（{platform_type}）缺少 appid",
                    id=platform_id,
                    type=platform_type,
                )
            )
            continue
        enabled_accounts.setdefault(appid, []).append((platform_id, platform_type))

    for platform_id, positions in seen_ids.items():
        if len(positions) > 1:
            joined = "、".join(str(position) for position in positions)
            issues.append(
                _issue(
                    "duplicate_id",
                    f"平台实例 id 重复：{platform_id}（第 {joined} 项）",
                    id=platform_id,
                    positions=", ".join(str(position) for position in positions),
                )
            )

    for appid, instances in enabled_accounts.items():
        if len(instances) <= 1:
            continue
        joined = "、".join(
            f"{platform_id}（{platform_type}）"
            for platform_id, platform_type in instances
        )
        issues.append(
            _issue(
                "duplicate_account",
                f"同一个 QQ 官方机器人（appid={appid}）被配置了多次：{joined}",
                appid=appid,
                instances=", ".join(
                    f"{platform_id} ({platform_type})"
                    for platform_id, platform_type in instances
                ),
            )
        )

    return {"ok": not issues, "issues": issues}

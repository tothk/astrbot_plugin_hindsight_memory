"""机器人账号目录的发现和聚合测试。"""

from types import SimpleNamespace

from astrbot_plugin_hindsight_memory.core.ai_catalog import list_ai_candidates
from astrbot_plugin_hindsight_memory.core.ai_scope import build_ai_scope
from astrbot_plugin_hindsight_memory.core.console import MemoryConsole


class FakePlatform:
    """只提供目录发现需要的平台元数据、配置和 OneBot 客户端。"""

    def __init__(self, platform_id: str, platform_type: str, **extra) -> None:
        self.client = extra.pop("_client", None)
        self.config = {"id": platform_id, "type": platform_type, **extra}

    def meta(self):
        return SimpleNamespace(
            id=self.config["id"],
            name=self.config["type"],
        )

    def get_client(self):
        return self.client


def make_context(platforms):
    return SimpleNamespace(
        platform_manager=SimpleNamespace(platform_insts=platforms),
    )


def make_profile(
    platform_id: str,
    platform_name: str,
    bot_id: str,
    *,
    bank_id: str = "bank-1",
    bank_confirmed: bool = False,
):
    scope = build_ai_scope(platform_id, platform_name, bot_id)
    return SimpleNamespace(
        ai_id=scope.ai_id,
        platform_id=scope.platform_id,
        platform_name=scope.platform_name,
        bot_id=scope.bot_id,
        bank_id=bank_id,
        bank_confirmed=bank_confirmed,
    )


def test_catalog_covers_every_configured_robot_account() -> None:
    onebot_client = SimpleNamespace(_wsr_api_clients={"999": object()})
    onebot_profile = make_profile("onebot-1", "aiocqhttp", "999")
    context = make_context(
        [
            FakePlatform("qq-1", "qq_official", appid="123456"),
            FakePlatform("onebot-1", "aiocqhttp", _client=onebot_client),
        ]
    )

    candidates = list_ai_candidates(context, [onebot_profile])
    by_identity = {(item["platform_id"], item["bot_id"]): item for item in candidates}

    assert set(by_identity) == {
        ("qq-1", "qq-1"),
        ("onebot-1", "999"),
    }
    assert by_identity[("qq-1", "qq-1")]["account_hint"] == "123456"
    assert by_identity[("onebot-1", "999")]["platform_name"] == "aiocqhttp"
    assert all("persona_id" not in item for item in candidates)


def test_catalog_keeps_observed_robot_without_active_platform() -> None:
    profile = make_profile("old-platform", "aiocqhttp", "777")
    context = make_context([])

    candidates = list_ai_candidates(context, [profile])

    assert len(candidates) == 1
    assert candidates[0]["ai_id"] == profile.ai_id
    assert candidates[0]["platform_id"] == "old-platform"
    assert candidates[0]["bot_id"] == "777"
    assert candidates[0]["platform_name"] == "aiocqhttp"


class CatalogStore:
    def __init__(self, profiles) -> None:
        self.profiles = profiles

    def list_ai_profiles(self):
        return list(self.profiles)


async def test_console_catalog_merges_profile_state_with_robot_candidates() -> None:
    profile = make_profile(
        "qq-1",
        "qq_official",
        "qq-1",
        bank_id="bank-fish",
        bank_confirmed=False,
    )
    missing = build_ai_scope("qq-2", "qq_official", "qq-2")
    candidates = [
        {
            "ai_id": profile.ai_id,
            "platform_id": "qq-1",
            "platform_name": "old-display-name",
            "bot_id": "qq-1",
            "account_hint": "123456",
        },
        {
            "ai_id": missing.ai_id,
            "platform_id": "qq-2",
            "platform_name": "qq_official",
            "bot_id": "qq-2",
            "account_hint": "123456",
        },
    ]
    console = MemoryConsole(
        None,
        CatalogStore([profile]),
        ai_candidates=lambda profiles: candidates,
    )

    items = await console.ai_catalog()

    assert [item["ai_id"] for item in items] == [profile.ai_id, missing.ai_id]
    observed = items[0]
    assert observed["has_profile"] is True
    assert observed["bank_id"] == "bank-fish"
    assert observed["bank_confirmed"] is False
    assert observed["platform_name"] == "qq_official"
    assert observed["account_hint"] == "123456"
    assert items[1]["has_profile"] is False
    assert items[1]["bank_id"] == ""
    assert items[1]["bank_confirmed"] is False

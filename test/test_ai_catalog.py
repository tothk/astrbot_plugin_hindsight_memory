"""机器人账号与人格目录的发现和聚合测试。"""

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


def make_context(platforms, personas):
    return SimpleNamespace(
        platform_manager=SimpleNamespace(platform_insts=platforms),
        persona_manager=SimpleNamespace(personas_v3=personas),
    )


def make_profile(
    platform_id: str,
    platform_name: str,
    bot_id: str,
    persona_id: str,
    *,
    bank_id: str = "bank-1",
    bank_confirmed: bool = False,
):
    scope = build_ai_scope(platform_id, platform_name, bot_id, persona_id)
    return SimpleNamespace(
        ai_id=scope.ai_id,
        platform_id=scope.platform_id,
        platform_name=scope.platform_name,
        bot_id=scope.bot_id,
        persona_id=scope.persona_id,
        bank_id=bank_id,
        bank_confirmed=bank_confirmed,
    )


def test_catalog_covers_every_configured_robot_and_persona() -> None:
    onebot_client = SimpleNamespace(_wsr_api_clients={"999": object()})
    onebot_profile = make_profile("onebot-1", "aiocqhttp", "999", "default")
    context = make_context(
        [
            FakePlatform("qq-1", "qq_official", appid="123456"),
            FakePlatform("onebot-1", "aiocqhttp", _client=onebot_client),
        ],
        [{"name": "default"}, {"name": "fish"}],
    )

    candidates = list_ai_candidates(context, [onebot_profile])
    by_identity = {
        (
            item["platform_id"],
            item["bot_id"],
            item["persona_id"],
        ): item
        for item in candidates
    }

    expected = {
        ("qq-1", "qq-1", "default"),
        ("qq-1", "qq-1", "fish"),
        ("onebot-1", "999", "default"),
        ("onebot-1", "999", "fish"),
    }
    assert set(by_identity) == expected
    assert by_identity[("qq-1", "qq-1", "default")]["account_hint"] == "123456"
    assert by_identity[("onebot-1", "999", "fish")]["platform_name"] == "aiocqhttp"


def test_catalog_keeps_observed_profile_bot_without_active_platform() -> None:
    profile = make_profile("old-platform", "aiocqhttp", "777", "fish")
    context = make_context([], [])

    candidates = list_ai_candidates(context, [profile])

    assert any(
        item["ai_id"] == profile.ai_id
        and item["platform_id"] == "old-platform"
        and item["bot_id"] == "777"
        and item["persona_id"] == "fish"
        for item in candidates
    )
    # No persona manager data still exposes the built-in default persona.
    assert any(item["persona_id"] == "default" for item in candidates)


class CatalogStore:
    def __init__(self, profiles) -> None:
        self.profiles = profiles

    def list_ai_profiles(self):
        return list(self.profiles)


async def test_console_catalog_merges_profile_state_with_candidates() -> None:
    profile = make_profile(
        "qq-1",
        "qq_official",
        "qq-1",
        "fish",
        bank_id="bank-fish",
        bank_confirmed=False,
    )
    missing = build_ai_scope("qq-1", "qq_official", "qq-1", "default")
    candidates = [
        {
            "ai_id": profile.ai_id,
            "platform_id": "qq-1",
            "platform_name": "old-display-name",
            "bot_id": "qq-1",
            "account_hint": "123456",
            "persona_id": "fish",
            "persona_name": "fish",
        },
        {
            "ai_id": missing.ai_id,
            "platform_id": "qq-1",
            "platform_name": "qq_official",
            "bot_id": "qq-1",
            "account_hint": "123456",
            "persona_id": "default",
            "persona_name": "default",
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

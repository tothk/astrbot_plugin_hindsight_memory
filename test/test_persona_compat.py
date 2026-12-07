"""Tests for persona resolution and display name across AstrBot versions."""

from types import SimpleNamespace

import pytest

from astrbot_plugin_hindsight_memory.core.capture import bot_display_name
from astrbot_plugin_hindsight_memory.core.persona import persona_from_conversation


class FakeConversationManager:
    def __init__(self, conversation=None):
        self.conversation = conversation
        self.calls = []

    async def get_curr_conversation_id(self, umo):
        self.calls.append("get_curr_conversation_id")
        return "cid" if self.conversation else None

    async def get_conversation(self, umo, cid):
        self.calls.append("get_conversation")
        return self.conversation


class FakeEvent:
    unified_msg_origin = "qq:friend:123"

    def get_platform_name(self):
        return "qq"


def make_context(resolver, conversation=None, config=None):
    persona_manager = SimpleNamespace(resolve_selected_persona=resolver)
    return SimpleNamespace(
        conversation_manager=FakeConversationManager(conversation),
        persona_manager=persona_manager,
        get_config=lambda _: config or {},
    )


class TestPersonaFromConversation:
    async def test_v430_two_arg_shape(self):
        calls = []

        async def resolver(*, umo, platform_name):
            calls.append((umo, platform_name))
            return ("persona-a", {"name": "persona-a"}, False)

        context = make_context(resolver)

        result = await persona_from_conversation(context, FakeEvent())

        assert result == "persona-a"
        assert calls == [("qq:friend:123", "qq")]
        # The modern signature resolves the persona itself, so the plugin must
        # not pay for conversation lookups on the common path.
        assert context.conversation_manager.calls == []

    async def test_legacy_four_arg_shape(self):
        calls = []

        async def resolver(**kwargs):
            calls.append(kwargs)
            if "provider_settings" in kwargs:
                return ("legacy-persona", None, None, None)
            raise TypeError("unexpected keyword argument 'conversation_persona_id'")

        conversation = SimpleNamespace(persona_id="conv-persona")
        context = make_context(resolver, conversation)

        result = await persona_from_conversation(context, FakeEvent())

        assert result == "legacy-persona"
        assert calls[0] == {"umo": "qq:friend:123", "platform_name": "qq"}
        assert calls[1]["conversation_persona_id"] == "conv-persona"
        assert calls[1]["provider_settings"] == {}

    async def test_resolver_failure_returns_empty(self):
        async def resolver(*, umo, platform_name):
            raise RuntimeError("boom")

        context = make_context(resolver)

        assert await persona_from_conversation(context, FakeEvent()) == ""


class TestBotDisplayName:
    def test_dict_personality(self):
        context = SimpleNamespace(
            persona_manager=SimpleNamespace(
                get_persona_v3_by_id=lambda _: {"name": "小助手"}
            )
        )
        assert bot_display_name(context, "p1") == "小助手"

    def test_object_personality(self):
        context = SimpleNamespace(
            persona_manager=SimpleNamespace(
                get_persona_v3_by_id=lambda _: SimpleNamespace(name="旧格式")
            )
        )
        assert bot_display_name(context, "p1") == "旧格式"

    @pytest.mark.parametrize(
        "persona",
        [None, {}, {"name": ""}, SimpleNamespace(name="")],
        ids=["none", "empty-dict", "empty-name-dict", "empty-name-object"],
    )
    def test_fallback(self, persona):
        context = SimpleNamespace(
            persona_manager=SimpleNamespace(
                get_persona_v3_by_id=lambda _: persona
            )
        )
        assert bot_display_name(context, "p1") == "助手"

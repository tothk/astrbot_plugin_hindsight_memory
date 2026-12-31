"""core/capture.py 里守卫判定的测试。

is_command_event 是唯一无法做成"纯函数"的守卫：它要读宿主写在事件上的
activated_handlers。这里用假事件对象把这条判定单独钉住，不需要真的
启动 AstrBot。
"""

from types import SimpleNamespace

import pytest
from astrbot_plugin_hindsight_memory.core import capture
from astrbot_plugin_hindsight_memory.core.capture import (
    is_agent_wakeup,
    is_command_event,
)

from astrbot.core.platform import MessageType
from astrbot.core.star.filter.command import CommandFilter
from astrbot.core.star.filter.command_group import CommandGroupFilter
from astrbot.core.star.filter.event_message_type import (
    EventMessageType,
    EventMessageTypeFilter,
)
from astrbot.core.star.filter.regex import RegexFilter


class FakeHandler:
    """宿主在 activated_handlers 里放的 handler 元数据，这里只用到过滤器。"""

    def __init__(self, *event_filters) -> None:
        self.event_filters = list(event_filters)


class FakeEvent:
    """只实现 is_command_event 会用到的那一个方法。"""

    def __init__(self, handlers=None, *, raise_exc: bool = False) -> None:
        self._handlers = handlers
        self._raise = raise_exc

    def get_extra(self, key: str):
        assert key == "activated_handlers"
        if self._raise:
            raise RuntimeError("boom")
        return self._handlers


class TestIsCommandEvent:
    def test_command_filter_marks_command(self):
        event = FakeEvent([FakeHandler(CommandFilter("help"))])
        assert is_command_event(event) is True

    def test_command_group_filter_marks_command(self):
        event = FakeEvent([FakeHandler(CommandGroupFilter("admin"))])
        assert is_command_event(event) is True

    def test_regex_filter_marks_command(self):
        # 正则处理器在宿主里同样不进 LLM，所以也算指令。
        event = FakeEvent([FakeHandler(RegexFilter(".*"))])
        assert is_command_event(event) is True

    def test_plain_handler_is_not_command(self):
        # 只有 event_message_type 之类的过滤器时，这是一条普通聊天。
        event = FakeEvent(
            [FakeHandler(EventMessageTypeFilter(EventMessageType.PRIVATE_MESSAGE))]
        )
        assert is_command_event(event) is False

    def test_no_activated_handlers_is_not_command(self):
        assert is_command_event(FakeEvent(None)) is False

    def test_empty_activated_handlers_is_not_command(self):
        assert is_command_event(FakeEvent([])) is False

    def test_second_handler_can_be_command(self):
        # 一条消息可以同时命中多个 handler，任一是指令即为指令。
        event = FakeEvent([FakeHandler(), FakeHandler(CommandFilter("reset"))])
        assert is_command_event(event) is True

    def test_should_record_user_text_respects_is_command(self):
        # 关键场景：剥掉前缀后正文是 "reset"，光看文本认不出来。
        from astrbot_plugin_hindsight_memory.core.recorder import (
            should_record_user_text,
        )

        assert should_record_user_text("reset") is True
        assert should_record_user_text("reset", is_command=True) is False


class StoppableReplyEvent:
    """一条带残留停止信号的私聊事件，用来钉住 reply 侧的记录门槛。"""

    def __init__(self, *, stopped: bool = True) -> None:
        self.unified_msg_origin = "qq_official:FriendMessage:u1"
        self.message_obj = SimpleNamespace(self_id="bot-1")
        self._stopped = stopped

    def get_message_type(self):
        return MessageType.FRIEND_MESSAGE

    def get_platform_id(self) -> str:
        return "qq_official"

    def is_stopped(self) -> bool:
        return self._stopped

    def get_extra(self, key: str):
        if key == "agent_stop_requested":
            return True
        return None


class RecordingRecorder:
    """只记录收到哪些行，落库逻辑交给别处的测试。"""

    def __init__(self) -> None:
        self.saved = []

    async def save(self, raw, notify) -> bool:
        self.saved.append(raw)
        return True


class TestCaptureReplyStopSignal:
    """4.30 起钩子看到的停止信号不代表这条回复被打断。

    宿主在 _complete_with_assistant_response 里先写入上下文、再调
    on_llm_response；真被打断时走 _finalize_aborted_step，压根不调钩子。
    所以钩子里的 stopped / agent_stop_requested 只可能来自别的插件调用了
    stop_event()，此时回复是真实完整的，丢掉会让本地历史与宿主上下文分叉。
    """

    async def test_residual_stop_signal_does_not_drop_real_reply(self, monkeypatch):
        async def fake_persona(context, event) -> str:
            return ""

        monkeypatch.setattr(capture, "persona_for_reply", fake_persona)
        recorder = RecordingRecorder()
        capture_messages = capture.MessageCapture(
            context=object(),
            recorder=recorder,
            notify_failed=None,
            log=SimpleNamespace(debug=lambda *a, **k: None),
        )
        resp = SimpleNamespace(
            role="assistant", result_chain=None, completion_text="那早点休息吧"
        )

        await capture_messages.capture_reply(StoppableReplyEvent(), resp)

        assert [row.raw_message for row in recorder.saved] == ["那早点休息吧"]


class AgentWakeupEvent:
    """只保留拦截判定需要的字段；若守卫没有提前返回，缺方法会直接报错。"""

    event_kind = "agent_wakeup"

    def __init__(self, source: str) -> None:
        self.source = source


@pytest.mark.parametrize("source", ["cron", "background_task", "plugin"])
async def test_agent_wakeup_is_never_captured(source: str) -> None:
    recorder = RecordingRecorder()
    messages = capture.MessageCapture(
        context=object(),
        recorder=recorder,
        notify_failed=None,
        log=SimpleNamespace(debug=lambda *args, **kwargs: None),
    )
    event = AgentWakeupEvent(source)
    resp = SimpleNamespace(
        role="assistant",
        result_chain=None,
        completion_text="Task complete",
    )

    await messages.capture_user(event)
    await messages.capture_reply(event, resp)

    assert recorder.saved == []


def test_is_agent_wakeup_only_matches_agent_wakeup_events() -> None:
    assert is_agent_wakeup(AgentWakeupEvent("cron")) is True
    assert is_agent_wakeup(SimpleNamespace(event_kind="message")) is False
    assert is_agent_wakeup(SimpleNamespace()) is False

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent
from astrbot.api.star import Context


async def persona_from_conversation(context: Context, event: AstrMessageEvent) -> str:
    """Resolve the effective persona ID for the current session.

    AstrBot >= 4.30 resolves the persona from the session-config mapping with
    ``resolve_selected_persona(umo=..., platform_name=...)`` (two keyword args,
    three return values). Older hosts accepted four keyword args and returned
    four values; that shape is kept as a fallback for backward compatibility.

    Args:
        context: Plugin context used to reach the persona manager.
        event: Current message event.

    Returns:
        The persona ID, or an empty string when it cannot be resolved.
    """
    try:
        persona_manager = context.persona_manager
        umo = event.unified_msg_origin
        platform_name = event.get_platform_name()
        try:
            # AstrBot >= 4.30: persona comes from the effective session config.
            result = await persona_manager.resolve_selected_persona(
                umo=umo, platform_name=platform_name
            )
        except TypeError:
            # AstrBot < 4.30: conversation/config overrides were passed in.
            # Only this branch needs the persisted conversation, so the two
            # database round trips stay out of the common path.
            conversation_manager = context.conversation_manager
            curr_cid = await conversation_manager.get_curr_conversation_id(umo)
            conversation = (
                await conversation_manager.get_conversation(umo, curr_cid)
                if curr_cid
                else None
            )
            result = await persona_manager.resolve_selected_persona(
                umo=umo,
                conversation_persona_id=(
                    conversation.persona_id if conversation else None
                ),
                platform_name=platform_name,
                provider_settings=context.get_config(umo).get(
                    "provider_settings", {}
                ),
            )
        # Both signatures return the persona ID as the first element.
        return result[0] or ""
    except Exception as e:
        logger.error(f"解析人格失败，先按空值记录: {e}")
        return ""


async def persona_for_reply(context: Context, event: AstrMessageEvent) -> str:
    """回复侧用：优先取 agent 已解析的结果，取不到再回查会话。"""
    persona_id = event.get_extra("_trace_persona_id")
    if persona_id:
        return persona_id
    return await persona_from_conversation(context, event)
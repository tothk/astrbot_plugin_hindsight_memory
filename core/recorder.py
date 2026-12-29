"""原始对话记录的装配与落库。

本模块刻意不 import astrbot：数据库、通知回调、日志函数全部由调用方注入，
因此可以在没有 AstrBot 宿主的环境里直接 import，便于单元测试。
"""

import asyncio
import hashlib
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Protocol

from ..db.models.models import RawMessage

# 只为类型注解导入，运行时不需要真正加载 SqlModelManager，
# 避免本模块被导入时顺带拉起引擎相关的依赖。
if TYPE_CHECKING:
    from ..db.models.sql_model_manager import SqlModelManager


# AstrBot 打断生成时会造一条 role="assistant"、正文恰好是这个字符串的伪回复
# （tool_loop_agent_runner.py 的 USER_INTERRUPTION_MESSAGE）。4.29 及更早它
# 会以正常回复身份到达 on_llm_response，且此时事件上的停止信号已经被宿主
# 复位，只有正文可以依赖；4.30 起合成中断回复不再触发该钩子，这条判据不再
# 生效但也没有副作用。所以打断判定一律只看正文，不看停止信号。
USER_INTERRUPTION_MESSAGE = "Output stopped."


class Logger(Protocol):
    """本模块用到的最小日志接口。

    astrbot 的 logger 是 LoggerAdapter，标准库的 Logger 也满足这个形状。
    用 Protocol 而不是直接 import astrbot，是为了让本模块保持无宿主依赖。
    """

    def debug(self, msg: str) -> None: ...

    def info(self, msg: str) -> None: ...

    def warning(self, msg: str) -> None: ...

    def error(self, msg: str) -> None: ...


def strip_wake_prefix(text: str, wake_prefixes: Sequence[str]) -> str:
    """去掉消息开头的唤醒前缀。

    AstrBot 收到消息后会先剥掉唤醒前缀，但它只改写 event.message_str，
    不改 event.message_obj.message；而 get_message_outline() 读的是后者。
    结果就是"带前缀的那段文本"会原样进入记忆：默认前缀是 "/" 时，
    用户发的 "/今天好累" 在 event.message_str 里已经是 "今天好累"，
    在 outline 里却还是 "/今天好累"，被指令守卫误杀；一旦前缀换成
    "!" 或 "@"，前缀则会连同正文一起写进库里。

    这里按 AstrBot 的规则自己剥一次，保持两边口径一致
    （参见 astrbot/core/pipeline/waking_check/stage.py:117-137）。

    Args:
        text: 消息正文，通常是 get_message_outline() 的结果。
        wake_prefixes: 当前生效的唤醒前缀列表，来自配置项的
            wake_prefix（默认 ["/"]）。配置被人手改成单个字符串时
            也接受，这里会自动包成列表。

    Returns:
        剥掉前缀后的正文；没有命中任何前缀时原样返回。
    """
    # 字符串本身也是 Sequence[str]，不单独处理的话会被按字符逐个当前缀。
    if isinstance(wake_prefixes, str):
        wake_prefixes = [wake_prefixes]
    for prefix in wake_prefixes:
        # 空前缀会让 startswith() 恒为真，必须跳过。
        if not prefix:
            continue
        if text.startswith(prefix):
            # 与 AstrBot 一致：剥掉前缀后再 strip()，避免留下前导空格。
            return text[len(prefix) :].strip()
    return text


# 只有 QQ 官方机器人适配器会往每条私聊消息前面塞一个 @机器人 组件，
# 渲染成 outline 里就是这段前缀。见
# astrbot/core/platform/sources/qqofficial/qqofficial_platform_adapter.py 的
# 私聊分支：msg.append(At(qq="qq_official"))。
_QQ_OFFICIAL_PLATFORM = "qq_official"
_QQ_OFFICIAL_AT_PREFIX = "[At:qq_official]"


def strip_bot_at(text: str, platform_name: str) -> str:
    """去掉消息开头的"@机器人"占位符。

    QQ 官方机器人适配器在私聊里会给每条消息追加一个 @机器人 组件，
    get_message_outline() 把它渲染成 "[At:qq_official]"，于是库里存的
    正文全是 "[At:qq_official] 你看一下……"。这段前缀不是用户说的话，
    送进 Hindsight 会干扰实体与事实抽取。

    只对 qq_official 生效：其他适配器不会产生这个组件，万一用户自己
    打了这串字符，也不该被无声吃掉。qq_official_webhook 适配器同样
    不追加该组件，故不在处理范围内。

    Args:
        text: 消息正文，通常是 get_message_outline() 的结果。
        platform_name: event.get_platform_name() 的返回值。

    Returns:
        去掉前缀后的正文；平台不匹配或没有前缀时原样返回。
    """
    if platform_name != _QQ_OFFICIAL_PLATFORM:
        return text
    if not text.startswith(_QQ_OFFICIAL_AT_PREFIX):
        return text
    # 组件之间用空格拼接，剥掉占位符后要再 strip() 一次。
    return text[len(_QQ_OFFICIAL_AT_PREFIX) :].strip()


def should_record_user_text(text: str, *, is_command: bool = False) -> bool:
    """判断一条用户消息是否应当记录。

    空文本（纯图片等非文本消息）与指令不记录：指令属于操作行为，
    写进记忆会污染下游的事实提取。

    斜杠判断只是兜底。真正区分指令与聊天的是 is_command：唤醒前缀
    剥掉之后，"/reset" 和 "/今天好累" 都变成不带斜杠的正文，光看文本
    已经分不出来，必须由调用方按宿主的事件信息判定。

    Args:
        text: 剥掉唤醒前缀后的消息正文。
        is_command: 这条消息是否命中了某个指令处理器。

    Returns:
        True 表示应当记录。
    """
    if is_command:
        return False
    return text != "" and not text.startswith(("/", "／"))


def should_record_reply(
    *,
    role: str,
    text: str,
    is_private: bool,
) -> bool:
    """判断一条机器人回复是否应当记录。

    需要排除四种情况：出错回复（role 为 "err"）、被用户打断的回复
    （此时 completion_text 是占位文本 "Output stopped."）、空回复，
    以及非私聊会话。

    只按正文判定打断，不看事件上的停止信号：那个信号既不可靠也无必要。
    4.29 的合成打断回复送达钩子时，宿主已经把信号复位；4.30 起根本不
    再触发钩子，钩子看到的停止信号只可能来自别的插件调用了
    stop_event()，此时这条回复是真实完整的，丢掉反而让本地历史与宿主
    上下文对不上。

    Args:
        role: LLMResponse.role。
        text: 经过 reply_text() 取到的回复正文。
        is_private: 是否私聊会话。

    Returns:
        True 表示应当记录。
    """
    if not is_private or role == "err" or not text:
        return False
    return text.strip() != USER_INTERRUPTION_MESSAGE


def resolve_bot_id(self_id: str, platform_id: str) -> str:
    """确定机器人自身的 ID。

    部分适配器拿不到 self_id，会返回空串或固定的 unknown_selfid，
    此时退回平台适配器 ID 占位。

    Args:
        self_id: event.message_obj.self_id。
        platform_id: event.get_platform_id()。

    Returns:
        可写入记录的机器人标识。
    """
    if not self_id or self_id == "unknown_selfid":
        return platform_id
    return self_id


def content_hash(document_id: str, role: str, text: str, bank_id: str = "") -> str:
    """计算一条记录的去重指纹。

    纳入"消息本身"的属性：同一天同一会话（document_id）、说话方（role）、
    正文（text）和记忆库（bank_id）。时间与人格刻意排除——message_sent_time
    是写入时刻，重写同一事件会得到不同的秒数，纳入后去重永远不会命中；
    不同 AI 属于不同记忆库，因此必须把 bank_id 纳入，避免甲 AI 说过的话
    把乙 AI 同样的一句话判成重复。

    代价：同一天同一会话里两段完全相同的正文会被判为重复而丢弃。

    Args:
        document_id: 文档标识，含日期与会话。
        role: 说话方，"user" 或 "llm"。
        text: 消息正文。
        bank_id: 记忆库标识；旧记录为空串时保持旧指纹不变。

    Returns:
        十六进制的 sha256 摘要。
    """
    # 用 \x1f（ASCII 单元分隔符）拼接，避免字段内容自身含分隔符时产生歧义。
    raw = f"{document_id}\x1f{role}\x1f{text}"
    if bank_id:
        raw += f"\x1f{bank_id}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def build_raw_message(
    *,
    role: str,
    sender_id: str,
    text: str,
    umo: str,
    persona_id: str,
    now: datetime,
    sender_name: str = "",
    ai_id: str = "",
    platform_id: str = "",
    bot_id: str = "",
    bank_id: str = "",
) -> RawMessage:
    """把一次对话装配成待落库的记录。

    Args:
        role: 说话方，"user" 或 "llm"。
        sender_id: 发送者 ID，llm 行为机器人 ID。
        text: 消息正文。
        umo: 会话统一消息来源，形如 "platform:type:session_id"。
        persona_id: 人格 ID，未知时传空串。
        now: 记录时刻，由调用方传入以便测试（测试可传固定时间断言字段值）。
        sender_name: 说话人显示名（昵称）。投递时优先用它当说话人，
            拿不到才退回 ``sender_id``。
        ai_id: 机器人账号 + 人格组成的 AI 身份；旧记录为空串。
        platform_id: AstrBot 平台适配器实例 ID。
        bot_id: 机器人账号 ID。
        bank_id: 该 AI 的记忆库 ID。

    Returns:
        尚未落库的 RawMessage。
    """
    # 先换算到本机时区，再取日期：否则传进来的 now 若带别的时区（例如 UTC），
    # record_date 会按那个时区的日期算，而 message_sent_time 却是本机时间，
    # 跨零点的消息就会出现「日期是昨天、时间戳是今天」的自相矛盾。
    local_now = now.astimezone()
    day = local_now.date().isoformat()
    # 文档边界是一天：同一天同一会话的记录归入同一个 document_id，
    # 便于下游按天提取事实。umo 自带冒号，故这里用冒号分隔不会破坏解析。
    document_id = f"{day}:{umo}"
    return RawMessage(
        record_date=day,
        document_id=document_id,
        sender_id=sender_id,
        sender_name=sender_name,
        persona_id=persona_id,
        ai_id=ai_id,
        platform_id=platform_id,
        bot_id=bot_id,
        bank_id=bank_id,
        role=role,
        raw_message=text,
        message_sent_time=local_now.isoformat(timespec="seconds"),
        content_hash=content_hash(document_id, role, text, bank_id),
    )


@dataclass(frozen=True)
class SaveResult:
    """一次（批量）写入的结果。

    Attributes:
        rows: 真正新增的记录，已带主键，顺序与传入顺序一致。
        duplicates: 判定为内容重复、被跳过的条数。
        ok: 数据库写入是否成功。为 False 时 ``rows`` 必定为空。

    Note:
        ``ok`` 与 ``rows`` 是两个独立维度：判重跳过是「成功但没新增」，
        不是失败——重复不是故障，不该让调用方以为出了错。
    """

    rows: tuple[RawMessage, ...] = ()
    duplicates: int = 0
    ok: bool = True


class Recorder:
    """把记录写入数据库；失败时仅在首次失败通知一次。

    "只通知一次" 是为了避免 database is locked 这类持续性故障刷屏：
    每句对话会触发两次写入（user 行与 llm 行），逐条提示会成倍放大。
    一旦写入成功，_warned 复位，下次故障可以再次通知。
    """

    def __init__(
        self,
        sql: "SqlModelManager",
        log: Logger,
        on_saved: Callable[[int], None] | None = None,
    ) -> None:
        """初始化。

        Args:
            sql: 提供 insert_raw 的数据库管理器。
            log: 日志对象，通常是 astrbot 的 logger。按对象注入而不是直接
                import astrbot.api，这样本模块仍可在没有宿主的测试里使用。
            on_saved: 写入成功后的回调，参数是正文长度。用来让上层累计字数、
                攒够一批就提前投递，免得死等每日定时。凭据：只有真正
                新增了一行才回调——判重丢弃的行本来就在库里有，不该重复计数。
        """
        self._sql = sql
        self._log = log
        self._on_saved = on_saved
        self._warned = False

    def _notify_saved(self, text_length: int) -> None:
        """把成功写入的正文长度报给上层。

        回调出错只记日志：它属于投递侧的优化，绝不能让「记录已经写进库了」
        这件事因为下游异常而被当成写库失败（那样会误发保存失败提示）。

        Args:
            text_length: 刚落库那条记录的正文长度。
        """
        if self._on_saved is None:
            return
        try:
            self._on_saved(text_length)
        except Exception as e:
            self._log.error(f"记录成功后的回调失败: {e}")

    async def save_many(
        self,
        rows: Sequence[RawMessage],
        notify: Callable[[], Awaitable[None]],
        *,
        trigger_backlog: bool = True,
    ) -> SaveResult:
        """在一个事务里写入多条记录。

        与 ``save()`` 的区别不只是省几次线程跳转：批量写入要么整批进库、
        要么整批失败，不会出现「前两行写进去了、后三行没有」的半批状态，
        调用方才能给出准确的结果文案。

        Args:
            rows: 待落库的记录列表。
            notify: 失败时调用的异步通知回调，只在首次失败时触发。
            trigger_backlog: 是否把新增正文的长度报给 ``on_saved``。那是个
                「攒够字数就投一轮全库积压」的触发器。调用方**紧接着要亲自
                投递这几行**时必须传 False（见 ``proactive_retain``）：否则
                累加器一旦被顶过阈值，后台那轮会先把手头这几行扫走并投一次，
                紧接着调用方又投一次，同一段内容在文档里追加两遍。

        Returns:
            写入结果：新增的行、被判重的条数、以及写库是否成功。
        """
        if not rows:
            return SaveResult(rows=(), duplicates=0, ok=True)

        try:
            # 同步的 Session + commit 不能直接放在事件循环里：
            # 抢不到 sqlite 写锁时会阻塞整个线程（最长 connect_args timeout 秒），
            # 连心跳与其它会话一起停摆，所以移到工作线程执行。
            inserted = await asyncio.to_thread(self._sql.insert_many, list(rows))
        except Exception as e:
            self._log.error(f"批量写入原始记录失败（{len(rows)} 条）: {e}")
            if not self._warned:
                self._warned = True
                # 记录失败对陪伴场景不可接受，必须让用户看见；但只提示第一次。
                await notify()
            return SaveResult(rows=(), duplicates=0, ok=False)

        duplicates = len(rows) - len(inserted)
        self._warned = False

        if not inserted:
            # 同一天同一会话里内容完全相同的消息会被判重丢弃，这是设计行为。
            # 打到 info 是为了实测时能对上"少了几行"，不必怀疑是漏记。
            self._log.info(f"内容重复，跳过写入 {duplicates} 条")
            return SaveResult(rows=(), duplicates=duplicates, ok=True)

        for raw in inserted:
            self._log.info(
                f"已记录 [{raw.role}] {raw.document_id} "
                f"id={raw.id} persona={raw.persona_id or '(空)'} "
                f"len={len(raw.raw_message)}"
            )
        if duplicates:
            self._log.info(f"另有 {duplicates} 条内容重复，跳过写入")

        # 攒字数触发只报一次，报新增正文的总长度而不是逐条报：
        # 下游 note_saved() 本来就是累加器，一次加总与多次累加等价，
        # 但少了几次调用，也不会因为中途异常而只加了一半。
        if trigger_backlog:
            self._notify_saved(sum(len(raw.raw_message) for raw in inserted))
        return SaveResult(rows=tuple(inserted), duplicates=duplicates, ok=True)

    async def save(
        self, raw: RawMessage, notify: Callable[[], Awaitable[None]]
    ) -> bool:
        """写入一条记录。

        Args:
            raw: 待落库的记录。
            notify: 失败时调用的异步通知回调，只在首次失败时触发。

        Returns:
            True 表示写入成功（内容重复也算成功），False 表示失败。
        """
        # 单条也只是长度为 1 的批量，两条路径共用同一套判重与通知逻辑，
        # 免得「单条能判重、批量不能」这类不一致。
        result = await self.save_many([raw], notify)
        return result.ok

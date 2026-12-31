"""把「记录 → 投递 → 召回」编排成插件可用的一个服务对象。

职责边界：

- ``MessageCapture`` 只管把消息变成库里的行（同步侧）。
- ``HindsightSync`` 只管把行投递给远端。
- 本模块负责把它们和配置、定时任务、HTTP 客户端生命周期接起来，
  并对外提供四个动作：``recall_for(text)``、``sync_once()``、
  ``sync_records()``（只投指定的几行）与 ``reconcile_once()``（只对账）。

本模块 import astrbot 仅用于类型注解，实际依赖全部由 main.py 注入。
"""

import asyncio
from collections.abc import Sequence
from datetime import datetime, time, timedelta

from ..db.models.models import RawMessage
from ..hindsight.client import HindsightClient, HindsightError
from ..hindsight.multi_sync import MultiBankSync
from ..hindsight.plugin_config import HindsightConfig
from ..hindsight.sync import SyncOutcome
from .recall import recall_memories

# 每日补投的默认时刻（配置 sync_daily_time 解析失败时使用）。
_DEFAULT_DAILY = time(hour=0, minute=5)

# 启动时确认记忆库存在的超时。客户端默认 30 秒，而这里是 await 的——
# 服务不可达时不能让插件加载挂半分钟。
_ENSURE_BANK_TIMEOUT = 5.0

# 定时任务的兜底间隔：如果算出的等待时间不合理（时钟回拨、配置写错），
# 也不要让任务睡上几天或负值空转。
_MIN_SLEEP = 60.0

# 周期对账的间隔秒数。
#
# 对账和投递是两件正交的事，触发条件不该共用：投递看「攒够多少字」，而对账
# 要看「上一批到底有没有落地」。只靠每日 00:05 的话，服务端早就 completed 的
# 批次会在本地一直卡在「已入队」——用户半夜发完消息、第二天看到 AI 记不住，
# 而库里明明有记录。
#
# 5 分钟是权衡：一轮对账在没有积压时只是一次 SELECT，很便宜；有积压时每条要
# 一次 HTTP 往返，频率再高就不划算。不做成配置项——用户分不清「对账间隔」和
# 「投递阈值」，而这个值对单实例插件足够安全。
_RECONCILE_INTERVAL = 300.0


def parse_daily_time(raw: str) -> time:
    """解析 ``HH:MM`` 形式的每日时刻。

    Args:
        raw: 配置值，例如 ``"00:05"``。

    Returns:
        解析出的 ``time``；格式不合法时返回默认的 00:05 而不是报错——
        一个手滑的配置不应该让整个插件起不来。
    """
    try:
        hour_text, minute_text = str(raw).strip().split(":", 1)
        return time(hour=int(hour_text), minute=int(minute_text))
    except (ValueError, AttributeError):
        return _DEFAULT_DAILY


def seconds_until(target: time, now: datetime | None = None) -> float:
    """算出距离下一次 ``target`` 还有多少秒。

    Args:
        target: 每日的目标时刻（本机时区）。
        now: 当前时刻，测试可注入。

    Returns:
        下次触发前的秒数，恒为正。
    """
    current = now or datetime.now()
    today_target = current.replace(
        hour=target.hour, minute=target.minute, second=0, microsecond=0
    )
    if today_target <= current:
        today_target += timedelta(days=1)
    return (today_target - current).total_seconds()


def format_sync_result(outcome: SyncOutcome) -> str:
    """把一轮同步的结果渲染成给用户看的一句话。

    单独抽成纯函数：手动指令要回复用户，而拼文案这种细节不该混进业务逻辑，
    也方便直接单测（不需要真的连数据库和 Hindsight）。

    Args:
        outcome: ``HindsightSync.run()`` 的返回值。

    Returns:
        一行中文摘要。
    """
    if not outcome.ok:
        return f"❌ 同步失败：{outcome.error}"
    if outcome.messages == 0:
        return "✅ 没有待提交的记录，本地记录已经全部同步过了。"
    return (
        f"✅ 同步完成：{outcome.flushed}/{outcome.messages} 条记录，"
        f"{outcome.batches} 批，{outcome.documents} 个文档。"
    )


class MemoryService:
    """插件的记忆服务：持有 HTTP 客户端、同步器与定时任务。"""

    def __init__(self, config: HindsightConfig, store, log) -> None:
        """初始化。

        Args:
            config: 解析好的插件配置。
            store: 待提交记录的来源，即 ``SqlModelManager``。
            log: 插件专属日志对象。
        """
        self._config = config
        self._log = log
        self._store = store
        # 一个进程一个连接池：retain 与 recall 共用，避免每次请求重新握手。
        self._client = HindsightClient.from_config(
            config.host, config.port, config.token
        )
        self._sync = MultiBankSync(
            store,
            self._client,
            primary_bank_id=config.bank_id,
            max_chars=config.batch_chars,
            log=log,
            user_name=config.user_nickname,
            primary_bot_name=config.llm_nickname,
        )
        self._daily = parse_daily_time(self._config.daily_time)
        self._task: asyncio.Task | None = None
        # 启动后台任务：确认记忆库存在并补投一轮。见 start()。
        self._startup_task: asyncio.Task | None = None
        # 自上次投递以来新落库的正文总字数。攒够 batch_chars 就提前投一次，
        # 免得所有记录都要等每日定时才离开本地库。
        self._pending_chars = 0
        # 后台投递任务：同一时刻只允许一个，否则连发几条消息会并发抢同一批记录。
        self._sync_task: asyncio.Task | None = None
        # 周期对账任务。与投递任务分开，见 _RECONCILE_INTERVAL 的说明。
        self._reconcile_task: asyncio.Task | None = None
        # 三路触发（积压/每日/手动）共用的互斥锁。见 start() 的说明。
        #
        # 注意它必须守的临界区是「读出待投递记录 → 提交 → 标记已入队」，而不是
        # 某一个触发源的入口：只要两个 sync_once() 交错跑进 submit()，双方都会
        # 读到同一批 flushed=0 的行，各自生成不同的 operation_id 交上去，
        # 同一段对话就在文档末尾被 append 了两遍。只挡后台任务挡不住另外两路。
        self._sync_lock = asyncio.Lock()

    @property
    def config(self) -> HindsightConfig:
        """返回解析后的只读配置，供控制台等只读消费者使用。"""
        return self._config

    @property
    def client(self) -> HindsightClient:
        """返回插件共享的 Hindsight 客户端。"""
        return self._client

    async def start(self) -> None:
        """启动每日补投与周期对账，并把建库确认和启动补投放到后台。"""
        if self._task is not None:
            return
        # 建库确认与启动补投都要访问远端，不能在这里 await：Hindsight 未启动时
        # 最坏会阻塞插件加载约 45 秒。放到后台任务里，异常由任务自己记日志。
        self._startup_task = asyncio.create_task(self._startup_sync())
        self._task = asyncio.create_task(self._daily_loop())
        self._reconcile_task = asyncio.create_task(self._reconcile_loop())
        # 把两个称呼也打出来：它们会写进 Hindsight 的对话文本，配错了只有从
        # 抽取出的事实里才看得出来，启动日志是最省事的核对点。
        user_name = self._config.user_nickname or "（沿用记录值）"
        bot_name = self._config.llm_nickname or "（沿用记录值）"
        self._log.info(
            f"Hindsight 记忆服务已启动：{self._client.base_url} "
            f"bank={self._config.bank_id} 每批≤{self._config.batch_chars} 字 "
            f"称呼：用户={user_name} / AI={bot_name}"
            f"{'（已配置 Token）' if self._client.token_present else '（未配置 Token）'}"
        )

    async def _startup_sync(self) -> None:
        """后台确认记忆库存在并补投一轮，异常只记日志。

        顺序不能反：先确认库存在再补投，否则首批可能撞上库缺失。
        """
        try:
            # 写入与召回共用同一个库，库不存在时召回会兜底建库，但那是
            # 「每轮对话前先召回」这条正常路径；召回超时或服务短暂不可达时
            # 这一轮不会建库，紧接着的首次投递就可能撞上库缺失。放在这里是
            # 一次性、幂等的，不占任何请求路径。
            await self._ensure_banks()
            # 启动后立刻补一轮完整同步。停机期间服务端可能已经跑完了在途
            # 批次，而本地还是「已入队」——这段漂移只有对账能消除。不在这里
            # 补的话，最近一次结论要等到下一个 00:05（甚至更晚），中间用户
            # 会发现 AI「记不住刚才说的话」。
            await self.sync_once(trigger="启动补投")
        except asyncio.CancelledError:
            raise
        except Exception as e:
            self._log.error(f"启动补投异常: {e}")

    async def _known_banks(self) -> list[str]:
        """Return the legacy base bank plus every bank that may be active."""
        banks = {self._config.bank_id}
        list_banks = getattr(self._store, "list_sync_bank_ids", None)
        if not callable(list_banks):
            list_banks = getattr(self._store, "list_bank_ids", None)
        if callable(list_banks):
            try:
                values = await asyncio.to_thread(list_banks)
                banks.update(str(value) for value in values if value)
            except Exception as exc:
                self._log.warning(f"读取可同步记忆库列表失败，仅检查主库: {exc}")
        return sorted(banks)

    async def _ensure_banks(self) -> None:
        """Ensure every known AI bank exists before normal traffic arrives."""
        for bank_id in await self._known_banks():
            await self._ensure_bank(bank_id)

    async def _ensure_bank(self, bank_id: str | None = None) -> bool:
        """确认记忆库存在，不存在就按默认配置建一个。

        失败只记日志、返回 False：插件的主要职责是记录对话，远端此刻不可达
        不应该阻止它启动——记录会留在本地，恢复后由每日补投或积压触发补上。

        Returns:
            库已确认存在（或刚建好）时为 True；无法确认时为 False。
        """
        wanted_bank = bank_id or self._config.bank_id
        try:
            created = await asyncio.wait_for(
                self._client.ensure_bank(wanted_bank),
                timeout=_ENSURE_BANK_TIMEOUT,
            )
        except TimeoutError:
            self._log.warning(
                f"启动时确认记忆库超时（{_ENSURE_BANK_TIMEOUT:.0f}s），"
                "稍后由召回或投递时补建"
            )
            return False
        except HindsightError as e:
            self._log.warning(f"启动时无法确认记忆库：{e}")
            return False
        if created:
            self._log.info(f"记忆库 {wanted_bank!r} 不存在，已按默认配置创建")
        return True

    async def stop(self) -> None:
        """取消定时任务、后台投递任务并关闭连接池。

        这些任务都已经自己兜住异常，正常不会带异常结束；这里仍再吞一次
        ``Exception``：任务是 await 出来的，万一它因为别的意外死掉，
        ``await`` 会把那个异常重新抛进 ``terminate()``，而卸载阶段的报错
        既没人处理、也掩盖了真正的原因。
        """
        for name, attr in (
            ("启动补投任务", "_startup_task"),
            ("后台投递任务", "_sync_task"),
            ("周期对账任务", "_reconcile_task"),
            ("每日补投任务", "_task"),
        ):
            task = getattr(self, attr)
            if task is None:
                continue
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                # 主动取消不是异常，吞掉即可。
                pass
            except Exception as e:
                self._log.error(f"{name}结束时异常: {e}")
            setattr(self, attr, None)
        await self._client.aclose()

    def note_saved(self, text_length: int) -> None:
        """累计新落库的正文长度，攒够一批就在后台提前投递。

        由 ``Recorder`` 在**真正新增了一行**之后回调（判重丢弃的行不计数）。
        这里必须是同步方法：调用方是同步的成功分支，不方便再往外传协程。

        Args:
            text_length: 刚落库那条记录的正文长度。
        """
        self._pending_chars += max(0, int(text_length))
        if self._pending_chars < self._config.batch_chars:
            return
        self._start_background_sync()

    def _start_background_sync(self) -> None:
        """起一个后台投递任务；已有任务在跑时不再重复起。

        并发投递会撞上同一批 ``flushed=0`` 的记录：两边都读到它、都提交一次，
        结果是远端重复。所以同一时刻只允许一个后台任务。
        """
        if self._sync_task is not None and not self._sync_task.done():
            self._log.debug("积压已达阈值，但上一轮后台同步仍在进行，跳过本次触发")
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            # 没有运行中的事件循环（例如同步上下文里被误调用）：不该在这里报错，
            # 记录还在库里，每日补投会兜住。
            self._log.debug("当前没有运行中的事件循环，跳过积压触发")
            return
        # 先把计数清零：这一轮投的是此刻之前的积压，投递期间新写入的
        # 记录会重新累计，避免同一批内容被反复触发。
        self._pending_chars = 0
        self._sync_task = loop.create_task(self._run_background_sync())

    async def _run_background_sync(self) -> None:
        """后台投递一轮，异常只记日志。

        记录已经安全落在本地库里，所以后台失败不该往上抛：没有人 await 这个任务，
        抛出去只会变成 "Task exception was never retrieved" 噪声。
        """
        try:
            await self.sync_once(trigger="积压触发")
        except asyncio.CancelledError:
            # 插件卸载时的正常取消，交回给 stop() 处理。
            raise
        except Exception as e:
            self._log.error(f"后台同步失败: {e}")

    async def _reconcile_loop(self) -> None:
        """每隔 ``_RECONCILE_INTERVAL`` 秒回查一次没结论的批次。

        只对账、不投递：这两件事的触发条件本来就不同——投递看「攒够多少字」，
        对账看「上一批到底落地没有」。混在一起的结果是，攒不够字的时候连对账
        都不跑，服务端早就 completed 的批次会在本地一直卡着。

        循环体必须自己兜住异常，理由与 ``_daily_loop`` 相同：这个任务没有人会
        重启，穿透一次就永久停摆。
        """
        while True:
            try:
                await asyncio.sleep(_RECONCILE_INTERVAL)
                await self.reconcile_once(trigger="周期对账")
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self._log.error(f"周期对账异常，本轮跳过，稍后重试: {e}")

    async def _daily_loop(self) -> None:
        """每天在配置的时刻补投一次未提交的记录。

        循环体必须自己兜住异常：``while True`` 一旦被穿透就永久停摆，而这个
        任务没有任何人会去重启它——插件看起来还在正常记录，只是再也不投递，
        几天后才从「远端没有新记忆」里发现。所以这里捕获所有异常、记日志，
        让循环活到下一次。
        """
        while True:
            try:
                delay = seconds_until(self._daily)
                # 防御：配置里若写了非法时刻导致等待过久，也不该整轮静默。
                await asyncio.sleep(max(_MIN_SLEEP, delay))
                await self.sync_once(trigger="每日补投")
            except asyncio.CancelledError:
                raise
            except Exception as e:
                # 记 error 而不是让任务死掉：这个任务不会有人重启，穿透一次
                # 就是永久停摆。失败后先歇一分钟再进下一轮，避免异常来自
                # 配置本身时变成忙循环刷日志。
                self._log.error(f"每日补投异常，本轮跳过，稍后重试: {e}")
                await asyncio.sleep(_MIN_SLEEP)

    async def reconcile_once(self, *, trigger: str = "对账") -> SyncOutcome:
        """只回查在途批次的状态，不投递任何新内容。

        与 ``sync_once()`` 拆开是必要的一步：投递的触发条件是「攒够了字数」，
        对账的触发条件却是「过了多久」。合成一个入口时，写了几条短消息的用户
        永远等不到一次对账，服务端已经 completed、本地还停在「已入队」。

        Args:
            trigger: 触发来源，仅用于日志。

        Returns:
            只含对账计数的摘要；失败时 ``error`` 非空而不抛异常。

        Note:
            与 ``sync_once()`` / ``sync_records()`` 共用同一把锁。``reconcile()``
            里的撤回操作会把行写回待投递状态，此时若有别的轮次正在读
            ``flushed=0`` 的快照，就会读到「放回了一半」的集合。锁之间不嵌套
            （``reconcile()`` 自己不取锁），不会死锁。
        """
        async with self._sync_lock:
            try:
                outcome = await self._sync.reconcile()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self._log.error(f"{trigger}异常: {e}")
                return SyncOutcome(error=str(e))
        touched = outcome.completed or outcome.retried or outcome.released
        if not touched:
            # 没有在途批次时这里每 5 分钟就会跑一次，别刷 info 把日志淹了。
            self._log.debug(f"{trigger}：没有需要确认的批次")
            return outcome
        self._log.info(
            f"{trigger}完成：确认落地 {outcome.completed} 批，"
            f"重新排队 {outcome.retried} 批，退回待投递 {outcome.released} 批"
        )
        return outcome

    async def sync_once(self, *, trigger: str = "手动") -> SyncOutcome:
        """执行一轮投递，失败只记日志不抛。

        调用方包括每日循环、手动指令和积压触发，三者都不适合处理异常：
        每日循环被穿透就停摆，手动指令会让 AstrBot 回一句「插件出现异常」，
        积压触发则是无人 await 的后台任务。所以这里把异常也收成结果对象。

        三路触发共用同一把锁：整轮（对账 + 投递 + 标记）必须串行。串在
        ``sync_once()`` 这一层而不是各触发源的入口，是因为要排除的不只是
        「两个后台任务同时跑」，而是任意两轮的交错——每日补投撞上手动指令
        同样会各自读出一份 ``flushed=0`` 的快照。

        Args:
            trigger: 触发来源，仅用于日志，便于区分定时补投与手动触发。

        Returns:
            本轮的结果摘要。调用方（例如手动指令）可以据此告诉用户投了多少条；
            失败时 ``error`` 非空而不抛异常——投递失败不该让指令本身报错。
        """
        async with self._sync_lock:
            return await self._sync_once_locked(trigger=trigger)

    async def _sync_once_locked(self, *, trigger: str) -> SyncOutcome:
        """``sync_once()`` 的实体，调用前必须已持有 ``_sync_lock``。

        Args:
            trigger: 触发来源，仅用于日志。

        Returns:
            本轮的结果摘要。
        """
        try:
            outcome = await self._sync.run()
        except asyncio.CancelledError:
            raise
        except Exception as e:
            # run() 自己已经兜了一层，这里是第二道保险：万一将来有人往里加
            # 新的存储调用而忘了处理，也不至于把上层拖垮。
            self._log.error(f"{trigger}同步异常: {e}")
            return SyncOutcome(error=str(e))
        if not outcome.ok:
            self._log.warning(f"{trigger}同步中断：{outcome.error}")
            return outcome
        if outcome.messages == 0:
            self._log.debug(f"{trigger}：没有待提交的记录")
            return outcome
        self._log.info(
            f"{trigger}同步完成：{outcome.flushed}/{outcome.messages} 条，"
            f"{outcome.batches} 批，{outcome.documents} 个文档"
        )
        return outcome

    async def sync_records(
        self, records: Sequence[RawMessage], *, trigger: str = "主动写入"
    ) -> SyncOutcome:
        """只投递指定的这些记录，不扫库、不对账。

        给主动写入用：模型说「我刚记下这几句」，就应该只送这几句，而不是
        顺手把库里所有积压一起投出去、更不该替别人的旧批次回查状态。

        Args:
            records: 待投递的记录，通常是刚刚写入的那几行。
            trigger: 触发来源，仅用于日志。

        Returns:
            投递阶段的结果摘要；失败时 ``error`` 非空而不抛异常。

        Note:
            必须持有与 ``sync_once()`` 同一把锁。否则后台的积压投递可能恰好
            把同样这几行取走并标成「已入队」，两边各生成一个 ``operation_id``，
            ``append`` 语义下服务端不会去重，文档里就多出一份。
        """
        if not records:
            return SyncOutcome()
        async with self._sync_lock:
            try:
                outcome = await self._sync.submit_records(records)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self._log.error(f"{trigger}投递异常: {e}")
                return SyncOutcome(error=str(e))
        if not outcome.ok:
            self._log.warning(f"{trigger}投递中断：{outcome.error}")
        elif outcome.flushed:
            self._log.info(
                f"{trigger}投递完成：{outcome.flushed}/{outcome.messages} 条，"
                f"{outcome.batches} 批，{outcome.documents} 个文档"
            )
        return outcome

    async def recall_for(self, text: str, *, bank_id: str | None = None) -> str:
        """按用户这一轮的消息召回记忆文本。

        Args:
            text: 用户消息正文。
            bank_id: 当前 AI 的记忆库；不传则回退到旧主库。

        Returns:
            可注入本轮用户消息的文本；没有记忆时为空串。
        """
        return await recall_memories(
            self._client,
            bank_id or self._config.bank_id,
            text,
            self._config.recall_quantity,
            self._log,
            max_tokens=self._config.recall_max_tokens,
        )

"""把插件配置字典解析成强类型对象。

自定义 ``config.json`` 与历史的 AstrBot 插件配置共用同一套键名，值可能缺失、
类型也可能被手改成字符串（用户手工改 JSON 时填错）。本模块是唯一读取这些键
的地方，其它模块只拿解析好的对象，避免同一个键名散落在多处、改一处漏一处。

本模块不 import astrbot，便于在没有宿主的环境里测试。
"""

from collections.abc import Mapping
from dataclasses import dataclass

# 升级前共享记忆库的默认标识；新 AI 首次出现时会各自生成一个 UUIDv7 库。
# 留空会拼出 ``/v1/default/banks//memories``，服务端一律 404，所以给个默认值。
DEFAULT_BANK_ID = "01a1c652-f619-77c9-87ab-ad9d71a5c910"

# 配置项缺失或非法时按这里的值兜底，与写入自定义配置文件的默认值一致。
_DEFAULT_HOST = "localhost"
_DEFAULT_PORT = 8888
_DEFAULT_BATCH_CHARS = 5000
_DEFAULT_RECALL_QUANTITY = 10
_DEFAULT_RECALL_TOKENS = 1500
_DEFAULT_DAILY_TIME = "00:05"

# 上限只做保护：表单会限制范围，但仍可能被手工改 JSON 或直接调接口绕过。
_MAX_BATCH_CHARS = 50000
_MAX_RECALL_QUANTITY = 30
_MIN_RECALL_TOKENS = 200
_MAX_RECALL_TOKENS = 4000


def _as_int(value, default: int, *, minimum: int, maximum: int) -> int:
    """把配置值转成整数并夹到区间内。

    Args:
        value: 配置里的原始值。
        default: 转换失败时用的值。
        minimum: 允许的最小值（含）。
        maximum: 允许的最大值（含）。

    Returns:
        夹紧后的整数。
    """
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(minimum, min(maximum, number))


def clean_nickname(value: object) -> str:
    """清洗一个自定义称呼：压掉换行与连续空白。

    换行必须清掉，这不是洁癖：Hindsight 把提交的正文按行解析成
    ``Name (timestamp): text``，称呼里一旦含换行，它后面那一行就没有说话人，
    整篇文档的归属都会错位——这比丢几个空格严重得多。

    Args:
        value: 配置里的原始值，可能是 None、数字或带空白的字符串。

    Returns:
        折成单行的字符串；清洗后为空则返回空串（调用方据此回退到数据库值）。
    """
    # 不用 replace("\n", " ")：split() 无参数时按任意空白切分，\r\n、制表符、
    # 全角空格都能一并处理，顺带把「连续多个空格」归一成一个。
    return " ".join(str(value or "").split())


@dataclass(frozen=True)
class HindsightConfig:
    """插件运行时需要的全部外部配置。

    Attributes:
        host: Hindsight 服务地址，可能已含 scheme 或端口。
        port: 服务端口。
        token: 鉴权 Token，空串表示服务端未开启鉴权。
        batch_chars: 单批提交的字符上限。
        bank_id: 记忆库标识。
        recall_quantity: 每次对话注入上下文的记忆条数**上限**。
        recall_max_tokens: 注入的记忆正文总 token 预算，由服务端截断。
        daily_time: 每日补投时刻，``HH:MM`` 形式。
        user_nickname: 旧版全局用户称呼；仅用于升级迁移和无主旧记录，机器人称呼在 AIProfile 中。
        llm_nickname: 旧版全局 AI 称呼；仅用于升级迁移和无主旧记录，机器人称呼在 AIProfile 中。
    """

    host: str = _DEFAULT_HOST
    port: int = _DEFAULT_PORT
    token: str = ""
    batch_chars: int = _DEFAULT_BATCH_CHARS
    bank_id: str = DEFAULT_BANK_ID
    recall_quantity: int = _DEFAULT_RECALL_QUANTITY
    recall_max_tokens: int = _DEFAULT_RECALL_TOKENS
    daily_time: str = _DEFAULT_DAILY_TIME
    user_nickname: str = ""
    llm_nickname: str = ""

    @classmethod
    def from_mapping(cls, config: Mapping | None) -> "HindsightConfig":
        """从配置字典构造。

        Args:
            config: 自定义 ``config.json`` 或历史 AstrBot 插件配置的内容，可为 None。

        Returns:
            解析后的配置对象；任何一项缺失或非法都退回默认值。
        """
        data = config or {}
        host = str(data.get("hindsight_host") or _DEFAULT_HOST).strip()
        token = str(data.get("hindsight_token") or "").strip()
        bank_id = str(data.get("hindsight_bank_id") or DEFAULT_BANK_ID).strip()
        return cls(
            host=host or _DEFAULT_HOST,
            port=_as_int(
                data.get("hindsight_port"), _DEFAULT_PORT, minimum=1, maximum=65535
            ),
            token=token,
            bank_id=bank_id or DEFAULT_BANK_ID,
            batch_chars=_as_int(
                data.get("sync_batch_chars"),
                _DEFAULT_BATCH_CHARS,
                minimum=1,
                maximum=_MAX_BATCH_CHARS,
            ),
            recall_quantity=_as_int(
                data.get("recall_memory_quantity"),
                _DEFAULT_RECALL_QUANTITY,
                minimum=1,
                maximum=_MAX_RECALL_QUANTITY,
            ),
            recall_max_tokens=_as_int(
                data.get("recall_max_tokens"),
                _DEFAULT_RECALL_TOKENS,
                minimum=_MIN_RECALL_TOKENS,
                maximum=_MAX_RECALL_TOKENS,
            ),
            daily_time=str(data.get("sync_daily_time") or _DEFAULT_DAILY_TIME).strip()
            or _DEFAULT_DAILY_TIME,
            user_nickname=clean_nickname(data.get("user_nickname")),
            llm_nickname=clean_nickname(data.get("llm_nickname")),
        )

    def to_mapping(self) -> dict:
        """转回自定义 ``config.json`` 使用的规范字典。

        Returns:
            包含全部配置键的字典，键名与历史 AstrBot 插件配置一致。
        """
        return {
            "hindsight_host": self.host,
            "hindsight_port": self.port,
            "hindsight_token": self.token,
            "hindsight_bank_id": self.bank_id,
            "sync_batch_chars": self.batch_chars,
            "sync_daily_time": self.daily_time,
            "recall_memory_quantity": self.recall_quantity,
            "recall_max_tokens": self.recall_max_tokens,
            "user_nickname": self.user_nickname,
            "llm_nickname": self.llm_nickname,
        }

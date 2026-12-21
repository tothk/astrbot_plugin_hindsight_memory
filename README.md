# Hindsight 记忆储存

> 原封不动地记录每一句私聊对话，再交给 [Hindsight](https://hindsight.vectorize.io) 沉淀成长期记忆，让 AI 真正记得你。

AstrBot 插件。原始层把每句话逐条写入本地 SQLite；记忆层把攒够一批的对话异步提交给 Hindsight，抽取事实并建立图谱，在后续对话前召回相关记忆注入用户消息。

## 适用与限制

- **只支持一对一私聊**：只记录 `FRIEND_MESSAGE`，群聊消息不入库，群聊调用记忆工具会被拒绝。
- **暂不隔离多用户**：写入与召回共用同一个 `bank_id`，服务多个互不相识的用户时，一人的记忆可能出现在另一人的对话里。
- **写入是异步的**：刚说的话不会立刻被记起，服务端抽取通常需要 80–100 秒。
- **依赖 Hindsight 服务**：可自托管（Docker 即可）；原始记录只存在本地 SQLite。
- **会话身份取自 `umo`**：不同平台算不同会话，不能自动打通。

## 工作原理

```
私聊消息 ──▶ 本地 SQLite ──▶ 攒够字数 / 定时触发 ──▶ 异步投递 Hindsight
                  │                                      │
                  │                                 抽取事实、建立图谱
                  │                                      │
                  └──── 下一轮对话前召回 observation ◀─────┘
                                 │
                       注入用户消息（临时内容，不入历史）
```

记录、投递、召回各自独立：记录失败会提示用户；投递失败留待下一轮重试；召回失败就当这一轮没有记忆。

## 功能特性

**记录**

- 原文入库，按天归档（`document_id` 为 `日期:平台:消息类型:会话ID`）；图片、表情等以占位符保留。
- 指令与被唤醒前缀触发的消息不入库；用户中途打断产生的占位回复不入库。
- 按 `document_id + role + 正文` 的 SHA-256 去重。代价是同一会话同一天里两段完全相同的正文只保留第一条。
- 写库失败不静默，同一故障只提示一次，恢复后自动复位。

**记忆**

- 异步投递，三态追踪：`待投递 → 已入队 → 已确认`。
- `operation_id` 本地生成且提交前落库，作为幂等键；超时或重启后可用同一个 id 查询、确认或重投。
- 五路触发：启动时后台确认建库并补投一轮（不阻塞插件加载）、攒够 `sync_batch_chars` 字后台投递、每 5 分钟周期对账、每日 `sync_daily_time` 补投、`/hindsight_sync` 手动投递。
- 对账按 id 游标分页遍历全部待对账批次；失败批次的 retry 使用 10 秒独立超时，遇到连接类错误直接结束本轮，避免大批次逐个超时。
- 只向服务端请求 `observation` 类型，并在检索阶段过滤；召回同时受条数上限和 token 预算约束。
- 昵称中的换行和冒号会被清洗，避免伪造其他发言人。

**主动记忆（LLM 工具）**

- `proactive_recall`：让模型在自动召回之外补充检索记忆。
- `proactive_retain`：让模型把值得立刻记住的内容整理后落库，并只投递刚写入的行。
- 两个工具仅在一对一私聊中可用，群聊调用直接返回拒绝文案。

## 安装

**前置**：AstrBot 4.29.3 及以上；可访问的 Hindsight 服务；Python 3.10+。

1. 把插件放到 `<AstrBot 根目录>/data/plugins/`，目录名必须为 `astrbot_plugin_hindsight_memory`（zip 解压带的 `-main` 后缀要去掉）。
2. 在 AstrBot 面板启用插件。
3. 配置 Hindsight 地址与端口（API 默认 `8888`，`9999` 是它的 Web 控制台）。
4. 私聊机器人发一句话，日志出现「已记录 [user] …」即记录正常。
5. 发送 `/hindsight_sync`，日志出现「✅ 同步完成：N/N 条记录」即投递正常；稍等片刻再对话即可看到召回日志。

## 配置项

| 配置项 | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `hindsight_host` | string | `localhost` | Hindsight 服务地址 |
| `hindsight_port` | int | `8888` | Hindsight API 端口（不是控制台端口） |
| `hindsight_token` | string | 空 | 可选鉴权 Token；留空时不发送 `Authorization` 头 |
| `hindsight_bank_id` | string | `01a1c652-f619-77c9-87ab-ad9d71a5c910` | 写入与召回共用的记忆库；服务端已有数据时必须填一致 |
| `sync_batch_chars` | int | `5000` | 单批字符上限，也是提前投递的字数阈值 |
| `sync_daily_time` | string | `00:05` | 每日补投时刻，`HH:MM`，按本机时区 |
| `recall_memory_quantity` | int | `10` | 每轮注入的记忆条数上限 |
| `recall_max_tokens` | int | `1500` | 每轮注入的记忆 token 预算，由服务端按分词器截断 |
| `user_nickname` | string | 空 | 记忆里用户的称呼；平台只给数字 id 时务必填写 |
| `llm_nickname` | string | 空 | 记忆里 AI 的称呼；留空则用人格名 |

`recall_memory_quantity` 与 `recall_max_tokens` 是两道独立闸门，先到者为准：前者本地计数，后者由服务端精确截断。默认 10 条 / 1500 token 是陪伴场景的起点。服务端存在兜底：若某条记忆放不进剩余预算会换更短的，一条都装不下时仍返回排名第一的那条，因此 token 预算不是绝对硬顶。

`user_nickname` / `llm_nickname`：Hindsight 靠 `名字 (时间): 内容` 识别说话人；传入 `10001` 这类数字串会让实体退化成 `user`，人格化事实难以建立。

## 指令

| 指令 | 说明 |
| --- | --- |
| `/hindsight_sync` | 立刻提交本地待投递记录，并回复投递结果 |

## 数据存储

原始记录：`<AstrBot 根目录>/data/plugin_data/astrbot_plugin_hindsight_memory/db/sqlite/raw_message.db`

核心字段：`id`、`record_date`（本机时区日期）、`document_id`、`sender_id` / `sender_name`、`persona_id`、`role`（`user` / `llm`）、`raw_message`、`message_sent_time`、`content_hash`、`flushed`（`0` 待投递 / `1` 已入队 / `2` 已确认）、`operation_id`（提交批次归属）。

首次使用带批次归属的版本时会自动迁移表结构（`PRAGMA user_version` 1 → 2）：增加 `operation_id` 列，并把升级瞬间仍在途的批次整体退回待投递；下一轮会重投一次，文档末尾可能多出一段重复内容。

SQLite 开启 WAL 模式，备份时需把 `raw_message.db-wal`、`raw_message.db-shm` 一起拷贝，或先执行 `PRAGMA wal_checkpoint(TRUNCATE)`。记忆本体存在 Hindsight 服务端。

## 故障排查

| 现象 | 排查方向 |
| --- | --- |
| 日志没有「已记录」 | 确认是私聊；插件不记录群聊 |
| 「⚠️ 本条对话记录保存失败」 | 数据库被占用或磁盘满，查看日志异常 |
| `/hindsight_sync` 报超时 | 服务过载或网络不通，先检查 `<host>:<port>/health` |
| `/hindsight_sync` 报 HTTP 404 | `hindsight_bank_id` 填错，或库尚未创建（插件会自动创建） |
| 一直「本轮没有命中记忆」 | 记录尚未投递成功或库为空，先执行 `/hindsight_sync` |
| 召回的记忆是英文的 | 服务端抽取模型倾向；给 bank 设置 `retain_mission` 可改中文，见 [docs/hindsight-api.md 8.7 节](docs/hindsight-api.md#87-记忆事实为什么是英文的怎么改成中文) |
| 记忆里的名字是 `user` | 配置 `user_nickname`，或确认平台能提供真实昵称 |

## 开发与测试

测试必须在 AstrBot 源码环境中运行：插件位于 `<AstrBot 源码根>/data/plugins/` 下（`test/conftest.py` 通过相对路径把宿主 `astrbot` 加入 `sys.path`），并使用激活了宿主依赖的虚拟环境。

```bash
pip install -r data/plugins/astrbot_plugin_hindsight_memory/requirements-dev.txt
python -m pytest data/plugins/astrbot_plugin_hindsight_memory -q
```

测试不连接真实服务：HTTP 由 `httpx.MockTransport` 拦截，SQLite 使用临时目录，全部跑完约需 10 秒。

## 相关文档

- [docs/hindsight-api.md](docs/hindsight-api.md)：Hindsight HTTP API 中文文档及本项目对接说明
- [CHANGELOG.md](CHANGELOG.md)：版本变更记录
- [CONTRIBUTING.md](CONTRIBUTING.md)：提交信息规范与开发约定

## 隐私与数据安全

- 原始对话仅保存在本机 SQLite，不上传第三方；建议与 AstrBot 配置、人格设定一起备份。
- 抽取事实时会发送到 Hindsight 服务（若配置了第三方 LLM，也由你自行确认可信度）。
- 卸载插件不会删除 `data/plugin_data/astrbot_plugin_hindsight_memory/`；彻底清除需手动删除该目录及服务端对应 bank。

## 许可

[AGPL-3.0](LICENSE)

# Hindsight 记忆储存

> 原封不动地记录每一句私聊对话，再交给 [Hindsight](https://hindsight.vectorize.io) 沉淀成长期记忆，让 AI 真正记得你。

AstrBot 插件。原始层把每句话逐条写入本地 SQLite；记忆层把攒够一批的对话异步提交给 Hindsight，抽取事实并建立图谱，在后续对话前召回相关记忆注入用户消息。每个机器人账号使用独立的记忆库，可在 WebUI 的记忆控制台查看记录、同步状态并配置记忆库。

## 适用与限制

- **记录范围仅限真实私聊消息**：只记录 `FRIEND_MESSAGE`；群聊、定时任务、后台任务和插件唤醒事件都不入库，群聊调用记忆工具会被拒绝。
- **记忆库按机器人账号隔离，不按用户隔离**：同一个机器人账号（平台实例 + 机器人账号 ID）下的所有私聊用户共用一个记忆库；服务多个互不相识的用户时仍可能串记忆。人格不参与记忆库归属，切换人格不会更换记忆库。
- **新机器人账号需要确认记忆库**：首次出现时只在本机记录，在记忆控制台保存该机器人的记忆库后才开始投递与召回。升级前的旧记录继续使用 `hindsight_bank_id` 指向的旧共享库。
- **写入是异步的**：刚说的话不会立刻被记起，服务端抽取通常需要 80–100 秒。
- **依赖 Hindsight 服务**：可自托管（Docker 即可）；原始记录只存在本地 SQLite。
- **会话身份取自 `umo`**：不同平台算不同会话，不能自动打通。

## 工作原理

```
私聊消息 ──▶ 本地 SQLite ──▶ 攒够字数 / 定时触发 ──▶ 异步投递对应记忆库
                  │                                      │
                  │                                 抽取事实、建立图谱
                  │                                      │
                  └──── 下一轮对话前召回 observation ◀─────┘
                                 │
                       注入用户消息（临时内容，不入历史）
```

记忆库由机器人账号唯一确定；未确认记忆库时只在本机暂存，不投递也不召回。记录、投递、召回各自独立：记录失败会提示用户；投递失败留待下一轮重试；召回失败就当这一轮没有记忆。

## 功能特性

**记录**

- 原文入库，按天归档（`document_id` 为 `日期:平台:消息类型:会话ID`）；图片、表情等以占位符保留。
- 指令与被唤醒前缀触发的消息不入库；用户中途打断产生的占位回复不入库。
- AstrBot 主动唤醒事件（定时任务、后台任务、插件唤醒）不入库，也不会创建机器人档案；`proactive_retain` 对这类事件同样拒绝写入。
- 在同一记忆库内按 `document_id + role + 正文` 的 SHA-256 去重。代价是同一会话同一天里两段完全相同的正文只保留第一条。
- 写库失败不静默，同一故障只提示一次，恢复后自动复位。

**记忆**

- **按机器人账号隔离**：每个机器人账号一个记忆库，首次出现时生成 UUIDv7 记忆库 ID；人格只作为对话元数据，不参与记忆库归属。
- **QQ 官方机器人身份稳定**：`qq_official` / `qq_official_webhook` 统一以平台实例 ID 作为机器人身份，不再受消息里多变的 `self_id` 影响。
- **未确认记忆库先暂存**：新机器人账号的消息先留在本地，不投递、不召回；在控制台保存记忆库后，待投递记录归入该库并开始同步。
- **切换记忆库**：只迁移待投递记录，已同步历史留在旧库；目标库已有相同内容时不会重复保留待投递记录。
- **旧记录兼容**：升级前 `ai_id` 为空的记录和批次继续使用 `hindsight_bank_id` 指向的旧共享库，不会分配给某个新机器人。
- 异步投递，三态追踪：`待投递 → 已入队 → 已确认`。
- `operation_id` 本地生成且提交前落库，作为幂等键；超时或重启后可用同一个 id 查询、确认或重投。
- 五路触发：启动时后台确认建库并补投一轮（不阻塞插件加载）、攒够 `sync_batch_chars` 字后台投递、每 5 分钟周期对账、每日 `sync_daily_time` 补投、`/hindsight_sync` 手动投递。
- 对账按 id 游标分页遍历全部待对账批次；失败批次的 retry 使用 10 秒独立超时，遇到连接类错误直接结束本轮，避免大批次逐个超时。
- 多个记忆库逐一同步；单个库失败不会阻断其他机器人，错误信息会汇总返回。
- 只向服务端请求 `observation` 类型，并在检索阶段过滤；召回同时受条数上限和 token 预算约束。
- **称呼按机器人保存**：每个机器人可在设置中配置用户称呼和 AI 称呼；投递与最近记录展示使用该机器人的称呼，留空沿用对话记录中的昵称。
- 昵称中的换行和冒号会被清洗，避免伪造其他发言人。

**主动记忆（LLM 工具）**

- `proactive_recall`：让模型在自动召回之外补充检索记忆。
- `proactive_retain`：让模型把值得立刻记住的内容整理后落库，并只投递刚写入的行。
- 两个工具仅在一对一私聊中可用，群聊调用直接返回拒绝文案；主动唤醒事件（定时任务、后台任务、插件唤醒）中的 `proactive_retain` 也会被拒绝写入。

**记忆控制台**

- 入口：AstrBot WebUI → 插件 → Hindsight 记忆储存 → 记忆控制台。
- 顶部四张卡片展示 Hindsight 连接、当前机器人记忆库、本地记录统计与在途同步批次；当前机器人记忆库卡片跟随顶部机器人选择器更新，并可直接打开该机器人的设置。
- 最近记录支持按机器人、投递状态筛选、分页和刷新；刷新按钮位于机器人筛选左侧，会同步刷新总览、记录与机器人目录。
- 顶部刷新按钮会同时检查 AstrBot 的平台配置文件 `data/cmd_config.json`（JSON 结构、平台条目、非法或重复的平台实例 ID、重复的 QQ 官方 `appid` 等），问题通过提示条显示，检查过程只读。
- 设置面板可修改连接、同步、召回；机器人记忆库页签支持按机器人确认、修改、随机生成 UUIDv7、选择沿用旧共享库，并分别保存用户称呼与 AI 称呼。
- Token 不会回显；留空保存表示保持原值。界面支持中英文。

## 安装

**前置**：AstrBot 4.30.0 及以上（低于 5）；可访问的 Hindsight 服务；Python 3.12+。

1. 把插件放到 `<AstrBot 根目录>/data/plugins/`，目录名必须为 `astrbot_plugin_hindsight_memory`（zip 解压带的 `-main` 后缀要去掉）。
2. 在 AstrBot 面板启用插件。
3. 打开 AstrBot WebUI → 插件 → Hindsight 记忆储存 → 记忆控制台 → 设置，填写 Hindsight 地址、端口和 Token（API 默认 `8888`，`9999` 是它的 Web 控制台）。
4. 在控制台顶部选择机器人，打开设置，在同一弹窗的机器人记忆库页签中保存记忆库 ID；可以「随机生成」新的 UUIDv7，或选择「使用旧共享库」沿用升级前的记忆。还可以填写该机器人专属的用户称呼与 AI 称呼。如果顶部下拉里还没有机器人，先私聊发一句话再刷新。
5. 私聊机器人发一句话，日志出现「已记录 [user] …」即记录正常。
6. 发送 `/hindsight_sync`，或在控制台点击「立即同步」，日志出现「✅ 同步完成：N/N 条记录」即投递正常；稍等片刻再对话即可看到召回日志。

## 配置项

实际配置保存在 `<AstrBot 根目录>/data/plugin_data/astrbot_plugin_hindsight_memory/config/config.json`，请在记忆控制台的「设置」中修改。AstrBot 插件配置页在迁移后只显示提示，不再承载实际配置。

| 配置项 | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `hindsight_host` | string | `localhost` | Hindsight 服务地址 |
| `hindsight_port` | int | `8888` | Hindsight API 端口（不是控制台端口） |
| `hindsight_token` | string | 空 | 可选鉴权 Token；留空时不发送 `Authorization` 头 |
| `hindsight_bank_id` | string | `01a1c652-f619-77c9-87ab-ad9d71a5c910` | 旧版共享记忆库；升级前的记录和批次继续使用它，也可在机器人记忆库设置中选择沿用 |
| `sync_batch_chars` | int | `5000` | 单批字符上限，也是提前投递的字数阈值 |
| `sync_daily_time` | string | `00:05` | 每日补投时刻，`HH:MM`，按本机时区 |
| `recall_memory_quantity` | int | `10` | 每轮注入的记忆条数上限 |
| `recall_max_tokens` | int | `1500` | 每轮注入的记忆 token 预算，由服务端按分词器截断 |

`recall_memory_quantity` 与 `recall_max_tokens` 是两道独立闸门，先到者为准：前者本地计数，后者由服务端精确截断。默认 10 条 / 1500 token 是陪伴场景的起点。服务端存在兜底：若某条记忆放不进剩余预算会换更短的，一条都装不下时仍返回排名第一的那条，因此 token 预算不是绝对硬顶。

机器人称呼不再由全局配置项控制：请在记忆控制台顶部选择机器人后，在「设置 → 机器人记忆库」中填写用户称呼与 AI 称呼，随机器人档案保存。配置文件中保留的旧 `user_nickname`、`llm_nickname` 仅用于升级时一次性继承和无主旧记录兜底，设置界面不再提供编辑入口。Hindsight 靠 `名字 (时间): 内容` 识别说话人；传入 `10001` 这类数字串会让实体退化成 `user`，人格化事实难以建立。

新机器人账号的记忆库 ID 在保存机器人记忆库时生成并确认；`hindsight_bank_id` 不再自动用于所有机器人。

## 指令

| 指令 | 说明 |
| --- | --- |
| `/hindsight_sync` | 立刻提交本地待投递记录，并回复投递结果 |

## 数据存储

原始记录：`<AstrBot 根目录>/data/plugin_data/astrbot_plugin_hindsight_memory/db/sqlite/raw_message.db`

核心字段：`id`、`record_date`（本机时区日期）、`document_id`、`sender_id` / `sender_name`、`persona_id`、`role`（`user` / `llm`）、`raw_message`、`message_sent_time`、`content_hash`、`flushed`（`0` 待投递 / `1` 已入队 / `2` 已确认）、`operation_id`（提交批次归属）、`ai_id` / `platform_id` / `bot_id`（机器人账号归属）、`bank_id`（记忆库归属）。

当前结构版本为 v5。首次使用旧版本时会自动从 v1 起逐级升级：

- v1 → v2：增加 `operation_id`，并把升级瞬间仍在途的批次整体退回待投递；下一轮会重投一次，文档末尾可能多出一段重复内容。
- v2 → v3：为记录和同步批次补充机器人、记忆库归属列，创建 `aiprofile` 表；已有的在途批次保留，旧记录和旧批次归入旧共享库。
- v3 → v4：`aiprofile` 增加 `user_nickname`、`llm_nickname`；已有机器人档案一次性继承旧版全局称呼，之后各自独立。
- v4 → v5：QQ 官方机器人统一使用平台实例 ID 作为机器人身份，并合并同一机器人的重复档案；被合并档案的记录会迁入保留库并重新投递，保留库已有相同内容时去重。被合并的旧 Hindsight 记忆库不会自动删除。
- 升级前会通过 SQLite 在线备份 API 把旧库保存到 `db/sqlite/backups/`，并生成 `.sha3-256` 校验文件；备份或校验文件写入失败会中止升级。

SQLite 开启 WAL 模式。手工备份时需把 `raw_message.db-wal`、`raw_message.db-shm` 一起拷贝，或先执行 `PRAGMA wal_checkpoint(TRUNCATE)`。记忆本体存在 Hindsight 服务端。

## 故障排查

| 现象 | 排查方向 |
| --- | --- |
| 日志没有「已记录」 | 确认是私聊；插件不记录群聊 |
| 「⚠️ 本条对话记录保存失败」 | 数据库被占用或磁盘满，查看日志异常 |
| 有新记录但一直不投递、不召回 | 到记忆控制台确认该机器人的记忆库已经在设置中保存 |
| 旧记忆在新机器人里找不到 | 旧记录仍在旧共享库；在机器人记忆库设置中选择「使用旧共享库」，或填写原来的记忆库 ID |
| 刷新时提示平台配置检查发现问题 | 按提示检查 `<AstrBot 根目录>/data/cmd_config.json` 的 `platform` 条目；检查只读，不会修改配置 |
| 同一个机器人出现两份配置或记忆库 | v5 升级会自动合并 QQ 官方重复档案；若仍异常，检查 AstrBot 平台配置是否将同一 `appid` 配置了多次 |
| 插件没有加载，日志提示配置损坏 | 按日志中的路径修复或恢复配置文件后重启；原文件不会被插件覆盖 |
| `/hindsight_sync` 报超时 | 服务过载或网络不通，先检查 `<host>:<port>/health` |
| `/hindsight_sync` 报 HTTP 404 | 当前机器人的记忆库 ID 填错或尚未保存，或库尚未创建（插件会自动创建） |
| 召回的记忆是英文的 | 服务端抽取模型倾向；给 bank 设置 `retain_mission` 可改中文，见 [docs/hindsight-api.md 8.7 节](docs/hindsight-api.md#87-记忆事实为什么是英文的怎么改成中文) |
| 记忆里的名字是 `user` | 在机器人记忆库设置中填写用户称呼，或确认平台能提供真实昵称 |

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
- 插件配置文件可能包含 Hindsight Token，请按凭据妥善保管。
- 抽取事实时会发送到 Hindsight 服务（若配置了第三方 LLM，也由你自行确认可信度）。
- 卸载插件不会删除 `data/plugin_data/astrbot_plugin_hindsight_memory/`；彻底清除需手动删除该目录及服务端对应 bank。

## 许可

[AGPL-3.0](LICENSE)

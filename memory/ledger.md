# MoonCode × Kimi Code 兼容 Ledger

> 长期记忆（L1）。每次 triage / patch / review 都会读到它，因此必须**短、准、可复用**。
> 由 distiller 阶段自动追加经验；超过 `context.ledger_max_chars` 时自动压缩重写。人工可随时编辑。

## 链路与不变量
- iOS App ⇄ `code-rc.kimi.com`（闭源中转）⇄ 用户电脑上的 `kimi rc` ⇄ 本地 kap-server（`/api/v1`、`/api/v1/ws`）。
- 用户电脑上的 Kimi Code 版本不一：**新协议优先，旧协议回退**；只有“路由不存在”（HTTP 404 / 信封 40401、40001）才降级。
- 上游承诺核心会话接口向后兼容（`/meta`、`/sessions*`、`/turns`、`/prompts`、`/interactions`、`/files`、WS `subscribe/turns/turn.*/item.*/interaction/agent/task.*`）；
  第一方宿主管理接口（`/config`、`/providers`、`/models`、`/oauth/*`、`/fs:*`、`/workspaces*`…）**随产品演进、不保证兼容**——MoonCode 的供应商设置页最容易被打破。
- 新能力探测看 `GET /api/v1/meta` 的 `data.capabilities` 与 `kimi_agent_protocol_version`。
- 契约真相源：上游 `packages/kap-server/schema/contract.txt`（一行一个字段）；`docs/kap.md` 是简明指南。

## 兼容史（浓缩）
- **2.4**：删旧 approvals/questions 列表与回写，改平铺 `interaction` 帧 + `POST /sessions/{id}/interactions/{interaction_id}`；订阅确认后重发 pending 全量。
- **2.5**：只保留 `subscribe_v2`；状态改扁平 `agent` / `usage` 帧（全量替换语义）；`GET /sessions/{id}/status` → 404。
- **2.6**：`/transcript` 删除 → `GET /sessions/{id}/agents/{agent_id}/turns`（`{turns,has_more}`，`before_ordinal` 分页）；
  WS 去掉 hello，直接 `subscribe` → `response` 确认；服务端 10s `ping` 需回 `pong`；增量帧 `turn.*`、`item.*`、`turns.removed`；
  `item.delta` 直接带追加文本；`item.output` 需按任意 JSON 解码；撤销改 `{turn_id, agent_id}`。
- **2.7 / KAP 1.0.0**：`Session` 改 `activity: idle|turn|background` + `last_turn_outcome`，`cwd` 顶层；`/profile` 返回 `{session, agent}`；
  停止 `:abort` → `:cancel`；WS `usage` → `context`；`agent.status` 为 `idle|running|ended` + 独立 `compacting`；新增 `GET /sessions/{id}/interactions`；供应商协议新增 `bedrock`。

## 适配模式
- 结构变化：自定义 `init(from:)` 同时接受新旧形状（`SessionSummary`、`SessionProfileResponse` 先例）。
- 帧改名：`EventStream` 同时接收新旧名（`context` / `usage` 先例）。
- 枚举扩展：可选 + `unknown` 兜底，避免整帧解码失败。
- 每次适配在 MoonCode `reference/README.md` 追加一节；`DemoClient` 也要跟着改，否则体验模式编译失败。

## 自动沉淀的经验
- 2.9 的压缩失败 system item 可能把 error 编成对象而非字符串；ConversationItem 与 ConversationItemPatch 都要接受双形态并保留对象详情，否则 GET turns 与 WS item.* 会整页/整帧解码失败。（run 20261203-204713）
- 压缩 marker 应按 outcome 区分 completed/failed；旧数据缺省 outcome 时必须继续按 completed 处理。（run 20261203-204713）
- 修改 ConversationItem 解码时，回归需同时覆盖 GET turns 整页和 WS turns/item.*，避免只验单条模型而漏掉分页或流式链路。（run 20261203-204713）
- 压缩 outcome 改动要同时审查 ConversationBuilder、StreamPipeline、TranscriptViews：失败分支不得再产生 token/summary 等成功结果，否则只改分隔线文案仍会显示假成功。（run 20261207-011643）
- 批量 prompts:steer 的立即发送要把 PROMPT_NOT_FOUND 与旧数字 40402 映射到同一成功竞态分支；仅扩展解码而不复用该分支，仍会误报失败并无法正确恢复队列项。（run 20261216-051104）
- 此类错误信封演进要同时保留旧数字码、旧路由回退和非目标错误抛出；回归至少覆盖新命名响应、旧数字响应、非目标错误及旧路由。（run 20261216-051104）
- iOS 27.1 新增的 SwiftUI 工具栏 API 不能只靠运行时 availability，需按 SwiftUI SDK 条件编译，避免旧 SDK 在编译期失败。（run 20261216-051104）

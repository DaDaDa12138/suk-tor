# Rust 路线图（R0–R4）

版本：v2026-12-22a（R0 基线；R1a 成熟度更新）
适用范围：suk 仓库中 `rust/`、`contracts/`、Rust CI 与发布门禁的演进计划。

## 总原则

- **Python 仍是行为与发送决策的权威**：Rust 每阶段只接管一段边界清晰、可对照、可回退的职责，未证明收益前不扩大范围。
- **共享契约先行**：跨语言枚举与判定以 `contracts/` 下的共享 fixture 为准；未知枚举值在反序列化时必须显式失败，不静默映射。
- **默认不改变外部行为**：对外 API、SQLite schema、前端形态保持兼容；每个阶段都保留回到 Python 路径的开关或镜像回退。
- **用数据晋级**：每阶段结束按正确性、失败率、p95 延迟、内存占用、镜像体积、回退成本、维护成本七项指标评审，不达标不进入下一阶段。
- **Rust 代码禁止 `unsafe`**：workspace 级 `unsafe_code = "forbid"`，仅使用最小依赖（当前只有 `serde`，测试用 `serde_json`）。

## R0：纯契约 + 共享 fixture + Rust CI（本轮）

范围仅限：

- `rust/` workspace：`suk-core` 库（lib 名 `suk_core`）提供纯数据类型与校验函数，不做任何 I/O。
- `contracts/identity-fixtures/cases.json`：身份判定共享 fixture（最小脱敏 HTML 片段 + 合成代码）。
- `contracts/collector-reasons.json`：12 个采集失败原因码，与 `backend/app/collect_reasons.py` 的 `REASONS` 完全一致。
- `.github/workflows/ci.yml` 新增独立 `rust` job（stable、cargo cache、工作目录 `rust`）：`cargo fmt --check`、`cargo clippy --all-targets --all-features -- -D warnings`、`cargo test --locked`。
- `.github/workflows/release.yml` 通过 `workflow_call` 复用完整 `ci.yml`，`image` job 以 `needs: ci` 为前置：发布镜像与创建 tag 之前，同一提交的 backend / frontend / rust 必须全部成功。

明确不做：无生产流量、无网络请求、无数据库访问、无 qBittorrent 调用、无后台进程、无新 API、不改 backend/frontend 源码。

### 契约类型

| 类型 | 取值（snake_case） | 说明 |
| --- | --- | --- |
| `IdentityStatus` | `matched` / `mismatched` / `unreadable` | 详情页身份与声明番号的比对结论 |
| `IdentityEvidence` | `panel_label` / `title_prefix` / `canonical` / `structured_attribute` / `none` | 身份证据来源 |
| `CollectorReason` | 12 个原因码，顺序与 Python `REASONS` 一致 | 采集失败结构化原因 |
| `SubmitDisposition` | `eligible` / `deferred` / `blocked` | 预留的提交处置三态，R0 不产生任何提交行为 |

不变量（`validate_identity` 校验）：

- `matched` 必须携带非 `none` 证据；
- `mismatched` 必须携带非 `none` 证据；
- `unreadable` 必须携带 `none`。

所有契约枚举实现 `as_str` / `from_code` / `Display` / `FromStr`，serde 仅接受规范 snake_case 字符串；大小写变体、前后空白、空串、未知值以及非字符串 JSON 一律反序列化失败。

### 身份 fixture 语义

- 面板标签：中文「番號」与日文「番号」均可识别；全角冒号、Unicode 空白（U+3000 / U+00A0）、嵌套 `span` / `a` 标签不影响取值。
- 面板缺失时可用标题前缀确认（`title_prefix`）；标题前缀是另一个番号则为 `mismatched`。
- 页面存在但面板无值、标题无番号 → `unreadable` + `none`。
- FC2：`FC2-5009781` 与 `FC2-PPV-5009781` 归一为同一个 `code_key` `FC25009781`。
- 数字前缀：`300MIUM-1451` → `300MIUM1451`。
- 日期式番号：`121626-001` → `121626001`（保留序号补零）。
- 更长番号续接拒绝：声明 `SSIS-858`、标题为 `SSIS-8584 ...` 时，不得按前缀截断为匹配，fixture 期望 `mismatched` / `title_prefix`。

fixture 仅含最小脱敏 HTML 与合成代码：不含 Cookie、URL、账号、代理、会话信息或完整正文；Rust 测试会校验这些约束。

## R0 JavBus 解析契约（v2026-12-23g）

- 范围：`rust/suk-core/src/javbus.rs` 只做上游 DTO 到来源证据的纯解析，不联网、不写库、不参与调度或发送。
- 覆盖：`Property{id,name}` 与旧字符串兼容、空值/错误类型/超长拒绝；体积文本 1024 进制与 `numberSize` 0.5% 容差、冲突不择优；`shareDate` 秒/分/日/ISO/时区解析，失败保留 unknown/invalid；作品日期与来源发布时间独立；peer 恒 `Unknown`。
- 类型：`SizeEvidence::{Known,Conflict,Unknown}`、`TimeEvidence`、`PeerEvidence`、`MetaStats`、`JavbusWork`、`JavbusError`；未知与实测 0 分开表达。
- 夹具：`contracts/javbus-fixtures/work-cases.json` 为 Python/Rust 共用中性合成样本，CI 同时跑两侧断言；不包含真实站点数据、令牌或原始响应。

## R0：作品身份别名只读契约（v2026-12-23h）

- `suk-core::identity` 提供纯只读 `resolve_alias`，与 Python `backend/app/identity.py` 共用 `verified` / `ambiguous` / `unresolved` 三态与证据不变量：候选 key 归一化一致、候选 `code` 归一化一致、标题包含展示番号；任一冲突或证据不足即不合并。
- `contracts/identity-fixtures/alias-cases.json` 是 Python/Rust 共用中性 fixture；`rust/suk-core/tests/identity_contract.rs` 与 `backend/tests/test_identity_contract.py` 对齐验证。
- 当前仍只做只读解释，不写库、不改 `code_key`、不参与排序/发送；Python 保持生产主路径，R1a 继续默认关闭。

## v2026-12-23l 作用域说明

- 本版本没有新增 Rust 运行时路径；exact-key 授权、只读快照与证据审计都在 Python 生产路径完成。
- `suk-core::identity` 的三态契约与 `contracts/identity-fixtures/alias-cases.json` 保持不变；前端继续 React/TS，R1a 继续默认关闭。

## R1a：只读 scrape 解析 shadow（v2026-12-21c 引入，v2026-12-22a 更新成熟度）

- 范围：`rust/suk-scrape` 只解析 bencode/tracker scrape 字节，fail-closed 校验输入上限、嵌套深度、整数范围、重复 key 与 infohash 长度；Python `peers.parse_scrape` 仍是生产主路径。
- 开关：`rust.scrape_shadow` 默认关闭；开启时仅以子进程对照并记录计数，二进制缺失、超时、崩溃或结果不一致都回退 Python。Dockerfile 不复制 Rust 二进制，镜像增量不是可运行证据。
- 一致性：Python 与 Rust 共享 `rust/fixtures/*.bin` 与 `expected.json`；v2026-12-22a 新增 `zero.bin`（明确 0）与 `mixed_invalid.bin`（混合无效条目），并把 Python `peers._decode` 改为拒绝尾随字节，和 Rust 同样 fail-closed。CI 同时运行 Rust fmt/clippy/test 与 Python 对照测试。
- 实测（隔离合成）：119 字节 `valid.bin` 连续 200 次独立进程调用 p50 0.479ms、p95 0.737ms、max 7.468ms；每次约 0.5ms 的进程启动开销是主要成本。批量/常驻方式理论上可省去这部分开销，但引入状态管理、取消与回退复杂度，当前没有生产 shadow 数据证明净收益，暂不实施。
- 当前决定：保持默认关闭、Python 主路径与子进程 shadow；无生产证据前不进入 R2。

## R1：只读 Tracker / 活跃度 Rust shadow

- Python 继续承担全部生产读写与发送；Rust 组件以旁路（shadow）方式只读获取 Tracker / 活跃度数据。
- 与 Python 同源数据逐条比对，记录差异率、解析失败率与延迟，不写库、不参与任何发送决策。
- 先以独立进程/独立开关运行，出现异常直接停用 Rust 旁路，不影响主流程。
- 退出条件：连续观察窗口内一致率达到约定阈值、无未解释差异、失败率与 p95 不劣于 Python、内存与镜像体积增量可接受、回退步骤演练通过、维护成本有明确归属。

## R2：只读探测切换到 Rust，Python 仍决定发送

- R1 指标稳定后，Rust 才接管只读探测（列表 / 详情 / 健康检查等）；**发送决策仍完全由 Python 做出**。
- 推进顺序：shadow → 小流量 canary → 全量只读探测；每一步保留按来源/开关一键切回 Python 的能力。
- 身份判定必须复用 R0 契约（状态 + 证据不变量）与共享 fixture；未知值显式失败并计入结构化原因码。
- 退出条件：正确性与 Python 对照一致、失败率不升、p95 达标、内存/镜像体积在预算内、回退演练通过、维护成本可控。

## R3：Rust qBittorrent 白名单网关

- Rust 仅作为 qBittorrent 的白名单网关：只允许**现有只读端点**，以及**一次明确授权的 `torrents/add`**；其余方法/路径/参数默认拒绝。
- 先 shadow（记录将发出的请求但不真正发送）并做故障注入：超时、5xx、连接中断、部分成功、重复提交、响应格式异常，验证幂等与不重试盲区。
- 所有请求带审计记录（脱敏、不含凭据），提交结果与 Python 路径可对账；网关故障时默认拒绝提交并回退到 Python 决策路径，不自动放宽白名单。
- 退出条件：白名单外请求零放行、故障注入全部按预期收敛、提交结果与 Python 对账一致、延迟/内存/镜像体积达标、回退开关演练通过、维护成本可接受。

## R4：再评估智能选种 / 候补 / API 与 SQLite 兼容

- 只有在 R1–R3 指标全部达标后，才评估是否把智能选种、候补队列、对外 API 迁到 Rust；不做预先承诺。
- SQLite schema 保持兼容：沿用现有表结构与迁移，schema 变更仍由 Python 侧迁移统一管理，Rust 只读写已约定的兼容视图/表，不引入不兼容的存储格式。
- 决策仍按七项指标：正确性、失败率、p95、内存、镜像体积、回退、维护成本；任一项不达标则保持现状。

## 明确保留在 Python / 现有栈的部分

- **JavDB HTML 解析**与 **ddddocr** 验证码识别暂留 Python：页面结构与识别模型变化频繁，迁移收益不足。
- **React + TS 前端**保留，不因 Rust 演进重写。
- 发布门禁保持：`release.yml` 必须通过同一提交的完整 CI（backend / frontend / rust）后才构建镜像与创建 tag。

## v2026-12-23m 作用域说明

- 本版本没有新增 Rust 运行时路径；作品级元数据解析、证据持久化、本地属性筛选与 UI 都在 Python/TypeScript 主路径完成。
- `suk-core::identity` 与既有 JavBus 纯解析契约保持不变；未启动 R1a，也未把元数据查询/发送决策迁移到 Rust。
- 字段契约矩阵是 Python 侧 `workmeta` 与上游公开 API 的清单，不作为 Rust 生产解析器的启用依据；只有共享契约稳定且证明收益后才另立 fixture/阶段。

## v2026-12-23aa 作用域说明

- 本版本在 `suk-core` 新增 `workmeta` 纯契约模块：`FieldStatus`（8 值：valid / missing / invalid / conflict / unknown / excluded / not_supported / empty）、`MergeWinner`、`FieldMerge`、`decide(new_status, old_status, truncated)`、`MetadataStatus`、`merged_metadata_status(...)`、`PropertyIdentity` / `property_identity(...)`。
- 作用：把本轮「作品资料观测状态 + 字段级合并 + 修订/属性身份」的决策固化为 Python/Rust 同输入可对比的契约，避免两侧规则漂移。对应 Python：`backend/app/workmeta.py::field_merge` / `merged_metadata_status` / `property_identity` / `merge_work`。
- 共享 fixture：`contracts/javbus-fixtures/workmeta-cases.json`（`javbus_workmeta_v1`，65 个字段合并用例、120 个元数据状态用例、5 个属性身份用例）；`backend/tests/test_workmeta_contract.py` 与 `rust/suk-core/tests/workmeta_contract.rs` 断言同一 fixture，任何语义分歧都会让 CI 失败。
- 边界：Rust 不参与真实网络、写库、授权判断或发送；`suk-core::workmeta` 没有 I/O、没有数据库访问、没有 unsafe。生产写入路径仍是 Python（`repo.upsert_javbus_works` + `workmeta.merge_work`）。
- 尚未迁移：`canonical_hash` 的 JSON 规范化（仍只有 Python 实现）、`source_work_*` 持久化、`repo_list` 查询与 API DTO 都不在 Rust 契约内；R1a 及之后的迁移决策仍按既有七项指标评估，不以契约代码占比代替功能成果。

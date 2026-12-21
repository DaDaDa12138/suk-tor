# v2026-12-21b 发布说明

状态：待发布（CI、tag、镜像 digest 与生产验证待补充）
代码提交：待补充 · 源码 tag：v2026-12-21b 待创建

## 新增

### Rust R0 纯契约工作区（无运行时接入）
- 建立 `rust/Cargo.toml` Cargo workspace 与 `rust/suk-core`（edition 2021，`unsafe_code = "forbid"`，仅 serde/serde_json，含 Cargo.lock）。
- 契约类型：`IdentityStatus`（matched / mismatched / unreadable，未知值拒绝）、`IdentityEvidence`（panel_label / title_prefix / canonical / structured_attribute / none）、`CollectorReason`（12 个原因码，与 Python `collect_reasons.REASONS` 完全一致）、保留用途的 `SubmitDisposition`。不提供任何网络、数据库、qB 或发送操作，R0 不改变现有行为。
- `contracts/identity-fixtures/cases.json` 共享身份夹具（14 个最小化脱敏 DOM 结构）与 `contracts/collector-reasons.json`，Python 与 Rust 测试读取同一夹具；`docs/RUST-ROADMAP.md` 记录 R0–R4 与 correctness / failure-rate / p95 / memory / image size / rollback / maintenance 七个准入点。JavDB HTML 与 ddddocr 仍留在 Python，前端仍为 React+TS。

### 采集源诊断的身份核验摘要
- 所选轮次详情新增「身份核验摘要」：一致 / 不一致 / 无法确认计数，番号面板 / 标题前缀 / canonical / 结构化属性证据计数，以及分别对应不一致（可能是链接指向其他作品，不使用页面其他番号）与无法确认（结构变化、权限/登录页或未知标签写法，不是合法空结果）的建议；只一致时提示可继续核验磁力并保存评分。
- 旧轮次或未进入详情身份校验的轮次显示「未记录」，不显示 0；保留轮次切换、历史提示、深链与窄屏折叠行为。已在 1440/1024/834/393/320 宽度检查无横向溢出。

## 修复

### JavDB 详情页身份核验三态（真实修复）
- **根因**：`normalize_query()` 要求番号含字母，纯数字日期型无码番号（如 `121626-001`、`112826_01`）在详情身份核验中返回 None，导致 `_detail_identity_ok()` 将真实可读页面误判为 `identity_mismatch`，详情待复检长期不推进。修复后身份核验改用严格的 `normalize_detail_code()`，接受完整单 token 的日期型番号（6 位日期 + 2/3 位序号，可带含字母的字母数字后缀）而不放宽搜索归一化。
- 身份核验改为三态：一致（仅此状态才能解析磁力、保存评分、推进成功提交）、不一致（记 `identity_mismatch`）、无法确认（记 `detail_structure_unknown`，不冒充分类为不一致或合法空）。证据只来自真实 `番號`/`番号` 标签值或 `h2.title` 前缀；不做模糊/子串/编辑距离匹配，也不改用页面上的其他番号。
- 登录/权限页判断优先于身份三态；429/401/403 等停止闸门、同站冷却与不绕代理/并发限制的策略保持不变。失败不会清除待复检记录，只有成功提交才推进。
- 新增 21 条回归测试（`backend/tests/test_round_w.py`）：数字型番号一致提交、标题前缀一致、面板另一番号不一致（不保存评分、不提交、待复检保留）、无法确认、权限优先、原始 HTML/声明/URL/异常文本不进入统计。共享 14 条身份夹具同时由 Python 与 Rust 验证。
- 安全：API/统计仅输出白名单枚举与计数，不返回原始页面 HTML、番号声明文本、URL、Cookie、请求头或异常栈。

## 性能与维护

- 同一 37k 合成基准（TestClient、25 次采样、3 次预热、相同副本数据）对比 `43b9de4`：`/api/sources/health` p95 84.22ms → 82.85ms（-1.6%）；`/api/sources/health/rounds?source_id=1&limit=10` p95 3.03ms → 2.95ms；`/api/feed?limit=50` p95 520.88ms → 537.29ms（+3.1%，低于 10% 阈值）。未隐藏回归；feed 为该合成库上既有慢查询波动，本轮未改其查询路径。
- `ci.yml` 新增 `rust` job：cargo fmt --check、cargo clippy --all-targets --all-features -- -D warnings、cargo test --locked。`release.yml` 通过 `uses: ./.github/workflows/ci.yml` 调用完整后端/前端/Rust CI，镜像构建与发布以它为前置；任一失败阻止 tag/Release/镜像。
- 本地验证：后端 657 passed；前端 22 个文件 142 passed，`tsc --noEmit` 与 `pnpm build` 通过；Rust fmt/clippy/test（8 passed）通过。

## 配置或迁移

### 数据库
- **无表/列迁移**。身份计数进入既有 `sources.last_stats` 与 `source_rounds.stats` 的 JSON 白名单字段；旧记录缺失这些键时 API 返回 null / 前端显示「未记录」，不会当作 0。SSH/部署无需新增迁移步骤。

### 配置
- 无新设置项、无设置键语义变更；不调整抓取间隔、并发或同站闸门。部署使用既有 scripts/upgrade.sh，升级前仍先做 SQLite 恢复点与隔离副本预检。
- 开发/CI 需要 Rust stable 工具链；生产镜像不包含 Rust 构建链（R0 未接入运行时）。

## 验证与镜像

- 代码提交：待补充
- CI：待补充
- Release workflow：待补充
- GitHub Release：待补充
- 镜像 digest：待补充

### 部署前隔离预检
待补充。

### 生产部署与只读验证
待补充。

## 真实生产证据（代表性 / 未闭环如实说明）
待补充。

## 已知限制
- Rust 仅 R0 纯契约与夹具验证，尚未接入任何运行时路径、未验证 JavDB 抓取或 qB 行为；不构成“全面 Rust 化”。
- 身份摘要只在新的成功/失败详情统计中写入；历史轮次仅显示「未记录」。生产闭环需要等待自然调度轮次，不能绕过冷却手动触发。
- 本轮未覆盖真实 JavDB 登录页/验证码/结构变化的线上全矩阵；夹具来自已观察结构与脱敏样本。
- 基准为合成 37k 库，非生产真实负载；feed p95 有小幅波动。
- 前端并行 vitest 偶发两个既有计时敏感用例失败，单独重跑通过；未修改其业务逻辑。

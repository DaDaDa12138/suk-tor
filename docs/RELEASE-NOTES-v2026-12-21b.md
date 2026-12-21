# v2026-12-21b 发布说明

状态：已发布并部署
代码提交：20ffe92cea4584e1523159b2cb3234551f6da74e · 源码 tag：v2026-12-21b（同提交）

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

- 代码提交：20ffe92cea4584e1523159b2cb3234551f6da74e
- CI：https://github.com/DaDaDa12138/suk-tor/actions/runs/50761343581 （success，含 Rust job）
- Release workflow：https://github.com/DaDaDa12138/suk-tor/actions/runs/50761742818 （success，ci job 通过后构建镜像并发布）
- GitHub Release：https://github.com/DaDaDa12138/suk-tor/releases/tag/v2026-12-21b （2026-12-21T08:39:41Z）
- 镜像 digest：index sha256:f0b5f00de2f696c2db0f7ae5076fd9f1f44a84841635fbfd4a2870c110315f29；linux/amd64 manifest sha256:c16325849c6b177ca784609b33060725492b4940db6e9d3a71c82f24f171cf41

### 部署前隔离预检
- 在生产 SQLite 备份副本上以候选镜像 `nick404/suk:2026-12-21b` 运行（--network none，SUK_WORKERS=0，仅隔离副本）：日志确认 background workers disabled；/api/health ok=true，db total 48523、with_cover 41393、pending_cover 0；PRAGMA integrity_check ok；torrents 48523、smart_operations 124、code_ratings 16162、source_rounds 550、detail_pending 196、sources 11。预检容器与临时目录随后删除。

### 生产部署与只读验证
- 升级前创建恢复点 /opt/suk/restore-points/suk-pre-2026-12-21b.db（288M，integrity ok，torrents 48523、smart_operations 124、source_rounds 550）。
- scripts/upgrade.sh 2026-12-21b 成功：.suk-image=2026-12-21b，.suk-previous=2026-12-21a，容器 running/healthy，运行镜像 ID sha256:ddd3756c269962b573248d81b15e6c507f082060c3dc04ae92da440fa0198db8。
- /api/health ok=true，db total 48526、with_cover 41396、pending_cover 0，feed item_count 75；未登录访问 /api/feed、/api/sources/health、/api/sources/health/rounds?source_id=1、/api/deferred、/api/downloads 均返回 401。
- 临时会话只读访问：/api/auth username nick authenticated true；/api/feed?limit=1 total 24677；/api/sources/health 11 源全部启用，healthy 9 / attention 2（source 6 partial，source 10 failed，均为身份错配原因），worker alive tick_age 2.9；coverage scanned 788 / attempted 29 / persisted 13 / deferred 196；/api/deferred waiting 94 / review 94 / sent 63 / expired 10 / due 0；/api/downloads readonly true 17 条；smart operations total 124。未在生产触发发送、手动检查、评分或设置写入。

## 真实生产证据（自然调度轮次闭环）

- 部署完成时只读快照：11 个来源全部启用，healthy 9 / attention 2（source 6 部分成功、source 10 失败，均因身份错配）；coverage scanned 788 / attempted 29 / persisted 13 / deferred 196；待复检 196。
- 未触发手动检查或重试，等待生产自然调度轮次：
  - source 6（JavDB · 无码）轮次 #1763，2026-12-21 17:33:26 CST：details_planned 49、details_attempted 49、details_success 49、details_committed 49、details_failed 0；identity_matched 49、identity_mismatched 0、identity_unreadable 0、identity_evidence_panel_label 49；结果 ok_new，versions_updated 1。上一轮 #1744（16:27:14，部署前）为 details_success 1 / details_failed 10、identity_mismatch 10。
  - source 10（JavDB · 无码标签）轮次 #1767，2026-12-21 17:35:41 CST：details_planned 31、details_attempted 1（30 条详情缓存命中，detail_cache_hits 30）、details_success 31、details_committed 31、details_failed 0；identity_matched 31、identity_mismatched 0、identity_unreadable 0、identity_evidence_panel_label 31；结果 ok_new。上一轮 #1748（16:29:46，部署前）为 details_planned 11 / details_success 0 / details_failed 11、identity_mismatch 11。
  - source 5（JavDB · 有码新片）轮次 #1762，2026-12-21 17:30:25 CST：本轮 details_planned 0，身份计数为 0，结果 ok_no_new；不据此声称该源身份修复效果。
- 自然轮次完成后只读快照：11 源全部 healthy、attention 0、全部 ok_empty；coverage scanned 788 / attempted 53 / persisted 83 / deferred 117；待复检 117（部署时 196）；/api/feed?limit=1 total 24676；smart operations total 124；deferred waiting 94 / review 94 / sent 63 / expired 10 / due 0；downloads readonly 17。全程未在生产执行发送、手动检查、评分或设置写入。
- 生产截图共 13 张（桌面 1440×900：feed、versions、source-health、source-health-identity、source-health-partial-identity、settings-sources；平板 1024×768 与 834×1194：source-health-identity；手机 393×659：feed、source-health、source-health-detail、source-health-identity、settings-sources），敏感标题/番号/封面与来源摘要行用 CSS 模糊，采集源诊断保持清晰；另有 8 张带「合成数据」标识的合成预览截图，共 21 张随 screenshots.zip 交付。

## 已知限制
- Rust 仅 R0 纯契约与夹具验证，尚未接入任何运行时路径、未验证 JavDB 抓取或 qB 行为；不构成“全面 Rust 化”。
- 身份摘要只在新的成功/失败详情统计中写入；部署前的历史轮次仅显示「未记录」。生产自然轮次已证明 source 6/10 恢复，但旧轮次不会回填。
- 本轮未覆盖真实 JavDB 登录页/验证码/结构变化的线上全矩阵；夹具来自已观察结构与脱敏样本。
- source 10 的 details_attempted 1 与 success 31 的差异来自 30 条详情缓存命中，不是漏计；统计口径保持原样。
- 基准为合成 37k 库，非生产真实负载；feed p95 有小幅波动。
- 前端并行 vitest 偶发两个既有计时敏感用例失败，单独重跑通过；未修改其业务逻辑。

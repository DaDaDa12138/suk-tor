# v2026-12-23g 发布说明

状态：已发布
代码提交：1293478（JavBus 契约与来源覆盖）· e504e1a（短横线番号版本查询修复）
上一版本：v2026-12-23f

## 新增

- **JavBus 正式源数据契约**：正确解析 `Property{id,name}`（保留展示名与稳定标识，兼容旧字符串格式，空值保留、错误类型与超长字段拒绝）；作品级 `director/producer/publisher/series/genres/stars` 与版本级 `HD/字幕` 标签分开保存。
- **体积证据**：同时解析 `size` 文本与 `numberSize`（1024 进制），一致时采用 `numberSize`；不一致记录 `size_conflict` 且不择优；仅文本、仅数值、缺失分别保留证据状态，不跨来源补体积。
- **时间证据**：`shareDate` 按完整格式解析（秒/分/日/ISO/时区），非法或缺失不再丢弃条目，保留为未知时间；作品发售日期与来源发布时间独立。
- **未知活跃度**：新增 `torrents.seeders_known`，JavBus 缺失做种/下载/完成数记为未知而非 0；卡片、详情、版本弹窗与筛选区分“未知”与“实测 0”，其他来源的真实 0 不被覆盖。
- **可恢复检查点**：JavBus 批次游标绑定来源、凭据修订、授权状态与配置，仅在入库事务成功后提交；失败轮次保留已成功条目并在后续轮次续跑。
- **数据覆盖工作台**：来源详情新增来源关系数、独立版本数、作品组数、当前筛选命中数，按各自单位显示；可切换「优选 / 全部 / 未入选」并展开体积、时间、活跃度证据漏斗；新增 `/api/sources/{id}/coverage` 服务端同快照统计。
- **发现口径拆分**：新增 hash、独立新作品、已有作品新版本、已有 hash 新来源、翻译待处理分别统计。
- **刷新状态与失败阶段**：补充 auth/config/parse/magnet 阶段与 `authorization_revoked`、`address_rejected`、`contract_mismatch` 原因；读取、校验、持久化、当前可见数分别展示；手动刷新与自动轮询共用既有单源调度/冷却闸门。
- **Rust 共享契约**：`suk-core` 新增 JavBus 纯解析契约（`Property`、可空元数据、类型错误、大小/时间证据、未知 vs 实测 0），Python/Rust 共用 `contracts/javbus-fixtures/work-cases.json` 中性 fixture。

## 修复

- 修复 `GET /api/codes/<code>` 对带短横线 `code_key`（如 `ABF-409`）无条件归一化为 `ABF409` 导致版本弹窗 404 的问题：先按原始 `code_key` 查询，未命中再回退归一化；新增回归测试。
- 修复 JavBus 详情/磁力失败被合并为同一失败数、且错误阶段固定为 `list` 的问题；列表、详情、磁力、解析、授权分别计数，磁力失败不推进游标。
- 修复 `size_conflict` 在 `source_items` 始终写入 0 的问题；冲突状态按新旧证据传播。
- 修复 `ExternalApiCandidateBar` 只读取 stale 状态的问题：改为只读缓存轮询（30 秒）、页面可见时刷新，并响应来源健康快照刷新键；不请求上游。
- 修复发现统计把“已有作品新版本”混入“新增 hash”的口径问题。
- 修复旧正式源硬编码 0 做种被当作真实 0 的显示问题；迁移仅对有界识别的 JavBus/JavDB 旧行回填 `seeders_known=0`。

## 性能与维护

- 来源健康快照继续使用 35 秒短缓存；新增覆盖统计走独立只读查询，不改变列表查询与排序。
- 不新增同源配置、不删除其他来源、不扩大授权采集范围、不绕过间隔/退避/同站闸门；qBittorrent 写入边界不变。
- 回归验证：后端 729 passed；前端 24 个文件 158 passed；`tsc --noEmit`、`pnpm build` 通过；Rust fmt/clippy/test 通过。

## 配置或迁移

- 新增迁移：`torrents.seeders_known INTEGER NOT NULL DEFAULT 1`；旧 JavBus/JavDB 未知行按有界条件回填为 0（仅做种/下载/完成均为 0 且无 `peers_at` 的行）。
- 无新增配置项、无凭据变更；JavBus 正式源继续按既有授权与 `feed.javbus_interval_sec` 调度。
- 旧轮次统计没有新 `javbus_*` 键时接口显示未知（`null`），下一轮采集后写入真实计数。

## 验证与镜像

- 代码提交：1293478、e504e1a
- 源码 tag：v2026-12-23g
- 镜像：nick404/suk:2026-12-23g、latest；GitHub Release 构建 digest `sha256:a245403d88c17c13cda0e02ecbff697f5d37fc1f85537af46dff6a8a85a3a135`（生产已拉取该 digest；本地预发布中间 digest `74c5e743...` 已被取代）
- 生产部署：`.suk-image=2026-12-23g`；首次从 v2026-12-23f 升级，修复后同版本重部署并拉取 GitHub Release 镜像，当前 `.suk-previous=2026-12-23g`（同版本）；`suk` 容器 healthy，`suk-oneshot` 运行；`/api/health` ok=true，时区 Asia/Shanghai，数据库 total=56289、with_cover=48883（快照会随 worker 变化）。
- 迁移验证：`torrents.seeders_known=0` 2402 行、`=1` 53887 行（快照）；来源 14 共 32 条来源关系，其中 17 条活跃度未知（15 条为其他来源已知活跃度）。
- 覆盖接口验证（来源 14）：relations=32、distinct_hashes=32、groups=5、missing=0、identity_issue=0；size in_range=32、conflict=0、unknown=0、out_of_range=0；time trusted=32、unknown=0；availability unknown=17、known=15；views default=4、total=4、preferred=4、excluded=0。
- 版本接口验证：`GET /api/codes/ABF-409?source_id=14` 返回 200，版本弹窗显示 9 个符合 1–10 GiB、9 个独立 infohash、仅当前来源。
- 刷新验证：来源 14 最近真实尝试/成功为 2026-12-23 21:20:20，按 21600 秒间隔下一轮允许时间约 2026-12-24 03:20:20；手动刷新被既有间隔闸门拒绝，未绕过闸门、未额外请求上游。
- 真实截图：`screenshots/` 20 张，覆盖 1440×900、1024×768、834×1194、393×659、320×700 的种子库、来源工作台、覆盖漏斗与版本弹窗；标题与封面已遮罩。
- 详细交付见 `/opt/projects/suk-deliverables/audit-2026-12-23g/`。

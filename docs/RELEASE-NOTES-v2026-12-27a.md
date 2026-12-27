# v2026-12-27a — 三源时间/排序/分页契约与诊断加固

发布日期：2026-12-27（Asia/Shanghai）

## 摘要

本版加固 JavDB HTML、JavBus API 正式源与 Sukebei RSS 三源的时间证据、排序/游标和分页增量契约，并把相关诊断接入现有来源健康接口：

- 统一来源时区与时间证据：JavDB/JavBus 的日精度按 `Asia/Shanghai`，RSS/Sukebei 按 `UTC`；分钟/小时按桶比较，秒精度精确相等；JavBus `shareDate` 仅作为 `source_published_at`，不冒充种子级 `torrent_posted_at`；显式种子发布时间与 share-only 回退按不同事件合并，冲突保留 raw 且不静默清除。
- JavDB 榜位/游标契约：明确区分空列表页与骨架/未知结构；新增持久 `sources.rank_sample_version`，在同一事务内随完整采样递增，并绑定 `source_order` 与单个 JavDB 来源的显式 `added` 游标；空首屏提交 0 条快照并升版本，骨架/未知保留原快照；`site_rank_current` 默认 0，仅 rank+有效采样时间可 current；`/api/feed` 暴露 `site_rank_current/site_rank_state`。
- JavBus 续扫对齐与番号：游标新增同页稳定作品 ID `anchor/last_id`，仅在本轮第一页命中时对齐，锚点缺失回退 `last_id`，两者都缺保持旧 offset 有界续扫；写读统一规范番号，旧横线键兼容不重复，同源证据回填不借全局番号；不保证头部新条目马上出现或无漏采。
- Sukebei RSS 诊断：按小写 infohash 去重；`feed_items_dropped` 保持泛丢弃口径（同页+跨页重复），新增 `feed_cross_page_overlap` 单独统计跨页重叠；不增加请求，不改变短页停止与历史补采预算。
- 来源健康诊断：`javbus_cursor_realigned`、`javbus_cursor_anchor_miss`、`feed_cross_page_overlap` 进入白名单、轮次、健康接口与本地合成测试；缺值返回 `null`，真实 0 保留 0。
- 前端接入：来源视图按 `site_rank_current/site_rank_state` 展示当前采样/历史位次，旧响应缺状态显示「采样状态未记录」不猜当前；健康面板按来源类型展示 JavBus 游标与分页/通用 RSS 解析诊断，旧值「未知」与真实 0 区分；游标失效自动重载、普通刷新与查询往返失败语义按当前源码/测试记录。
- 冻结联合验收后的补修：前端健康面板区分分页 RSS（`kind=nyaa`）与通用 RSS（`kind=rss`），只有分页 RSS 显示跨页重叠；后端补修 JavDB 无效列表盒识别、单源来源身份隔离与单源分页查询重复扫描，移除两个持久化 UDF 表达式索引并保留普通 `source_id` 索引与批次范围/计数裁剪（本次后端定向回归 **176 passed**，不并入历史冻结的 1000 passed）。

## 后端变更

### 时间证据与时区

- 新增/统一 `backend/app/time_evidence.py`：JavDB/JavBus 来源时区为 `Asia/Shanghai`，RSS/Sukebei 等为 `UTC`；`min_year` 年份边界、日精度比较、DTO `time_date/time_tz` 与折叠组 `group_time_date/group_time_tz` 使用同一映射。
- 时间精度兼容：日精度与同日精确时间兼容，分钟/小时按桶比较，秒精度精确相等；只允许向更细精度补全，不降级。
- 全局时间合并：显式种子发布时间优先于 JavBus share-only 回退，顺序无关且不制造跨事件冲突；同一事件类冲突记 `time_conflict=1` 并保留去重排序的 `time_raw`（上限 500 字符）；已有冲突后兼容细化仍保留全部冲突 raw，不清冲突。
- JavBus `shareDate` 按原始字符串保留 `day/minute/second` 精度，写入 `source_items.posted_at` 与源视图 `source_published_at`；源视图/DTO 不写入 `torrent_posted_at`。作品发售日独立写入来源作用域的 `site_codes.release_at`，不拿分享时间冒充。
- 来源作用域修复：源视图/版本接口的发售日只读本来源关系，缺失保持未知；`min_year` 使用 `Asia/Shanghai` 年份边界。
- 保守迁移：`migration.javbus_evidence_v1` 只修复 `time_conflict=0` 且单一无 `|` raw 的 JavBus 干净行，恢复 `posted_at/time_kind/time_precision/time_source`；不改 `time_raw/size_raw`、不改 `first_at/first_seen`、不清冲突；独立的 `_migrate_javbus_size_evidence` 仍只按旧十进制精确等值做有界体积修复。

### JavDB 列表、榜位与游标

- `_list_page_state` 区分 `items/empty/unknown`：真正空容器或明确空态文案为合法 `empty`，容器内无文本子元素（骨架/加载占位）为 `unknown`。首屏 `empty` 提交 0 条快照（`list_empty=1`、`rank_cb([], at)`）：清旧 `site_rank_current`、保留历史 `site_rank/rank_at`、同事务递增 `rank_sample_version`，使 `source_order` 与 JavDB 单源 `added` 旧游标失效；后页 `empty` 结束并提交前面页完整样本；骨架/未知结构记 `list_layout=1` 并失败，不调用 `rank_cb`，保留原快照与版本。
- `sources` 新增 `rank_sample_version`（旧库默认 0）；每次完整采样在写 `site_codes` 位次的同一 SQLite 事务内递增。`source_order` 与单个 JavDB 来源显式 `added`（`source_id` 单源兼容与 `code_source_id` 站点视图）的游标签名绑定 `rank_sample_version`；同秒换位也会使旧游标返回 400 `cursor_invalid`。
- `site_codes.site_rank_current`：完整采样把旧行置 0、本次出现行置 1；新库与旧库迁移默认均为 0，`rank_sample_version` 默认 0；启动不变量把缺少真实 `site_rank` 或 `site_rank_at>0` 的 current 行清 0，上一迭代有真实 rank+采样时间的可信行保留，显式 historical 不动；不回填、不猜测当前榜。同轮重复番号保留首次位次，off-list 补抓不刷新历史 `site_rank_at`。
- `/api/feed` 来源视图（或行带标记时）暴露 `site_rank_current`（bool）与 `site_rank_state`（`current`/`historical`/`none`）；仅 `site_rank` 非空且 `site_rank_at` 非空且 `>0` 时承认证据，仅发售日/无采样证据不得 current（返回 false/none）；混合视图不暴露这组 rank 字段。

### JavBus 番号规范化、旧键兼容与同源回填

- 写入：JavBus `_work_item` 保留上游展示番号作为 `code/code_key/source_code_key`（如 `SSIS-406`）；release-only `site_codes` 写入使用统一规范 key（`parse_code`/`normalize_query`，如 `SSIS406`）且 `site_rank_current=0`，发售日不写入位次/current。
- 读取：SQL `suk_code_key` 统一归一两侧番号；`/api/feed`、`/api/codes/{key}`、`versions_for_codes` 与 `site_codes` JOIN 让规范键（`SSIS406`）与旧横线键（`SSIS-406`）互相匹配且不重复，`min_year`/release 按来源作用域。
- 旧库回填：`source_items.source_code_key` 只从本源自己的 `version_title_raw/title` 恢复展示形式，不读全局 `torrents.code_key/title`；无证据保持为空。`migration.site_release_at` 只用本源 `source_items` 规范化番号与同源 torrent 匹配，保留既有 `release_at`，不借其它来源同番号日期；marker 幂等。

### JavBus 游标续扫

- 游标（`javbus.cursor.v2.<source_id>`）新增 `anchor`（本页下一个待处理作品 id）与 `last_id`（本页最后一个已处理作品 id）。
- 每轮仅对本轮第一页应用对齐：命中 `anchor` 使用其位置；`anchor` 缺失记 `javbus_cursor_anchor_miss`，再用 `last_id + 1` 定位；两者都缺保持旧 offset，不额外请求、不重置为 0、不声称完整覆盖；回绕清空 `anchor/last_id` 并记 `javbus_cursor_wrapped`。
- 诊断计数：`javbus_cursor_realigned`、`javbus_cursor_anchor_miss` 进入适配器统计、白名单、`source_rounds` 持久化与 `/api/sources/health` 的 `coverage.external.cursor_realigned/cursor_anchor_miss`；不记录 ID/URL/令牌。
- 明确不保证：头部新插入条目不会在当前回绕前立刻出现；列表重排可能把未处理条目移到锚点之前；不承诺无漏采。

### Sukebei RSS 与诊断

- `feed._fetch_nyaa_pages` 按小写 infohash 去重，短页停止与页数预算不变；新增统计：`feed_entries_seen`、`feed_items_kept`、`feed_items_dropped`（泛丢弃，等于 `entries_seen - kept`，同页+跨页重复都算）、`feed_cross_page_overlap`（只计前序页已见重复，是 `items_dropped` 子集）。
- `/api/sources/health` 映射到 `coverage.parser.entries_seen/items_kept/items_dropped/cross_page_overlap` 与 `coverage.external.cursor_realigned/cursor_anchor_miss`，并保留 `last_stats.<原始键>`、`rounds[].stats.<原始键>`；`/api/sources/health/rounds` 返回 `items[].stats.<原始键>`。
- 缺值语义：`source_health._stat` 缺键返回 `None`（JSON `null`），真实 0 保留 0；`coverage_pct` 始终为 `null`。
- 历史补采仍按 `feed.max_items` 从列表第 1 页重扫，最多 12 页/轮，无持久游标；不改变 RSS 去重/重叠统计。

### 排序契约补充

- 非 JavDB 单源 `sort=added` 使用本源 `source_items.first_at`（重复采集不刷新、不重排）；混合/全局 `sort=added` 使用 `torrents.first_seen`（同值按 infohash 稳定），不受站点 rank/采样时间污染；单个 JavDB 源显式 `added` 保留旧 `sort_added`/`site_rank` 兼容分支，但游标同样绑定 `rank_sample_version`。
- `sort=source_order` 仍只在当前 JavDB 来源视图有效，最新完整样本行优先、历史留榜行排后；其他视图回退 `date`。
- `days` 窗口使用冻结锚点闭区间 `[anchor-days*86400, anchor]`，追加比锚点更新的条目不会进入已冻结窗口；游标 v4 签名绑定筛选/排序/模式/锚点。

### 冻结验收后的后端补修

- **JavDB 无效列表盒**：页面含 `a.box` 但没有任何有效 `/v/` 链接与可识别番号时视为未知结构（首屏与后页一致），失败并保留原榜单快照与 `rank_sample_version`，不当作合法空页或部分快照。
- **单源来源身份隔离**：来源视图、筛选、版本与依赖查询按本源 `source_items` 身份匹配，不借用被其它来源覆盖的全局 `torrents.code_key`；本源身份缺失的关系按 hash 隔离，不把同番号其它来源作品串入；源级位次/发售日/`min_year` 证据跟随本源身份。
- **单源分页查询**：新版移除两个依赖 Python UDF 的持久化表达式索引（`idx_sc_source_norm` / `idx_si_source_code_norm`），迁移副本会删除它们；保留普通 `source_id` 索引、批次范围过滤与计数裁剪（普通单源计数不再附带无关 `site_codes`/`code_ratings` join，`min_year` 计数与行查询按来源键裁剪，`versions_for_codes` 只查请求键）。不再使用或宣称规范化 UDF 表达式索引加速。
- **旧连接写入兼容**：迁移副本会 `DROP` 上述两个持久化 UDF 表达式索引；旧式不注册新 `suk_*` UDF 的 SQLite 连接已在**本地合成迁移副本**上实际写入/更新 `source_items` 与 `site_codes` 成功。该实测**不是上一版正式镜像，也不是生产**。
- **本次后端验证**：上述补修的定向回归 **176 passed**（本地；改动文件为 `backend/app/sites_javdb.py`、`backend/app/db.py`、`backend/app/repo.py`、`backend/app/repo_list.py`、`backend/app/selector.py` 与 `backend/tests/test_subscription_pagination_regression.py`、`backend/tests/test_time_evidence_javbus.py`），`git diff --check` 通过。该 176 项是本次补修验证，**未包含于历史冻结的 1000 passed 验收**。性能相关仅本地合成数据查询计划/批次裁剪断言，不记录旧索引加速数字，不代表生产数据性能实测。

## 前端变更

- **站点位次三态与旧响应**：来源视图卡片/详情按 `site_rank_state=current/historical/none` 显示「当前采样/历史位次/不显示」；旧响应缺 `site_rank_state`/`site_rank_current` 但有 `site_rank/site_rank_at` 时显示「采样状态未记录」，不推断为当前；全库/混合视图即使响应带 rank 字段也不显示。卡片使用已提交结果 `resultSourceView`，切换来源未返回前旧卡保持旧来源视图口径。
- **健康面板（含冻结后诊断补修）**：JavBus 覆盖区显示 `游标重对齐`/`游标缺锚点`（`coverage.external.cursor_realigned/cursor_anchor_miss`），轮次显示 `JavBus 游标重对齐`/`JavBus 游标缺锚点`，并附字段说明。解析覆盖区按来源类型区分：
  - 分页 RSS（`kind=nyaa`）显示「最近一轮分页 RSS 解析」：`原始条目`/`去重保留`/`泛丢弃量（含同页与跨页重复）`/`跨页重叠（泛丢弃量子集）`；
  - 通用 RSS（`kind=rss`）显示「最近一轮通用 RSS 解析」：`原始条目`/`保留条目`/`丢弃量（含重复或无法识别身份的条目）`，不显示分页专属跨页重叠；
  - 技术统计按来源类型筛选适用键（`javbus_*` 仅 JavBus，`feed_cross_page_overlap` 仅分页 RSS，其余 `feed_*` 按 RSS 类型），旧轮次/旧覆盖缺值显示「未知」，真实 0 保留 `0`；面板说明明确泛丢弃量与跨页重叠不可混用。
- **游标重试与失败语义**：续页 `cursor_invalid` 自动丢弃旧游标并按当前查询重载首屏；成功换新游标并解除阻断，失败保留旧列表并阻断旧续页直到同查询首屏成功；同一查询连续失效停止自动重试；普通同查询刷新失败保留原有效游标；A→B→A 查询往返阻断与晚到旧响应丢弃按已提交结果签名处理。
- **编辑来源路径**：来源健康面板的「编辑来源」链接改用 `appPath` 生成应用内路径，兼容子路径部署。

## 验证

### 历史冻结联合验收（补修前）

以下为 2026-12-27 冻结联合验收记录（`/tmp/opencode/suk-three-source-acceptance/final-run/frozen/`），使用**真实本地 API**（`127.0.0.1:8798`）与**合成数据**，未访问真实 JavDB/JavBus/Sukebei、生产或真实凭据：

- **后端**：全量 **1000 passed**（exit 0）；fixture **109** 项、双排序游标 **19** 项、checkpoint probe 通过。
- **前端**：**284 passed（32 files）**、`tsc` 通过、`vite build` 通过（exit 0）。
- **迁移矩阵**：`migration-matrix.json` ok=true，**7/7** cases。
- **浏览器**：`browser-evidence.json` ok=true，**41 项检查**；18 张截图；167 个请求全部发往 `127.0.0.1`，外部请求 0，控制台错误 0，HTTP 状态 161×200 + 1×400（预期 stale cursor）。联合脚本**禁用 `IntersectionObserver` sentinel 自动触底**，改用显式「加载更多」按钮验证同秒换位版本 2→3、真实 400 `cursor_invalid` 与同查询首屏恢复。
- **边界**：冻结快照起止 app digest 一致、HEAD 未变、`git diff --check` 为空；历史冻结的 1000/284/7/7/41 在本次补修前取得，**不包含**下面的后续补修。

### 本次补修（冻结之后）

- **前端最终**：**285 passed**，`tsc` 与 `vite build` 通过（健康面板按分页/通用 RSS 区分指标与文案、JavBus 游标诊断与 `appPath` 补修）。
- **后端补修**：JavDB 无效列表盒、单源来源身份隔离与单源分页查询重复扫描的修复随本版发布；本次后端定向回归 **176 passed**（本地；`sites_javdb.py`/`db.py`/`repo.py`/`repo_list.py`/`selector.py` 与 `test_subscription_pagination_regression.py`、`test_time_evidence_javbus.py`），`git diff --check` 通过；**不并入历史冻结的 1000 passed**。新版移除两个持久化 UDF 表达式索引，保留普通 `source_id` 索引与批次范围/计数裁剪；旧式不注册新 `suk_*` UDF 的 SQLite 连接已在本地合成迁移副本实际写入/更新 `source_items`/`site_codes` 成功（**非上一版正式镜像、非生产**）。性能相关仅本地合成数据查询计划/批次裁剪断言，不记录旧索引加速数字。
- 本次不新增本地浏览器/环境演练；正式发布前完整验证由 CI 发布门禁执行，CI 结果以实际运行记录为准。
- **发布工具**：停机安全与回滚固定摘要（本地工具回归 **54 passed**，`test_release_remote.py` + `test_rollback_gate.py`）：`compose_stop` 必须通过 `docker inspect` 证明容器已停（`Running=false` 且 `Status∈{created,exited,dead}`；`no such object/container` 视为已停；其它错误/非法 JSON fail closed），无法证明停止则不进 gate/不启动/不写状态；显式 tag 回滚必须带固定 `EXPECTED_DIGEST`，默认 previous 使用 `.suk-release.json` 已保存 digest；`compose_up` 固定为 `docker compose up -d --no-deps --force-recreate --no-build suk`。本地准备阶段未执行停服/发布，**生产未使用**。

## 发布与回滚

正式镜像由 GitHub Actions `Release image` 在完整 CI 通过后构建并发布，使用不可变 digest；升级使用 `scripts/upgrade.sh TAG EXPECTED_DIGEST`，回滚默认使用状态文件保存的 previous（`scripts/rollback.sh`），不猜测 digest、不降到 `latest`。实际镜像 digest、previous 与部署记录由 CI/部署流程按实际结果记录，不在本说明中预填。

升级前备份口径为当前实现的数据库归档（`suk.db` + `secret.key`，不是完整 data 目录备份）；需要媒体时显式 `--media`。

## 文档同步

- `docs/ARCHITECTURE.md`、`docs/DESIGN.md`、`docs/EXTERNAL-API-CANDIDATE.md`、`docs/THREE-SOURCE-INTEGRATION-REVIEW.md`：同步三源时间/排序/分页契约、榜位迁移/空榜/骨架、JavBus 规范番号/旧键/同源回填、诊断 JSON、历史冻结验收（1000/284/7/7/41）、本次前端 285/构建及后端补修 176 passed（不并入历史 1000；含 UDF 表达式索引移除与旧连接本地合成迁移副本实测）的边界。
- `docs/DEPLOY-REMOTE.md`：不可变 digest 发布/回滚流程、实际 compose 命令、备份内容、停机确认与显式 digest 固定摘要、54 项本地工具回归与生产未使用。
- `README.md`：当前版本指向 `v2026-12-27a`，并链接本发布说明。

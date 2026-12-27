# 三源集成审查与排查（JavDB HTML / JavBus API / Sukebei RSS）

日期：2026-12-27。本文按工作区当前源码与合成测试整理，只使用中性示例（`SYN-*`、`example.invalid`），不读取真实业务记录、凭据、浏览器登录态或远端。

**证据边界（先看这一段）**

- 本次审查没有连接真实 JavBus API；工作区文档里 2026-12-23 的连接/授权记录属于历史记录，不能当作当前线上可用性证明。
- JavDB HTML 与 Sukebei RSS/列表页只有先前公开页面/RSS 的结构核对记录；本轮没有发起外部请求，无法确认这些站点现在的页面结构、排序或可用性。
- 下文凡标「工作区」「合成测试」的结论，均只证明当前源码、本地夹具与冻结联合验收记录的行为；**冻结联合验收已完成（本地真实 API + 合成数据），但真实上游站点、生产部署与真实凭据仍未验证**，不能把本地/冻结验收表述为线上已实现。
- 冻结联合验收证据（`/tmp/opencode/suk-three-source-acceptance/final-run/frozen/`，日志与 `browser-evidence.json`）：后端全量 **1000 passed**；前端 **284 passed**（32 files）、`tsc` 与 `vite build` 通过；迁移矩阵 **7/7**；浏览器 **41 项检查**通过（18 张截图、167 个请求全部为 `127.0.0.1`、外部请求 0、控制台错误 0、161×200 + 1×400 预期 stale cursor）。使用**真实本地 API**（`127.0.0.1:8798`）与**合成数据**（`合成源`/`JDA-*`/`SYN-*`），未访问真实 JavDB/JavBus/Sukebei、生产或真实凭据。
- 联合脚本说明：测试上下文**禁用 `IntersectionObserver` sentinel 自动触底**，改用显式「加载更多」按钮验证同秒换位后的真实 400 `cursor_invalid` 与同查询首屏恢复；真实前端代码、真实本地 API 与真实浏览器 profile 均参与。后续补修（前端诊断、后端无效榜单/单源身份/分页查询）**尚未纳入本批冻结证据**；补修状态见下一条。
- 冻结之后补修（2026-12-27）：前端最终 **285 passed**、`tsc` 与 `vite build` 通过；后端补修 JavDB 无效列表盒、单源来源身份隔离与单源分页查询重复扫描，本次后端定向回归 **176 passed**（本地；`backend/app/sites_javdb.py`、`db.py`、`repo.py`、`repo_list.py`、`selector.py` 与 `backend/tests/test_subscription_pagination_regression.py`、`test_time_evidence_javbus.py`），`git diff --check` 通过；该 176 项**未包含于历史冻结的 1000/284/7/7/41**。新版移除两个持久化 UDF 表达式索引，保留普通 `source_id` 索引与批次范围/计数裁剪；旧式不注册新 `suk_*` UDF 的 SQLite 连接已在本地合成迁移副本实际写入/更新 `source_items`/`site_codes` 成功（**非上一版正式镜像、非生产**）。本次不新增本地浏览器/环境演练，CI 结果以实际运行记录为准；性能相关仅本地合成数据查询计划/批次裁剪断言，不记录旧索引加速数字，不代表生产数据。
- 冻结快照边界：起止 app digest 一致、HEAD 未变、`git diff --check` 为空；release tooling digest 独立记录且起止一致。发布材料见 `docs/RELEASE-NOTES-v2026-12-27a.md` 与 README；最终快照、镜像 digest、previous 与部署事实由实际发布/部署流程记录，不预填。

## 1. 一页结论

| 源 | 时间证据与排序口径 | 分页 / 增量 | 单源与混合视图 | 历史位次与游标 | 诊断与主要限制 |
| --- | --- | --- | --- | --- | --- |
| JavDB HTML | 列表日期=发售日（Asia/Shanghai 日精度，写 `site_codes.release_at`）；详情行内绝对时间才进入发布时间证据（支持 `day`/`minute`/`second`，无时区的钟点时间不采信）。单源默认 `source_order`，显式 `added` 保留旧兼容。 | 有界列表页 + 详情预算 + `detail_pending/detail_state` 增量复检；磁力锚点 200/提交 40；同轮重复详情去重。空首屏是合法 0 条快照（清旧 current、保留历史位次、升采样版本并失效游标）；骨架占位/未知结构失败并保留原快照。 | 源视图只读本源 `source_items` 时间/发售日/位次；混合视图用全局合并后的发布时间或 `first_seen`，不借用站点 rank。 | 每次完整列表采样更新 `site_rank_current` 并在同事务递增 `sources.rank_sample_version`：当前样本排前、历史留榜排后；`source_order` 与 JavDB 单源 `added` 游标都绑定 `rank_sample_version`，新采样（含空样本/同秒换位）后旧游标 400 `cursor_invalid`。 | 榜位 API 暴露 `site_rank/site_rank_at/site_rank_current/site_rank_state`；仅 rank+有效采样时间证据可 current，仅发售日/无证据为 none；冻结浏览器验收已覆盖 current/historical 与旧响应「采样状态未记录」；真实站点/生产未验证。 |
| JavBus API 正式源 | `shareDate` 是来源分享时间（Asia/Shanghai，`day`/`minute`/`second`），只进 `source_published_at`，不是种子级 `torrent_posted_at`；作品 `date` 是独立发售日（Asia/Shanghai）。单源默认 `date`，`added` 用本源 `first_at`。 | 列表 `max_pages` 1–3（默认 1）/ `max_details` 1–30（默认 12），不传 `type` 默认 `normal`；`/api/magnets` 显式 date-desc、响应最多 200 行/256 KiB，先逐行验证/去重再本地排序、取消前 20 截断；`javbus.cursor.v2.<source_id>` 保存 page/offset/wraps/anchor/last_id、磁力检查点、head/recheck/lane/seen，与 items/works 同事务提交；按需搜索仅发送兜底。 | 写读统一规范番号（`suk_code_key`），旧横线键与规范键匹配不重复；旧库同源证据回填不借全局番号；源视图只读本源关系时间/发售日。 | 作品列表/磁力续扫用稳定 ID/infohash 对齐；头部短扫与旧作品公平复查共用既有 `max_details` 配额；有界补采，不保证完整覆盖。 | `javbus_cursor_realigned/anchor_miss` 与 `javbus_magnet_realigned/anchor_miss/cursor_reset` 等进入白名单/轮次/健康接口并由合成测试覆盖；上游无全站最新磁力端点；前端分享日期/时间精度与逐来源证据已接入（307 passed + 构建）；真实 API/生产未验证。 |
| Sukebei RSS / 历史补采 | RSS `pubDate` 是绝对 UTC 时间；显式 UTC 午夜仍是 `second` 精度，纯日期才 `day`。源视图用本源 `source_published`，混合视图用全局可信时间或 `first_seen`。 | RSS 按 `feed.nyaa_pages` 抓 1–3 页，每页 75 条，短页停止，按小写 infohash 去重；历史补采按 `feed.max_items` 翻列表页，最多 12 页/轮，无持久化游标。 | 单源 `added` 用 `source_items.first_at`；混合 `added` 用 `torrents.first_seen`；源视图不读全局 rank/其他源时间。 | `days` 窗口用冻结锚点的闭区间；游标 v4 绑定筛选/排序/锚点；同 `first_seen` 用 infohash 稳定排序；游标失效重载/普通刷新/查询往返失败语义见 §6.3。 | `feed_cross_page_overlap` 与泛丢弃口径已通过后端合成测试；冻结浏览器验收已覆盖泛丢弃/跨页重叠（5/3/2/1）与 0/未知；真实 RSS/生产未验证。 |

## 2. 三源共用的读取契约

### 2.1 时区与时间字段

工作区统一入口是 `backend/app/time_evidence.py`：

- `javdb*` 与 `javbus*` 的来源时区是 `Asia/Shanghai`；RSS/Sukebei 及其它来源是 `UTC`。
- 同一来源的日精度按来源地日历日比较；`min_year` 的年份起点也按 `Asia/Shanghai` 计算，不跟宿主机时区漂移。
- 日精度与同日精确时间兼容；分钟精度按分钟桶比较，小时精度按小时桶比较，秒精度要求相等。证据精度只允许向更细方向补全（`day < hour < minute < second`），不降级。
- 字段分工：
  - `published_at`：历史兼容列（RSS 是发帖时刻，番号站是发售日），不应当作统一发布时间。
  - `torrent_posted_at`：种子级发布时间；JavBus 的 `shareDate` 不是种子级时间，源视图/DTO 不把它写到这里。
  - `source_published_at`：源站明确给出的发布时间或分享时间。
  - `time_kind` / `time_precision` / `time_source` / `time_conflict` / `time_raw`：口径、精度、来源、冲突与原始证据；`time_raw` 上限 500 字符，冲突时按排序去重合并，不无限增长。
  - `first_seen` / `source_items.first_at`：首次发现时间，只表示「本库第一次见到」，重复采集不刷新。
  - `site_codes.release_at` / DTO `release_date`：来源作用域的作品发售日；缺失保持 NULL/0，不拿上传时间或首次发现补。
- 全局合并规则（`repo._merge_global_time`）：
  - 显式种子发布时间（如 RSS 上传、JavDB 详情时间）与 share-only 回退（如 JavBus `shareDate`）是不同事件，不是互相矛盾的证据；显式时间优先，后到的 share-only 不会覆盖显式时间，也不制造跨事件冲突。
  - 只有 share-only 证据时，全局保留带标签的 `source_published` 回退；来源视图仍只显示该来源自己的证据。
  - 同一事件类的证据不兼容才记 `time_conflict=1`；已有冲突后即使补到兼容的更高精度，也只细化派生时间并保留全部原始冲突值，不清冲突、不改 raw。
- DTO 与折叠组：
  - 冲突或非 `source_published` 的行，API 把 `torrent_posted_at/source_published_at` 序列化为 NULL，返回 `time_kind=unknown`、`time_precision=unknown`、`time_is_proxy=true`，但保留 `time_conflict/time_raw`。
  - 日精度的 `time_date/time_tz` 用可信有效时间按来源时区计算；折叠组用 `_g_time/_g_hash/_g_kind/_g_prec` 暴露组排序时间，日精度在 `_g_prec` 里编码为 `day@Asia/Shanghai` 或 `day@UTC`。

### 2.2 排序与视图

| 排序 | 全局 / 混合视图 | 单源视图 | 时间窗口（`days`） |
| --- | --- | --- | --- |
| `date`（默认） | 可信发布时间优先，缺失回退 `first_seen` | 本源可信 `source_published` 优先，缺失回退本源 `first_at` | 与排序维度一致；组内取最大时间 |
| `published` | 只看可信发布时间；冲突/未知降级为 unknown 并排最后 | 只看本源确认且无冲突的 `source_published` | 只筛可信发布时间 |
| `first_seen` | 只看 `torrents.first_seen` | 只看 `source_items.first_at` | 只筛首次发现 |
| `added` | 只看 `torrents.first_seen`，不受 `site_rank`/采样时间影响；同值按 infohash 稳定 | 非 JavDB 源用本源 `source_items.first_at`；单个 JavDB 源显式 `added` 保留旧 `sort_added`/`site_rank` 兼容 | 非 JavDB 单源用 `first_at`；JavDB 单源兼容分支沿用 `COALESCE(pub, first)`；混合用 `first_seen` |
| `source_order` | 非 JavDB 视图回退 `date` | 仅当前 JavDB 来源视图有效：最新完整样本行优先按位次，历史留榜行排后 | 与 `date`/`published` 的相应表达式一致 |
| `discovered` | 发现事件时间（首次收录/新来源关系），不是发布时间；有 `discover` 时强制此排序 | 来源视图用本源 `first_at` | 发现窗口独立冻结锚点 |

- 前端只在「单个来源元数据已确认是 JavDB 且用户没有显式选排序」时隐式使用 `source_order`；显式排序不被覆盖。显式 `source_order` 离开 JavDB 来源时按后端契约回退 `date`，但显式偏好保留，回到 JavDB 来源可恢复。
- 单源视图的时间、体积、发售日、位次只读该源自己的 `source_items`/`site_codes`；混合视图才使用全局 `torrents` 证据。混合视图不泄漏 JavDB 站点 rank。
- `sort=source_order` 只对当前 JavDB 来源视图有意义，不代表全站榜；采样页数受来源配置上限约束。

### 2.3 游标与窗口

- 游标格式为 `["v4", sha1(签名), k1, k2, rowid, anchor]`。签名包含 `time_v=4`、排序、折叠/全版本、来源、查询/分类/体积/评分/语言/年份/时间、下载与历史筛选、`work_prop`（去重排序后的 token）、`work_prop_mode`、`infohash`、关注修订、qB 快照摘要等。
- `sort=source_order` 与单个 JavDB 来源的显式 `sort=added`（包括 `source_id` 单源兼容分支与 `code_source_id` 站点视图）的签名额外包含 `rank_sample = sources.rank_sample_version`。每次完成列表采样写榜位时，`sources.rank_sample_version` 在同一 SQLite 事务内递增；即使 `site_rank_at` 落在同一秒，换位也会使旧游标返回 400 `cursor_invalid`。混合/全局 `added` 和非 JavDB 单源 `added` 不使用该版本号。
- `rank_sample_version` 通过幂等迁移加入 `sources`（旧库默认 0）；`site_codes.site_rank_current` 旧库迁移默认 0，旧榜位在下一次完整采样前视为历史留榜，不冒充当前榜。
- 旧版本游标（v3）或筛选/排序/模式/来源变化后的游标一律 400 `cursor_invalid`；前端应丢弃游标并从第一页重载。
- `days` 窗口使用服务端锚点：优先游标内锚点，其次显式 `window_anchor`，否则取当前时间；范围是 `[anchor - days*86400, anchor]` 闭区间。追加比锚点更新的条目不会进入已冻结窗口；不宣称跨请求的通用数据库快照一致性。

## 3. JavDB HTML

### 3.1 抓取与增量

- 列表按来源配置的 `pages`（工作区上限 20）逐页抓取，每个列表 box 从 0 开始记位次；被 `min_year`、`magnet_only`、`fresh_only` 过滤掉的 box 仍参与位次编号。
- **空页、骨架占位与未知结构分开**：`_list_page_state` 将单页分为 `items` / `empty` / `unknown`。`div.movie-list` 真正无子元素且无文本，或容器/正文是明确空态文案（无链接），判为 `empty`；有盒子判为 `items`；容器内只有无文本子元素（骨架/加载占位）或其它无法识别的登录/布局页判为 `unknown`。
  - 首屏或后页 `unknown`（含骨架占位）：记 `list_layout=1` 并抛出列表错误，不调用 `rank_cb`，保留上一份完整榜位与 `rank_sample_version`，不重试匿名/自动登录。
  - 首屏 `empty`：是合法 0 条样本（`list_empty=1`），会调用 `rank_cb([], at)` 提交空快照：旧行 `site_rank_current` 置 0、保留历史 `site_rank/rank_at`、同一事务递增 `rank_sample_version`，使 `source_order` 与 JavDB 单源 `added` 旧游标失效；旧行仍可在新首屏以 historical 展示。
  - 后页 `empty`：视为列表结束；前面已读页的位次仍构成一次完整样本并提交（`rank_cb` 只调用一次）。
  - 合成用例：`test_javdb_later_page_unknown_structure_rejected_but_explicit_empty_is_complete`、`test_javdb_explicit_first_screen_empty_commits_zero_snapshot_and_invalidates_cursors`、`test_javdb_first_page_skeleton_unknown_keeps_snapshot_but_explicit_empty_marker_commits`。
- 列表页全部成功（包括合法的首屏/后页空态结束）后才会调用 `rank_cb` 写位次；中途列表页失败或未知/骨架结构会停止本轮且不写部分 rank 快照，保留上一份完整样本。
- 详情受 `max_details`、`detail_state` TTL、失败退避、同站冷却和待复检预算约束；同一轮相同详情身份去重，详情缓存 600 秒、最多 64 条；只有身份匹配且结构确认的详情才提交版本/时间/评分。
- 磁力锚点最多检查 200 个，按「1–10 GiB 且体积大的优先」最多提交 40 个；超出预算的记录仍保留为未入选，不当作不存在。
- `detail_pending` 记录扫描到但被预算推迟的详情；下一轮按新作品 / 待复检 / 到期公平分配预算，硬冷却优先于列表信号变化。部分详情失败保留成功条目并标记 partial；全部计划详情失败才判源失败。

### 3.2 时间与排序

- 列表日期是作品发售日（只有日期），按 `Asia/Shanghai` 当天 0 点写入 `site_codes.release_at`；它不等于种子发布时间，也不参与可信发布时间排序。
- 详情页行内时间只从确认的唯一 hash 容器读取；只有带时区偏移/`Z` 的绝对时间或纯日期才可解析：
  - 纯日期 → `day` 精度，按 `Asia/Shanghai` 解释；
  - `YYYY-MM-DDTHH:MM+08:00` 一类 → `minute` 精度；
  - 带秒 → `second` 精度；
  - 带钟点但没有时区偏移、非法或超过当前时间 +86400 秒 → unknown，不猜。
- 同详情内同 hash 多行时间按精度合并；兼容的细精度可细化时间，不兼容记 `time_conflict=1` 并保留全部 raw；详情没有可用绝对时间时条目仍可入库，但 `time_kind` 不是可信 `source_published`，只回退首次发现代理。
- 单源默认排序是 JavDB 的 `source_order`；显式 `sort=added` 在单个 JavDB 来源视图保留旧 `sort_added`/`site_rank` 兼容分支。混合视图的 `added` 严格用 `first_seen`，不受 rank 或采样时间污染。

### 3.3 历史榜位、迁移与游标失效

- `touch_site_ranks` 把一次完整列表采样视为当前快照：先把该来源旧行的 `site_rank_current` 置 0，再把本次出现的番号 upsert 为 1，并写入 `site_rank/site_rank_at`。同一轮多页重复番号只保留第一次出现的位次。
- 已离开当前列表的番号保留历史 `site_rank/site_rank_at` 与 `site_rank_current=0`；从待复检 backlog 补抓的 off-list 条目也保持历史样本时间，不刷新榜位时间，不排到当前样本之前。
- `sort=source_order` 的排序键：当前样本行优先（`site_rank_current=1` 且 rank 非空），再按 rank 升序，历史留榜行在后；历史位次可展示，但不是当前榜。
- **持久版本与游标**：每次完整采样在写榜位的同一 SQLite 事务内执行 `UPDATE sources SET rank_sample_version = COALESCE(rank_sample_version,0)+1`；`source_order` 与单个 JavDB 来源的显式 `added`（`source_id` 单源兼容与 `code_source_id` 站点视图）游标签名都使用 `rank_sample = sources.rank_sample_version`，不再依赖 `MAX(site_rank_at)`。同一秒内换位也会递增版本并使旧游标返回 400 `cursor_invalid`，前端应回第一页；这是预期行为，不是分页丢失。合成用例：`test_same_second_rank_swap_invalidates_source_order_and_javdb_added_cursors`。
- **历史迁移与旧数据边界**：
  - `sources.rank_sample_version` 与 `site_codes.site_rank_current` 均通过幂等 `ALTER TABLE` 补列；**新库 `CREATE TABLE` 与旧库迁移的 `site_rank_current` 默认值均为 0**，`rank_sample_version` 默认 0。
  - 启动时强制证据不变量：`site_rank_current<>0` 但缺少真实 `site_rank` 或 `site_rank_at`（NULL/<=0）的行一律清 0；上一迭代中已有真实 rank+采样时间的行保留可信（即使旧默认值为 1），显式 historical 行保持 0；不回填、不猜测当前榜。仅发售日（`release_at`）或无 rank/rank_at 证据的行不会是 current。
  - 旧 `site_codes` 行保留原 `site_rank/site_rank_at`，无有效采样证据时 API 返回 `site_rank_current=false`、`site_rank_state="none"`；有历史 rank/rank_at 但非当前为 `historical`；真实 rank+有效采样时间且 current=1 才为 `current`。
  - 合成用例：`test_old_database_rank_column_migration_is_conservative_and_api_state`、`test_previous_iteration_default_current_migration_keeps_trusted_samples`、`test_release_only_and_no_evidence_rank_rows_are_not_current`、`test_site_rank_state_exposes_current_historical_and_none`。
- **榜位 API 字段**：来源视图（或行上带 `site_rank_current` 时）的 `/api/feed` 条目包含 `site_rank`、`site_rank_at`、`site_rank_current`（布尔）与 `site_rank_state`（`current` / `historical` / `none`）。API 只在 `site_rank` 非空且 `site_rank_at` 非空且 `>0` 时承认位次证据；否则即使原始 `site_rank_current=1` 也返回 `site_rank_current=false`、`site_rank_state="none"`。当前样本且证据有效为 `current`，有历史证据但非当前为 `historical`。混合/非来源视图不暴露这组 rank 字段。
- **前端展示（当前契约；冻结浏览器验收已覆盖）**：`frontend/src/siteRank.ts` 只在来源视图解析位次：`site_rank_state` 为 `current`/`historical`/`none` 时直接使用；若旧响应缺 `site_rank_state` 但有布尔 `site_rank_current`，按布尔降级；两者都缺但有 `site_rank`/`site_rank_at` 时显示「采样状态未记录」（内部 `unknown`），绝不推断为 `current`；`none` 或无 rank 时不显示。卡片显示「站点位次 第 N 位 · 当前采样/历史位次/采样状态未记录 · 位次采样时间 …」，详情弹窗同样展示并说明不是发布时间/分享时间/收录时间；混合视图即使响应带 rank 字段也不显示。`FeedPage` 用已提交结果 `resultSourceView` 传给卡片，切来源/筛选但新响应未成功前，旧卡仍保持旧来源视图的位次显示/隐藏，成功后才切换。前端测试见 `TorrentCard.test.tsx`、`DetailModal.test.tsx`、`FeedPage.test.tsx`；冻结浏览器验收 `browser-evidence.json` 已覆盖 JavDB 当前/历史位次列表与详情、旧响应「采样状态未记录」、混合视图隐藏与已提交来源口径。

### 3.4 诊断与限制

- 可用轮次统计：`details_planned/attempted/success/failed/empty`、`details_unattempted`、`identity_matched/mismatched/unreadable`、`anchors_total/invalid/duplicate/truncated/submitted`、`pending_*`、`time_trusted/time_conflict` 等；通过 `/api/sources/health` 与 `/api/sources/health/rounds` 读取。
- 限制：本轮没有连接 JavDB；页面结构/反爬/排序来自先前记录；榜单是配置页数的有界采样，不是完整站点榜；详情预算意味着新作品不一定在同一轮全部出现。

## 4. JavBus API 正式源

### 4.1 边界与增量

- 正式源只访问固定列表/详情/磁力路径（`GET /api/movies`、`GET /api/movies/{id}`、`GET /api/magnets/{id}?gid=&uc=&sortBy=date&sortOrder=desc`）；`GET /api/movies/search` 仅在发送兜底按需调用（`fetch_work`: search→detail→magnets），不参与后台默认采集。使用 `j-auth-token` 请求头，不跟随跳转；响应上限 256 KiB、超时 12 秒；列表 `max_pages` 1–3（默认 1）、`max_details` 1–30（默认 12），不传 `type`，上游默认 `normal`；磁力响应最多 200 行；默认刷新间隔 `feed.javbus_interval_sec=21600`，范围 1800–86400。
- 上游契约（javbus-api v2.1.6/main）：`/api/magnets/{movieId}` 必须带 `movieId`+`gid/uc`，上游默认 `size-desc` 且缺失值日期比较不完整；SUK 显式请求 `sortBy=date&sortOrder=desc`，但对响应逐行验证、按 infohash 去重（优先可证最新 `shareDate`）后本地按可证 `shareDate` 新→旧、未知在后排序；取消预验证前 20 截断（`MAX_MAGNETS_PER_WORK=20` 仅旧游标指纹兼容）；上游无全站最新磁力端点，不能承诺全站最新或完整覆盖。
- 授权撤销或未确认的正式源在适配器入口 fail closed；令牌缺失/401/403/跳转按鉴权失败停止。版本阶段缺少 `gid/uc` 时只记 `javbus_versions_blocked` 并保留作品资料，不造版本。
- 详情失败（非阻塞原因）会记录并前进；磁力失败停在当前作品磁力检查点，下一轮重试同一作品；达到条数上限时停在当前作品磁力检查点（`anchor/last_hash/offset`），不丢进度。

### 4.2 时间与排序

- `_parse_share_time` 完整解析 `shareDate`：
  - `YYYY-MM-DD` / `YYYY/MM/DD` → `day`，按 `Asia/Shanghai`；
  - `YYYY-MM-DD HH:MM` / ISO 带分钟 → `minute`；
  - 带秒 → `second`；
  - 带 `Z` 或偏移的 ISO 会换算到 `Asia/Shanghai`；缺失/非法保留条目但记 unknown/invalid。
- 入库时 `source_items.posted_at` 取 `shareDate`；`torrent_posted_at=0` 表示上游没有种子级时间。源视图 DTO 把 `source_published_at` 设为 share 时间，把 `torrent_posted_at` 置 NULL；全局合并时显式种子发布时间优先于 share-only 回退，且不会把两者判成冲突。
- 作品 `date` 独立解析为 `Asia/Shanghai` 日精度的发售日，写来源作用域的 `site_codes.release_at`；不拿 `shareDate` 冒充发售日。
- JavBus 没有 JavDB 式站点 rank；单源默认 `date`，显式 `added` 用本源 `source_items.first_at`，`source_order` 在非 JavDB 视图回退 `date`。

### 4.3 分页、锚点续扫与保证边界

- 游标键 `javbus.cursor.v2.<source_id>`（无 id 时按 origin 摘要），指纹包含来源 id、origin、启用状态、external_api、凭据修订、授权状态、契约、参数摘要、`max_pages`、`max_details`、`limit`、`max_magnets`（兼容旧指纹）。指纹不匹配或 `page > max_pages` 时重置到第 1 页/偏移 0，并记 `javbus_cursor_reset`。
- 游标保存 `page`、`offset`、`wraps`、`anchor`（本页下一个待处理作品 id）、`last_id`（本页最后一个已处理作品 id）、磁力检查点 `magnet`（`work_id/anchor/last_hash/offset`）、`head`、`recheck`/`recheck_magnet`、`lane`、`seen`。游标只在 `upsert_items` 与 `upsert_javbus_works` 同一 SQLite 事务提交成功后写入；提交失败回滚本轮 items 并报 `persist_failed`，磁力失败保留旧检查点。
- 作品列表续扫只对「本轮第一页」应用同页对齐（`_resolve_resume_offset`）：
  1. `anchor` 在当前页找到 → 使用其当前位置；位置与保存 offset 不同记 `javbus_cursor_realigned`。
  2. `anchor` 缺失 → 记 `javbus_cursor_anchor_miss`；若 `last_id` 找到 → 从 `last_id + 1` 继续，位置不同记 `realigned`。
  3. 两者都缺 → 保持保存的旧 offset，不额外请求、不重置为 0、不声称完整覆盖。
  4. 回绕（无下一页或达到 `max_pages`）→ `page=1, offset=0, wraps+1`，清空 `anchor/last_id`，记 `javbus_cursor_wrapped`。
- 磁力续扫在单个作品的有序磁力列表内用稳定 infohash：`anchor` 命中其位置，缺失记 `javbus_magnet_anchor_miss` 并退回 `last_hash+1`，仍缺保持有界 `offset`；位置变化记 `javbus_magnet_realigned`；不兼容旧磁力状态记 `javbus_magnet_cursor_reset`。头部插入不跳过旧条目，旧条目按检查点继续。
- 调度分 `history`/`head`/`recheck` 三条 lane，共用既有 `max_pages`/`max_details`/`limit` 预算：`max_details>=3` 时 head/recheck 各 `max(1, max_details//5)`，history 取剩余；不足 3 时按轮换顺序分配，剩余预算同序复用，不额外请求。头部短扫发现页首新增前缀（`head.pending` 上限 500）按配额处理，不重写历史位置；回绕后或既有已回绕游标把本源已知作品加入持久 `recheck` 队列（上限 5000，`seen` 上限 5000）轮转复查。
- **保证边界**：
  - 头部短扫按配额捕获新插入前缀，旧锚点仍会到达；但头部积压、重排/删除和列表外旧作品复查均为有界补采，不保证立即全量或无漏采。
  - 上游未知排序与并发变化下，锚点/`last_hash` 都缺时只做有界位置续扫；诊断计数只说明发生了对齐/缺锚点，不证明完整性。

### 4.4 诊断与验证状态

- 既有统计：`javbus_cursor_hit/reset/wrapped/save_failed`、列表/详情/磁力/体积/时间/日期/元数据计数；新增 `javbus_magnets_duplicate`、`javbus_magnet_realigned`、`javbus_magnet_anchor_miss`、`javbus_magnet_cursor_reset`。
- `javbus_cursor_realigned`、`javbus_cursor_anchor_miss` 已进入适配器 `_STAT_KEYS`、`sources._STAT_KEYS`、`source_rounds` 持久化、`source_health` 的 `coverage.external.cursor_realigned/cursor_anchor_miss` 与健康接口，并由 `test_feed_collection_phase2.py` 的合成用例验证入库/轮次/健康接口；新磁力统计进入同一白名单/轮次/健康接口 `coverage.external.magnets_duplicate/magnet_realigned/magnet_anchor_miss/magnet_cursor_reset`，由 `test_javbus_magnets.py` 与 `test_javbus_cursor_atomic.py` 覆盖。
- **前端健康面板（当前契约；冻结浏览器验收已覆盖）**：覆盖区显示 `游标重对齐` ← `coverage.external.cursor_realigned`、`游标缺锚点` ← `coverage.external.cursor_anchor_miss`；轮次技术统计显示 `JavBus 游标重对齐` ← `javbus_cursor_realigned`、`JavBus 游标缺锚点` ← `javbus_cursor_anchor_miss`。旧轮次缺值显示「未知」，真实 0 显示 `0`（`counterNum`/技术统计缺值不使用 0 兜底）；面板附字段对照说明。前端测试见 `SourceHealthPanel.test.tsx`；冻结浏览器验收 `browser-evidence.json` 实测 JavBus 重对齐 1、缺锚点 0、保存失败「未知」。**后端与冻结本地联合验收已覆盖；真实 JavBus API 与生产未验证。** 新磁力统计字段、分享日期/时间精度与逐来源 SourceOption 证据展示已接入（前端 307 passed + 构建）。实际 JSON 键与缺值语义见第 6.2 节。

### 4.5 番号规范化、旧横线键兼容与同源证据回填

- **写入**：JavBus `_work_item` 以作品/磁力来源的展示番号为 `code`/`code_key`（如 `SSIS-406`），`source_items.source_code_key` 保存该来源自己的展示形式；`site_codes` 的 release-only 写入使用统一规范 key（`parse_code`/`normalize_query`，如 `SSIS406`）且 `site_rank_current=0`，不把发售日写入位次/current。
- **读取**：SQL 辅助 `suk_code_key` 对两侧番号做同一规范归一；`/api/feed`、`/api/codes/{key}`、`versions_for_codes` 与 `site_codes` JOIN 都能让规范键（`SSIS406`）与旧横线键（`SSIS-406`）互相匹配，并按 `(source_id, 规范化番号)` 确定性选一行，避免 legacy+new 双行重复；`min_year`/release 日期仍按来源作用域匹配，不跨源借用。
- **旧库同源回填**：`source_items.source_code_key` 只从本源自己的 `version_title_raw`/`title` 恢复展示形式，**不读全局 `torrents.code_key`/`torrents.title`**（可能已被共享同 hash 的其他来源改写）；无本源证据保持为空。`migration.site_release_at` 只用本源 `source_items` 的规范化番号与同源 torrent 匹配，保留既有 `release_at`，不借其它来源同番号的日期；marker 幂等，二次启动不批量修复新 legacy 证据。
- 合成用例：`test_javbus_ssis_406_synthetic_adapter_reaches_list_versions_and_year`、`test_legacy_hyphen_site_codes_key_matches_without_duplicate_rows`、`test_legacy_identity_backfill_rejects_global_code_and_release_dates`。

## 5. Sukebei RSS 与历史补采

### 5.1 RSS 分页与去重

- 按 `feed.nyaa_pages`（默认 2，范围 1–3）抓 RSS 页：第 1 页原 URL，后续页追加 `p=N`；每页最多 75 条；某页原始条目数 `< 75` 即停止，不再请求下一页。
- 按小写 infohash 去重，保留首次出现；32 位 base32 磁力先转为 40 位 hex，避免与 RSS 条目重复。
- 统计字段（**后端本地合成验证通过；冻结浏览器验收已覆盖**）：
  - `feed_entries_seen`：所有页原始条目总数；
  - `feed_items_kept`：去重后保留数；
  - `feed_items_dropped`：泛丢弃量，等于 `entries_seen - kept`，同页重复和跨页重复都算；
  - `feed_cross_page_overlap`：仅统计落在前序页已见集合里的重复条目，是 `items_dropped` 的子集；同页重复不计入跨页重叠。
  - 这些字段已进入 `feed._fetch_nyaa_pages`、`sources._STAT_KEYS`、`source_health` 的 `coverage.parser`；合成测试验证了入库统计、白名单持久化、同页/跨页口径与短页零重叠（`test_feed_collection_phase2.py` 的 4 个 Sukebei 用例）。`source_health._coverage` 的实际 JSON 键与缺值 null 已本地合成核对。
  - 前端覆盖区显示 `原始条目` ← `parser.entries_seen`、`去重保留` ← `parser.items_kept`、`泛丢弃量（含同页与跨页重复）` ← `parser.items_dropped`、`跨页重叠（泛丢弃量子集）` ← `parser.cross_page_overlap`；轮次技术统计显示 `RSS 原始条目`、`RSS 去重保留`、`RSS 泛丢弃量（同页+跨页重复）`、`RSS 跨页重叠（泛丢弃量子集）`。旧轮次/旧覆盖缺值显示「未知」，真实 0 显示 `0`（例如旧轮次 `feed_items_dropped=0` 显示 0，缺失的 `feed_cross_page_overlap` 显示未知）；面板说明明确跨页重叠是泛丢弃量子集、不可混用。测试见 `SourceHealthPanel.test.tsx`；冻结浏览器验收实测 Sukebei 原始条目 5 / 去重保留 3 / 泛丢弃量 2 / 跨页重叠 1，以及 JavDB 真实 0 与缺失「未知」。真实 Sukebei RSS 未访问。
- 分页不增加额外请求，不改变按 hash 去重、短页停止或回溯预算。

### 5.2 历史补采

- `feed.refresh_all` 只对 `kind='nyaa'` 的来源执行 `backfill`；目标来自 `feed.max_items`（默认 300，0 关闭）。只有本源 `source_item_count < target` 才动作。
- 把 RSS URL 转成列表页 URL（保留 `c/f`，要求有 `c` 参数；无分类则跳过）；每轮从列表第 1 页往回翻，最多 12 页，单页失败/空页/不足 20 条即停止，页间有延迟。
- 列表页 `parse_listing` 从行内 magnet 取 infohash，时间取 `data-timestamp` 的 epoch 秒，精度 `second`、`time_source=nyaa_listing`；按 hash upsert，不触发自动下载规则但会入封面/翻译队列。
- 补采没有持久化游标/断点，每轮从第 1 页重新开始；不会改变 RSS 页间去重和 `feed_cross_page_overlap` 统计。目标值调小不删除已有数据。

### 5.3 时间与排序

- RSS `pubDate` 用 RFC 2822 解析：
  - `-0000`/无时区按 UTC 解释（站点 RSS 约定为 UTC）；
  - 显式 UTC 午夜（如 `00:00:00 +0000`）仍是 `second` 精度，不降级成 `day`；
  - 纯 `YYYY-MM-DD` 才是 `day` 精度（UTC）；
  - 解析失败为 unknown，不用 `now` 或首次发现冒充。
- 入库写 `torrent_posted_at=source_published_at=published_ts`、`time_kind=source_published`（解析成功时）、`time_precision`、`time_source=rss_pubdate/rss_date`。源视图只读本源 `source_items` 时间；混合视图用全局可信发布时间，缺失回退 `first_seen`。
- 单源 `added` 用 `source_items.first_at`，重复采集不刷新、不重排；混合 `added` 用 `torrents.first_seen`，同值用 infohash 升序，不读站点 rank/采样时间。
- `days` 窗口对 `published` 只筛可信发布时间；对 `first_seen`/`added` 按对应首次发现表达式；其他默认排序用 `COALESCE(published, first_seen)`，并受冻结锚点闭区间限制。

### 5.4 诊断与限制

- 可用统计：`feed_entries_seen/items_kept/items_dropped/cross_page_overlap`、做种证据、时间来源/精度计数、`feed_partial/metadata_only` 等；原始键在轮次 `stats` 中，健康接口在 `coverage.parser` 下映射为 `entries_seen/items_kept/items_dropped/cross_page_overlap`。后端入库与白名单已通过合成测试，健康 JSON 键与缺值 null 已本地合成核对；冻结浏览器验收已覆盖前端健康面板字段标签、旧值「未知」与真实 0 的区分。
- 限制：本轮没有访问真实 Sukebei RSS 或列表页，当前页面结构与排序未复核；补采是「库存不足时从第 1 页重扫」的有界策略，不是持续历史游标；RSS 短页停止和站点分页行为依赖上游当前实现。

## 6. 排查手册

| 现象 | 先看什么 | 判断与处理 |
| --- | --- | --- |
| JavDB 单源默认顺序不是最新收录 | 当前来源是否为 JavDB；是否显式选过排序；`sort_applied` | 单个 JavDB 来源未显式排序时默认 `source_order`；显式 `added` 才走收录兼容分支，且游标同样绑定 `rank_sample_version`。 |
| JavDB `source_order` / 单源 `added` 翻页报 400 `cursor_invalid` | 是否刚完成新一轮列表采样；`sources.rank_sample_version` 是否递增 | 新一轮完整采样（含同秒换位）改变 `rank_sample_version`，旧游标按设计失效；从第一页重载即可，不要复用旧游标。 |
| JavDB 列表页看起来为空/登录页/布局变化 | `list_layout`、`list_empty`、`list_page_state` 判定；是否后页失败 | 明确空页是合法结束；未知结构才记 `list_layout` 并失败，保留上一份完整榜位与版本，不写部分快照。 |
| JavDB 历史条目排到当前样本前 / 榜单看起来不全 | `site_rank_current`、`site_rank_state`、`site_rank_at`、来源配置页数 | 历史留榜应排后；旧库迁移后旧榜位默认 historical；榜单只是配置页数的采样，不是全站完整榜。 |
| JavBus 头部新条目没有马上出现 | 游标 `head`/`head.pending`、`javbus_cursor_realigned/anchor_miss` | 头部短扫按配额处理页首新增前缀，旧锚点仍会到达；头部积压/重排/复查有界，不保证全部立即出现或完整覆盖。 |
| JavBus 重排后漏条或重扫 | 是否 `anchor_miss`；列表是否删除/重排 | 同页锚点/`last_id` 都缺时保持旧 offset 是有界降级，不保证完整覆盖；头部短扫/旧作品复查按预算补采；如需强制重扫应在维护窗口按游标重置流程处理。 |
| JavBus 每轮从第一页开始 | `javbus_cursor_reset`、`javbus_cursor_hit`、来源配置/凭据/授权是否变化 | 游标指纹包含配置/凭据/授权/上限；任一变化或 `page > max_pages` 会按设计重置重扫。 |
| JavBus 磁力失败后下一轮跳条 | `javbus_magnets_failed`、游标 `magnet.anchor/last_hash/offset`、`javbus_magnet_realigned/anchor_miss` | 磁力失败保留旧检查点并在当前作品下轮重试；头部插入按 `anchor` 续扫不跳旧条目；若详情失败才会前进。 |
| Sukebei 同一条在页间重复 | `feed_cross_page_overlap` 与 `feed_items_dropped` | 跨页重叠按 hash 去重后不重复入库；`cross_page_overlap` 是跨页重复数，`items_dropped` 含同页重复。 |
| Sukebei 每轮补采从第 1 页开始 / 库存不涨 | `feed.max_items`、`source_item_count`、补采日志页数/停止原因 | 补采无持久游标；目标已满足会 skipped，页面失败/空页/不足 20 条会停止。 |
| 时间差 8 小时或日期差一天 | `time_kind`、`time_precision`、`time_source`、`time_raw`、`time_date/time_tz`、`time_conflict`、`time_is_proxy` | 先分来源时区：JavDB/JavBus 日精度按 Asia/Shanghai，RSS 按 UTC；再分事件：JavBus `shareDate` 不是种子级发布时间；冲突/未知不应显示为可信时间。 |
| 卡片时间显示为首次发现/未知 | `time_kind`、`time_is_proxy`、`first_seen/source_first_seen_at` | 没有可信发布时间时只作首次发现代理；不要拿 `published_at` 旧列单独判断。 |
| 旧库时间/迁移后数据异常 | `migration.javbus_evidence_v1` 标记、`time_raw/size_raw`、`time_conflict/size_conflict` | `migration.javbus_evidence_v1` 只修复干净（无冲突、单一 raw）的 JavBus 时间派生字段；不会清除时间冲突、改 raw 或改 `first_at/first_seen`。该迁移不再修 size；独立的 `_migrate_javbus_size_evidence` 仍只按旧十进制精确等值修复 JavBus 体积误冲突，真实冲突保持不动。 |

### 6.1 本地只读诊断入口

- 来源健康：`GET /api/sources/health`（来源列表、最近轮次、覆盖/外部计数、调度与闸门）。
- 轮次明细：`GET /api/sources/health/rounds?source_id=<id>&limit=...` 与 `GET /api/sources/health/rounds/<round_id>?source_id=<id>`（白名单数字统计，不含 URL/令牌/异常栈）。
- 来源覆盖：`GET /api/sources/{id}/coverage`（关系/作品/时间/体积/活跃度/外部覆盖）。
- 种子列表返回 `as_of`、`data_version`（连接本地诊断，不能跨 HTTP 请求比较）、`query_signature`、`sort_applied`、`window_anchor`、`next_cursor`；不要用两个请求的 `data_version` 相等推断同一快照。
- 合成回归（仅临时数据目录，不发外部请求）：

```bash
mkdir -p /tmp/opencode/suk-review-test
SUK_DATA_DIR=/tmp/opencode/suk-review-test SUK_WORKERS=0 .venv/bin/python -m pytest -q \
  backend/tests/test_time_evidence_javbus.py \
  backend/tests/test_source_added_order.py \
  backend/tests/test_subscription_pagination_regression.py \
  backend/tests/test_feed_collection_phase2.py \
  backend/tests/test_round_i.py \
  backend/tests/test_source_coverage.py
```

2026-12-27 冻结联合验收结果：后端全量 `1000 passed`；前端 `284 passed`（32 files）、`tsc`/`vite build` 通过；迁移矩阵 `7/7`；浏览器 `41` 项检查通过（`browser-evidence.json`，18 张截图；167 个请求全部 `127.0.0.1`，外部请求 0，控制台错误 0，161×200 + 1×400 预期 stale cursor）；后端 fixture `109` 项、双排序游标 `19` 项检查通过。覆盖合成时间证据、单源/混合 `added`、JavDB 采样/游标/榜位迁移/空榜/骨架边界、JavBus 可移动列表续扫/规范番号/旧键/同源回填与健康接口、Sukebei 页间重叠与泛丢弃统计、来源覆盖缺值 null 语义。

### 6.2 诊断实际 JSON 键、缺值语义与本地验证

| 层级 / 入口 | 实际键 | 本地验证 |
| --- | --- | --- |
| 采集/轮次原始 `stats`（Sukebei） | `feed_entries_seen`、`feed_items_kept`、`feed_items_dropped`、`feed_cross_page_overlap` | `test_feed_collection_phase2.py` 覆盖入库统计、白名单 `_safe_stats` 持久化、同页/跨页与短页零重叠；`test_feed_collection_phase2` 中入库/持久化断言 |
| 采集/轮次原始 `stats`（JavBus） | `javbus_cursor_realigned`、`javbus_cursor_anchor_miss` | `test_javbus_cursor_diagnostics_persist_in_rounds_and_health_api` 覆盖入库、`source_rounds.stats` 与健康接口 |
| `/api/sources/health` 条目 | `last_stats.<原始键>`、`rounds[].stats.<原始键>`、`coverage.external.cursor_realigned`、`coverage.external.cursor_anchor_miss`、`coverage.parser.entries_seen`、`coverage.parser.items_kept`、`coverage.parser.items_dropped`、`coverage.parser.cross_page_overlap` | JavBus 健康接口断言由 phase2 测试覆盖；`coverage.parser` 映射与缺值 null 由本地合成调用 `source_health._coverage` 核对 |
| `/api/sources/health/rounds` | `items[].stats.<原始键>`（如 `items[0].stats.javbus_cursor_realigned`） | phase2 测试直接请求该接口并断言 |
| 缺值 / 真实 0 | `source_health._stat`：键缺失返回 `None`（JSON `null`），真实 0 保留 `0`；`coverage_pct` 始终 `null` | `test_round_i.py::test_a9_committed_counter_precedence_and_days_semantics` 验证 `persisted/coverage_pct` 缺值 null；`_coverage({})` 合成调用验证 `parser`/`external` 新字段均返回 null；新增字段未逐个单独写缺值用例，但共用 `_stat` |
| 泛丢弃 / 跨页重叠 | `feed_items_dropped = feed_entries_seen - feed_items_kept`（同页+跨页重复）；`feed_cross_page_overlap` 只计前序页已见重复，是 `items_dropped` 的子集 | `test_sukebei_cross_page_overlap_recorded_without_extra_requests`、`test_sukebei_same_page_duplicate_is_not_cross_page_overlap`、`test_sukebei_same_page_and_cross_page_duplicates_sum_correctly`、`test_sukebei_short_page_stops_and_records_zero_overlap` |
| 前端健康面板 | JavBus：`coverage.external.cursor_realigned/cursor_anchor_miss` → 覆盖区 `游标重对齐/游标缺锚点`，轮次 `javbus_cursor_realigned/javbus_cursor_anchor_miss` → `JavBus 游标重对齐/游标缺锚点`；Sukebei：`coverage.parser.entries_seen/items_kept/items_dropped/cross_page_overlap` → `原始条目/去重保留/泛丢弃量（含同页与跨页重复）/跨页重叠（泛丢弃量子集）`，轮次对应 `RSS 原始条目/RSS 去重保留/RSS 泛丢弃量（同页+跨页重复）/RSS 跨页重叠（泛丢弃量子集）` | 本地前端测试 `SourceHealthPanel.test.tsx` 覆盖；旧轮次/旧覆盖缺值显示「未知」，真实 0 显示 `0`，不混淆；冻结浏览器验收实测 Sukebei 5/3/2/1、JavDB 真实 0 与缺失未知、JavBus 重对齐 1/缺锚点 0/保存失败未知。真实上游/生产未验证 |
| 站点位次前端展示 | `site_rank_state`（`current`/`historical`/`none`）、`site_rank_current`（旧响应回退）、`site_rank/site_rank_at`；来源视图专用 | `TorrentCard`/`DetailModal`/`FeedPage` 测试覆盖；冻结浏览器验收覆盖 JavDB 当前/历史位次列表与详情、旧响应「采样状态未记录」、混合视图隐藏、`resultSourceView` 已提交结果口径 |

### 6.3 前端游标重试、普通刷新与查询往返失败语义

- **续页 `cursor_invalid` 自动重载**：`loadMore` 收到 400 `cursor_invalid` 时丢弃旧游标、按当前查询签名阻断旧列表续页，显示「游标已失效，正在按当前筛选重新加载第一页…」，并以无游标第一页重载（`loadFirst(true, {cursorRecovery:true})`）。
  - 重载成功：新首屏替换旧列表、保存新游标、解除阻断，提示「游标已失效，已按当前筛选重新加载第一页」；之后续页使用新游标（`useFeedPagination.test.tsx`、`FeedPage.test.tsx` 的续页失效恢复用例）。
  - 重载失败：保留旧列表供查看，但置 `done`、阻断触底/按钮/详情所有旧续页路径，显示「游标已失效，重新加载第一页失败：…」并提供「重试加载第一页」；手动重试在途或再次失败仍保持阻断，直到同一查询首屏成功。
  - 同一查询已自动恢复过一次后再次 `cursor_invalid`：停止自动重试，提示「游标连续失效，已停止自动重试；请重新加载第一页或调整筛选」，避免死循环。
- **普通同查询刷新失败**：非游标恢复的普通刷新失败时保留旧列表和原有效游标/`done` 状态，`canLoadMore` 与 `loadMore` 判定一致；没有游标时刷新失败仍不可续页（`useFeedPagination.test.tsx` 的普通刷新失败用例）。
- **查询往返/切换语义**：游标阻断绑定已提交结果签名，切到另一查询请求未成功前不会清除旧查询的阻断；A 查询游标失效阻断 → 切 B 失败 → 回 A 失败时 A 阻断仍保留，直到 A 首屏成功才清除并恢复新游标；旧查询晚到的 `cursor_invalid` 不会重置已切换的新筛选。旧列表在新结果成功前保持已提交的 `resultSourceView/resultSort/resultDiscover/resultAllVersions` 口径并标 stale，避免提前改写旧卡文案/位次。
- **冻结联合浏览器证据**：真实本地 API（`127.0.0.1:8798`）+ 合成数据；同秒换位使 `rank_sample_version` 2→3，浏览器续页收到真实 HTTP 400 `cursor_invalid`，自动以**同查询**无游标重载第一页并显示「游标已失效，已按当前筛选重新加载第一页」，恢复后可继续加载。测试上下文**禁用 `IntersectionObserver` sentinel 自动触底**，改用显式「加载更多」按钮验证该路径；全部 167 个请求均在 `127.0.0.1`，无外部请求、无控制台错误。

## 7. 验证状态与待核实项

| 字段 / 事项 | 本地验证（工作区源码 + 合成测试/前端桩） | 仍待核实（不能假定已实现/已上线） |
| --- | --- | --- |
| 后端全量/相关合成测试 | 历史冻结联合验收：后端全量 **1000 passed**；迁移矩阵 **7/7**；后端 fixture 109 项、双排序游标 19 项检查通过。本次补修后端定向回归 **176 passed**（本地；不并入历史 1000）；JavBus v2.1.6/main 补修旧候选快照（按需双截止修复前）后端全量 **1031 passed**（本地合成测试）；最后 **52 项定向回归**与 1031 有重叠，不可相加（逐来源 SourceOption 证据、满队列失败让槽、按需截止保留元数据等）；修复后最终结果待补，不预填 | 历史 1000 passed 不含本次补修；1031 项为旧候选快照；52 项与 1031 有重叠，不可相加；生产部署/真实上游未验证 |
| `javbus_cursor_realigned`、`javbus_cursor_anchor_miss` | 后端适配器、白名单、`source_rounds`、`source_health.coverage.external`、健康接口有合成测试；冻结浏览器验收实测覆盖区重对齐 1/缺锚点 0、轮次标签与 0/未知 | 真实 JavBus API 未连接；生产未验证 |
| `feed_cross_page_overlap` 与泛丢弃口径 | 后端入库/白名单/`coverage.parser` 映射/同页跨页短页测试通过；冻结浏览器验收实测 Sukebei 原始条目 5 / 去重保留 3 / 泛丢弃量 2 / 跨页重叠 1，旧值未知与真实 0 区分 | 真实 Sukebei RSS 未访问；生产未验证 |
| `feed_items_dropped` | 口径由测试锁定为 `entries_seen - kept`（同页+跨页重复）；前端显示标签已标明含同页与跨页重复 | 旧轮次/旧统计可能沿用历史口径，需结合轮次版本看 |
| `sources.rank_sample_version`、`site_rank_current` 迁移、榜位 API 字段 | 空首屏 0 条快照/升版本、骨架/未知结构保留快照、默认 0、仅发售日/无采样证据不得 current、上一迭代可信行保留、旧库迁移、游标失效均有合成测试；冻结浏览器验收覆盖 JavDB 当前/历史位次列表与详情、旧响应「采样状态未记录」、混合视图隐藏、已提交来源口径 `resultSourceView`；本次补修补强无效列表盒识别（本次后端定向回归 176 passed 覆盖，未并入历史 1000） | 生产旧库实际迁移未执行核对；本次补修 176 passed 未并入历史 1000 |
| JavBus 番号/旧键/同源回填 | 写读规范番号、旧横线键匹配不重复、`min_year`/release 同源、source_items 仅按本源标题回填、migration 不借全局番号/其它源日期均有合成测试；本次补修补强单源来源身份隔离（本次后端定向回归 176 passed 覆盖，未并入历史 1000） | 生产旧库实际回填未执行核对；本次补修 176 passed 未并入历史 1000 |
| 前端游标失效重试/普通刷新/查询往返 | 前端测试覆盖自动重载成功/失败、连续失效停止自动重试、普通刷新保留游标、A→B→A 阻断与晚到旧响应丢弃；冻结浏览器验收：同秒换位版本 2→3、真实 HTTP 400 `cursor_invalid`、同查询首屏恢复与提示；联合脚本禁用自动触底，改用「加载更多」按钮验证 | 生产/真实上游响应未验证 |
| 前端测试/构建/浏览器联合验收 | 历史冻结验收：前端 **284 passed**（32 files）、`tsc` 与 `vite build` 通过；浏览器 **41 项检查**（18 截图；167 请求全部 `127.0.0.1`；外部 0；控制台错误 0；161×200 + 1×400 预期 stale cursor）；真实本地 API + 合成数据 | 历史 284/41 不含本次补修；真实站点/生产部署未验证 |
| 本次补修（冻结之后） | 前端最终 **285 passed**、`tsc`/`vite build` 通过；后端修复 JavDB 无效列表盒、单源来源身份隔离与单源分页查询重复扫描，本次后端定向回归 **176 passed**（本地；不并入历史 1000） | 后端补修 176 passed 不并入历史 1000；不新增本地浏览器/环境演练；CI 结果以实际运行记录为准；真实上游/生产未验证 |
| 单源分页/UDF 索引迁移 | 移除 `idx_sc_source_norm` / `idx_si_source_code_norm` 两个持久化 UDF 表达式索引；保留普通 `source_id` 索引、批次范围过滤与计数裁剪；旧式不注册新 `suk_*` UDF 的 SQLite 连接已在本地合成迁移副本实际写入/更新 `source_items`/`site_codes` | 该实测非上一版正式镜像、非生产；不记录旧索引加速数字 |
| 发布工具停机安全/本地回归 | 54 项本地工具回归通过（`test_release_remote.py` + `test_rollback_gate.py`）；停止确认、显式 digest 回滚、`--no-deps ... suk` 命令已记录；只读挂载核对显示仅 `suk` 挂载数据目录，`suk-oneshot` 无数据挂载 | 本地准备阶段未执行停服/发布；生产未使用；最终部署事实待填 |
| JavBus 真实源状态 | 生产只读探针记录本库最新 JavBus 分享日 12-24、已配置上游抽样 12-26；仅记录为抽样差距，没有分页全量结论 | 不表示 JavBus v2.1.6/main 补修已上线，也不构成全站最新保证；未访问生产/凭据/浏览器/真实上游 |
| JavDB / Sukebei 线上结构 | 仅有先前公开页面/RSS 结构核对记录 | 本轮未发外部请求，无法确认当前页面 DOM、RSS 字段、分页与排序 |
| JavBus 续扫完整性 | 合成可移动列表覆盖头插/删除/重排/回绕/失败重试、磁力检查点与头部短扫/复查配额 | 头部短扫/旧作品复查为有界补采，不保证完整覆盖；上游未知排序与并发变化下不保证无漏采 |
| JavBus v2.1.6/main 补修 | 旧候选快照（按需双截止修复前）后端全量 **1031 passed**（本地合成测试；显式 date-desc、先验证去重、取消前 20、磁力检查点、头部短扫/复查与既有预算、按需搜索、满队列失败让槽、按需截止保留元数据）；修复后最终结果待补，不预填；最后 **52 项定向回归**与 1031 有重叠不可相加；前端 **307 passed** + `tsc`/`vite build` 通过（分享日期/时间精度/逐来源 SourceOption 证据/新磁力统计展示）；字段矩阵与相关文档已同步 | 生产探针 12-24/12-26 仅抽样差距，不表示已上线或全站最新保证 |
| 迁移行为 | 源码与合成测试覆盖冲突保留、raw 不变、重复启动幂等；迁移矩阵 7/7 | 生产旧库数据量/实际修复计数未读取，不可引用历史样本作为当前结果 |

## 8. 冻结联合验收结果与仍待填项

冻结联合验收证据位于 `/tmp/opencode/suk-three-source-acceptance/final-run/frozen/`（`README.md`、`frozen-summary.json`、`browser-evidence.json` 与日志/截图）：

- **后端**：全量 `1000 passed`（exit 0）；fixture 109 项、双排序游标 19 项、checkpoint probe 通过。
- **前端**：`284 passed`（32 files）、`tsc` 通过、`vite build` 通过（exit 0）。
- **迁移**：`migration-matrix.json` ok=true，**7/7** cases。
- **浏览器**：`browser-evidence.json` ok=true，**41 项检查**；18 张截图；167 个请求全部发往 `127.0.0.1`，外部请求 0，控制台错误 0，HTTP 状态 161×200 + 1×400（预期 stale cursor）。覆盖位次 current/historical、旧响应状态未记录、健康面板真实字段与 0/未知、时间回退、游标 400 与同查询首屏恢复。
- **边界**：使用**真实本地 API**（`127.0.0.1:8798`）与**合成数据**，未访问真实 JavDB/JavBus/Sukebei、生产或真实凭据；联合脚本**禁用 `IntersectionObserver` sentinel 自动触底**，改用显式「加载更多」按钮验证。冻结快照起止 app digest 一致、HEAD 未变、`git diff --check` 为空。
- **发布工具**：停机安全/回滚固定摘要：`compose_stop` 必须通过 `docker inspect <name> --format '{{json .State}}'` 证明容器已停（`Running=false` 且 `Status∈{created,exited,dead}`；`no such (object|container)` 视为不存在/已停；其它错误或非法 JSON fail closed），无法证明停止则不进 gate/不启动/不写状态；显式 tag 回滚必须带固定 `EXPECTED_DIGEST`，默认 previous 使用 `.suk-release.json` 已保存 digest；`compose_up` 为 `docker compose up -d --no-deps --force-recreate --no-build suk`。本地工具回归 **54 passed**，本阶段未执行停服/发布，**生产未使用**；只读挂载核对显示仅 `suk` 挂载数据目录、`suk-oneshot` 无数据挂载，停 `suk` 即停项目数据写入。

仍待填/待同步：

1. **后续补修状态**：前端最终 **285 passed** 与构建通过；后端补修 JavDB 无效列表盒、单源来源身份隔离与单源分页查询重复扫描，本次后端定向回归 **176 passed**（本地；文件为 `sites_javdb.py`/`db.py`/`repo.py`/`repo_list.py`/`selector.py` 与 `test_subscription_pagination_regression.py`、`test_time_evidence_javbus.py`），`git diff --check` 通过；历史冻结的 1000/284/7/7/41 不含本次补修。新版移除两个持久化 UDF 表达式索引，保留普通 `source_id` 索引与批次范围/计数裁剪；旧式不注册新 UDF 的 SQLite 连接已在本地合成迁移副本实际写入/更新 `source_items`/`site_codes` 成功（非上一版正式镜像、非生产）。性能相关仅本地合成数据查询计划/批次裁剪断言，不记录旧索引加速数字。
2. **发布材料**：`docs/RELEASE-NOTES-v2026-12-27a.md` 已整理，README 当前版本指向已更新为 `v2026-12-27a`；最终发布快照、镜像 digest、发布日期、previous 与部署事实由实际发布/部署流程记录，不预填。
3. **真实上游/生产**：未连接真实 JavBus API，JavDB/Sukebei 当前线上状态未复核，生产部署未执行；本地/冻结验收不能替代真实站点验证。
4. **README 已更新当前版本指向 `v2026-12-27a`**；`docs/DEPLOY-REMOTE.md` 已同步不可变 digest、实际 compose 命令、备份口径与停机安全固定摘要。
5. **JavBus v2.1.6/main 补修**：旧候选快照（按需双截止修复前）后端全量 **1031 passed**（本地合成测试）；按需双截止修复后的最终测试结果待原作者修复并冻结后补充，不预填；最后 **52 项定向回归**与 1031 有重叠不可相加（逐来源 SourceOption 证据、满队列失败让槽、按需截止保留元数据等）；前端 **307 passed**，`tsc`/`vite build` 通过；生产只读探针本库 12-24 / 上游抽样 12-26 仅记录为**抽样差距**，没有分页全量结论，不表示本补修已上线或构成全站最新保证；本轮未访问生产、凭据、浏览器或真实上游。

## 9. 文档同步说明

- `docs/ARCHITECTURE.md`：同步三源时间/排序契约、空榜 0 条快照/骨架保留、榜位证据与迁移边界、JavBus 规范番号/旧键/同源回填、诊断 JSON；写入历史冻结验收计数（1000/284/7/7/41）、真实本地 API + 合成数据、自动触底禁用与按钮验证，以及冻结后前端 285/构建与后端补修 176 passed（不并入历史 1000；含 UDF 索引移除与旧连接本地合成迁移副本实测）的边界。
- `docs/EXTERNAL-API-CANDIDATE.md`：收紧迁移措辞并区分独立体积修复；补充 JavBus 规范番号/旧键/同源回填；冻结浏览器验收覆盖健康面板真实字段与 0/未知，真实 API/生产待核实。
- `docs/DESIGN.md`：校正时区/时间、`sort=added`/站点位次、游标与前端重试/刷新语义、空榜/骨架与位次证据、JavBus 规范番号/回填，标注历史设计记录性质与冻结验收边界。
- `docs/DEPLOY-REMOTE.md`：修正不可变 digest 发布/升级/回滚流程、备份内容、实际 compose 命令、停机确认与显式 digest 固定摘要、54 项本地工具回归与生产未使用。
- `docs/RELEASE-NOTES-v2026-12-27a.md` 与 `README.md`：整理候选 `v2026-12-27a` 发布说明并更新 README 当前版本/发布命令/文档链接；发布正文区分历史冻结 1000/284/41 与本次前端 285/构建及后端补修 176 passed（不并入历史 1000），不预填未知 digest/CI/部署事实。
- `docs/JAVBUS-FIELD-MATRIX.md`：按 javbus-api v2.1.6/main 同步 route 状态（search 为 `on_demand`）、`sortBy/sortOrder`、默认 `normal`、页范围、200 行/256 KiB、无全站最新磁力端点、先验证去重/取消前 20/磁力检查点/头部短扫与复查、1031 passed（旧候选；52 项定向有重叠不可相加）、前端 307 passed + 构建与生产抽样边界。
- `docs/EXTERNAL-API-CANDIDATE.md` 与 `docs/ARCHITECTURE.md`（§38）：同步 JavBus v2.1.6/main 实际覆盖、按需搜索状态、磁力/调度预算、1031 passed（旧候选；52 项定向有重叠不可相加）、前端 307 passed + 构建与生产抽样差距边界。

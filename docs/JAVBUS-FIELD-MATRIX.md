# JavBus 公开 API 字段契约矩阵（同步 javbus-api v2.1.6/main）

> 核对日期：2026-12-27。上游契约依据 `ovnrain/javbus-api` main / v2.1.6（`api/types.ts`、`api/router.ts`、`api/javbus-parser.ts`）；字段清单版本仍为 `2026-12-23aa`，本文件与 `backend/app/javbus_field_inventory.json` 的字段键保持对应，并按已交付后端实现补充 2026-12-27 的实际覆盖、调度预算与限制。机器清单与 `workmeta.CAPABILITIES` 的 `/api/movies/search` 已同步为 `on_demand`（仅发送兜底按需调用，不参与默认采集），见 §1、§8。

## 1. 五类公开路由

| 路由 | 能力 | 状态 | 当前范围 |
| --- | --- | --- | --- |
| `GET /api/movies` | 作品列表 | `enabled` | 已授权正式源；每轮 `max_pages` 1–3（默认 1）/ `max_details` 1–30（默认 12）；不传 `type`，上游默认 `normal`；响应 256 KiB/12 秒 |
| `GET /api/movies/search` | 作品搜索 | `on_demand` | 仅发送兜底按需调用（用户明确发送且所选 JavBus 来源无合格候选时 search→detail→magnets）；不参与后台默认采集；本地作品工作台搜索仍读 `source_works`；响应 256 KiB/12 秒 |
| `GET /api/movies/{id}` | 作品详情 | `enabled` | 已授权正式源；只落规范化非敏感字段，原 JSON/内部索引不落库；响应 256 KiB/12 秒 |
| `GET /api/magnets/{movieId}` | 版本磁力 | `enabled` | 已授权正式源；显式 `sortBy=date&sortOrder=desc`；本地逐行验证→infohash 去重→按可证 `shareDate` 排序；响应最多 200 行/256 KiB；无预验证前 20 截断；磁力检查点续扫 |
| `GET /api/stars/{id}` | 人物资料 | `excluded` | 未启用；人物画像/身体字段不采集、不存储、不展示 |

状态含义：enabled=正式源在既有预算内使用；on_demand=仅在明确发送兜底时按需调用，不参与默认采集；fixture_only=仅契约/本地 fixture（保留的兼容状态定义）；excluded=不采集、不保存、不展示。

## 2. 字段总表

### GET /api/movies · 作品列表

| 上游字段 | 类型 | 可空 | 语义层 | 当前解析 | 持久化 | API DTO | UI | policy | native coverage | 测试 | 备注 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| query.page | string | False | query | bounded 1..max_pages (source 1–3, default 1) | cursor offset/page | none | pagination | bounded | bounded | test_javbus_adapter_uses_bounded_paths_and_real_magnets; test_javbus_magnet_response_over_bound_and_list_default_normal |  |
| query.type | normal\|uncensored | True | query | not passed (upstream default normal) | none | none | none | not_supported | not_supported | test_javbus_magnet_response_over_bound_and_list_default_normal | SUK 不传 type，仍按上游默认 normal |
| query.magnet | all\|exist | True | query | always magnet=all | none | none | none | bounded | bounded | contract |  |
| query.filterType | star\|genre\|director\|studio\|label\|series | True | query | not used | none | none | none | not_supported | not_supported | contract |  |
| query.filterValue | string | True | query | not used | none | none | none | not_supported | not_supported | contract |  |
| movies[].id | string | False | work_identity | _movie_list / _work_meta | source_works.work_id, source_work_versions, source_items.source_code_key | work.work_id | card/detail | stored | stored | workmeta |  |
| movies[].title | string | False | work_metadata | _work_meta | source_works.title, source_items.title | work.title | card/detail | stored | stored | workmeta |  |
| movies[].date | string\|null | True | work_metadata | _work_meta | source_works.release_date/release_at | work.release_date | card/detail | stored | stored | workmeta |  |
| movies[].img | string\|null | True | work_asset | _work_meta | source_works.cover_ref (SHA1 prefix only) | work.cover_status | cover status; no third-party image | reference_only | stored_reference | workmeta |  |
| movies[].tags | string[] | False | work_metadata | _work_meta | source_work_tags | work.tags | card/detail chips | stored | stored | workmeta |  |
| pagination.currentPage | number | False | pagination | _movie_list | cursor page | none | none | internal | request_only | test_javbus_cursor_atomic |  |
| pagination.hasNextPage | boolean | False | pagination | _movie_list | cursor next_page | none | none | internal | request_only | test_javbus_cursor_atomic |  |
| pagination.nextPage | number\|null | True | pagination | _movie_list | cursor next_page | none | none | internal | request_only | test_javbus_cursor_atomic |  |
| pagination.pages | number[] | False | pagination | _movie_list | not persisted | none | none | internal | request_only | contract |  |
| filter | object\|null | True | query_echo | not used | none | none | none | not_supported | not_supported | contract | parser returns filter{name,type,value} when filterType/filterValue supplied |

### GET /api/movies/search · 作品搜索

| 上游字段 | 类型 | 可空 | 语义层 | 当前解析 | 持久化 | API DTO | UI | policy | native coverage | 测试 | 备注 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| query.keyword | string | False | query | upstream exact-code keyword (send fallback); local workbench source_works.title/work_id LIKE | none (upstream) / source_works (local) | works.q (local) | fallback only / local search box | bounded | request_only | test_javbus_fallback; test_javbus_fetch_work_validates_all_magnets_and_keeps_sorted_unknown | 仅发送兜底按需调用；不默认请求上游 |
| query.page | string | True | query | fixed page=1 (send fallback) | none | none | none | bounded | request_only | test_javbus_fallback |  |
| query.magnet | all\|exist | True | query | fixed magnet=all (send fallback) | none | none | none | bounded | request_only | test_javbus_fallback |  |
| query.type | normal\|uncensored | True | query | not passed (upstream default normal) | none | none | none | not_supported | not_supported | test_javbus_fallback | SUK 不传 type |
| keyword | string | False | query_echo | upstream response echo not used; local works.q echo | none | works.q echo | none | internal | request_only | test_javbus_field_inventory |  |
| movies[] | Movie[] | False | work_list | upstream _movie_list/_work_meta (fallback persists under selected source); local source_works | source_works/source_items (fallback) / source_works (local) | works.items / fallback rows | source workbench / send fallback | stored | stored | test_javbus_fallback | 仅兜底按需持久化到所选来源 |
| pagination | Pagination | False | pagination | upstream _movie_list (fallback); local limit/offset/total | cursor/request only | works.total/limit/offset | workbench pager | internal | request_only | test_javbus_fallback |  |

### GET /api/movies/{id} · 作品详情

| 上游字段 | 类型 | 可空 | 语义层 | 当前解析 | 持久化 | API DTO | UI | policy | native coverage | 测试 | 备注 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| id | string | False | work_identity | detail id check | source_works.work_id | work.work_id | detail | stored | stored | workmeta |  |
| title | string | False | work_metadata | _work_meta | source_works.title | work.title | detail | stored | stored | workmeta |  |
| img | string\|null | True | work_asset | _work_meta | source_works.cover_ref | work.cover_status | status only | reference_only | stored_reference | workmeta |  |
| date | string\|null | True | work_metadata | _work_meta | source_works.release_date | work.release_date | detail | stored | stored | workmeta |  |
| videoLength | number\|null | True | work_metadata | _work_meta | source_works.duration_min/duration_status | work.duration_min | detail | stored | stored | workmeta |  |
| director | Property\|null | True | work_property | _prop_items | source_properties + source_work_properties | work.properties[role=director] | detail chips | stored | stored | workmeta |  |
| producer | Property\|null | True | work_property | _prop_items | source_properties + source_work_properties | work.properties[role=producer] | detail chips | stored | stored | workmeta |  |
| publisher | Property\|null | True | work_property | _prop_items | source_properties + source_work_properties | work.properties[role=publisher] | detail chips | stored | stored | workmeta |  |
| series | Property\|null | True | work_property | _prop_items | source_properties + source_work_properties | work.properties[role=series] | detail chips | stored | stored | workmeta |  |
| genres | Property[] | False | work_property | _prop_items | source_properties + source_work_properties | work.properties[role=genre] | detail chips/filter | stored | stored | workmeta |  |
| stars | Property[] | False | work_property | _prop_items | source_properties + source_work_properties | work.properties[role=star] | detail chips/filter | stored | stored | workmeta |  |
| imageSize.width | number | False | work_asset | _work_meta | source_works.cover_width | work.cover_width | detail | stored | stored | workmeta |  |
| imageSize.height | number | False | work_asset | _work_meta | source_works.cover_height | work.cover_height | detail | stored | stored | workmeta |  |
| samples[].alt | string\|null | True | work_asset | _work_meta (count only) | source_works.sample_count | none | none | excluded | excluded | workmeta |  |
| samples[].id | string | False | work_asset | _work_meta (count only) | none | none | none | excluded | excluded | workmeta |  |
| samples[].thumbnail | string | False | work_asset | _work_meta (count only) | none | none | none | excluded | excluded | workmeta |  |
| samples[].src | string\|null | True | work_asset | _work_meta (count only) | none | none | none | excluded | excluded | workmeta |  |
| similarMovies[].id | string | False | work_relation | _work_meta | source_work_relations (local targets only) | work.similar | detail related local works | stored_local_only | stored_local | workmeta |  |
| similarMovies[].title | string | False | work_relation | _work_meta (not persisted) | none | none | none | excluded | excluded | workmeta |  |
| similarMovies[].img | string\|null | True | work_relation | _work_meta (not persisted) | none | none | none | excluded | excluded | workmeta |  |
| gid | string\|null | True | internal_index | _text (request only) | none | none | none | excluded | excluded | workmeta |  |
| uc | string\|null | True | internal_index | _text (request only) | none | none | none | excluded | excluded | workmeta |  |

### GET /api/magnets/{movieId} · 版本磁力

| 上游字段 | 类型 | 可空 | 语义层 | 当前解析 | 持久化 | API DTO | UI | policy | native coverage | 测试 | 备注 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| query.gid | string | False | query | passed from detail | none | none | none | internal | request_only | test_javbus_adapter_uses_bounded_paths_and_real_magnets |  |
| query.uc | string | False | query | passed from detail | none | none | none | internal | request_only | test_javbus_adapter_uses_bounded_paths_and_real_magnets |  |
| query.sortBy | date\|size | True | query | _magnets_url explicit sortBy=date | none | none | none | bounded | request_only | test_javbus_requests_explicit_date_sort_and_uses_twenty_first_new_small | 上游 v2.1.6 默认 size-desc 且缺失值日期比较不完整；本地验证/排序为权威 |
| query.sortOrder | asc\|desc | True | query | _magnets_url explicit sortOrder=desc | none | none | none | bounded | request_only | test_javbus_requests_explicit_date_sort_and_uses_twenty_first_new_small | 请求 date-desc；响应每行仍本地验证/去重/排序 |
| id | string | False | version_identity | _work_item | source_items.magnet_id | version.magnet_id | version row id | stored | stored | workmeta |  |
| link | string | False | version_evidence | _work_item | source_items.magnet | detail.magnet only | download action | stored | stored | test_javbus_adapter_uses_bounded_paths_and_real_magnets |  |
| isHD | boolean | False | version_evidence | _work_item tri-state | source_items.is_hd (1/0/NULL) | version.is_hd | version row badge | stored | stored | workmeta |  |
| title | string | False | version_evidence | _work_item | source_items.version_title_raw | version.version_title_raw | version row title | stored | stored | workmeta |  |
| size | string\|null | True | version_evidence | _size_evidence | source_items.size_raw | version.size_raw | version row size | stored | stored | test_javbus_property_metadata_and_size_evidence |  |
| numberSize | number\|null | True | version_evidence | _size_evidence (binary 1024) | source_items.size_bytes | version.size_bytes | size/filter | stored | stored | test_javbus_property_metadata_and_size_evidence |  |
| shareDate | string\|null | True | version_evidence | _parse_share_time | source_items.time_raw/posted_at | version.time_raw/posted_at | time evidence | stored | stored | test_javbus_share_day_is_stable_across_refresh_rounds |  |
| hasSubtitle | boolean | False | version_evidence | _work_item tri-state | source_items.has_subtitle (1/0/NULL) | version.has_subtitle | version row badge | stored | stored | workmeta |  |

### GET /api/stars/{id} · 人物资料

| 上游字段 | 类型 | 可空 | 语义层 | 当前解析 | 持久化 | API DTO | UI | policy | native coverage | 测试 | 备注 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| query.type | normal\|uncensored | True | query | not used | none | none | none | excluded | excluded | contract |  |
| avatar | string\|null | True | person_profile | not parsed | none | none | none | excluded | excluded | contract |  |
| id | string | False | person_profile | not parsed | none | none | none | excluded | excluded | contract |  |
| name | string | False | person_profile | not parsed | none | none | none | excluded | excluded | contract |  |
| birthday | string\|null | True | person_profile | not parsed | none | none | none | excluded | excluded | contract |  |
| age | number\|null | True | person_profile | not parsed | none | none | none | excluded | excluded | contract |  |
| height | number\|null | True | person_profile | not parsed | none | none | none | excluded | excluded | contract |  |
| bust | string\|null | True | person_profile | not parsed | none | none | none | excluded | excluded | contract |  |
| waistline | string\|null | True | person_profile | not parsed | none | none | none | excluded | excluded | contract |  |
| hipline | string\|null | True | person_profile | not parsed | none | none | none | excluded | excluded | contract |  |
| birthplace | string\|null | True | person_profile | not parsed | none | none | none | excluded | excluded | contract |  |
| hobby | string\|null | True | person_profile | not parsed | none | none | none | excluded | excluded | contract |  |

## 3. 作品级字段（`work_fields`）

| 字段 | 状态口径 | 说明 |
| --- | --- | --- |
| `title` | valid/missing/invalid/conflict/unknown/excluded/not_supported | 详情标题优先；列表标题作为 list_only 证据；逐来源翻译不覆盖原文 |
| `date` | valid/missing/invalid/conflict/unknown/excluded/not_supported | 区分发售日、种子发布时间、首次发现、最后刷新；保留原始值/精度/源时区 |
| `video_length` | valid/missing/invalid/conflict/unknown/excluded/not_supported | 分钟；0/负数/超上限/非数字为 invalid，不用 0 冒充未知 |
| `director` | valid/missing/invalid/conflict/unknown/excluded/not_supported | 稳定 Property ID；旧字符串 legacy=1，不可作为稳定筛选 |
| `producer` | valid/missing/invalid/conflict/unknown/excluded/not_supported | 稳定 Property ID；旧字符串 legacy=1 |
| `publisher` | valid/missing/invalid/conflict/unknown/excluded/not_supported | 稳定 Property ID；旧字符串 legacy=1 |
| `series` | valid/missing/invalid/conflict/unknown/excluded/not_supported | 稳定 Property ID；旧字符串 legacy=1 |
| `genres` | valid/missing/invalid/conflict/unknown/excluded/not_supported | 稳定 Property ID 可筛选；legacy 仅展示 |
| `stars` | valid/missing/invalid/conflict/unknown/excluded/not_supported | 公开职业署名；不调用 /api/stars，不保存人物画像 |
| `list_tags` | valid/missing/invalid/conflict/unknown/excluded/not_supported | 列表标签，独立于作品属性；保留来源证据 |
| `img` | valid/missing/invalid/conflict/unknown/excluded/not_supported | 仅存不透明 cover_ref/尺寸；不下载第三方图片字节 |
| `image_size` | valid/missing/invalid/conflict/unknown/excluded/not_supported | 详情封面尺寸；缺失为 missing |
| `similar_movies` | valid/missing/invalid/conflict/unknown/excluded/not_supported | 仅同源本地已存在作品建立有限关联；未知目标不联网补全 |
| `samples` | valid/missing/invalid/conflict/unknown/excluded/not_supported | 仅登记数量；不保存/展示样本 URL |
| `gid_uc` | valid/missing/invalid/conflict/unknown/excluded/not_supported | 仅本轮磁力请求使用；不持久化 |
| `star_profile` | valid/missing/invalid/conflict/unknown/excluded/not_supported | 不调用 /api/stars；人物资料不采集 |

状态口径自 v2026-12-23aa 起新增 `empty`（上游明确返回空数组，例如 `similarMovies: []` / `genres: []`），与「字段缺失 `missing`」区分；完整 8 值：`valid` / `missing` / `invalid` / `conflict` / `unknown` / `excluded` / `not_supported` / `empty`。

## 4. 处置定义

- `stored`：normalized field persisted in source_work_* / source_items
- `stored_locally`：local work metadata only; upstream search is on-demand fallback only, not default
- `reference_only`：opaque reference retained; third-party asset not downloaded/displayed
- `stored_local_only`：relation only when target work already exists in the same source
- `internal`：used for bounded pagination/cursor or request only; never UI/API
- `excluded`：not collected, not persisted, not displayed
- `on_demand`：仅在明确发送兜底时按需调用，不参与默认采集
- `fixture_only`：contract fixture only; real route not called by default
- `not_supported`：upstream field exists but current adapter deliberately does not use it
- `bounded`：request/loop field used within existing budget; not exposed as user data

## 5. 强制边界

- No raw upstream JSON, gid/uc, person profiles, sample URLs or third-party image bytes are persisted.
- Property ids are stable upstream ids when present; legacy string properties keep legacy=1 and are not clickable filters.
- false and unknown are distinct: is_hd/has_subtitle use 1/0/NULL.
- Metadata-only works are valid source_works rows with zero source_work_versions and never become fake torrents.
- Version/send authorization remains bound to exact source work/hash evidence; metadata browse never grants send scope.
- `/api/movies` 不传 `type`，源仍默认 `normal`；列表 `max_pages` 1–3（默认 1）、`max_details` 1–30（默认 12）；所有请求 256 KiB/12 秒，不跟随跳转。
- `/api/magnets/{movieId}` 响应最多 200 行；超过上限按结构未知失败，不静默截断；没有预验证前 20 截断（`MAX_MAGNETS_PER_WORK=20` 仅为旧游标指纹兼容）。
- 上游 v2.1.6/main 无全站最新磁力端点；磁力仅按作品 `movieId` + `gid/uc` 获取，不能据此承诺全站最新或完整覆盖。
- 磁力顺序：显式 `sortBy=date&sortOrder=desc` 只是请求；本地先逐行验证、按 infohash 去重（同 hash 优先可证最新 `shareDate`，平局/未知保留首行），再按可证 `shareDate` 新→旧、未知在后排序。
- 磁力检查点保存 `anchor/last_hash/offset`，失败保留旧检查点；头部短扫/复查与历史续扫共用 `max_details` 配额，不增加请求或全量覆盖保证。

## 6. 复核来源

- 上游 README：https://github.com/ovnrain/javbus-api（本轮核对 main / v2.1.6）
- 上游 types/router/parser：见仓库 main 分支 `api/types.ts`、`api/router.ts`、`api/javbus-parser.ts`
- 当前适配器：`backend/app/sites_javbus.py`、`backend/app/workmeta.py`
- 机器可读清单：`backend/app/javbus_field_inventory.json`
- 本轮核对日期：2026-12-27；上游 v2.1.6 默认磁力排序 size-desc，且缺失值日期比较不完整；`/api/magnets/{movieId}` 最多 200 行；无全站最新磁力端点。

## 7. v2026-12-23aa 观测状态与合并政策

### 7.1 字段状态与权威性

| 状态 | 含义 | 可否覆盖已存值 |
| --- | --- | --- |
| `valid` | 本次响应给出可用值 | 是 |
| `empty` | 本次响应明确给出空数组（`[]`） | 是（权威清空列表） |
| `excluded` | 策略性登记（如样本数量、内部索引） | 是 |
| `missing` | 字段缺失/未观测（不等于空） | 否，仅记录尝试 |
| `invalid` | 字段存在但值不可用 | 否，仅记录尝试 |
| `conflict` | 两个来源值冲突 | 否，仅记录尝试 |
| `unknown` | 尚未观测（如未获授权的尝试） | 否，仅记录尝试 |
| `not_supported` | 上游该路由不支持此字段 | 否，仅记录尝试 |

只有 `valid` / `empty` / `excluded`（`AUTHORITATIVE_STATUSES`）可以替换已存值；其余状态只更新 `attempt_status` / `attempt_at`，不得擦除旧的 `valid` 值。

### 7.2 合并规则（`workmeta.merge_work`）

- **新权威 → 新值；旧权威 → 保留旧值；两边都不权威 → 存新值**（`field_merge` / Rust `decide`）。
- **显式空数组权威清空**：`similarMovies: []`、`genres: []` 等 `empty` 会替换旧列表（`similarMovies: []` 仍会删除关联关系）。
- **截断列表 union**：`truncated=true` 的 `valid` 列表与旧值取并集，不因上游截断（>40 关联、>20 演员、>20 标签）而静默删关系/属性。
- **修订号**：合并后的规范化 `canonical_hash` 变化才 +1；重复观测不增 `metadata_revision`。每字段保留 `observed_at`（所存值的时间）与 `attempt_at`（最近一次尝试的时间）。
- **元数据状态**：`date` + `video_length` 都 valid → `detail`；否则任一侧曾为 `detail`/`partial` → `partial`；旧状态存在且新观测为 `list_only`/`unknown` → 保留旧状态。
- **版本耦合解除**：作品资料先于版本阶段生成并入库；缺 `gid`/`uc` 只记 `javbus_versions_blocked`，不抛 `detail_structure_unknown`、不造版本行、不放弃作品资料。
- **源级隔离**：`source_work_*` 全部带 `source_id`，合并只读同一来源同一 `work_key` 的旧值。

### 7.3 共享契约

- 机器可读：`backend/app/javbus_field_inventory.json` 的 `field_statuses` / `authoritative_statuses` / `merge_policy`。
- 共享 fixture：`contracts/javbus-fixtures/workmeta-cases.json`（`contract: "javbus_workmeta_v1"`，65 个字段合并用例、120 个元数据状态用例、5 个属性身份用例）。
- Python 断言：`backend/tests/test_workmeta_contract.py`；Rust 断言：`rust/suk-core/tests/workmeta_contract.rs`（`suk-core::workmeta` 仅纯决策，不参与网络/写库/授权/发送）。

## 8. 2026-12-27 上游 v2.1.6/main 与 SUK 实际数据覆盖

### 8.1 上游契约与请求限制

- 依据 `ovnrain/javbus-api` main / v2.1.6：`GET /api/movies` 支持 `type=normal|uncensored`，SUK 当前不传 `type`，因此仍按上游默认 `normal` 获取列表；`magnet=all` 固定传入。
- 列表/详情/磁力请求沿用既有页范围与预算：`max_pages` 1–3（默认 1）、`max_details` 1–30（默认 12）；响应上限 256 KiB、超时 12 秒、不跟随跳转；每轮仍受 `limit`、同站冷却、全局抓取锁与 `feed.javbus_interval_sec`（默认 21600 秒，范围 1800–86400）约束。
- `GET /api/magnets/{movieId}` 必须带作品 `movieId`、`gid`、`uc`；上游 v2.1.6 默认 `size-desc`，且缺失值日期比较不完整，因此 SUK 显式请求 `sortBy=date&sortOrder=desc`，但不信任上游排序作为唯一顺序/完整性保证。
- 上游 `/api/magnets/{movieId}` 最多返回 200 行（`MAX_MAGNETS_RESPONSE=200` 结构保护）；超过 200 行按结构未知失败，不静默截断。`MAX_MAGNETS_PER_WORK=20` 仅保留在旧游标指纹兼容中，**不再作为前 20 条截断**。
- 上游没有“全站最新磁力”端点：磁力只能按作品经 `gid/uc` 获取；`shareDate` 是单条磁力分享时间，不能据此声称全站最新或完整覆盖。
- `GET /api/movies/search` 实际用于发送兜底按需查询（`fetch_work`: search → detail → magnets，仅用户明确发送且所选 JavBus 来源无合格候选时）；不参与后台默认采集；本地作品工作台搜索仍读 `source_works`。机器清单与 `workmeta.CAPABILITIES` route status 已同步为 `on_demand`。

### 8.2 磁力验证、去重与排序

- 对 `/api/magnets/{movieId}` 返回的每一行先验证：只接受对象行、真实 40 位 infohash、正体积与可用时间证据；非法行计入 `javbus_magnets_rejected`，重复 infohash 计入 `javbus_magnets_duplicate`。
- 按 infohash 去重：同 hash 优先保留可证 `shareDate` 更新的一行；平局或双方未知时保留首次出现行，遍历顺序确定。
- 去重后本地排序：可证 `shareDate` 新→旧，`shareDate` 未知的行排在已知之后并保持上游相对顺序；不因预验证 top-N 截断丢掉后续有效行。
- `javbus_magnets` 统计原始响应行数；`javbus_items` 只计实际入库/返回条目；每个有效行在轮次 `limit`/`max_details` 预算内可继续遍历。

### 8.3 磁力检查点与头部短扫/复查

- 游标 `javbus.cursor.v2.<source_id>` 除 `page/offset/wraps/anchor/last_id` 外，还保存 `magnet`（`v/order/work_id/anchor/last_hash/offset`）、`head`、`recheck`、`recheck_magnet`、`lane`、`seen`；与 items/works 同事务提交，失败保留旧检查点并回滚本轮结果。
- 磁力续扫按 `anchor`（下一个待处理 infohash）定位；锚点缺失记 `javbus_magnet_anchor_miss` 并退回 `last_hash+1`，仍缺则保留有界 `offset`；位置变化记 `javbus_magnet_realigned`；不兼容旧磁力状态记 `javbus_magnet_cursor_reset`。
- 调度分 `history`、`head`、`recheck` 三条 lane，共用既有 `max_pages`/`max_details`/`limit` 预算：`max_details>=3` 时 head/recheck 各取 `max(1, max_details//5)`，history 取剩余；不足 3 时按轮换顺序分配；剩余预算按同一轮换顺序复用，不额外增加请求。
- 头部短扫：从列表第 1 页在已保存位置之前发现新插入前缀，加入有界 `head.pending`（上限 500），按配额抓详情/磁力；不重写历史 `page/offset/anchor`，旧锚点仍会被到达；不承诺无限头部积压或全量覆盖。
- 旧作品公平复查：回绕后（或既有已回绕游标）把本源已知 `source_works` 放入持久 `recheck` 队列（上限 5000，`seen` 上限 5000），按配额轮转处理列表外旧作品；低预算轮次仍轮换 head/history/recheck。复查是有界补采，不保证所有旧作品在固定轮次内覆盖。`recheck` 队列满时失败作品按退避让出槽位，允许队列外健康作品进入本轮，避免失败条目长期占满队列。
- 磁力失败保留当前作品/旧检查点，下轮重试；提交/检查点失败保持 `persist_failed` 原子回滚。
- 按需兜底共享总截止时间；超时/失败发生在磁力阶段时保留已解析作品元数据（metadata-only，不造版本、不入发送），取消信号继续向上传播。
- 逐来源 SourceOption 证据按来源批量读取发售日/时间证据，不跨来源借用；前端按来源展示分享日期/发售日与时间精度。

### 8.4 验证状态与边界

- **后端验证（旧候选快照，按需双截止修复前）**：后端全量 **1031 passed**（本地合成测试；含 `test_javbus_magnets.py`、`test_javbus_scheduling.py`、`test_javbus_cursor_atomic.py`、`test_feed_collection_phase2.py`、`test_sites_javbus.py` 等新增/更新用例）。最后 **52 项定向回归**与 1031 有重叠，**不可相加**（覆盖逐来源 SourceOption 证据、满队列失败让槽、按需截止保留元数据等）。不并入历史冻结 1000/284/7/7/41；按需双截止修复后的最终测试结果待原作者修复并冻结后补充，**不预填**。
- **前端（旧候选快照，修复前）**：**307 passed**，`tsc`/`vite build` 通过（分享日期展示、时间精度证据、SourceOption 逐来源证据与健康面板新磁力统计展示）；修复后最终结果待补。
- **生产探针边界**：已有只读探针记录本库最新 JavBus 分享日 12-24、已配置上游抽样 12-26；这仅记录为**抽样差距**，没有分页全量结论，不表示本补修已上线，也不构成全站最新或完整覆盖保证。
- **数据/访问边界**：本轮只依据已交付后端、测试与脱敏记录整理文档；未访问生产、凭据、浏览器或真实上游。

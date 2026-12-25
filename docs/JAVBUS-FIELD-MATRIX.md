# JavBus 公开 API 字段契约矩阵（v2026-12-23aa）

本文件与 `backend/app/javbus_field_inventory.json` 同步；机器可读版本是契约测试的输入。字段处置以 policy 为准，不能把「已解析」当作「已持久化/已展示」。

## 1. 五类公开路由

| 路由 | 能力 | 状态 | 当前范围 |
| --- | --- | --- | --- |
| `GET /api/movies` | 作品列表 | `enabled` | 已授权正式源；分页/详情/磁力请求受既有预算约束 |
| `GET /api/movies/search` | 作品搜索 | `fixture_only` | 仅契约/中性 fixture；本地搜索基于已授权 work 元数据，不默认请求上游搜索 |
| `GET /api/movies/{id}` | 作品详情 | `enabled` | 已授权正式源；只落规范化非敏感字段，原 JSON/内部索引不落库 |
| `GET /api/magnets/{movieId}` | 版本磁力 | `enabled` | 已授权正式源；沿用版本证据、大小/时间冲突与发送权限，不扩预算 |
| `GET /api/stars/{id}` | 人物资料 | `excluded` | 未启用；人物画像/身体字段不采集、不存储、不展示 |

状态含义：enabled=正式源在既有预算内使用；fixture_only=仅契约/本地 fixture，不默认请求上游；excluded=不采集、不保存、不展示。

## 2. 字段总表

### GET /api/movies · 作品列表

| 上游字段 | 类型 | 可空 | 语义层 | 当前解析 | 持久化 | API DTO | UI | policy | native coverage | 测试 | 备注 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| query.page | string | False | query | bounded 1..max_pages | cursor offset/page | none | pagination | bounded | bounded | test_javbus_adapter_uses_bounded_paths_and_real_magnets |  |
| query.type | normal\|uncensored | True | query | not passed (default normal) | none | none | none | not_supported | not_supported | contract |  |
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
| query.keyword | string | False | query | local source_works.title/work_id LIKE | source_works | works.q | search box | fixture_only | fixture | test_javbus_field_inventory |  |
| query.page | string | True | query | not used upstream | none | none | none | fixture_only | fixture | contract |  |
| query.magnet | all\|exist | True | query | not used upstream | none | none | none | fixture_only | fixture | contract |  |
| query.type | normal\|uncensored | True | query | not used upstream | none | none | none | fixture_only | fixture | contract |  |
| keyword | string | False | query_echo | local query echo | none | works.q echo | none | fixture_only | fixture | contract |  |
| movies[] | Movie[] | False | work_list | local source_works | source_works | works.items | source workbench | stored_locally | stored | test_javbus_field_inventory |  |
| pagination | Pagination | False | pagination | local limit/offset/total | none | works.total/limit/offset | workbench pager | internal | request_only | test_javbus_field_inventory |  |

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
| query.sortBy | date\|size | True | query | not used | none | none | none | not_supported | not_supported | contract |  |
| query.sortOrder | asc\|desc | True | query | not used | none | none | none | not_supported | not_supported | contract |  |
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
- `stored_locally`：local work metadata only; upstream search route not enabled
- `reference_only`：opaque reference retained; third-party asset not downloaded/displayed
- `stored_local_only`：relation only when target work already exists in the same source
- `internal`：used for bounded pagination/cursor or request only; never UI/API
- `excluded`：not collected, not persisted, not displayed
- `fixture_only`：contract fixture only; real route not called by default
- `not_supported`：upstream field exists but current adapter deliberately does not use it
- `bounded`：request/loop field used within existing budget; not exposed as user data

## 5. 强制边界

- No raw upstream JSON, gid/uc, person profiles, sample URLs or third-party image bytes are persisted.
- Property ids are stable upstream ids when present; legacy string properties keep legacy=1 and are not clickable filters.
- false and unknown are distinct: is_hd/has_subtitle use 1/0/NULL.
- Metadata-only works are valid source_works rows with zero source_work_versions and never become fake torrents.
- Version/send authorization remains bound to exact source work/hash evidence; metadata browse never grants send scope.

## 6. 复核来源

- 上游 README：https://github.com/ovnrain/javbus-api
- 上游 types/router/parser：见仓库 main 分支 `api/types.ts`、`api/router.ts`、`api/javbus-parser.ts`
- 当前适配器：`backend/app/sites_javbus.py`、`backend/app/workmeta.py`
- 机器可读清单：`backend/app/javbus_field_inventory.json`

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

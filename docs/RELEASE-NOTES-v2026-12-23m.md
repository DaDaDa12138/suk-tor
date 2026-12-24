# v2026-12-23m — JavBus 作品级元数据与公开 API 契约

发布日期：2026-12-24（Asia/Shanghai）

## 摘要

本版本把 JavBus 公开 API 从「列表/详情/磁力三接口 + 扁平字符串」推进到**可核对的作品级元数据**：五类公开路由和 68 个字段逐项给出契约处置；详情中的稳定 Property ID、发售日、时长、封面引用/尺寸、列表标签、公开职业署名与有限关联进入来源作用域的作品模型，并在卡片、详情、版本弹窗、来源工作台与本地属性筛选中实际使用。未授权或不应保存的内容（人物画像、gid/uc、样本 URL、第三方封面字节）明确排除，不靠「解析到了」冒充「已保存/已展示」。

## 公开 API 契约

- 新增机器可读 `backend/app/javbus_field_inventory.json` 与 `docs/JAVBUS-FIELD-MATRIX.md`，覆盖：
  - `GET /api/movies`（enabled）
  - `GET /api/movies/search`（fixture_only，真实上游搜索不默认调用）
  - `GET /api/movies/{id}`（enabled）
  - `GET /api/magnets/{movieId}`（enabled）
  - `GET /api/stars/{id}`（excluded）
- 每个字段记录 endpoint、上游类型/可空、语义层、当前解析、存储、API DTO、UI、policy、测试与 native coverage；`work_fields` 与 `workmeta.WORK_FIELDS` 对齐。
- 稳定 `Property{id,name}` 写 `source_properties`/`source_work_properties`；旧字符串只标 `legacy=1`，不可作为稳定属性筛选。
- `isHD` / `hasSubtitle` 使用 1/0/NULL 三态，`false` 与缺失不混用；磁力 `id` 保存到 `source_items.magnet_id`，不参与发送优先级。
- `gid/uc` 仅用于本轮磁力请求，不落库；`samples` 仅登记数量；`star_profile` 不调用 `/api/stars`、不保存；`img` 只保存 SHA1 不透明 `cover_ref` 与尺寸，不下载/展示第三方图片字节。

## 作品模型与证据

- 新增来源作用域的 `source_works`、`source_properties`、`source_work_properties`、`source_work_tags`、`source_work_relations`、`source_work_versions`、`source_work_fields`。
- `source_works` 以 `(source_id, work_key)` 独立；`work_key` 来自上游作品 ID 的大写投影，不按全局番号合并。多源同作品不互相覆盖属性。
- 每个作品字段保留 `valid/missing/invalid/conflict/unknown/excluded/not_supported` 与来源、原因、原始证据；`metadata_revision` 随字段证据、属性、标签、关联变化递增，`metadata_hash` 可对账。
- `source_work_versions` 只连接本地已存在的 `source_items` 关系；**metadata-only** 作品（无本地版本）是合法的 `source_works` 行，不伪造 torrent，不进入版本/发送范围。
- `similarMovies` 只连接同一来源内已存在的作品，未知目标不联网补全；移除的关联在重建时删除。
- 旧库一次性 `migration.javbus_workmeta_v1` 只回填 `source_code_key` 分组、标题、`work_id` 与 `source_work_versions`；没有结构化证据的日期、时长、属性、封面尺寸保持 `missing`，不编造 ID/日期/属性。

## 版本与筛选

- `/api/feed` 每条返回 `work`（typed DTO），`/api/sources/{id}/works` 返回来源作品（含 metadata-only 与字段证据），`/api/sources/{id}/coverage` 返回 `metadata` 计数与 5 类 capability。
- `work_prop` 使用 `role:property_id` token（逗号分隔），仅匹配 `legacy=0` 的稳定属性；`work_prop_mode=all|any` 为 AND/OR，无 `source_id` 时 fail closed；非法 token 返回 400。
- 卡片显示作品资料（时长、导演、演员等）与作品状态；详情显示作品 ID、状态、发售日/精度、时长、封面尺寸、稳定属性、legacy 禁用说明和有限关联；版本弹窗显示 `magnet_id`、HD/字幕三态。
- 来源工作台新增作品/仅元数据/有版本/稳定属性计数、字段完整度、API 能力与「仅元数据作品」列表。
- 属性 chip 点击只查询本地已授权资料，不触发上游请求；多属性筛选在筛选条显示「同时满足/任一满足」并可切换。
- `data_version` 仍是连接本地诊断值，**不能跨 HTTP 请求比较**；列表与覆盖各自标注 `as_of`，移除跨请求「数据版本」暗示；同请求内仍用 `read_snapshot()` 保证单一快照。

## 验证

- 后端：`PYTHONPATH=. .venv/bin/pytest backend/tests -q` → **776 passed**。
- 前端：`pnpm --dir frontend test -- --run` → **24 files / 168 passed**；`tsc --noEmit` 与 `build` 通过。
- Rust：`cargo fmt --all -- --check`、`cargo clippy --workspace --all-targets --all-features -- -D warnings`、`cargo test --workspace` 通过（24 tests）。
- 旧库副本（生产 2026-12-24 14:30 备份，58,803 torrents / 76,058 source_items）迁移：integrity ok、二次 init 幂等；source 14 为 7 个来源作品 / 47 条版本关系；marker `javbus_workmeta_v1=works=7,versions=47`；回填只信任 title，其余 missing/excluded。
- 迁移副本 source 14 coverage：relations 47、source_groups 7、全局 groups 9、projection_changed 4；metadata works 7 / metadata_only 0 / with_versions 7。
- 基准（同一副本、5 runs）：coverage 25 SQL / p50 252.70ms / p95 265.69ms；feed 21 SQL / p50 227.48ms / p95 233.87ms；source_health 39 SQL / p50 330.72ms；写 1000 行 0.122s（约 8178 rows/s）。相对 l 基线 coverage 20 SQL / 223.62ms、feed 14 SQL / 201.48ms，增加来自作品元数据分组查询（无逐行 N+1）；生产 m 部署后的数值见生产验证记录。

## 升级与回滚

- 使用既有不可变 digest 发布链：CI 成功后新 tag / release，镜像 digest 可追溯；不移动 l 或旧 tag，不让本地 candidate 覆盖正式 latest。
- 生产升级使用 `HOST=... SSH_PORT=... scripts/upgrade.sh 2026-12-23m sha256:<CI_DIGEST>`；升级前自动备份，失败按既有安全闸与 previous 回滚。
- 迁移只新增表和列（`source_items.magnet_id/is_hd/has_subtitle` 等），旧版本读取时忽略新表；旧记录/授权不扩权。

## 已知边界

- 真实上游搜索与 `/api/stars` 未启用；搜索仅本地已授权作品标题/ID。
- 封面仅保留不透明引用与尺寸，不下载/展示第三方图片；详情封面仍走既有封面处理链路。
- 旧库回填没有历史结构化字段，因此旧作品大多为 `backfill_partial`，不能把缺失当 0；需要下一轮真实详情才会补全。
- 作品元数据按来源隔离，不自动合并跨源作品；发送授权仍绑定 exact source/hash，不因浏览元数据扩大范围。
- 本次未新增 Rust 生产路径；Rust 仅保持既有只读契约。

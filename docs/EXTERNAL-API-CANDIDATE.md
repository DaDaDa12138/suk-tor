# 外部 API 候选源与正式源审查

本文件记录外部 API 的部署、授权与接入状态。候选连接不会进入来源调度、不会写种子库；只有经过显式授权确认并单独启用后，正式源才参与采集。

| 编号 | 对象 | 当前状态 | 角色 | 接入状态 | 备注 |
| --- | --- | --- | --- | --- | --- |
| A01 | JavBus API（用户提供实例） | 已部署／2026-12-23 实测连接与令牌通过／2026-12-23 用户明确确认数据授权并启用 | authorized_metadata | 正式源 id 14 已创建并启用 | 设置「采集与筛选 → 外部 API 候选连接」已登记 `javbus_api_v1`；正式源按 `feed.javbus_interval_sec` 调度，每轮最多 3 页 / 30 条详情 / 20 条磁力。 |

## 正式源生命周期

1. 候选连接需填写角色「授权元数据」、授权状态「授权已确认」、授权范围与授权依据。
2. 使用当前凭据版本通过 `javbus_api_v1` 连接检查。
3. 管理员显式确认授权后创建 `javbus` 正式源；创建结果默认停用，不自动参与调度。
4. 启用前需再次通过当前连接检查；凭据轮换、源站或契约变化、授权范围/依据变化、撤销或停用都会使旧连接失效或降级。
5. 撤销只作用于目标正式源；撤销后该源立即停用，其它正式源不受影响。

## 采集适配器边界

- 固定路径：`GET /api/movies`、`GET /api/movies/{id}`、`GET /api/magnets/{id}?gid=&uc=`；使用 `j-auth-token` 请求头，不跟随跳转，HTTPS 源站精确匹配。
- 每轮上限：3 页列表、30 条详情、20 条磁力；响应上限 256 KiB、超时 12 秒，沿用同站冷却、全局抓取锁与 `feed.javbus_interval_sec`（默认 21600 秒，范围 1800–86400）。
- 只有真实磁力链接（40 位 infohash）的条目才进入入库候选；体积与 `shareDate` 缺失/冲突时保留条目并记录证据状态（未知/冲突），不编造做种数或评分。做种/下载/完成写入 `seeders_known=0`（未知），卡片与详情显示「活跃度未知」而非 0。旧十进制体积证据只在正式源内按同一 `size_raw` 有界迁移为 1024 进制并清除误冲突，不跨源补体积。
- 来源健康工作台显示正式源授权状态、凭据版本、最近连接与外部覆盖计数；采集可用性、退避与限流沿用既有来源健康与调度闸门。批次进度使用绑定来源/凭据修订/授权状态/配置/启用状态/参数摘要的持久化游标，与 `upsert_items` 同一 SQLite 事务提交；提交失败回滚本轮 items，不能出现「已入库但进度丢失」。
- 来源详情「数据覆盖」展示来源关系、独立版本、原始/逻辑作品组与当前筛选命中，并可展开体积/时间/活跃度证据漏斗；发现口径区分新增 hash、独立新作品、已有作品新版本、已有 hash 新来源与翻译待处理。
- 作品身份别名只读解释：`START-679`/`START679` 等仅在正式证据（归一化、`code`、标题）充分时显示为已确认同一作品，冲突或证据不足显示待核验；不合并、不删行、不改 `code_key`，不改变授权范围或发送范围。
- 来源时间/体积证据：JavBus `torrent_posted_at=0` 表示无种子级时间，`source_items.posted_at` 必须取 `shareDate`；一次性 `migration.javbus_evidence_v1` 只修复正式源单一 `time_raw` 覆盖的时间与同 `size_raw` 二进制体积误冲突，含 `|` 的真实冲突、未知值与其他来源保持不动。
- 读取一致性：来源覆盖、列表与来源工作台在显式只读快照内读取；`source_items.source_code_key` 保存来源自己的番号 key，不随其他来源改写全局 `torrents.code_key` 而漂移。覆盖/feed 返回 `as_of`、连接本地 `data_version` 与 `query_signature`；两个 HTTP 请求不能凭 `data_version` 相等视为同一快照（该值按连接独立变化）。需要同快照时必须在同一请求/连接内读取，或显式标注为独立采样。
- 证据审计：JavBus 时间/体积迁移保留原始值、前后统计、revision、精确 source 范围与审计样本；旧 k marker 缺审计时只补一次计数记录。体积迁移只更新精确 `source_id` 的 torrent，不跨同 kind 来源。证据不足、真实冲突、未知与真 0 均保持原状，不在运行时覆盖。
- 作品级元数据（v2026-12-23m）：五类公开 API 的字段处置以 `backend/app/javbus_field_inventory.json` 与 `docs/JAVBUS-FIELD-MATRIX.md` 为准。`/api/movies/search` 仅保留契约/fixture，不默认请求；`/api/stars` 不调用。列表/详情/磁力进入 `source_works`、`source_properties`、`source_work_properties`、`source_work_tags`、`source_work_relations`、`source_work_versions`、`source_work_fields`；作品按 `(source_id, work_key)` 隔离，多源同作品不互相覆盖。`gid/uc` 仅用于本轮磁力请求，`samples` 只计数，`star_profile` 不采集，`img` 只保存 SHA1 不透明引用与尺寸，不下载/展示第三方图片字节。旧字符串属性 `legacy=1` 不作为稳定筛选；`work_prop` 只查本地已授权资料，不触发上游请求；metadata-only 作品不创建 torrent、不进入发送范围。
- 发送作用域：浏览可只读展示已验证别名；候补确认、复检与发送前复核使用 chosen exact key，不把 browse `alias_keys` 拼入授权范围。旧 normalized `work_code` 授权通过 selected hash 恢复 exact key，无法证明时 fail closed；不自动扩权、不写 qB、不改变采集预算或上游请求。

## 生产授权状态

- 用户提供的令牌只证明服务访问可用，不构成内容采集、存储或下载授权。
- 2026-12-23 用户在对话中明确指示：JavBus API 需要正式参与采集，抓取获得的种子需要显示在种子库中，需要进行自动参与采集，并正式授权确认此操作。授权范围与依据已写入候选连接和正式源记录（正式源 id 14）。
- 生产正式源已创建并启用，每轮最多 3 页 / 30 条详情 / 20 条磁力，按 `feed.javbus_interval_sec` 调度，沿用同站冷却、全局抓取锁与单源重试限制。
- 本地验证使用显式标注的合成夹具与临时数据目录，不把夹具结果表述为生产授权成功。

## 边界

- 只有管理员可在设置页登记或修改候选、创建/启用/停用/撤销正式源；候选元数据与令牌不会出现在通用设置接口中。
- 只有显式提供 `metadata_health_v1` 或 `javbus_api_v1` 契约与访问令牌时，才允许手动检查；无契约、无令牌或未配置时不发起任何外部请求。
- `metadata_health_v1` 只请求精确源站的固定 `/healthz`；`javbus_api_v1` 只请求固定 `GET /api/movies?page=1&magnet=all`，响应上限 256 KiB、超时 8 秒、不跟随跳转。302 登录跳转与 401/403 判为鉴权被拒绝；200 且列表结构有效只表示连接与令牌通过，`authorization_status` 仍为待确认。
- 健康检查只验证连接与鉴权状态，不证明数据授权；`authorization_status` 必须由管理员依据实际授权证据确认。
- 2026-12-23 已用用户提供的真实 JavBus API 实例验证列表连接：带 `j-auth-token` 返回 HTTP 200、30 条；未访问详情、磁力或封面接口，未在仓库、日志或文档中记录令牌。生产授权状态见上节。

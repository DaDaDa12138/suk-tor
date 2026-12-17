# Release Notes · v2026-12-17d

## 新增

- **显式候补授权契约**：立即发送失败只返回机器可读错误码（`availability_insufficient` / `probe_unknown` / `duplicate_check_unavailable`），不再自动写入候补、不重置既有候补、不授权未来发送。只有用户在版本列表明确点击「等待此版本可用并发送」或对终态记录执行「重新登记」，才写入候补并记录授权证据（`auth_kind/auth_at/auth_hash/auth_policy_version/auth_savepath/auth_category`）。
- **来源证据隔离与版本对齐**：`source_items` 新增 `size_bytes/magnet/version_tags/work_title`，按来源叠加版本证据；`/api/codes/{key}` 与 `/api/codes/{key}/live` 支持 `source_id`，版本弹窗只展示当前来源版本，卡片推荐、版本弹窗和实际提交的 infohash 使用同一候选集与同一份证据。
- **JavDB 真实增量采集**：详情身份改为 `/v/<id>`（回退 `code:<code_key>`）；列表日期/标签变化通过 `signal_key` 触发一次有界优先复检；同轮相同详情共享 600 秒缓存（最多 64 条）但每个来源独立建立关系、排名与首次发现；新增真实请求/详情请求/缓存命中/信号变化/锚点解析与提交统计，`backfill_meta` 请求也计入预算。
- **可信时间与分组时间**：旧库未经验证的 `time_kind='source'` 降级为 `unknown/legacy_unverified`；分组折叠返回组内最新时间、对应 infohash、类型与精度（`group_time_at/hash/kind/precision`）；「源站顺序」只在当前 JavDB 来源视图提供；游标升级为带排序/筛选/模式签名的 v3，签名不匹配返回 400 `cursor_invalid` 并由前端自动从第一页重载。
- **回滚安全闸门**：`scripts/rollback_gate.py` 设定最低安全版本 `2026-12-17c`。`upgrade.sh` / `rollback.sh` 在回滚前用新镜像执行闸门：低于最低安全版本或表结构不兼容时停止服务等待人工复核；回滚到 `2026-12-17c` 时把 `waiting + authorized` 记录改为 `blocked`，保留记录但不发送，确保旧版不会自动发送或恢复 qB 控制逻辑。

## 修复

- **立即发送失败被当作候补成功**：`App.tsx` 改为按响应 `code` 分支提示，不再匹配中文文案，也不再在失败后把卡片标成候补；立即发送路径完全不写 `deferred_downloads`。
- **重复检查读失败仍继续添加**：qB `torrents/info` 读取失败按重复状态未知处理，返回 `duplicate_check_unavailable`（503）并且不提交；后台 tick 遇到同一情况只延后复检，绝不盲目 `add`。
- **同番号不同 hash 被互相取消**：移除按 `code_downloaded` 取消候补的逻辑；只有完全相同的 infohash 已存在于 qB 时才标 `sent`，其它版本仅作为提示。
- **候补使用旧快照发送**：tick 在锁内重新读取最新 `torrents` 行并重新评估大小/来源/清晰度/活种策略；不符合当前策略的记录标为 `blocked`，不发送。
- **来源字段互相污染**：作品标题只由拥有该记录的来源更新；JavDB 的 0 做种不再覆盖已有实测值，非 JavDB 的 0 正常更新；未知体积只补空不覆盖已有体积；按来源查询时使用该来源自己的标题/体积/磁力/标签/时间。
- **清晰度误判**：通用「HD」不再当作 720p，改为「高清标签（具体分辨率未知）」；清晰度只读版本自己的标题与标签，不读作品标题或同组其它版本。
- **JavDB 解析边界**：最多检查 200 个锚点、优先提交最多 40 个「在范围内且带明确分辨率」的版本，并记录真实锚点/无效/重复/截断/提交数；体积改用 `Decimal` 精确换算（1 GiB 含、10 GiB 不含）；只在确认的行容器内读取 size/tag/time；作品标题与版本标题分开保存。
- **JavDB 详情成功先于落库**：`last_success` 只在 `db.atomic()` 内版本、来源关系与 `detail_state` 一起提交成功后写入；落库失败标 `persist_failed` 并 300 秒后重试，不会出现「详情已成功但条目没入库」。
- **429/认证失败继续打详情**：遇到限流或认证失败立即停止本轮剩余详情并记录 `stopped_early`。
- **旧时间冒充可信发布时间**：迁移时清空旧来源的 `torrent_posted_at/source_published_at` 并标为 `legacy_unverified`；`release_date` 不再回退到上传时间。
- **前端排序/选择/导航口径**：默认排序文案改为「最新种子 / 最近发现」，非 JavDB 来源隐藏「源站顺序」；卡片主按钮改为「选择版本 / 查看推荐版本」，不直接发送代表条目；无番号卡片才直接发送自身 hash；导航「自动下载」改为「订阅规则」并说明只通知记录、不自动提交 qB。
- **版本弹窗竞态与假刷新**：实时探测复用 5 分钟缓存（不再每次强制 refresh），请求序号防止旧响应覆盖新番号/新来源；超过 5 分钟的探测结果显示已过期并撤销发送资格；旧 `time_kind=source` 不再显示为可信种子发布。
- **刷新失败/游标失效体验**：顶部合并只统计去重后的变化 key，`pendingNew` 不再累加；游标失效时丢弃旧游标并从第一页重载；请求失败保留上次成功数据与时间戳并标记过期。
- **采集源健康面板**：补充真实请求、详情请求/缓存、信号变化、锚点总数/无效/重复/截断/提交、限流提前停止、未变化、持久化详情状态、旁路元数据请求等本轮统计。

## 性能与维护

- 列表查询新增 `site_codes` 作品发售日聚合连接；分组时间、组内代表 hash、时间类型与精度在同一 SQL 窗口函数内返回，不增加 N+1 查询。
- 游标签名校验在 SQL 查询前完成，不匹配立即 400；前端检测 `cursor_invalid` 后自动回到第一页，避免空列表或跳页。
- JavDB 同轮详情缓存（600 秒、最多 64 条）减少重复详情请求；429/认证失败提前停止剩余详情；`backfill_meta` 计入真实请求统计。
- 数据库写入使用 `db.atomic()` 让 `torrents`、`source_items`、`site_codes` 与 `detail_state` 在同一 SQLite 事务中提交，避免部分成功；网络请求不在写事务内。
- 性能样本（合成 34,000 条种子、4,250 组、1 个来源）：`list_torrents` 日期分组首页 441 ms、游标第二页 447 ms、`all_versions` 首页 288 ms、`source_order` 171 ms、48 个番号批量版本 9.6 ms、单番号版本行 1.3 ms、搜索 34 ms。
- 测试：后端 461 passed；前端 15 个测试文件 86 passed；`tsc --noEmit` 与 `pnpm build` 通过。新增覆盖：立即发送失败零候补/零授权、重复检查未知不提交、显式候补授权证据与目标目录、旧授权迁移降级、来源证据叠加与 peer 语义、清晰度误判、JavDB 45 锚点优先提交、429 提前停止、原子落库失败、65 个超限版本仍推荐 8 GiB 4K、分组时间字段与游标签名失效、前端去重 pending 与 cursor_invalid 重载、回滚闸门 6 项。

## 配置或迁移

- 启动时 `db._migrate` 自动迁移：`torrents` 新增 `work_title`；`source_items` 新增 `size_bytes/magnet/version_tags/work_title`；`deferred_downloads` 新增 `auth_kind/auth_at/auth_hash/auth_policy_version/auth_savepath/auth_category`；`detail_state` 新增 `signal_key/signal_at`。
- 旧 `waiting + policy_state='authorized'` 但缺少 `auth_kind` 的候补迁移为 `legacy_review`，需要人工复核后重新登记；不会自动发送。`sent/cancelled/expired` 状态保留。
- 旧 `time_kind='source' + time_source='legacy_source'` 的种子与来源时间降级为 `unknown/legacy_unverified`；首次发现时间保留；后续正常采集拿到明确证据后升级为 `source_published`。
- 无新增环境变量。升级不会修改 qB 侧任何任务、分类、标签、限速或偏好；候补发送沿用登记时保存路径/分类。
- **回滚语义**：最低安全回滚版本为 `v2026-12-17c`。回滚到 `v2026-12-17b` 或更早版本会被闸门拒绝并停止服务等待人工复核，不会自动运行旧版控制 worker。回滚到 `v2026-12-17c` 时会把等待中的已授权候补改为 `blocked`（保留记录与历史），需要在旧版或新版重新复核后显式登记。回滚镜像不删除新增列、表或已有数据。
- 升级前建议创建 SQLite 恢复点（`scripts/upgrade.sh` 不负责备份数据库）。

## 验证与镜像

- 后端：`../.venv/bin/python -m pytest -q` → 461 passed。
- 前端：`npx vitest run` → 15 files / 86 passed；`npx tsc --noEmit` 通过；`pnpm run build` 通过。
- CI：[49970223636](https://github.com/DaDaDa12138/suk-tor/actions/runs/49970223636)
- 发布：[49970407946](https://github.com/DaDaDa12138/suk-tor/actions/runs/49970407946)
- 镜像：`nick404/suk:2026-12-17d` 与 `nick404/suk:latest`；镜像索引 Digest `sha256:49304290b4ad5dbebc5b0151da9d4a9fdd784509d9c1dfdb99a89d5f9b2b76ec`。
- 生产：已于 2026-12-17 部署生产并通过健康检查（总条目 34,858、封面 28,202、后台 worker 存活）；随后由 v2026-12-17e 接替生产。

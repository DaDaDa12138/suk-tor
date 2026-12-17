# Release Notes · v2026-12-17c

## 新增

- **qBittorrent 只读 + 仅提交种子**：`qbit.py` 用请求白名单限定只读查询（登录、版本、`torrents/info`、`sync/maindata`、`torrents/categories`、`torrents/files`、`torrents/properties`）与 `torrents/add`；未知请求失败关闭。提交只发送磁力/种子地址与可选保存路径、已存在分类，不再创建或修改远端分类、标签、暂停、限速或偏好。
- **JavDB 多版本独立展示**：每个 magnet 锚点按独立 infohash 保存，版本弹窗逐个显示体积、清晰度标签、来源、可信时间、质量证据、实测做种与可用状态；1–10 GiB 之外或来源不符的版本折叠为「未入选」，不再在入库前丢弃。
- **版本选择只依据自身证据**：质量档位只读该版本自己的标题与 `version_tags`，不把同组其他版本的清晰度套过来；区分推荐、可发送、做种不足、未探测、已过期与未入选。未探测不视为死种，只有实测达到做种阈值的版本显示「发送至 qB」，其余可登记等待该 infohash。
- **可信时间口径**：新增 `torrent_posted_at`、`source_published_at`、`version_tags`、`time_kind`、`time_precision`、`time_source`。RSS/Atom 只接受明确时间；JavDB 只接受确认的绝对时间；没有时间写 NULL，界面显示「时间未知」或用首次发现并明确标注，作品发售日不再冒充种子发布时间。
- **排序与分组口径**：种子库新增/调整按最新可信时间、种子发布（仅已知）、首次发现、源站顺序等排序；时间范围筛选与所选时间维度一致；缺失时间排最后；同组折叠取组内最大可信时间。
- **下载页边界调整**：实时任务标签改为「qB 实时状态（只读）」，移除暂停、继续、限速、过滤、删除等 qB 控制按钮，状态与进度只读同步；批量暂停/继续接口不再提供。候补队列保留独立加载、搜索、筛选、分页、逐条安全复检与重新登记。
- **候补策略复核**：旧库 `waiting` 记录迁移为 `legacy_review`，不会自动发送；明确重新登记后按当前 1–10 GiB、来源与做种规则复核。下载页与候补列表显示「需复核」及原因。
- **版本弹窗**：独立 infohash 展示、推荐/可发送排序、未入选折叠与原因、近似体积只标「可能重复」、等待按钮登记具体 infohash；移动端版本卡片改为纵向布局，标题与操作按钮可读。
- **采集源健康面板**：最近一轮抓取保留版本/详情统计（新增、更新、未入选、详情成功/失败等），可在源卡片内展开查看。
- **接口**：`GET /api/codes/{code_key}/live` 返回每个版本的 `sendable` / `recommended` / 可用状态与原因；新增 `POST /api/deferred/wait` 显式登记等待；旧的 qB 控制接口（limit / bulk / filter-all / filter / stop / start / delete）返回 410 与 `qbit_control_removed`。

## 修复

- **JavDB 已知番号永久跳过**：改为按 `detail_state` 的 TTL 与失败退避增量复检；每个作品最多解析 40 个 magnet 锚点，超出范围与未知体积仍保存为未入选记录。
- **旧版候补被自动发送**：升级后旧 `waiting` 记录必须显式重新登记，后台只处理通过策略且已授权的到期记录。
- **发送绕过策略**：候补 tick、手动重试、立即等待共用同一策略校验；禁用候补或 worker 停止时返回明确错误，不静默执行。
- **部分失败被当作整源成功**：全部计划详情失败才让源失败；部分失败保留成功条目并写入错误，但不推进 `last_ok`。
- **RSS/Atom 时间伪造**：无法解析的发布时间不再回退到当前时间，改为未知并保留首次发现时间。
- **旧 JavDB 上架时间被当成发布时间**：迁移时清空 JavDB 的旧 `source_posted_at` 与 `posted_at` 代理值，改为首次发现口径；不删除首次发现时间。
- **qB 分类被隐式创建**：提交前只检查分类是否存在，不存在返回可读错误；不修改远端分类或偏好。
- **错误泄露**：qB、候补、批量接口、日志与健康面板统一经 `redact.sanitize_error` 脱敏，隐藏 URL、凭据、Cookie/Authorization、磁力链接与堆栈。
- **移动端版本弹窗标题截断**：小屏下版本行改为纵向排列，标题允许换行，按钮与正文不再挤压。
- **设置页残留 qB 控制项**：移除标签、添加后暂停、只下视频、小视频过滤、最大同时下载与全局限速；旧设置键被忽略并在界面上说明由 qBittorrent 自行管理。

## 性能与维护

- JavDB 详情复检使用 `detail_state(source_id, detail_key)` 记录最近尝试/成功、下次复检、失败次数与冷却；默认 TTL 24 小时，失败按 300 秒 × 2^(n-1) 退避、最长 6 小时；新作品优先分配详情预算，已知番号在预算与 TTL 内复检。
- 单轮抓取统计写入 `sources.last_stats`，健康面板直接读取快照，不在请求中逐源探测；错误脱敏后展示。
- 实时版本探测保留 5 分钟缓存、LRU 64、并发 4 与 single-flight；只对当前番号的版本做有界 `live_stats`，不新增逐条 tracker 查询。
- 全局列表按可信时间与分组折叠在 SQL 内完成；新增 `idx_torrents_torrent_posted`、`idx_si_posted`、`idx_si_source_posted`、`idx_detail_recheck` 与候补复合索引 `idx_deferred_pick(status, policy_state, priority DESC, next_at, first_at, infohash)`。
- 移除 qB 视频过滤后台循环与相关控制路径；候补保持单 worker、每轮最多发送 2 条、认领 CAS + `mutation_lock` 串行、失败退避与超时回查 qB。
- 测试：后端 444 passed；前端 78 passed；`tsc --noEmit` 与 `pnpm build` 通过。新增覆盖：多版本解析与未入选保留、旧候补策略阻断、RSS 未知时间不伪造、qB 旧控制接口 410、实时推荐/可发送判断、版本弹窗与卡片时间口径、候补登记按钮等。

## 配置或迁移

- 启动时 `db._migrate` 自动迁移：`torrents` 新增时间与 `version_tags` 列；`source_items` 新增时间口径列；`sources` 新增 `last_stats`；`deferred_downloads` 新增 `policy_state` / `policy_reason`；新增 `detail_state` 表与索引。
- 时间回填只执行一次且不删除首次发现时间：非 JavDB 旧源保留 `published_at` 作为源时间；JavDB 旧源清空 `torrent_posted_at` / `source_published_at` / `source_posted_at` / `source_items.posted_at`，改用首次发现口径；无法确认的时间显示未知。
- 旧 `waiting` 候补迁移为 `legacy_review`，不会自动发送；需在下载页候补队列中明确重新登记。旧 `sent` / `cancelled` / `expired` 状态保留。
- 无新增环境变量。qB 设置只保留连接信息、已有分类与保存路径、候补阈值/间隔/保留天数等；旧 qB 标签、暂停、限速、过滤键不再读取或写回。
- 回滚提示：回滚到 v2026-12-17b 会恢复旧版候补自动补发逻辑（旧版本不认识 `policy_state`），可能自动发送被新版本标记为需复核的候补；回滚前请先在候补队列中取消不需要的记录。回滚镜像不会删除新增列、`detail_state` 表或已有数据；qB 侧已有的分类/标签/限速不会被本次升级或回滚改写。

## 验证与镜像

- 后端：`../.venv/bin/python -m pytest -q` → 444 passed。
- 前端：`npx vitest run` → 78 passed；`npx tsc --noEmit` 通过；`pnpm run build` 通过。
- CI：[49959269585](https://github.com/DaDaDa12138/suk-tor/actions/runs/49959269585) — 成功（backend pytest、frontend test/tsc/build）。
- 发布：[Release image 49959500095](https://github.com/DaDaDa12138/suk-tor/actions/runs/49959500095) — 成功；发布页 [v2026-12-17c](https://github.com/DaDaDa12138/suk-tor/releases/tag/v2026-12-17c)（Latest）。
- 镜像：`nick404/suk:2026-12-17c` 与 `nick404/suk:latest`；镜像索引 Digest `sha256:ffdcc6726db7af7c3db64c0e427c7cf79215488ca46e15d71ba8028aeb811a16`（RepoDigest `nick404/suk@sha256:ffdcc6726db7af7c3db64c0e427c7cf79215488ca46e15d71ba8028aeb811a16`）；linux/amd64 manifest `sha256:e73060fc3e361c1c9c9ff0759fe99fa8905207ed9184018da17c92b2b4e038b7`。
- 生产：已升级到 `2026-12-17c`（`.suk-previous=2026-12-17b`），容器 `d1ba4caa3529788d02502d9da3ab86494475734e54635ba4594db4e8598bd810` 状态 healthy，运行镜像 ID `sha256:65cbd20feb0af607df965da0b41a7222bfb10c43dbbfb4fc7b305ea573700f92`；`/api/health` 返回 `ok=true`、`workers=true`，数据库 `quick_check=ok`，种子总数 33863、封面 27214、待补封面 0，feed `last_error=null`、`item_count=58`；候补 waiting=89、sent=61、expired=10、due=0，`worker_alive=true`，旧候补全部为 `legacy_review`、到期已授权数 0，升级后不会自动发送。
- 生产只读校验：新增列与 `detail_state` 表/索引已自动迁移；未登录访问 `/api/deferred`、`/api/sources/health`、`/api/downloads` 均返回 401；部署静态资源包含「qB 实时状态（只读）」「待发送 / 种子候补」「时间未知」「首次发现」「需复核」「重新登记」等新界面文案。升级前已创建数据库恢复点 `/opt/suk/restore-points/suk-pre-2026-12-17c.db`（`quick_check=ok`）。

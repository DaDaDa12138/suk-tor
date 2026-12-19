# Suk v2026-12-19b 发布说明

发布标签：`v2026-12-19b`（镜像 `nick404/suk:2026-12-19b` / `latest`）。本版完成两个用户可见目标：平板/手机种子库工作台与可操作的订阅源管理中心；同时把评分尝试状态、历史过滤与 Feed 预检的证据口径贯通到界面。qB 仍只允许认证、只读查询与用户明确授权的一次 `torrents/add`，不新增远端控制动作。

## 新增

- **种子库工作台（Feed / TorrentCard / FeedToolbar）**：卡片保留自然比例完整封面，标题、番号、可信时间/发现时间、体积、做种、评分与历史状态分区展示；主按钮「一键发送」、次按钮「版本 N」，库内最大候选与当前代表版本使用不同标识；新增「舒适/紧凑」密度（本地持久化，不改服务器默认），筛选抽屉包含密度与历史过滤，排序文案明确「最新发现」与「可信发布时间（仅已确认）」。
- **历史过滤**：新增「全部 / 未有该番号历史 / 同番号新版本 / 当前 qB 中（只读）」四种状态，基于已下载番号台账、精确 hash 与 qB 只读快照区分；旧台账无精确 hash 不强行绑定，qB 读取失败显示未知而不是无任务。
- **评分状态贯通**：卡片、详情与评分设置显式区分有效评分、旧有效分待更新/失败、暂无评价、未抓取/不可确认/受限；评分排序与「只看已评分」只使用有效分，不把失败或缺失当作 0 分。
- **订阅源管理中心（SourcesPanel）**：设置页打开即显示「我的来源」列表，优先展示实际启用/运行/待验证/受限状态与最近成功、最后采集数量；支持按状态筛选，点行展开单个来源编辑，测试、编辑、停用、删除入口分离；推荐模板移入「添加订阅源」向导。
- **添加订阅源向导与只读预检**：输入名称、合法 URL、协议（自动识别 RSS/Atom/Torznab）、翻译偏好与授权状态；先测试得到能力报告再确认保存；新源默认不自动启用、不自动回溯历史。`POST /api/sources/preflight` 与 `POST /api/sources/{id}/test` 均不写业务库、不触发 JavDB 抓取、不调用 qB，返回类型化状态（可读订阅 / 仅文章元数据 / 真实空源 / 访问受限 / 格式错误 / 部分字段缺失或冲突）与字段计数，不返回标题或 URL。
- **通用 Feed 证据语义**：严格校验显式 hash 与 magnet BTIH 一致，冲突条目隔离不可发；enclosure length 仅作为附件字节数，不再当作视频 payload 体积；RSS/Atom 文章 `pubDate` 仅标注订阅发布时间，只有显式 Torznab `pubdate` 才作为源站发布时间；缺失字段与冲突分别计数。

## 修复

- **评分请求预算**：改为请求前原子预留，手动与批量共用同一每日预算，避免并发超额；403/429/451 立即停止本轮并写入冷却，不通过代理出口轮换规避限流。
- **Feed 解析冲突**：同一 entry 内多个 hash 字段不一致、magnet 与 hash 不一致、非法 magnet 均计为冲突并跳过该条，不再优先采信其中一个值。
- **平板/手机布局**：修复 761–900px 竖屏设置页分类导航横向溢出；详情弹窗在 768/834/1024/1180 宽度下「复制磁力链接」为次要左键、「发送到 qBittorrent」为主键同一行，来源选择独立一行，520px 以下才上下堆叠；卡片触控目标保持 44px，封面 contain 不裁切。
- **设置草稿**：SourcesPanel 等子面板未保存输入在切换分类组后保留；保存只提交实际修改键，秘密字段留空表示不变；停用/启用等单键操作合并现有字段，不会清空 scope/query/category。
- **已下载历史文案**：下载历史面板不再声称「下次抓取重新入库」，明确入库与浏览过滤分离；解除过滤立即在种子库生效，且不影响 qB 远端或授权。

## 性能与维护

- 本地验证：后端全量 pytest **607 通过**（46.75s）；前端 Vitest **20 个文件 / 126 通过**；`tsc --noEmit` 与 `pnpm build` 通过。
- 新增测试：`backend/tests/test_round_p.py`（私网/回环/凭证/协议拒绝、redirect 逐跳预检、预检只读且不返回标题、metadata_only 与 hash 冲突分类、enclosure 长度不作为体积、历史过滤精确 hash 不绑定旧台账）；前端补充历史过滤、密度、评分状态与详情底栏测试。
- 预检复用既有解析上限与冷却表，不新增后台循环、定时任务或并发请求；qB 发送仍为单次调用路径。
- 本轮未修改数据库 schema，无生产迁移；升级前仍会创建 SQLite 恢复点并在独立副本上做候选镜像预检。

## 配置或迁移

- 无数据库 schema 变更。新增设置/查询参数：`density`（comfortable/compact，本地持久化）、历史过滤 `history`（空/no_history/same_code_new/in_qb）、评分与 Feed 相关状态均为现有字段的读取口径调整。
- `feed.skip_downloaded` 不再作为入库丢弃开关；历史面板只控制浏览过滤，解除过滤不影响 qB 远端任务或发送授权。
- 生产旧发送账本、候补记录与 qB 任务均不改写；升级前恢复点为 `/opt/suk/restore-points/suk-pre-2026-12-19b.db`，失败可回滚。

## 验证与镜像

- 代码提交：`6c212ddc83b857e6855974e23c5325d1cabd73e4`（37 个文件，+1792/-695）；CI [50468356729](https://github.com/DaDaDa12138/suk-tor/actions/runs/50468356729) 通过；Release workflow [50468556275](https://github.com/DaDaDa12138/suk-tor/actions/runs/50468556275) 通过；GitHub Release [v2026-12-19b](https://github.com/DaDaDa12138/suk-tor/releases/tag/v2026-12-19b) 于 2026-12-19T09:05:38Z 发布。
- 镜像 digest（index）：`sha256:f1808fbe7b06a609da6cd358cfd365491e7b702df7413848d0b16203f09d718b`；linux/amd64 manifest：`sha256:e60480e3194112e67087b2a8259a66396a5519d34c4845726c1892b8ca162668`。
- 候选镜像预检：在生产独立 SQLite 备份副本 `/tmp/suk-preflight-19b` 上以 `--network none`、`SUK_WORKERS=0` 启动 `nick404/suk:2026-12-19b`；启动日志显示后台 worker 已禁用，`PRAGMA integrity_check` 为 ok，torrents 42133、`smart_operations` 49 条、`code_ratings` 15513 条；`/api/health` 返回 ok=true（db total 42133，with_cover 35217，pending_cover 0）。预检容器与目录已删除。
- 生产部署与只读验证：升级前创建 SQLite 恢复点 `/opt/suk/restore-points/suk-pre-2026-12-19b.db`（250M）；`scripts/upgrade.sh 2026-12-19b` 完成，`.suk-image=2026-12-19b`、`.suk-previous=2026-12-19a`，容器 healthy（运行镜像 ID `sha256:2bec111ac5d41b3243aff98a2ddacc7dd4b285c482e2a226a3c5d78040d1c645`）。`/api/health` ok=true（db total 42137，with_cover 35221，pending_cover 0，feed 75）；未认证访问 `/api/feed`、`/api/sources/health`、`/api/downloads`、`/api/deferred` 均为 401。临时只读会话验证：登录身份 nick；feed total 23766；采集源 11 个全部启用（运行中 1、ok 1、ok_empty 9，healthy 10，attention 0）；发送记录 total 49；候补 waiting 94、review 94、sent 63、expired 10、due 0；qB 下载列表只读 17 条。未在生产执行发送、重试、探测、预检或设置写入。
- 截图与合成场景：生产只读截图 23 张，覆盖 1440×900、1024×768、834×1194、393×659，包含种子库、详情底栏、采集源状态、设置·采集源（手机含列表滚动）、下载任务、发送记录与候补；敏感标题/番号/封面/版本/来源/发送记录使用模糊遮罩，采集源状态不含敏感数据保持未遮罩。本地合成预览截图 40 张（统一标注「合成数据 / SYNTHETIC PREVIEW」），覆盖 320/393/430/768/834/1024/1180/1440 宽度与桌面/手机关键路径；假 qB 的 add 调用最终构建场景共 1 次（GHI-003 版本 E），重复点击由按钮禁用阻止，未在生产调用 qB 写入。交付物 `/opt/projects/suk-deliverables/audit-2026-12-19b`。

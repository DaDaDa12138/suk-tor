# Suk v2026-12-19a 发布说明

发布标签：`v2026-12-19a`（镜像 `nick404/suk:2026-12-19a` / `latest`）。本版是 2026-12-18d 基线后的全盘审计修复：先保证时间、体积、番号身份、评分状态与采集过滤不互相污染，再补齐通用 Feed 安全解析，并重做设置页主从导航与详情弹窗固定操作栏。qB 仍只允许认证、只读查询与用户明确授权的一次 `torrents/add`，不新增远端控制动作，也不回填旧发送账本。

## 新增

- **结构化 Feed 解析与预检边界**（`backend/app/feedparse.py`）：支持带命名空间的 RSS 2.0、Atom、Torznab 常见字段，识别 size/seeders/enclosure/magnet；输入、条目、字段长度均有上限，禁止 DTD/ENTITY，识别 UTF-8/UTF-16 BOM 与声明/响应 charset（含 GBK），XML 坏格式返回类型化结果而不是空源；**不再伪造缺失 magnet 或 hash**，仅保留 feed 实际提供的下载位置。
- **订阅地址防护**：通用 RSS 抓取校验 `http(s)`、拒绝内嵌凭证与私有/回环/链路本地地址（可配置明确的授权 allowlist）；HTTP 401/403/451/429 与网络失败分类记录，不当作空结果。
- **通用订阅预检（匿名只读）**：对指定入口 `https://pornolab.net/forum/rss.php` 做了一次匿名 GET 观测，结果为 HTTP 200 `application/rss+xml; charset=utf-8`（48,171 字节，RSS 2.0）。此结果与旧审计记录的匿名 403 不同，故仅记录本次观测；本轮未接入该源、未默认启用、未保留样本内容，也未绕过任何访问限制。
- **评分状态分离**：`code_ratings` 保留有效评分/票数/时间，并新增最近尝试状态、尝试时间、连续失败、重试等待与已验证详情 ID；失败、缺失、登录受限不再覆盖已有有效分，界面对外仍只展示有效分。
- **设置页主从分类**：下载、采集源、识别与界面、维护、安全五组分类导航；仅挂载当前分类面板，未保存修改与未保存标记保留，保存时只提交相对加载基线的实际变更键（密码/API Key 留空表示不变）。支持 `?group=...` 深链、读取失败提示与重试，不再一次挂载 13 个面板。
- **详情弹窗独立底部操作栏**：来源选择、复制、发送与结果状态固定在弹窗底部，脱离封面列；`sent/already_present/confirmed_not_sent/uncertain/blocked` 类型化结果，异步发送带序号保护，切换作品后忽略旧响应。
- **收藏/平板布局补充**：设置分类按钮与主要操作触控高度 44px，新增平板宽度下的分类布局、弹窗底部操作栏独立滚动、封面 `object-fit: contain` 不裁剪。

## 修复

- **缺失/非法时间不再用当前时间补全**：JavDB 之外的适配器（Knaben、Apibay、通用 RSS）缺失或非法时间返回 `None`，发布字段为 0 + `time_kind=unknown`，保留首次发现时间与源站时间字段的区分；旧库中由 now 补出的可疑时间只做读取降级，不做批量回填。
- **`skip_downloaded` 不再丢弃新版本**：非 JavDB 源启用已下载过滤时仍入库并保留新 hash/来源证据，不再在 refresh 时直接 `record_skip` 后丢弃；已下载只影响浏览展示，不改变发送资格与授权。
- **近似体积身份**：`payload_bucket` 改为固定 64 MiB 粗桶（未知体积不建组），并用直接两两容差（较小体积 1%，下限 64 MiB）匹配；`repo_payload` 不再按相同桶做传递性合并，7/8/9 GiB 不再因动态 1% 桶宽落入同一组，未知体积不参与匹配。
- **旧 `payload_key` 迁移**：新增幂等迁移版本，重算不同桶键，未知体积置空；不删除种子、封面、历史账本。
- **全部源禁用时真正停止抓取**：`refresh_all` 在无启用源时直接返回 `all_sources_disabled`，不再回退到默认 RSS 地址。
- **JavDB 番号身份**：详情解析要求已验证详情身份（详情番号/标题边界）与 `detail_id` 后才写入评分/元数据，不再把列表番号机械拼到标题前缀；无 magnet 但身份有效的详情仍可保存评分与元数据。
- **JavDB 评分匹配**：独立评分搜索/详情匹配改为严格规范化精确码，不再接受前缀/缺数字厂牌模糊匹配；403/429 时不再通过代理池轮换规避，直接按受限/限流失败退出。
- **评分量程与缺失**：评分校验为有限数值 `0 < score <= 5`，越界/NaN 拒绝并保留上次有效评分；零票与缺失不伪装成 0 分。
- **翻译触发与覆盖**：标题字母检测扩展到西里尔、希腊、阿拉伯、希伯来、天城文、泰文等 Unicode 文字；写入翻译时带标题源哈希条件，旧译文不能覆盖新标题。
- **共享主机限速**：`HostThrottle` 改为每主机统一信号量，不再按并发参数拆分多个槽位导致绕开全局每主机上限。

## 性能与维护

- 本地验证：后端全量 pytest **597 通过**（45.80s）；前端 Vitest **20 个文件 / 122 通过**；`tsc --noEmit` 与 `pnpm build` 通过。
- 新增测试：`backend/tests/test_feedparse.py`（RSS/Atom/Torznab、GBK、DTD 拒绝、SSRF 拒绝、无伪造 magnet、未知时间）与 `frontend/src/settings/SettingsPage.patch.test.ts`（精确差异键、秘密字段留空、分组脏标记）；评分、站点、Feed、JavDB 缓存等既有测试同步更新。
- 未新增后台循环、定时任务或并发请求；qB 发送仍为单次调用路径。
- 本轮未做生产全表重迁移；`payload_key` 与评分列迁移在启动时幂等补列/重算，生产执行前将用 SQLite 备份副本预检。

## 配置或迁移

- `code_ratings` 新增 `attempt_status`、`attempted_at`、`consecutive_failures`、`retry_after`、`verified_detail_id`；旧数据按既有状态回填最近尝试状态，有效评分保留。
- `payload_key` 重算由数据库迁移标记保证只跑一次；未知体积写入 `NULL`，重复判定以两两规则为准，不进行跨行传递合并。
- 设置存储字段与 qB 配置语义未改变；`feed.skip_downloaded` 保留设置键，但不再丢弃新入库版本。qB 写边界、候补授权与旧发送账本着陆行为不变。
- 生产旧发送记录不会自动重试或改写；升级前恢复点为 `/opt/suk/restore-points/suk-pre-2026-12-19a.db`，升级失败可回滚。

## 验证与镜像

- 代码提交：`8a6b445ea09a0adceeee977e5ba58d66b9eebd0b`（30 个文件，+1435/-559）；CI [50359707041](https://github.com/DaDaDa12138/suk-tor/actions/runs/50359707041) 通过；Release workflow [50360048300](https://github.com/DaDaDa12138/suk-tor/actions/runs/50360048300) 通过；GitHub Release [v2026-12-19a](https://github.com/DaDaDa12138/suk-tor/releases/tag/v2026-12-19a) 于 2026-12-18T18:25:33Z 发布。
- 镜像 digest（index）：`sha256:22be45f5fd792b7bef3e439a3e6030278637f421fdb834738de8526cc052b62d`；linux/amd64 manifest：`sha256:3534fe15b60fe5f43d5e5dcef9221f2b1ddc9ea842b6786aed9b79f2568a4a0e`；attestation manifest：`sha256:daccaa0edaf1f0d6ef7011195d8453f09ca81b201aa37e5ab721327f02f93033`。
- 候选镜像预检：在生产独立 SQLite 备份副本 `/tmp/suk-preflight-19a` 上以 `--network none`、`SUK_WORKERS=0` 启动 `nick404/suk:2026-12-19a`；启动日志显示后台 worker 已禁用，`PRAGMA integrity_check` 为 ok，torrents 40851、已有 `smart_operations` 46 条、`code_ratings` 已含新增尝试/重试/验证列；`/api/health` 返回 ok=true（db total 40851，with_cover 33974，pending_cover 0）。预检容器与目录已删除。
- 生产部署与只读验证：升级前创建 SQLite 恢复点 `/opt/suk/restore-points/suk-pre-2026-12-19a.db`（241M）；`scripts/upgrade.sh 2026-12-19a` 完成，`.suk-image=2026-12-19a`、`.suk-previous=2026-12-18d`，容器 healthy（运行镜像 ID `sha256:cd9188227e592196b37edd2d6db75ec2b58a96b85ad37a6123cecc5e129ce5f5`）。`/api/health` ok=true（db total 40855，with_cover 33978，pending_cover 0，feed 75）；未认证访问 `/api/feed`、`/api/sources/health`、`/api/downloads/smart/operations`、`/api/deferred`、`/api/downloads` 均为 401。临时只读会话验证：登录身份 nick；feed total 23600；采集源 11 个全部启用（运行中 1、ok 4、ok_empty 6，healthy 统计 10，attention 0），最近轮次汇总 scanned 740、attempted 143、persisted 146、round_pending 120，当前待复检 120 且计划完整；发送记录 46 条（sent 27、no_eligible 15、no_live 2、unknown 2），其中 40 条旧记录去向为空、6 条为 confirmed_present，均未回填或自动重试；候补 waiting 94、review 94、sent 63、expired 10、due 0；qB 下载列表只读 17 条。未在生产执行发送、重试、探测或设置写入。
- 截图与合成场景：生产只读截图 20 张，覆盖 1440×900、1024×768、834×1194、393×659 四个视口，各含种子库、详情底部操作栏、设置分类页（下载与网络 / 采集与筛选）与采集源状态；截图对标题、番号、封面、版本、磁力/哈希、输入值与来源地址使用不透明色块遮罩，采集源状态不含敏感数据保持未遮罩。本轮未创建本地合成预览服务，也未调用假 qB 的 add（0 次）；仅进行生产只读验证，交付物 `/opt/projects/suk-deliverables/audit-2026-12-19a`。

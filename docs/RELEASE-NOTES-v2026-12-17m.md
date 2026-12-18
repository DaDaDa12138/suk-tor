# Suk v2026-12-17m 发布说明

> **已知问题（已由 v2026-12-18a 修复）**：清晰度证据冲突的版本仍被算作「符合条件」，且未探测时原因显示为「尚未实测做种」而非清晰度冲突。生产请使用 v2026-12-18a。

发布标签：`v2026-12-17m`（镜像 `nick404/suk:2026-12-17m` / `latest`）。本版本围绕「版本证据可信化、候选一致性与提交安全」：清晰度只读版本自身证据并保留冲突，体积/时间严格解析，列表/版本弹窗/范围令牌/智能发送共用同一候选集与漏斗，提交前按实际选中 hash 复核范围，qB 目标配置用服务端 HMAC 快照在提交边界校验；同时补齐版本对比工作台、发送记录全局/筛选总数、移动端候补首屏与采集源证据统计。上一版 v2026-12-17l 的窄投影查询、游标/筛选修复与智能发送恢复保持兼容。

## 新增

- **版本级证据（P0-A）**：新增 `backend/app/evidence.py`。清晰度只由该版本自己的 `version_title_raw`（JavDB 行内锚点标签）与 `version_tags` 计算，证据写入 `quality_evidence` JSON；作品标题 `work_title` 永不参与。4K/2160p/uhd 归同一 4K 族，1080p/fhd、720p、480p、360p 各自成族，多个族并存记 `quality_conflict`（360p+480p 不再折叠）；通用 HD/SD 只作标签不判分辨率。旧记录缺少版本级证据时按未知处理，不沿用共享标题。
- **严格解析与冲突计数**：JavDB 体积仅接受严格整数+单位（GB/GiB 按源站二进制语义；`data-size` 裸数字按源站 MiB 语义），时间仅接受带时区绝对时间或日精度（其余留空并用 `first_seen` 代理），不再猜单位/时区/裸数字。行容器必须只包含该 hash 的锚点；同 hash 多行只在非冲突字段合并，体积/标签/时间冲突分别计数（`size_conflict`/`quality_conflict`/`time_conflict`/`duplicate_conflict`），并写入源站统计与健康面板。
- **候选漏斗与未入选原因（P0-B）**：智能发送 `candidate_summary` 新增 `unique_hashes/included/excluded/probed/verified/below/unprobed/available/unknown/reason_codes/primary_reasons/truncated/scope_total`。恒等：`included+excluded=unique_hashes`、`verified<=probed<=included`、`verified=available+below+unknown`；`unprobed` 只计符合条件但未入池的 hash，`unknown` 只计已探测未确认的 hash。旧账本缺少这些字段时不补零。前端卡片与发送历史可展开查看漏斗与主要未入选原因。
- **实际选中 hash 复核**：最终提交在 `deferred.mutation_lock` 内按实际选中的 hash + source_id + evidence_rev 重新检查当前范围；范围超过 500 行时用单 hash 精确查询，避免截断误判。选中版本离开范围时返回 `scope_changed`，不自动改用其他候选。排序先清晰度、再实测做种，置信度/次要信号只做 tie-break；静态推荐与实测结果分开标注。
- **提交边界与配置快照（P0-C）**：`settings_store.qbit_config_snapshot()` 从服务端设置计算规范化 URL、保存路径、分类、认证模式与凭据的 HMAC 指纹（`target_fp/auth_fp/config_fp`），不信任客户端自报；配置 PUT 与提交临界区共用 `deferred.mutation_lock`，在开始、最终 await 后、`before_submit` 写入后与 `add` 前各校验一次，变化即不调用 `add`。`_op_settle_stale` 只把提交前阶段（空/preparing/probing/selecting/before_submit）的旧 `in_progress` 记录 CAS 为 `not_sent`；`submitting` 等不可判定阶段保持 `in_progress`/未知，绝不超时自动放行。
- **前端提交语义**：取范围令牌失败（POST 尚未发出）才显示「未提交」；POST 已发出后的网络中断/代理或网关 4xx/5xx 一律按「结果未确认，请查看发送历史或 qB 状态」处理。刷新/重新登录后只读核对本机未决引用，页面可见时每 30 秒低频刷新、不可见时不请求，失败保留现有状态；查不到记录只显示「暂未找到操作记录…结果未确认」，不提示重新发起。
- **版本对比工作台与移动端**：版本弹窗新增工作台头部（作品番号/标题、符合/未入选/总数、静态与实测状态、静态建议、最近一次智能选择）、「符合条件 / 全部 / 未入选」筛选、每行证据与时间精度展开、候选漏斗与主要未入选原因。移动端 393px 首屏可见第一条候补；窄屏把搜索/排序/筛选折叠为「搜索与筛选」。
- **发送历史总数与采集源证据**：发送记录接口新增 `global_total`，前端筛选时保留全局总数（不再用筛选结果覆盖）。采集源健康面板新增「版本证据质量汇总」（清晰度未知/冲突、体积/时间/重复冲突、截断等，缺失显示「尚无记录」）与每源最近自然轮次。

## 修复

- **SQL 与 Python 筛选不一致**：`repo_list.list_torrents` 的 `max_rating` 不再包含未评分行（`cr.score IS NOT NULL AND cr.score <= ?`），`max_size` 不再包含 NULL/0 体积（`eff_size IS NOT NULL AND >0 AND <= ?`）；`selector.scope_versions` 同步为相同语义。
- **360p+480p 冲突被折叠**：清晰度族按分辨率独立比较，多族并存记冲突，不再因同属 tier1 而视为单一结果。
- **共享标题污染清晰度**：JavDB 详情把作品标题与版本标签分开保存；旧记录标题等于/扩展作品标题时按未知处理。
- **同 hash 重复行首条胜出**：改为合并非冲突字段并记录冲突计数，不再静默丢弃后续行。
- **同源多行证据串行复用**：`repo.upsert_items` 写入 `source_items` 时每行重新计算版本证据字段，修复循环变量沿用上一条记录的问题。
- **5 秒无记录误判未提交**：前端不再把「服务端查不到记录」推断为未提交，也不再把 4xx 一律当作业务拒绝；只有本地可证明 POST 未发出或后端返回同一 request_id 的 `status=failed` 才提示未提交。
- **发送历史筛选覆盖全局总数**：筛选后全局标签仍显示全部记录数，筛选结果单独显示「当前筛选 N 条 / 全部 M 条」。
- **旧记录过期结算范围过宽**：只结算提交前阶段，`submitting` 等阶段保持未知，避免超时自动释放锁。

## 性能与维护

- **基准（合成库副本 37k 行，48 条/页，5 次预热 + 30 次采样，SQLite 直接函数调用与 HTTP 分别计时）**：

| 视图 | 基线 SQL p50/p95 | 候选 SQL p50/p95 | 基线 HTTP p50/p95 | 候选 HTTP p50/p95 |
| --- | --- | --- | --- | --- |
| 默认 | 279.00 / 577.63 ms | 275.58 / 314.35 ms | 399.36 / 526.52 ms | 380.35 / 446.05 ms |
| 优选 | 359.46 / 446.05 ms | 352.11 / 464.49 ms | 483.36 / 583.40 ms | 461.72 / 623.27 ms |
| 来源优选 | 321.04 / 384.43 ms | 316.28 / 332.25 ms | 358.38 / 438.64 ms | 360.07 / 432.58 ms |
| 近 30 天 | 272.54 / 346.54 ms | 280.19 / 350.38 ms | 383.67 / 514.73 ms | 384.34 / 482.84 ms |
| 全部版本 | 214.42 / 276.70 ms | 203.41 / 231.46 ms | 244.73 / 310.71 ms | 240.00 / 292.81 ms |
| 评分 | 94.60 / 114.33 ms | 91.82 / 112.68 ms | 184.66 / 196.67 ms | 182.88 / 204.96 ms |
| 深页（第 50 页） | 294.02 / 357.43 ms | 276.52 / 293.27 ms | 412.64 / 468.29 ms | 385.38 / 404.60 ms |

  所有列表视图 p50/p95 相对 v2026-12-17l 的回退均不超过 10%（最大为优选 HTTP p95 +6.8%、评分 HTTP p95 +4.2%）。版本详情与范围诊断另用独立进程 100 次采样：版本详情基线 7.27/8.55 ms → 候选 7.18/8.38 ms；范围诊断 2.24/3.57 ms → 2.00/2.45 ms（同一进程连续跑完 7 个列表场景后的 30 次采样存在 TestClient 线程/GC 尾噪，故尾延迟以独立进程 100 次采样为准）。
- **测试**：后端 **550 通过**；前端 19 个文件 **115 通过**；`tsc --noEmit` 与 `pnpm build` 通过。新增 `backend/tests/test_round_m_evidence.py`（严格体积/时间、行容器唯一 hash、重复合并、清晰度族冲突、来源覆盖、SQL/Python 筛选一致、排序 tie-break、漏斗恒等、范围变化不提交、qB 配置快照）及前端 FeedPage/SendHistory/SourceHealthPanel/VersionsModal 用例。

## 配置或迁移

- 自动迁移 `torrents` 与 `source_items`：新增可空列 `version_title_raw`、`quality_evidence`、`quality_conflict`（默认 0）、`time_conflict`（默认 0）、`size_raw`、`time_raw`；旧行保持 NULL/0，清晰度按旧记录未知处理。无需手工 SQL，无新环境变量。
- qB 配置 HMAC 键从 `config.SECRET_PATH` 派生，不写入任何接口或日志；`secret.key` 缺失时使用进程内回退键（不创建文件，避免打断现有会话签名）。
- 升级前按流程创建 SQLite 恢复点；候选镜像在独立生产库副本（`--network none`、`SUK_WORKERS=0`）预检通过后再升级。回滚仍走 `scripts/rollback.sh` 内置闸门。

## 验证与镜像

- 候选镜像预检：在独立生产库副本（`--network none`、`SUK_WORKERS=0`、容器 `suk-preflight-17m`）启动，旧库自动迁移通过；预检副本与容器随后清理。
- CI：[50203552363](https://github.com/DaDaDa12138/suk-tor/actions/runs/50203552363) 成功；Release workflow：[50203951552](https://github.com/DaDaDa12138/suk-tor/actions/runs/50203951552) 成功；GitHub Release：[v2026-12-17m](https://github.com/DaDaDa12138/suk-tor/releases/tag/v2026-12-17m)；镜像 digest：`sha256:04d1a382d264316a467c5288b32b962606348fa7966c7bccdb78a8623cb2beb2`（index），linux/amd64 manifest `sha256:cb3c33f24e84a2d935f5dea499658cded8689c474e98b6d92679134ce7b4714b`。
- 生产部署与只读验证：已升级到 `2026-12-17m`（上一版 `2026-12-17l`），容器 healthy，运行镜像 ID `sha256:2b008055cf50a37e05a3416abae72caa328524cb14ca5cd7aae75121ee23b9ca`；`/api/health` ok=true。升级前恢复点 `/opt/suk/restore-points/suk-pre-2026-12-17m.db`（224M）。清晰度冲突资格与原因文案的两处缺陷已由 v2026-12-18a 修复，生产应升级到 v2026-12-18a。

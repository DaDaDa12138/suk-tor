# Suk v2026-12-18d 发布说明

发布标签：`v2026-12-18d`（镜像 `nick404/suk:2026-12-18d` / `latest`）。本版修复**发布时间可信度**与**智能发送提交去向口径**：源站时间按来源 reconcile，日精度不再被客户端时区或全局聚合影响；只有可证未提交的记录才能重试，旧记录不再被误判为未提交。同步收紧采集源健康与候补工作台的移动端信息层级，并补充对应测试。

## 新增

- **可信发布时间**：同一 hash 的发布时间证据按来源独立核对。JavDB 使用 `Asia/Shanghai` 日历日，其它源使用 UTC；日精度与同日精确时间兼容，不同日期/时刻或缺少精度证据记为 `time_conflict`，不借用其它来源或全局聚合。冲突时间不采纳、保留 `time_raw`；旧记录在读取时降级，不做批量回填。
- **日期精度与时区**：`GET /api/feed` 返回 `time_date/time_tz` 与 `group_time_date/group_time_tz`，日期精度按来源地日历日展示，不随浏览器时区变化；绝对时间仍以 UTC 传输、客户端本地化显示。
- **排序与筛选口径**：`sort=published`、默认分组最新时间、日期范围筛选都只使用 `time_kind='source_published' AND time_conflict=0` 的时间，冲突/未知统一排最后；分组聚合把 `day@Asia/Shanghai` 编码进 `_g_prec`，不增加额外窗口查询；游标签名加入 `time_v=2`，旧游标安全失效。
- **时间证据展示**：卡片、版本弹窗、详情弹窗与版本证据面板展示发布时间精度、来源、时区、原始证据、首次发现；冲突行显示「发布时间未确认 / 时间冲突」，并明确「不影响发送」。
- **智能发送可证未提交口径**：`submit_disposition` 只有 `not_attempted` / `confirmed_not_sent` 可证明未提交；`may_have_submitted` 及缺失去向的旧记录只允许只读核对。旧 `empty` 阶段、旧 `failed/not_sent` 与失去执行所有权的记录不再推断为未提交；失去所有权返回 `unknown` 且去向留空。
- **qB 配置不可用时的账本优先**：先重放已有 `request_id` 记录，再返回 `unknown` + `not_attempted`（本次未调用 add），不覆盖既有已发送历史。
- **采集源健康首屏**：第一屏保留健康汇总、筛选与源卡片；版本证据、详情积压分类与最近轮次折叠到「采集详情」。证据计数新增「时间可信」，与时间未知/时间冲突分开统计，缺失值仍显示「尚无记录」。
- **候补需复核入口**：摘要改为「已授权等待 / 需复核 / 到期可检查」；需复核行明确不会自动发送、没有自动复检倒计时，详情摘要显示「授权状态」，并新增「在种子库查看版本」入口；页面上始终显示需复核说明。
- **移动端**：≤640px 隐藏重复说明与密集元信息，393×659 首屏可见健康汇总、筛选标签与首张源卡片；候补摘要与首行更紧凑；卡片时间标签改为「发布 / 发现 / 未确认」，版本证据仍可展开。

## 修复

- **日精度时间被客户端时区偏移**：过去按毫秒时间戳在客户端格式化日期，跨时区可能显示成前一天；现由后端按来源地时区返回日历日期。
- **冲突时间混入最新/发布时间排序**：冲突或未知的发布时间不再参与 published 排序与 N 天筛选，默认混合排序只在可信时使用发布时间。
- **旧记录误判未提交**：`empty` 阶段、无 `submit_disposition` 的旧记录、旧 `failed/not_sent` 不再提供重试；只有服务端确认本次未调用 add 才显示重试/重新核验。卡片状态、按钮与徽标共用同一判定，`unknown/uncertain` 不再在可证未提交时被统一显示为「待确认」。
- **失去所有权误报未提交**：执行所有权丢失时返回 `unknown` 且不填 `confirmed_not_sent`，避免并发恢复后重复提交。
- **qB 配置不可用时丢失历史**：先查 `request_id` 账本；命中已存在记录时返回原结果，不因当前配置不可用覆盖原发送历史。
- **需复核候补仍显示倒计时/自动执行**：需复核行不再显示下次复检倒计时与状态提示，自动执行事实显示「未授权（需复核）」。
- **来源证据哈希范围**：`send_evidence_rev` 只覆盖身份、来源、体积、磁力与冲突字段，清晰度/标题/时间变化不再触发无意义的证据变化拒绝。
- **来源健康首屏信息过载**：移动端先前首屏只看到汇总与长说明，首张源卡片在折叠线下；现折叠为「采集详情」，首屏可见源卡片。

## 性能与维护

- 同机同 37,000 行数据基准（v2026-12-18c 基线 vs v2026-12-18d 候选）：种子库优选 p95 474.58→472.77ms（-0.4%）；全部种子 p1 433.34→433.35ms（0.0%）；全部种子 p2 393.24→406.96ms（+3.5%）；`scope_token` 2.46→2.38ms；scope 读取 13.13→10.03ms。均满足 p95 不高于基线 10%。
- 优化说明：早先候选在优选视图出现约 +11.7% p95 回退，原因是按日范围额外引入一个分组窗口列；最终把 `day@Asia/Shanghai`/`day@UTC` 编码进既有 `_g_prec` 后消除该窗口，回退至 -0.4%。
- 未新增后台循环、定时器或并发探测；发送路径仍单次 `torrents/add`，qB 只读边界不变。
- 本地验证：后端全量 pytest **584 通过**（46.06s，含新增 `backend/tests/test_round_p_time_safety.py` 的时间矩阵与提交去向安全矩阵）；前端 Vitest 19 个文件 **119 通过**；`tsc --noEmit` 与 `pnpm build` 通过。
- 本地合成场景（`SUK_WORKERS=0`，假 qB）实际调用 add 共 **2 次**：TRU-001/H("a") 与 CNF-003/H("e") 各一次成功；UNK-004/H("f") 因实测做种低于阈值未调用 add。场景与请求 ID 记录在交付物清单。

## 配置或迁移

- 无新增数据库列、迁移或环境变量；沿用现有 `smart_operations.submit_disposition` 与时间证据列。旧数据只在读取时降级，无批量回填。
- 旧记录空 `submit_disposition` 不推断；旧 `empty` 阶段不再结算为未提交。候补授权策略、qB 配置快照与回滚闸门不变。
- 回滚继续走 `scripts/rollback.sh` 与升级前 SQLite 恢复点；本版不改变最低安全版本。

## 验证与镜像

- 代码提交：`606970a367e0106daff7573d35ba3cd93021510d`（27 个文件，+927/-226）；CI [50309805122](https://github.com/DaDaDa12138/suk-tor/actions/runs/50309805122) 通过；Release workflow [50310163566](https://github.com/DaDaDa12138/suk-tor/actions/runs/50310163566) 通过；GitHub Release [v2026-12-18d](https://github.com/DaDaDa12138/suk-tor/releases/tag/v2026-12-18d) 于 2026-12-18T13:59:20Z 发布。
- 镜像 digest（index）：`sha256:c23a2c79aed3e67c5b968231ff31b3b02f22f008938f535cb635a00343e6465a`；linux/amd64 manifest：`sha256:da686531601167794c9e8d1f891648c1b0a3173888723ba7b8a008da0587e0b7`；attestation manifest：`sha256:d2dc3fa8cefb24c9e5ae072f8c30894a94112b80e864201d79e6b6d5b2d56984`。
- 候选镜像预检：在生产独立 SQLite 备份副本 `/opt/suk/preflight-18d` 上以 `--network none`、`SUK_WORKERS=0` 启动 `nick404/suk:2026-12-18d`；`PRAGMA integrity_check` 为 ok，torrents 40433、已有 `smart_operations` 40 条且 `submit_disposition` 全为空（旧记录未被回填）、候补 waiting/review 各 94；`/api/health` 返回 ok=true（db total 40433，with_cover 33574，pending_cover 0），启动日志显示后台 worker 已禁用。预检容器与目录已删除。
- 生产部署与只读验证：升级前创建 SQLite 恢复点 `/opt/suk/restore-points/suk-pre-2026-12-18d.db`（237M）；`scripts/upgrade.sh 2026-12-18d` 完成，`.suk-image=2026-12-18d`、`.suk-previous=2026-12-18c`，容器 healthy。`/api/health` ok=true（db total 40434，with_cover 33578，pending_cover 0）；未认证访问 `/api/feed`、`/api/sources/health`、`/api/downloads/smart/operations`、`/api/deferred`、`/api/downloads` 均为 401。临时只读会话验证：feed total 23484；sources 11 个全部启用且健康（ok 2 / ok_empty 9）；coverage scanned 803、attempted 16、persisted 16；发送记录 40 条，状态含 sent 18 / no_eligible 8 / no_live 2 / unknown 2，`submit_disposition` 全为空（旧记录未回填）；候补 waiting 94 / review 94 / sent 63 / expired 10 / due 0；qB 下载列表只读 20 条。未在生产执行发送、重试、探测或写入。
- 截图：生产只读截图 17 张（桌面 1440×900，移动 393×659 及 430/320 宽度，敏感字段以不透明色块遮罩）与本地合成截图 28 张（页面带「合成数据」）收进交付物 `screenshots.zip` 与清单，不保留展开目录。

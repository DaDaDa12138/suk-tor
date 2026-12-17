# Release Notes · v2026-12-17f

## 新增

- **优选种子库**：`GET /api/feed` 新增服务端 `preferred=preferred|excluded` 静态视图，前端工具栏提供「优选 1–10 GiB / 全部种子 / 未入选」。新用户默认优选，已保存的显式筛选保持不变；优选只按番号、体积 1–10 GiB、启用来源关系与来源证据冲突做静态入选，不把实时做种或探测当硬门槛。游标签名包含优选视图，切换视图不会复用旧游标。
- **卡片推荐只来自当前候选集**：推荐版本按当前搜索、分类、体积、做种、时间、标签、片商、语言等有效候选集计算；卡片上的推荐标题、体积与做种不混用代表 hash 的字段；「查看该番号全部版本」显示每个 hash 自己的属性与证据，不再混入推荐版本属性；无番号、来源证据缺失或冲突的条目禁用发送。
- **来源证据隔离与版本指纹**：按来源查询时只使用该来源 `source_items` 的标题、体积、磁力、标签与时间，不再借用全局或其它来源字段；同源重观测到不同体积会标记 `size_conflict` 并阻止发送。每条来源版本带 `evidence_rev`，立即发送与候补登记必须携带 `source_id + evidence_rev`，由统一 `selector.resolve_candidate` 校验来源启用、关系、证据版本、大小、清晰度与活种策略。
- **JavDB 有界详情复检计划**：新增 `detail_pending` 持久化「已扫描但被预算推迟」的详情；每轮预算按新作品 40% / 待复检 30% / 到期 30% 公平分配并允许补满，待复检按最早等待优先。429/认证/Retry-After/退避等硬冷却先于信号变化判断；`attempted_signal_key/at` 与成功提交后的 `signal_key/at` 分开；缓存键包含认证上下文，不跨 Cookie 复用；限流或认证失败后停止 `backfill_meta` 与同站点后续来源。
- **采集覆盖摘要与最近轮次**：采集源状态面板新增全局与每源的覆盖摘要（扫描、已尝试、已持久化、待复检、覆盖率、最早等待）以及最近 5 轮抓取记录（成功/失败/部分失败与关键计数）；全部来自已落库统计，不额外请求源站。

## 修复

- **推荐版本越出当前筛选**：修复卡片推荐无视当前搜索/体积/做种/时间/标签条件的问题；现在没有候选版本时返回「当前筛选下暂无推荐版本」，而不是继续展示范围外版本。
- **代表 hash 与推荐版本混用**：修复卡片把推荐版本的体积/做种与代表 hash 的标题混排的问题；全版本模式下不再附带推荐，按钮改为「查看该番号全部版本」。
- **旧证据借用**：修复来源视图在缺失自身字段时回退到全局或其它来源证据的问题；缺失关系明确标 `evidence_missing`，不再用别的来源内容冒充确认。
- **候补授权缺少来源与证据**：`enqueue` 默认只产生 `legacy_review`，不再默认 `authorized`；只有显式登记并解析出 `source_id + evidence_rev` 才记录授权并快照目标目录。到期、认领与最终发送前都重新校验授权哈希、策略版本、来源启用/关系、目标目录、证据版本、大小、清晰度与活种；证据变化或来源禁用时阻断并提示重新登记。
- **JavDB 冷却与信号顺序**：硬冷却先于信号变化判断，避免冷却期内因列表日期/标签变化继续打详情；`next_recheck_at` 只在真实成功提交后推进，尝试失败保留 pending 与尝试记录。
- **部分失败统计丢失**：整轮失败也会把本轮统计写入 `last_stats` 与 `source_rounds`，但不会推进 `last_ok`；后续同站源在上一源限流/认证失败后跳过并记录原因。
- **回滚闸门过宽**：`rollback_gate.py` 严格校验 `YYYY-MM-DDx` 版本、拒绝 `latest/main/v` 等别名；先停 worker 再执行闸门；目标早于 v2026-12-17f 或等于最低安全版本时阻断已授权候补并保留记录，v2026-12-17e 兼容自身 schema 并执行阻断，v2026-12-17f 及以后允许。

## 性能与维护

- 采集覆盖摘要与最近轮次只读 `sources.last_stats`、`detail_pending` 计数与 `source_rounds`，不增加源站请求；`source_rounds` 每源只保留最近 50 轮。
- 列表性能抽样（合成数据，48 条/页，5 次 p50）：34k 行 default 404ms / preferred 590ms / preferred+2–8 GiB 458ms / all_versions 266ms / 来源视图 preferred 359ms；70k 行 default 882ms / preferred 1195ms / preferred+2–8 GiB 960ms / all_versions 540ms / 来源视图 preferred 722ms。样本为本地合成库，不含网络与鉴权。
- 新增回归测试覆盖优选视图、来源视图体积与 SQL 限定、证据版本、候补授权失效、JavDB pending 计划/冷却/认证缓存、回滚闸门、卡片全版本模式、无番号禁用与 URL 默认优选；后端 486 passed，前端 16 files / 91 passed。

## 配置或迁移

- 新增列：`source_items.size_conflict`；`detail_state.attempted_signal_key/attempted_signal_at`；`deferred_downloads.auth_source_id/evidence_rev`。新增表：`detail_pending`、`source_rounds`。均为向后兼容的增量迁移，旧数据不删除。
- 旧候补缺少来源/证据版本的保持 `legacy_review`，不会自动发送；需要用户在版本弹窗明确选择来源版本后重新登记。旧 JavDB 时间口径与来源证据继续按 v2026-12-17d/e 的规则处理。
- 无新增环境变量、无 qB 侧配置变更；仍保持 qB 只读查询 + 单次显式 `torrents/add`，不新增控制操作。
- 回滚：最低安全版本仍为 `2026-12-17c`；回滚到 v2026-12-17e 或更早（且不低于最低安全版本）会先阻断等待中的已授权候补；回滚到 v2026-12-17f 及以后无需阻断。升级前创建 SQLite 恢复点；不执行 prune、不删除数据卷。

## 验证与镜像

- 后端：`../.venv/bin/python -m pytest -q` → 486 passed。
- 前端：`pnpm test -- --run` → 16 files / 91 passed；`npx tsc --noEmit` 通过；`pnpm build` 通过。
- CI：[49992884733](https://github.com/DaDaDa12138/suk-tor/actions/runs/49992884733)
- 发布：[49993133237](https://github.com/DaDaDa12138/suk-tor/actions/runs/49993133237)
- 镜像：`nick404/suk:2026-12-17f` 与 `nick404/suk:latest`；镜像索引 Digest `sha256:c9cc251a7a9665a1af1dac154350e98d47a34ed2d8e7380d0515c35ff341793f`。
- 生产：已于 2026-12-17 部署验证（健康检查、数据库迁移、鉴权与 qB 只读边界通过）；旧授权缺少来源/证据版本的 5 条记录由 v2026-12-17g 迁移降级并修正统计。

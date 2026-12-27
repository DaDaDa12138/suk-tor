# v2026-12-27b — JavBus API v2.1.6/main 数据覆盖补修

发布日期：2026-12-27（Asia/Shanghai）

## 摘要

针对已授权 JavBus API 正式源，按上游 main / v2.1.6 契约补修磁力覆盖、续扫与来源证据展示；保留既有来源授权、采集预算、来源隔离和发送范围，不增加请求预算，不改变授权边界。

## 后端采集与诊断

- **磁力请求与响应边界**：`/api/magnets/{movieId}` 显式请求 `sortBy=date&sortOrder=desc`（上游默认 `size-desc` 且缺失值日期比较不完整，本地验证/排序为权威）；响应最多 200 行、256 KiB，超过按结构未知失败；取消预验证前 20 条截断（`MAX_MAGNETS_PER_WORK=20` 仅旧游标指纹兼容）。上游无全站最新磁力端点，不承诺全站最新或完整覆盖。
- **先验证、去重、再排序**：逐行验证对象、40 位 infohash、正体积与时间证据；按 infohash 去重（同 hash 优先可证最新 `shareDate`）；去重后按可证 `shareDate` 新→旧、未知在后排序。非法/重复计数进入统计。
- **磁力检查点与调度**：游标新增 `magnet`（`work_id/anchor/last_hash/offset`）、`head`、`recheck`/`recheck_magnet`、`lane`、`seen`；磁力失败保留旧检查点，items/works/cursor 同事务提交。调度分为 `history`/`head`/`recheck`，共用既有 `max_pages`/`max_details`/`limit` 预算；头部短扫与旧作品复查为有界补采。`recheck` 队列满时失败作品按退避让出槽位，允许队列外健康作品进入本轮，避免失败条目长期占满队列。
- **诊断**：新增 `javbus_magnets_duplicate`、`javbus_magnet_realigned`、`javbus_magnet_anchor_miss`、`javbus_magnet_cursor_reset`、`javbus_magnets_too_many`、`javbus_response_too_large`、`javbus_timeouts` 等进入白名单、轮次与来源健康接口。
- **按需搜索与作品资料**：`/api/movies/search` 仅用于发送兜底按需查询（search→detail→magnets），不参与后台默认采集；本地作品工作台搜索仍读 `source_works`。按需兜底共享总截止时间；超时/失败时保留已解析作品元数据（metadata-only，不造版本、不入发送），取消信号继续向上传播。来源作用域的 `release_at` 回填与同源证据隔离保持既有约束。
- **兼容性**：保留普通 `source_id` 索引与旧 SQLite 连接可写兼容；不引入持久化 UDF 表达式索引。

## 前端证据展示

- 统一按 `Asia/Shanghai` 展示来源时间证据，保留日/小时/分钟/秒精度，不伪造精度；区分 JavBus `shareDate`（分享时间）与种子级发布时间，作品发售日独立取值。
- 详情、版本、卡片与来源选项展示分享日期/发售日与时间证据状态，未知/冲突不当作可信时间；逐来源 SourceOption 证据按来源批量读取，不跨来源借用；补充对应前端测试。

## 边界与验证

- 不改变 JavBus 授权范围、凭据机制、采集间隔与既有预算；不访问其他服务。
- 旧候选快照（按需双截止修复前）本地验证：前端 **307 passed**，`tsc`/`vite build` 通过；后端全量 **1031 passed**；最后 **52 项定向回归**与 1031 有重叠，**不可相加**（覆盖逐来源 SourceOption 证据、满队列失败让槽、按需截止保留元数据等）。按需双截止取消清理修复后的最终测试/CI/上线结果待原作者修复并冻结后补充，**不预填**。
- 验证以最终冻结记录、CI 与部署实际记录为准；本文不预填未发生的 CI/上线事实。
- 已知边界：上游无全站最新磁力端点；头部短扫/旧作品复查为有界补采，不保证无漏采或完整覆盖；登录后页面/API 的现场验证需通过正常已授权路径进行。

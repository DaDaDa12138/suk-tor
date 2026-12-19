# Suk v2026-12-19c 发布说明

发布标签：`v2026-12-19c`（镜像 `nick404/suk:2026-12-19c` / `latest`）。本版聚焦采集可信度与用户可见的「新发现」：JavDB 身份错配不再被当作成功，RSS 后台与预检共用逐跳安全传输，预检候选要求同一条目证据，逐来源标题翻译偏好真正生效，采集源状态显示真实结果分类，种子库新增按本库收录时间统计的新发现视图。qB 仍只允许认证、只读查询与用户明确授权的一次 `torrents/add`。

## 新增

- **新发现视图**：种子库工具栏「新发现」入口，支持 24 小时/7 天窗口、全部发现/新收录作品/已有作品新增版本/已有 hash 新来源/同番号有下载历史新版本；服务端锚点固定分页，按本库首次收录时间统计，不使用来源发布时间，同 hash 多来源全局合并去重；空窗口提示扩大范围而不是抓取失败。
- **逐来源标题翻译偏好**：来源添加向导与已有来源编辑均可选「保持原文 / 希望中文标题」；新增 `source_translations` 按 `(source_id, infohash)` 隔离缓存，未配置翻译服务或未授权时不外发任何标题，不跨来源复用译文，来源标题变化后旧译文不覆盖。
- **采集源状态真实分类**：每源显示有新版本、只有新来源关系、合法但无新增、内容合法空、仅文章元数据、字段不完整/冲突、身份待核实、尚无记录；质量中心顶部显示近 24 小时新增不同版本、新来源关系、身份待核实源、独立新作品；新增按分类筛选、查看新增、编辑来源与立即检查入口。
- **预检配置绑定**：预检结果携带 `config_revision`（URL/类型/范围等归一化指纹，不含秘密）；修改地址、类型、范围或关键词后旧预检立即失效并提示重新执行只读预检，过期异步响应不会覆盖新配置。
- **采集详情**：源详情保留最近轮次、积压分类、请求与缓存计数；失败、受限、身份待核实分别展示，不把旧成功数据伪装成当前成功。

## 修复

- **JavDB 身份错配**：`identity_mismatch`、`list_layout`、`unknown_result` 统一归入失败集合，调度 SQL、详情判定与提交门禁共用同一集合；身份不匹配不会更新 `last_success`、不会删除待复检记录，也不会写入评分或版本。
- **JavDB 列表异常**：列表页 0 条不再自动匿名重试或强制重登；401/403 与 429 直接停止本轮并保留退避/限流状态，避免加重封禁。
- **JavDB 详情请求**：移除无磁力链接时的第二次匿名 GET；详情缓存绑定 `scope` 与登录上下文指纹，同源同 scope 单飞复用，不同作用域/账号不共享私有内容，错误与拒绝不写入缓存。
- **RSS 安全传输**：后台抓取改用 `safefetch`，在每一跳访问前校验协议/主机/端口/全部解析 IP，连接固定到校验过的 IP 并保持正确 Host/SNI；重定向先校验再请求，私网/回环/链路本地/云元数据地址拒绝，响应大小、解析与重定向次数有界。
- **预检证据口径**：`has_candidates` 不再跨条目累加字段；要求同一条目同时具备合法 40 位 hash、BTIH 一致的 magnet、可信 1–10 GiB 体积和可识别番号；enclosure 长度不作为视频体积，不臆造下载地址，预检不写业务库、不发送种子。
- **真实采集结果**：`ok_empty` 仅表示合法无新增；元数据文章、部分字段缺失、身份待核实、新来源关系与真实新版本分别统计；数据库提交失败不算成功，旧轮次缺少字段显示未知/尚无记录。
- **表格/布局细节**：新发现栏、采集源状态与来源编辑表单适配平板 1024×768 / 834×1194、桌面与 393px 手机宽度。

## 性能与维护

- 本地验证：后端全量 pytest **611 通过**（45.99s）；前端 Vitest **20 个文件 / 127 通过**；`tsc --noEmit` 与 `pnpm build` 通过（最终构建 `index-BeC43v3d.js`）。
- 新增 `backend/tests/test_round_r.py`：新发现计数/分类与查询、逐来源翻译隔离、预检同一条目证据、身份失败集合。
- 请求预算保持现有串行来源、JavDB 间隔与冷却；详情缓存只复用成功结果，缓存命中不计网络请求或新版本。未新增后台循环或 worker。
- 发现计数采用单次聚合查询与既有索引方向；无逐卡片请求。

## 配置或迁移

- 新增 SQLite 表 `source_translations`（`CREATE TABLE IF NOT EXISTS`，幂等），不修改既有表列与历史数据；升级前在独立生产备份副本做迁移/完整性/历史门禁，正式升级前创建恢复点。
- 来源 `params.title_language` 从仅存储变为实际消费：`original`（默认）或 `zh`；未配置翻译服务时保持原文。旧来源默认保持旧行为。
- 新增 Feed 查询参数 `discover`（`all/new_work/new_version/new_relation/downloaded_new`）与 `window_anchor`；`days` 在发现视图限制为 1–30 天。
- 新发现统计按 `torrents.first_seen` 与 `source_items.first_at` 判断；旧记录缺少精度时按本库可见最早记录展示，不做回溯补写。

## 验证与镜像

- 代码提交：`52734dd`（feat(sources): 加固采集身份与安全传输并新增发现视图）。CI [50497620536](https://github.com/DaDaDa12138/suk-tor/actions/runs/50497620536) 通过；Release workflow [50497931321](https://github.com/DaDaDa12138/suk-tor/actions/runs/50497931321) 通过；[GitHub Release v2026-12-19c](https://github.com/DaDaDa12138/suk-tor/releases/tag/v2026-12-19c) 于 2026-12-19T14:19:12Z 发布（标签指向 `52734dde84b05fce4a1320fa5aa07b7b42bae022`）。
- 镜像 digest（多架构索引）：`sha256:fb2b366c6a0f7aea64269d47af9c84b2eed948b2c75aaa605e6a919b70544a12`；linux/amd64 manifest `sha256:b14687557f562e39e4757a2ca1d856e3fd6598ee945bf6183a2d704575cfd107`。
- 升级前门禁：在独立生产备份副本（`/opt/suk/preflight-19c`）上以候选镜像 `--network none`、`SUK_WORKERS=0` 启动，日志确认后台 worker 已禁用；`/api/health` 为 `ok=true`，数据库 total 42687 / with_cover 35741 / pending_cover 0；`PRAGMA integrity_check` = ok；表 `source_translations` 已创建，既有 `torrents` 42687、`sources` 11、`smart_operations` 110、`downloaded_codes` 2121 完整保留，`source_translations` 0 行。预检容器与目录检查后删除。
- 正式部署：先创建恢复点 `/opt/suk/restore-points/suk-pre-2026-12-19c.db`（254M），再执行 `scripts/upgrade.sh 2026-12-19c`；完成后 `.suk-image=2026-12-19c`、`.suk-previous=2026-12-19b`，容器健康，运行镜像 ID `sha256:d0966d2aa209e4269cc753c670b6befc80c507c1be780238b37363266425f780`，`/api/health` `ok=true`（total 42687 / with_cover 35741）。
- 只读验证（临时会话，验证后删除）：未认证 `/api/feed`、`/api/sources/health`、`/api/downloads`、`/api/deferred` 均 401；已认证 `/api/feed` total 23812，近 24 小时发现 hashes 2572（新作品 1504 / 新版本 738 / 新来源 330 / 有下载历史新版本 306）；`/api/sources/health` 11 个来源全部 `ok_empty`，结果分类 no_new 4 / unknown 7（其余 0）；`/api/downloads/smart/operations` total 110；`/api/deferred` waiting 94 / review 94 / sent 63 / expired 10 / due 0；`/api/downloads` 只读 true、76 条。未在生产触发发送、抓取、重试、预检或配置写入。
- 清理：删除旧镜像 `nick404/suk:2026-12-19a` 与旧恢复点 `suk-pre-2026-12-19b.db`；保留 `2026-12-19c`/`latest`、`2026-12-19b`（上一版）、`2026-12-17c`（最小安全回退）及唯一恢复点 `suk-pre-2026-12-19c.db`。未执行 docker prune、未删除数据。清理前后 `/` 已用 55595896 KB（58%）→ 55335604 KB（57%），restore-points 504M → 254M（清理前数值为部署后、清理前记录）。
- 截图证据：生产 24 张（桌面 1440×900 8 张：种子库、发现、发现分类、版本弹窗、采集源状态、状态详情、来源设置、来源翻译偏好；平板 1024×768 与 834×1194 各 5 张：种子库/发现/版本/状态/来源；手机 393×659 6 张：种子库、发现、版本、状态、状态列表、来源）。生产标题/番号/封面/磁力等敏感字段用不透明 #161616 遮挡（非模糊）；来源状态不含标题与 hash，未遮挡。
- 合成预览截图 22 张，全部带「合成数据」标识，覆盖桌面、平板横竖屏、手机与发现/状态/来源翻译偏好；预览使用 `SUK_WORKERS=0` 与 FakeQbit，本轮 qB add 调用 0 次。

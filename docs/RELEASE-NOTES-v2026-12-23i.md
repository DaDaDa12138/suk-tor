# v2026-12-23i — 发布 digest 解析与 Release 备注补丁

发布日期：2026-12-24

## 摘要

`v2026-12-23h` 的镜像已由 CI 发布，但首次部署时远端 buildx 0.13 忽略 `--format "{{.Manifest.Digest}}"`，`release_remote.py` 未能从表格输出提取 digest，升级在停止服务前被拒绝（生产仍为 g）。本补丁修复该解析，并让 Release 工作流在创建 Release 后明确写入实际镜像 digest。应用功能和数据契约与 h 相同。

## 变更

- `scripts/release_remote.py`：新增 `_digest_from_inspect`，支持裸 digest、JSON 字符串和 `Digest:` 表格；`remote_digest` 依次尝试 JSON format、旧 format、无 format。
- `.github/workflows/release.yml`：删除无效的 `append_body`，新增 `Record image digest in release notes`，在 Release 创建后用 `gh release edit` 追加 `## 镜像`。
- `backend/tests/test_release_remote.py`：新增 digest 解析测试；release 测试 16 passed。
- `v2026-12-23h` 保留为已发布历史版本，不移动 tag；其 Release 备注已补记实际 digest `sha256:3826e76a7586ee77b167821bcacb24f49f67060d7b1d980b9b16c594ae29b646`。生产从 g 直接升级 i；首次升级 `.suk-release.json` 的 previous 为空，i 健康后才写入 g。

## 验证

- 后端 754 passed（含本次新增的 digest 解析测试；release 相关 16 passed）；前端 159 passed；Rust 24 tests。
- 生产迁移预检：备份副本 `integrity ok`，torrents 56735、source_items 73335、JavBus source 14 的 32 条 `size_conflict` 全部修复为 0，其他来源无冲突。

## 升级与回滚

```bash
# 1. 通过 Release image 发布 tag=2026-12-23i，从 Release/CI 取得 digest
# 2. 按 digest 升级（必须提供 EXPECTED_DIGEST）
HOST=root@your-server scripts/upgrade.sh 2026-12-23i sha256:<CI_DIGEST>
# 3. 回滚到 i 部署后记录的不同已验证安全版本
HOST=root@your-server scripts/rollback.sh
```

## 已知限制

- h 镜像中的 `scripts/release_remote.py` 是修复前版本；生产升级脚本使用本地仓库版本，不依赖镜像内该脚本。正式部署与验证以 i 的 CI 镜像为准。

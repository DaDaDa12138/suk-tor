# v2026-12-23j — 列表身份别名提示

发布日期：2026-12-24

## 摘要

在 v2026-12-23i 的基础上，把已有的只读身份别名解释带到种子库列表：每条作品返回 `identity`，卡片显示 verified 别名或 ambiguous 待核验提示，与版本弹窗、搜索、关注共用同一规则。应用功能与 i 相同，发布工具链补丁保持不变。

## 变更

- `backend/app/api/feed.py`：列表批量解析 `identity.resolve_many(code_keys)`，为每条 item 附加 `identity`；不新增查询范围，不合并行。
- `frontend/src/types.ts`、`frontend/src/components/TorrentCard.tsx`：新增 `identity` 类型与卡片 chip；verified 多 key 显示「别名 …」，ambiguous 显示「可能重复，待核验」，unresolved 不显示提示。
- `frontend/src/styles.css`：`.chip-alias` / `.chip-alias.ambiguous`。
- 测试：`backend/tests/test_source_coverage.py` 断言 feed 条目带 verified identity；`frontend/src/components/TorrentCard.test.tsx` 新增 verified/ambiguous 两条测试。后端 754 passed；前端 163 passed（24 文件）。
- 版本、搜索、关注、`/api/codes/{code}` 的规则不变：只读解释，不自动合并、不改 `code_key`、不改变授权或发送范围。

## 升级与回滚

```bash
# 通过 Release image 发布 tag=2026-12-23j，从 Release/CI 取得 digest
HOST=root@your-server scripts/upgrade.sh 2026-12-23j sha256:<CI_DIGEST>
HOST=root@your-server scripts/rollback.sh
```

- 生产从 i 升级到 j；j 健康后 previous 为 i（不同 digest、已验证）。i 的 previous 为 g。
- 发布仍使用不可变 digest、`.suk-release.json` 与 `--no-build`；同 tag 不同 digest 拒绝，回滚先停服务并运行安全闸。

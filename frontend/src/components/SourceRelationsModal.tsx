import { useEffect, useState } from "react";
import { api } from "../api";
import type { Source, SourceRelation, SourceRelationsResponse } from "../types";
import { Modal, Spinner } from "../ui";
import { bytes, dateTime } from "../format";

const PAGE = 20;

const EVIDENCE_LABEL: Record<string, string> = {
  verified: "体积证据已核验",
  conflict: "体积证据冲突",
  unavailable: "证据不可用",
  unknown: "证据未知",
};

function evidenceLabel(status: string): string {
  return EVIDENCE_LABEL[status] ?? status;
}

/**
 * v2026-12-23t：当前 hash 的「全部来源关系」只读有界列表。
 *
 * 卡片下拉只保留前 8 条；这里按页读取全部关系（有界 limit≤100），
 * 并明确区分「当前 hash 的关系」与「此作品其他版本（只读浏览）」。
 * `can_send` 是静态预检结果，不是实时做种，也不是发送授权。
 */
export function SourceRelationsModal({
  infohash,
  codeLabel,
  title,
  selectedSourceId,
  sources,
  onClose,
  onOpenVersions,
}: {
  infohash: string;
  codeLabel?: string;
  title?: string;
  selectedSourceId?: number;
  sources?: Source[];
  onClose: () => void;
  onOpenVersions?: () => void;
}) {
  const [offset, setOffset] = useState(0);
  const [data, setData] = useState<SourceRelationsResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  useEffect(() => {
    let alive = true;
    setLoading(true);
    setError("");
    api
      .torrentRelations(infohash, selectedSourceId, PAGE, offset)
      .then((res) => {
        if (alive) setData(res);
      })
      .catch((err: unknown) => {
        if (alive) setError(err instanceof Error ? err.message : "读取来源关系失败");
      })
      .finally(() => {
        if (alive) setLoading(false);
      });
    return () => {
      alive = false;
    };
  }, [infohash, selectedSourceId, offset]);

  const items = data?.items ?? [];
  const total = data?.total ?? 0;
  const currentId = selectedSourceId ?? items.find((r) => r.selected)?.source_id ?? 0;
  const anySendable = items.some((r) => r.can_send);
  const otherSources = (sources ?? []).filter((s) => s.enabled && s.id !== currentId);

  const pick = (rel: SourceRelation): string => (rel.source_id === currentId ? "当前选择" : "");

  return (
    <Modal
      title="来源关系（只读）"
      subtitle={`当前版本 ${infohash.slice(0, 12)}…${codeLabel ? ` · ${codeLabel}` : ""}${title ? ` · ${title.slice(0, 40)}` : ""}`}
      onClose={onClose}
      wide
    >
      <div className="source-relations">
        <p className="muted small">
          这里只列<strong>当前 hash</strong>在各来源的关系；同一作品的其它版本属于只读版本工作台，不会替换当前选择的 hash。
          「可发送」是发送前静态预检（体积/磁链/冲突/来源启用），不代表实时做种，也不是新的发送授权。
        </p>
        {loading ? <Spinner label="读取来源关系…" /> : null}
        {error ? (
          <div role="alert">
            <p className="error">{error}</p>
            <button type="button" className="ghost-btn" onClick={() => setError("")}>
              关闭提示
            </button>
          </div>
        ) : null}
        {!loading && !error && data && items.length === 0 ? (
          <p className="muted">这个版本没有可展示的来源关系。</p>
        ) : null}
        {items.length ? (
          <>
          <p className="muted small dh-scroll-hint">表格较宽，左右滑动查看全部列 →</p>
          <div className="dh-table-wrap">
          <table className="download-history-table source-relations-table">
            <thead>
              <tr>
                <th>来源</th>
                <th>关系</th>
                <th>大小 / 证据</th>
                <th>发送前预检</th>
              </tr>
            </thead>
            <tbody>
              {items.map((rel) => (
                <tr key={rel.source_id} className={rel.source_id === currentId ? "current" : undefined}>
                  <td>
                    <span className="src-rel-name">{rel.display_name}</span>
                    <span className="muted small"> #{rel.source_id} · {rel.kind}</span>
                    {rel.enabled ? null : <span className="chip" title="来源已停用">停用</span>}
                    {pick(rel) ? <span className="chip chip-current">{pick(rel)}</span> : null}
                  </td>
                  <td>
                    {rel.via === "owner" ? "主来源" : "关联来源"} · {rel.has_magnet ? "有磁链" : "无磁链"}
                    {rel.first_at ? <div className="muted small">首次 {dateTime(rel.first_at)}</div> : null}
                  </td>
                  <td>
                    {rel.size_bytes ? bytes(rel.size_bytes) : "大小未知"}
                    <div className="muted small">{evidenceLabel(rel.evidence_status)}</div>
                  </td>
                  <td>
                    {rel.can_send
                      ? rel.needs_confirmation
                        ? "静态预检可发送（超过 10 GiB，需二次确认）"
                        : "静态预检可发送"
                      : rel.reason || "不可发送"}
                    <div className="muted small">静态证据，非实时做种</div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          </div>
          </>
        ) : null}
        {total > PAGE ? (
          <div className="source-relations-pager">
            <button
              type="button"
              className="ghost-btn"
              disabled={offset === 0 || loading}
              onClick={() => setOffset(Math.max(0, offset - PAGE))}
            >
              上一页
            </button>
            <span className="muted small">
              第 {Math.min(offset + 1, total)}–{Math.min(offset + items.length, total)} 条 / 共 {total} 条（每页 {PAGE}）
            </span>
            <button
              type="button"
              className="ghost-btn"
              disabled={offset + PAGE >= total || loading}
              onClick={() => setOffset(offset + PAGE)}
            >
              下一页
            </button>
          </div>
        ) : null}
        {!loading && total > 0 && !anySendable ? (
          <div className="source-relations-empty" role="status">
            <p>
              当前选择（{currentId ? `来源 #${currentId}` : "来源"}）没有静态预检可发送的候选。
              {otherSources.length ? ` 已启用的其它来源：${otherSources.map((s) => s.name).slice(0, 6).join(" / ")}${otherSources.length > 6 ? " 等" : ""}。` : " 没有其它已启用来源。"}
            </p>
            {otherSources.length && onOpenVersions ? (
              <>
                <p className="muted small">
                  跨来源浏览会进入新的精确来源范围（只读版本工作台）；需在版本弹窗里显式选择来源并重新获取范围，不会复用当前来源的发送令牌或发送资格。
                </p>
                <button type="button" className="ghost-btn" onClick={onOpenVersions}>
                  查看其他来源版本（只读）
                </button>
              </>
            ) : null}
          </div>
        ) : null}
      </div>
    </Modal>
  );
}

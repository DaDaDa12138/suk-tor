import { useEffect, useState } from "react";
import { api } from "../api";
import type { DownloadHistoryItem, DownloadHistoryResponse } from "../types";
import { Modal, Spinner } from "../ui";
import { bytes, dateTime } from "../format";

const STATUS_LABEL: Record<string, string> = {
  added: "已添加",
  exists: "qB 中已存在",
  completed: "已完成",
  removed: "已从 qB 移除",
  stalled: "已停滞",
  uncertain: "结果未确认",
  failed: "发送失败",
};

const GROUPS: { key: "current" | "other" | "ledger"; title: string; note: string }[] = [
  { key: "current", title: "当前版本", note: "这个精确 hash 的发送记录" },
  { key: "other", title: "其他已核实版本", note: "同一已验证番号组里的其它 hash" },
  { key: "ledger", title: "仅台账（版本未核实）", note: "只有番号台账记录，无法对应到具体 hash" },
];

function groupOf(item: DownloadHistoryItem): "current" | "other" | "ledger" {
  if (item.group === "current" || item.group === "other" || item.group === "ledger") return item.group;
  if (item.current) return "current";
  if (item.ledger_only) return "ledger";
  return "other";
}

/**
 * v2026-12-23r：只读下载历史；v2026-12-23t：按「当前版本 / 其他已核实版本 / 仅台账」分组。
 *
 * 数据来自本地 download_log 与 downloaded_codes 台账，不读取、不修改
 * qBittorrent；历史 hash 只作展示，不构成发送授权。来源列是历史发送时的
 * 来源记录，不是卡片当前选中的来源。
 */
export function DownloadHistoryModal({
  codeKey,
  infohash,
  title,
  onClose,
}: {
  codeKey?: string;
  infohash?: string;
  title?: string;
  onClose: () => void;
}) {
  const [data, setData] = useState<DownloadHistoryResponse | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let alive = true;
    setLoading(true);
    setError("");
    api
      .downloadHistory({ code_key: codeKey, infohash, limit: 50 })
      .then((res) => {
        if (alive) setData(res);
      })
      .catch((err: unknown) => {
        if (alive) setError(err instanceof Error ? err.message : "读取下载历史失败");
      })
      .finally(() => {
        if (alive) setLoading(false);
      });
    return () => {
      alive = false;
    };
  }, [codeKey, infohash]);

  const items = data?.items ?? [];
  return (
    <Modal
      title="下载历史（只读）"
      subtitle={`${codeKey || infohash || ""}${title ? ` · ${title.slice(0, 40)}` : ""}`}
      onClose={onClose}
      wide
    >
      <div className="download-history">
        <p className="muted small">
          只读本地发送台账（download_log / downloaded_codes），不读取、不修改 qBittorrent；历史 hash 只作展示，不代表可再次发送。
        </p>
        {data?.ambiguous ? (
          <p className="download-history-ambiguous" role="status">
            身份待核实：番号身份尚未核验（歧义），以下仅按原始 key 展示，未自动合并其它别名。
          </p>
        ) : null}
        {loading ? <Spinner label="读取下载历史…" /> : null}
        {error ? (
          <div className="download-history-error" role="alert">
            <p className="error">{error}</p>
            <button className="ghost-btn" onClick={() => setError("")}>
              关闭提示
            </button>
          </div>
        ) : null}
        {!loading && !error && data && items.length === 0 ? (
          <p className="muted">没有找到这个版本或番号的下载历史。</p>
        ) : null}
        {items.length
          ? GROUPS.map((group) => {
              const rows = items.filter((item) => groupOf(item) === group.key);
              if (!rows.length) return null;
              return (
                <section key={group.key} className={`dh-group dh-group-${group.key}`} aria-label={group.title}>
                  <h4 className="dh-group-title">
                    {group.title}
                    <span className="dh-group-count">{rows.length}</span>
                    <span className="dh-group-note">{group.note}</span>
                  </h4>
                  <div className="dh-table-wrap">
                    <table className="download-history-table">
                      <thead>
                        <tr>
                          <th>hash</th>
                          <th>状态</th>
                          <th>发送时间</th>
                          <th>大小</th>
                          <th>历史发送来源</th>
                        </tr>
                      </thead>
                      <tbody>
                        {rows.map((item) => (
                          <tr
                            key={`${item.infohash}-${item.added_at ?? 0}-${item.status}`}
                            className={group.key === "current" ? "current" : undefined}
                          >
                            <td>
                              <code title={item.infohash}>
                                {item.infohash ? `${item.infohash.slice(0, 10)}…` : "—"}
                              </code>
                              {item.current ? <span className="chip chip-current">当前版本</span> : null}
                              {item.ledger_only ? (
                                <span className="chip" title="只有番号台账记录，没有 download_log 明细">
                                  仅台账
                                </span>
                              ) : null}
                            </td>
                            <td>{STATUS_LABEL[item.status] ?? item.status}</td>
                            <td>{item.added_at ? dateTime(item.added_at) : "—"}</td>
                            <td>{item.size_bytes ? bytes(item.size_bytes) : "—"}</td>
                            <td>{item.source_name || (item.source_id ? `来源 #${item.source_id}` : "—")}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </section>
              );
            })
          : null}
        {data ? (
          <p className="muted small">
            共 {data.count} 条本地历史记录
            {data.groups
              ? `（当前版本 ${data.groups.current ?? 0} · 其他已核实版本 ${data.groups.other ?? 0} · 仅台账 ${data.groups.ledger ?? 0}）`
              : ""}
            。
          </p>
        ) : null}
      </div>
    </Modal>
  );
}

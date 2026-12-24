import { useEffect, useState } from "react";
import { api } from "../api";
import type { DownloadHistoryResponse } from "../types";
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

/**
 * v2026-12-23r：只读下载历史。
 *
 * 数据来自本地 download_log 与 downloaded_codes 台账，不读取、不修改
 * qBittorrent；历史 hash 只作展示，不构成发送授权。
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
            可能存在同番号历史：番号身份尚未核验（歧义），以下仅按原始 key 展示，未自动合并其它别名。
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
        {items.length ? (
          <table className="download-history-table">
            <thead>
              <tr>
                <th>hash</th>
                <th>状态</th>
                <th>发送时间</th>
                <th>大小</th>
                <th>来源</th>
              </tr>
            </thead>
            <tbody>
              {items.map((item) => (
                <tr key={`${item.infohash}-${item.added_at ?? 0}-${item.status}`} className={item.current ? "current" : undefined}>
                  <td>
                    <code title={item.infohash}>{item.infohash.slice(0, 10)}…</code>
                    {item.current ? <span className="chip chip-current">当前版本</span> : null}
                    {item.ledger_only ? <span className="chip" title="只有番号台账记录，没有 download_log 明细">仅台账</span> : null}
                  </td>
                  <td>{STATUS_LABEL[item.status] ?? item.status}</td>
                  <td>{item.added_at ? dateTime(item.added_at) : "—"}</td>
                  <td>{item.size_bytes ? bytes(item.size_bytes) : "—"}</td>
                  <td>{item.source_name || (item.source_id ? `来源 #${item.source_id}` : "—")}</td>
                </tr>
              ))}
            </tbody>
          </table>
        ) : null}
        {data ? <p className="muted small">共 {data.count} 条本地历史记录。</p> : null}
      </div>
    </Modal>
  );
}

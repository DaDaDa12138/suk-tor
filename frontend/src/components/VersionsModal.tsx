import { useEffect, useMemo, useState } from "react";
import { api } from "../api";
import type { CodeVersions, Torrent } from "../types";
import { bytes, quality, relative } from "../format";
import { Modal, Spinner, useToast } from "../ui";

/**
 * 同一番号的多个版本（不同压制/清晰度/体积）。
 * 从卡片右下角的番号角标进入，按体积从大到小排，直接挑一版下载。
 *
 * 同一个番号常有「同一个小片被两个站各发一遍」的情况：番号一样、体积几乎
 * 一模一样，其实是**同一份文件**。服务端给这种行打了同一个 payload_key，
 * 这里把多余的收进「同尺寸 ×N」里，默认只显示做种最多的那条，免得挑花眼。
 */
type VersionGroup = {
  key: string;
  primary: Torrent;
  mates: Torrent[];
  hasCurrent: boolean;
};

function groupVersions(items: Torrent[], current: string): VersionGroup[] {
  const groups = new Map<string, Torrent[]>();
  const order: string[] = [];
  for (const item of items) {
    // 没有 payload_key（老数据）时，每条自成一组
    const key = item.payload_key || `solo:${item.infohash}`;
    if (!groups.has(key)) {
      groups.set(key, []);
      order.push(key);
    }
    groups.get(key)!.push(item);
  }
  return order.map((key) => {
    const rows = groups.get(key)!;
    // 主行：做种最多，其次体积最大——也就是「最值得下」的那条
    const sorted = [...rows].sort(
      (a, b) => b.seeders - a.seeders || b.size_bytes - a.size_bytes,
    );
    return {
      key,
      primary: sorted[0],
      mates: sorted.slice(1),
      hasCurrent: rows.some((row) => row.infohash === current),
    };
  });
}

export function VersionsModal({
  codeKey,
  current,
  onClose,
  onDownload,
  busy,
}: {
  codeKey: string;
  current: string;
  onClose: () => void;
  onDownload: (item: Torrent) => void;
  busy: Set<string>;
}) {
  const toast = useToast();
  const [data, setData] = useState<CodeVersions | null>(null);
  const [error, setError] = useState("");
  // 默认展开：当前查看的那一条所在的组（其余保持收起，免得一屏全是重复项）
  // closed 记「用户手动收起过」的组，否则默认展开的组点了没反应
  const [open, setOpen] = useState<Set<string>>(new Set());
  const [closed, setClosed] = useState<Set<string>>(new Set());

  useEffect(() => {
    let alive = true;
    api
      .codeVersions(codeKey)
      .then((result) => {
        if (alive) setData(result);
      })
      .catch((err: Error) => {
        if (alive) setError(err.message);
      });
    return () => {
      alive = false;
    };
  }, [codeKey]);

  const groups = useMemo(() => (data ? groupVersions(data.items, current) : []), [data, current]);
  const hidden = groups.reduce((sum, group) => sum + group.mates.length, 0);

  const isExpanded = (key: string, hasCurrent: boolean) =>
    !closed.has(key) && (open.has(key) || hasCurrent);

  const toggle = (key: string) => {
    const group = groups.find((item) => item.key === key);
    const expanded = group ? isExpanded(group.key, group.hasCurrent) : open.has(key);
    setClosed((prev) => {
      const next = new Set(prev);
      if (expanded) next.add(key);
      else next.delete(key);
      return next;
    });
    setOpen((prev) => {
      const next = new Set(prev);
      if (expanded) next.delete(key);
      else next.add(key);
      return next;
    });
  };

  const row = (item: Torrent, inGroup: boolean) => {
    const res = quality(item.title);
    const isCurrent = item.infohash === current;
    return (
      <div
        key={item.infohash}
        className={`version${isCurrent ? " current" : ""}${inGroup ? " mate" : ""}`}
      >
        <div className="version-main">
          <div className="version-title" title={item.title}>
            {res ? <span className="chip chip-res">{res}</span> : null}
            {item.title}
          </div>
          <div className="version-meta muted small">
            {bytes(item.size_bytes)} · ▲ {item.seeders} · ▼ {item.leechers} ·{" "}
            {relative(item.published_at)}
            {isCurrent ? " · 当前查看" : ""}
          </div>
        </div>
        <button
          className="primary-btn"
          disabled={busy.has(item.infohash)}
          onClick={async () => {
            await onDownload(item);
            toast("ok", `已发送 ${data?.code ?? codeKey}`);
          }}
        >
          {busy.has(item.infohash)
            ? "添加中…"
            : item.download_status === "completed" || item.downloaded
              ? "再次下载"
              : "下载"}
        </button>
      </div>
    );
  };

  return (
    <Modal
      title={data?.code ?? codeKey}
      subtitle={
        hidden > 0
          ? `同番号 ${groups.length} 份文件（${data?.items.length ?? 0} 条种子），同尺寸的已并成一组`
          : "同番号的所有版本，按体积从大到小"
      }
      onClose={onClose}
      wide
    >
      {error ? <p className="error">{error}</p> : null}
      {!data && !error ? <Spinner label="加载版本列表…" /> : null}

      {data ? (
        <div className="versions">
          {groups.map((group) => {
            const expanded = isExpanded(group.key, group.hasCurrent);
            return (
              <div key={group.key} className="version-group">
                {row(group.primary, false)}
                {group.mates.length > 0 ? (
                  <>
                    <button
                      className={`version-more${expanded ? " open" : ""}`}
                      onClick={() => toggle(group.key)}
                    >
                      {expanded ? "▾" : "▸"} 同尺寸 ×{group.mates.length + 1}
                      {expanded ? "（收起）" : "（其它来源）"}
                    </button>
                    {expanded ? group.mates.map((item) => row(item, true)) : null}
                  </>
                ) : null}
              </div>
            );
          })}
        </div>
      ) : null}
    </Modal>
  );
}

/** 卡片上显示用：番号 + 版本数。 */
export function codeLabel(item: Torrent): string | null {
  if (!item.code) return null;
  const variants = item.variants ?? 0;
  return variants > 1 ? `${item.code} ×${variants}` : item.code;
}

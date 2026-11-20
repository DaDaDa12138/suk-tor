import { useEffect, useState } from "react";
import { api } from "../api";
import type { CodeVersions, Torrent } from "../types";
import { bytes, quality, relative } from "../format";
import { Modal, Spinner, useToast } from "../ui";

/**
 * 同一番号的多个版本（不同压制/清晰度/体积）。
 * 从卡片右下角的番号角标进入，按体积从大到小排，直接挑一版下载。
 */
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

  return (
    <Modal
      title={data?.code ?? codeKey}
      subtitle="同番号的所有版本，按体积从大到小"
      onClose={onClose}
      wide
    >
      {error ? <p className="error">{error}</p> : null}
      {!data && !error ? <Spinner label="加载版本列表…" /> : null}

      {data ? (
        <div className="versions">
          {data.items.map((item) => {
            const res = quality(item.title);
            const isCurrent = item.infohash === current;
            return (
              <div key={item.infohash} className={`version${isCurrent ? " current" : ""}`}>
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
                    toast("ok", `已发送 ${data.code}`);
                  }}
                >
                  {busy.has(item.infohash)
                    ? "添加中…"
                    : item.download_status === "completed"
                      ? "再次下载"
                      : item.downloaded
                        ? "再次下载"
                        : "下载"}
                </button>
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

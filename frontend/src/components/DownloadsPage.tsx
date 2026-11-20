import { useCallback, useEffect, useState } from "react";
import { api, asset } from "../api";
import { bytes, eta, percent, speed, stateLabel } from "../format";
import type { DownloadItem } from "../types";
import { useToast } from "../ui";

export function DownloadsPage({ active, blur }: { active: boolean; blur: boolean }) {
  const toast = useToast();
  const [items, setItems] = useState<DownloadItem[]>([]);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [tick, setTick] = useState(0);

  const load = useCallback(async () => {
    try {
      const result = await api.downloads();
      setItems(result.items ?? []);
      setError(result.ok ? "" : result.error ?? "qBittorrent 不可用");
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (!active) return;
    // 只在页面可见时轮询：切到别的浏览器标签页就停，回来立刻补一次
    const poll = () => {
      if (document.visibilityState === "visible") void load();
    };
    void load();
    const timer = window.setInterval(poll, 3000);
    const onVisible = () => {
      if (document.visibilityState === "visible") void load();
    };
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [active, load, tick]);

  const act = async (label: string, fn: () => Promise<unknown>) => {
    try {
      await fn();
      toast("ok", label);
      setTick((value) => value + 1);
    } catch (err) {
      toast("err", (err as Error).message);
    }
  };

  if (loading && items.length === 0) {
    return <div className="page"><p className="muted">读取 qBittorrent 任务…</p></div>;
  }

  return (
    <div className="page">
      <div className="toolbar">
        <h2 className="section-title">下载任务</h2>
        <span className="muted small">每 3 秒刷新 · 共 {items.length} 个</span>
        <button
          className="ghost-btn"
          onClick={() =>
            act("已重新排队，30 秒内完成过滤", async () => {
              const res = await api.filterAll();
              if (!res.requeued) throw new Error("没有需要重新过滤的任务");
            })
          }
        >
          重新套用过滤
        </button>
        <button className="ghost-btn" onClick={() => setTick((v) => v + 1)}>
          立即刷新
        </button>
      </div>

      {error ? <p className="error">{error}</p> : null}

      {items.length === 0 && !error ? (
        <div className="empty">还没有任务，去种子库点「下载」试试</div>
      ) : null}

      <div className="download-list">
        {items.map((item) => {
          const paused = (item.state ?? "").startsWith("paused") || (item.state ?? "").startsWith("stopped");
          const done = (item.progress ?? 0) >= 1;
          return (
            <div className="download" key={item.infohash}>
              <img
                className={`download-thumb${blur ? " masked" : ""}`}
                src={asset(`covers/${item.infohash}.webp`)}
                alt=""
                loading="lazy"
                onError={(event) => {
                  event.currentTarget.style.opacity = "0.12";
                }}
              />
              <div className="download-body">
              <div className="download-head">
                <span className="download-name" title={item.name}>
                  {item.name ?? item.infohash}
                </span>
                <span className={`badge ${done ? "badge-done" : "badge-state"}`}>
                  {stateLabel(item.state)}
                </span>
              </div>

              <div className="progress">
                <div className="progress-fill" style={{ width: percent(item.progress) }} />
              </div>

              <div className="download-meta">
                <span>{percent(item.progress)}</span>
                <span>
                  {bytes(item.downloaded)} / {bytes(item.size)}
                </span>
                <span>↓ {speed(item.dlspeed)}</span>
                <span>↑ {speed(item.upspeed)}</span>
                <span>剩余 {eta(item.eta)}</span>
                <span>
                  ▲ {item.num_seeds ?? 0} / ▼ {item.num_leechs ?? 0}
                </span>
              </div>

              <div className="download-actions">
                <label className="limit-select">
                  <span>限速</span>
                  <select
                    value={String(Math.round((item.dl_limit ?? 0) / 1048576))}
                    onChange={(event) => {
                      const mbps = Number(event.target.value);
                      void act(
                        mbps ? `已限速 ${mbps} MB/s` : "已取消限速",
                        () => api.setLimit(item.infohash, mbps ? mbps * 1024 * 1024 : 0),
                      );
                    }}
                  >
                    <option value="0">全局</option>
                    <option value="1">1 MB/s</option>
                    <option value="5">5 MB/s</option>
                    <option value="10">10 MB/s</option>
                    <option value="20">20 MB/s</option>
                    {item.dl_limit && ![1, 5, 10, 20].includes(Math.round(item.dl_limit / 1048576)) ? (
                      <option value={String(Math.round(item.dl_limit / 1048576))}>
                        {(item.dl_limit / 1048576).toFixed(1)} MB/s
                      </option>
                    ) : null}
                  </select>
                </label>
                <button
                  className="ghost-btn"
                  title="把 jpg / url / nfo 等非视频文件设为不下载"
                  onClick={() =>
                    act("已提交过滤", async () => {
                      const result = await api.filterTask(item.infohash);
                      if (result.result === "no-metadata") throw new Error("元数据还没到，稍后再试");
                      if (result.result === "no-video") throw new Error("这个种子里没有视频文件");
                      return result;
                    })
                  }
                >
                  只下视频
                </button>
                {paused ? (
                  <button
                    className="ghost-btn"
                    onClick={() => act("已继续", () => api.start(item.infohash))}
                  >
                    继续
                  </button>
                ) : (
                  <button
                    className="ghost-btn"
                    onClick={() => act("已暂停", () => api.stop(item.infohash))}
                  >
                    暂停
                  </button>
                )}
                <button
                  className="ghost-btn danger"
                  onClick={() => act("已移除任务", () => api.remove(item.infohash, false))}
                >
                  移除
                </button>
                <button
                  className="ghost-btn danger"
                  onClick={() => act("已移除任务与文件", () => api.remove(item.infohash, true))}
                >
                  删除文件
                </button>
              </div>
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
}

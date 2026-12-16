import { useCallback, useEffect, useState } from "react";
import { api, asset } from "../api";
import { PageHeader } from "./PageHeader";
import { bytes, eta, percent, speed, stateLabel } from "../format";
import type { DeferredItem, DeferredStats, DownloadItem } from "../types";
import { useToast } from "../ui";

export function DownloadsPage({ active, blur }: { active: boolean; blur: boolean }) {
  const toast = useToast();
  const [items, setItems] = useState<DownloadItem[]>([]);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [tick, setTick] = useState(0);
  const [filter, setFilter] = useState<"all" | "active" | "done" | "paused">("all");
  const [deferred, setDeferred] = useState<DeferredItem[]>([]);
  const [deferredStats, setDeferredStats] = useState<DeferredStats | null>(null);

  const load = useCallback(async () => {
    try {
      const [result, queue] = await Promise.all([
        api.downloads(),
        api.deferred().catch(() => null),
      ]);
      setItems(result.items ?? []);
      setError(result.ok ? "" : result.error ?? "qBittorrent 不可用");
      if (queue) {
        setDeferred(queue.items ?? []);
        setDeferredStats(queue.stats ?? null);
      }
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

  const isPaused = (item: DownloadItem) =>
    (item.state ?? "").startsWith("paused") || (item.state ?? "").startsWith("stopped");
  const isDone = (item: DownloadItem) => (item.progress ?? 0) >= 1;
  const counts = {
    all: items.length,
    active: items.filter((item) => !isPaused(item) && !isDone(item)).length,
    done: items.filter(isDone).length,
    paused: items.filter(isPaused).length,
  };
  const visible = items.filter((item) => {
    if (filter === "active") return !isPaused(item) && !isDone(item);
    if (filter === "done") return isDone(item);
    if (filter === "paused") return isPaused(item);
    return true;
  });

  const bulk = async (label: string, fn: (infohash: string) => Promise<unknown>, list: DownloadItem[]) => {
    if (!list.length) return;
    try {
      await Promise.all(list.map((item) => fn(item.infohash)));
      toast("ok", `${label}（${list.length} 个）`);
      setTick((value) => value + 1);
    } catch (err) {
      toast("err", (err as Error).message);
    }
  };

  const retryDeferred = async (infohash: string) => {
    try {
      await api.download(infohash);
      toast("ok", "已重新发送到 qBittorrent");
    } catch (err) {
      toast("err", (err as Error).message);
    } finally {
      setTick((value) => value + 1);
    }
  };

  if (loading && items.length === 0 && deferred.length === 0) {
    return <div className="page"><p className="muted">读取 qBittorrent 任务…</p></div>;
  }

  return (
    <div className="page downloads">
      <PageHeader
        title="下载任务"
        subtitle={`每 3 秒刷新 · 共 ${items.length} 个 · 进行中 ${counts.active}`}
        actions={
          <>
            <button
              className="ghost-btn"
              onClick={() => void bulk("已全部暂停", (hash) => api.stop(hash), visible.filter((item) => !isPaused(item) && !isDone(item)))}
              disabled={!counts.active}
            >
              全部暂停
            </button>
            <button
              className="ghost-btn"
              onClick={() => void bulk("已全部继续", (hash) => api.start(hash), visible.filter(isPaused))}
              disabled={!counts.paused}
            >
              全部继续
            </button>
            <button
              className="ghost-btn"
              title="按当前「只下视频」设置重新过滤所有任务"
              onClick={() => void act("已重新排队过滤", () => api.filterAll())}
            >
              重新套用过滤
            </button>
            <button className="icon-btn" title="立即刷新" onClick={() => setTick((v) => v + 1)}>
              ↻
            </button>
          </>
        }
      />

      {error ? (
        <div className="feed-error" role="alert">
          <span>{error}</span>
          <button className="ghost-btn" onClick={() => void load()}>
            重试
          </button>
        </div>
      ) : null}

      {deferred.length > 0 ? (
        <section className="deferred-panel" aria-label="待补种">
          <header className="deferred-head">
            <div>
              <strong>待补种 {deferredStats?.waiting ?? deferred.length}</strong>
              <span className="muted small">
                后台会定期复检，活跃度达标后自动补发；也可点「重试发送」立即检测
              </span>
            </div>
            <span className="muted small">{deferredStats?.expired ? `${deferredStats.expired} 条已过期` : "仅登记，不占 qB 队列"}</span>
          </header>
          <div className="deferred-rows">
            {deferred.map((item) => (
              <div className="deferred-row" key={item.infohash}>
                <div className="deferred-main">
                  <span className="deferred-title">{item.title || item.code || item.infohash.slice(0, 12)}</span>
                  <span className="muted small">
                    {item.code ? `${item.code} · ` : ""}
                    {bytes(item.size_bytes ?? 0)} · 当前 {item.seeders ?? 0} 做种 · 第 {item.attempts ?? 0} 次复检
                    {item.next_at ? ` · 下次 ${new Date(item.next_at * 1000).toLocaleTimeString()}` : ""}
                  </span>
                  {item.error ? <span className="deferred-error">{item.error}</span> : null}
                </div>
                <div className="deferred-actions">
                  <button
                    className="ghost-btn"
                    onClick={() => void retryDeferred(item.infohash)}
                  >
                    重试发送
                  </button>
                  <button
                    className="ghost-btn"
                    onClick={() => void act("已取消候补", () => api.cancelDeferred(item.infohash))}
                  >
                    取消
                  </button>
                </div>
              </div>
            ))}
          </div>
        </section>
      ) : null}

      {items.length > 0 ? (
        <div className="dl-filters" role="group" aria-label="任务状态筛选">
          {([
            ["all", "全部", counts.all],
            ["active", "进行中", counts.active],
            ["done", "已完成", counts.done],
            ["paused", "暂停", counts.paused],
          ] as const).map(([key, label, count]) => (
            <button
              key={key}
              className={`dl-filter${filter === key ? " active" : ""}`}
              aria-pressed={filter === key}
              onClick={() => setFilter(key)}
            >
              {label}
              <span className="cat-count">{count}</span>
            </button>
          ))}
        </div>
      ) : null}

      {items.length === 0 && !error ? (
        <div className="empty-state">
          <p>还没有任务</p>
          <p className="muted small">去种子库点「下载」，任务会出现在这里。</p>
        </div>
      ) : null}
      {items.length > 0 && visible.length === 0 ? (
        <div className="empty-state">
          <p>没有「{filter === "active" ? "进行中" : filter === "done" ? "已完成" : "暂停"}」的任务</p>
          <button className="ghost-btn" onClick={() => setFilter("all")}>
            查看全部
          </button>
        </div>
      ) : null}

      <div className="download-list">
        {visible.map((item) => {
          const paused = isPaused(item);
          const done = isDone(item);
          const bad = (item.state ?? "").startsWith("error") || (item.state ?? "").startsWith("missingFiles");
          return (
            <div className={`download${bad ? " is-error" : paused ? " is-paused" : done ? " is-done" : ""}`} key={item.infohash}>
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
                <div
                  className={`progress-fill${bad ? " bad" : paused ? " paused" : done ? " done" : ""}`}
                  style={{ width: percent(item.progress) }}
                />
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
                  onClick={() => {
                    if (!window.confirm(`从 qBittorrent 移除任务（保留文件）？\n${item.name ?? item.infohash}`)) return;
                    void act("已移除任务", () => api.remove(item.infohash, false));
                  }}
                >
                  移除
                </button>
                <button
                  className="ghost-btn danger"
                  onClick={() => {
                    if (!window.confirm(`删除任务并删除已下载文件？不可恢复。\n${item.name ?? item.infohash}`)) return;
                    void act("已移除任务与文件", () => api.remove(item.infohash, true));
                  }}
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

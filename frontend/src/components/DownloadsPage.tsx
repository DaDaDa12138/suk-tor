import { useCallback, useEffect, useRef, useState } from "react";
import { api, asset } from "../api";
import { PageHeader } from "./PageHeader";
import { DeferredWorkbench, type DeferredStatusFilter } from "./DeferredWorkbench";
import { bytes, dateTime, eta, percent, speed, stateLabel } from "../format";
import type { DeferredItem, DeferredStats, DownloadItem } from "../types";
import { useToast } from "../ui";

type LiveFilter = "all" | "active" | "done" | "paused" | "error" | "waiting" | "seeding";
type LiveSort = "added_on" | "name" | "progress" | "dlspeed";
type Tab = "live" | "deferred";

const DEFERRED_LIMIT = 50;
const WAITING_STATES = new Set([
  "stalledDL",
  "metaDL",
  "forcedMetaDL",
  "queuedDL",
  "checkingDL",
  "checkingUP",
  "moving",
]);
const SEEDING_STATES = new Set(["uploading", "stalledUP", "queuedUP", "forcedUP", "checkingUP"]);

const LIVE_FILTER_HINTS: Record<LiveFilter, string> = {
  all: "全部任务",
  active: "未完成且未暂停的任务",
  done: "进度达到 100% 的任务（包含已完成但暂停的任务）",
  paused: "qB 状态为 paused* 或 stopped* 的任务",
  error: "qB 状态为 error* 或 missingFiles 的任务",
  waiting: "stalledDL / metaDL / forcedMetaDL / queuedDL / checkingDL / checkingUP / moving",
  seeding: "uploading / stalledUP / queuedUP / forcedUP / checkingUP（且未暂停）",
};

function stamp(ms: number): string {
  return ms ? dateTime(Math.floor(ms / 1000)) : "尚未成功获取";
}

function matchesLive(item: DownloadItem, query: string): boolean {
  const needle = query.trim().toLowerCase();
  if (!needle) return true;
  return [item.name, item.code, item.code_key, item.infohash]
    .filter(Boolean)
    .some((value) => String(value).toLowerCase().includes(needle));
}

export function DownloadsPage({ active, blur }: { active: boolean; blur: boolean }) {
  const toast = useToast();
  const [tab, setTab] = useState<Tab>("live");

  const [items, setItems] = useState<DownloadItem[]>([]);
  const [liveError, setLiveError] = useState("");
  const [liveLoading, setLiveLoading] = useState(true);
  const [liveGoodAt, setLiveGoodAt] = useState(0);
  const liveSeq = useRef(0);

  const [filter, setFilter] = useState<LiveFilter>("all");
  const [liveQuery, setLiveQuery] = useState("");
  const [liveSort, setLiveSort] = useState<LiveSort>("added_on");
  const [bulkBusy, setBulkBusy] = useState(false);

  const [deferred, setDeferred] = useState<DeferredItem[]>([]);
  const [deferredStats, setDeferredStats] = useState<DeferredStats | null>(null);
  const [deferredTotal, setDeferredTotal] = useState(0);
  const [deferredHasMore, setDeferredHasMore] = useState(false);
  const [deferredError, setDeferredError] = useState("");
  const [deferredLoading, setDeferredLoading] = useState(true);
  const [deferredGoodAt, setDeferredGoodAt] = useState(0);
  const [deferredStatus, setDeferredStatus] = useState<DeferredStatusFilter>("waiting");
  const [deferredQuery, setDeferredQuery] = useState("");
  const [deferredSearch, setDeferredSearch] = useState("");
  const [deferredSort, setDeferredSort] = useState("next_at");
  const [deferredOffset, setDeferredOffset] = useState(0);
  const [deferredPending, setDeferredPending] = useState<Set<string>>(new Set());
  const deferredPendingRef = useRef<Set<string>>(new Set());
  const deferredSeq = useRef(0);
  const [fastPoll, setFastPoll] = useState(false);
  const fastTimer = useRef<number | null>(null);

  const loadLive = useCallback(async () => {
    const seq = ++liveSeq.current;
    setLiveLoading(true);
    try {
      const result = await api.downloads();
      if (seq !== liveSeq.current) return;
      if (result.ok) {
        setItems(result.items ?? []);
        setLiveError("");
        setLiveGoodAt(Date.now());
      } else {
        setLiveError(result.error ?? "qBittorrent 不可用");
      }
    } catch (err) {
      if (seq !== liveSeq.current) return;
      setLiveError((err as Error).message || "qBittorrent 请求失败");
    } finally {
      if (seq === liveSeq.current) setLiveLoading(false);
    }
  }, []);

  const loadDeferred = useCallback(async () => {
    const seq = ++deferredSeq.current;
    setDeferredLoading(true);
    try {
      const result = await api.deferred({
        status: deferredStatus,
        limit: DEFERRED_LIMIT,
        offset: deferredOffset,
        q: deferredSearch,
        sort: deferredSort,
      });
      if (seq !== deferredSeq.current) return;
      if (!result.ok) {
        setDeferredError("候补队列暂时不可用");
        return;
      }
      setDeferred(result.items ?? []);
      setDeferredStats(result.stats ?? null);
      setDeferredTotal(result.total ?? result.items?.length ?? 0);
      setDeferredHasMore(Boolean(result.has_more));
      setDeferredError("");
      setDeferredGoodAt(Date.now());
    } catch (err) {
      if (seq !== deferredSeq.current) return;
      setDeferredError((err as Error).message || "候补队列请求失败");
    } finally {
      if (seq === deferredSeq.current) setDeferredLoading(false);
    }
  }, [deferredStatus, deferredSearch, deferredSort, deferredOffset]);

  useEffect(() => {
    if (!active) return;
    const poll = () => {
      if (document.visibilityState === "visible") void loadLive();
    };
    void loadLive();
    const timer = window.setInterval(poll, 5000);
    const onVisible = () => {
      if (document.visibilityState === "visible") void loadLive();
    };
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [active, loadLive]);

  const anyChecking = deferred.some((item) => item.checking);
  const fast = fastPoll || anyChecking;

  useEffect(() => {
    if (!active) return;
    const poll = () => {
      if (document.visibilityState === "visible") void loadDeferred();
    };
    void loadDeferred();
    const timer = window.setInterval(poll, fast ? 2000 : 20000);
    const onVisible = () => {
      if (document.visibilityState === "visible") void loadDeferred();
    };
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [active, loadDeferred, fast]);

  useEffect(() => {
    const timer = window.setTimeout(() => {
      setDeferredSearch(deferredQuery.trim());
      setDeferredOffset(0);
    }, 350);
    return () => window.clearTimeout(timer);
  }, [deferredQuery]);

  useEffect(() => {
    return () => {
      if (fastTimer.current !== null) window.clearTimeout(fastTimer.current);
    };
  }, []);

  const kickFastPoll = () => {
    setFastPoll(true);
    if (fastTimer.current !== null) window.clearTimeout(fastTimer.current);
    fastTimer.current = window.setTimeout(() => {
      setFastPoll(false);
      fastTimer.current = null;
    }, 30000);
  };

  const act = async (label: string, fn: () => Promise<unknown>) => {
    try {
      await fn();
      toast("ok", label);
      void loadLive();
    } catch (err) {
      toast("err", (err as Error).message);
      void loadLive();
    }
  };

  const isPaused = (item: DownloadItem) =>
    (item.state ?? "").startsWith("paused") || (item.state ?? "").startsWith("stopped");
  const isDone = (item: DownloadItem) => (item.progress ?? 0) >= 1;
  const isErrorState = (item: DownloadItem) => {
    const state = item.state ?? "";
    return state.startsWith("error") || state.startsWith("missingFiles");
  };
  const isWaitingState = (item: DownloadItem) => WAITING_STATES.has(item.state ?? "");
  const isSeedingState = (item: DownloadItem) =>
    SEEDING_STATES.has(item.state ?? "") && !isPaused(item) && !isErrorState(item);

  const searched = items.filter((item) => matchesLive(item, liveQuery));
  const counts: Record<LiveFilter, number> = {
    all: searched.length,
    active: searched.filter((item) => !isPaused(item) && !isDone(item)).length,
    done: searched.filter(isDone).length,
    paused: searched.filter(isPaused).length,
    error: searched.filter(isErrorState).length,
    waiting: searched.filter(isWaitingState).length,
    seeding: searched.filter(isSeedingState).length,
  };

  const visible = [...searched.filter((item) => {
    if (filter === "active") return !isPaused(item) && !isDone(item);
    if (filter === "done") return isDone(item);
    if (filter === "paused") return isPaused(item);
    if (filter === "error") return isErrorState(item);
    if (filter === "waiting") return isWaitingState(item);
    if (filter === "seeding") return isSeedingState(item);
    return true;
  })].sort((a, b) => {
    if (liveSort === "name") {
      return (a.name ?? a.infohash).localeCompare(b.name ?? b.infohash, "zh-CN") ||
        a.infohash.localeCompare(b.infohash);
    }
    if (liveSort === "progress") {
      return (b.progress ?? 0) - (a.progress ?? 0) || a.infohash.localeCompare(b.infohash);
    }
    if (liveSort === "dlspeed") {
      return (b.dlspeed ?? 0) - (a.dlspeed ?? 0) || a.infohash.localeCompare(b.infohash);
    }
    return (b.added_on ?? 0) - (a.added_on ?? 0) || a.infohash.localeCompare(b.infohash);
  });

  const liveActionsDisabled = Boolean(liveError);
  const pauseScope = visible.filter((item) => !isPaused(item) && !isDone(item));
  const continueScope = visible.filter(isPaused);

  const bulk = async (action: "stop" | "start", list: DownloadItem[]) => {
    if (!list.length) return;
    const verb = action === "stop" ? "暂停" : "继续";
    if (!window.confirm(
      `将对当前搜索和筛选结果中的 ${list.length} 个任务执行「${verb}」；筛选外的任务不会受影响。继续？`,
    )) return;
    setBulkBusy(true);
    try {
      const result = await api.bulkDownload(action, list.map((item) => item.infohash));
      const succeeded = result.succeeded?.length ?? 0;
      const failed = result.failed ?? [];
      if (failed.length) {
        toast("err", `已${verb} ${succeeded} 个，失败 ${failed.length} 个：${failed[0].error}`);
      } else if (!result.ok) {
        toast("err", `${verb}任务失败`);
      } else {
        toast("ok", `已${verb} ${succeeded} 个（仅当前筛选范围）`);
      }
    } catch (err) {
      toast("err", (err as Error).message);
    } finally {
      setBulkBusy(false);
      void loadLive();
    }
  };

  const setDeferredBusy = (infohash: string, busy: boolean) => {
    if (busy) deferredPendingRef.current.add(infohash);
    else deferredPendingRef.current.delete(infohash);
    setDeferredPending(new Set(deferredPendingRef.current));
  };

  const retryDeferred = async (item: DeferredItem) => {
    const infohash = item.infohash;
    if (deferredPendingRef.current.has(infohash)) return;
    if (!item.retry_allowed || !item.retry_action) {
      toast("err", item.retry_reason ?? "当前不可操作");
      return;
    }
    const action = item.retry_action;
    setDeferredBusy(infohash, true);
    try {
      await api.retryDeferred(infohash, action);
      toast("ok", action === "requeue" ? "已重新登记，将立即复检" : "已安排立即复检");
      kickFastPoll();
      void loadDeferred();
    } catch (err) {
      toast("err", (err as Error).message);
      void loadDeferred();
    } finally {
      setDeferredBusy(infohash, false);
    }
  };

  const cancelDeferred = async (item: DeferredItem) => {
    const infohash = item.infohash;
    if (deferredPendingRef.current.has(infohash)) return;
    const name = item.title || item.code || infohash.slice(0, 12);
    if (!window.confirm(`取消候补「${name}」？\n取消后不会自动发送，也不会自动复检；之后可在「已取消」里重新登记。`)) return;
    setDeferredBusy(infohash, true);
    try {
      await api.cancelDeferred(infohash);
      toast("ok", "已取消候补");
      void loadDeferred();
    } catch (err) {
      toast("err", (err as Error).message);
      void loadDeferred();
    } finally {
      setDeferredBusy(infohash, false);
    }
  };

  const liveConnection = liveError
    ? (liveGoodAt ? "不可用 · 显示上次数据" : "不可用")
    : liveGoodAt ? "正常" : "检查中";
  const autoText = !deferredStats
    ? "读取中"
    : !deferredStats.enabled
      ? "已关闭"
      : deferredStats.worker_alive
        ? "运行中"
        : "worker 未运行";
  const liveSubtitle = tab === "live"
    ? `每 5 秒刷新 · 共 ${items.length} 个 · 进行中 ${counts.active}`
    : `每 20 秒刷新（检查中会加快） · 候补等待 ${deferredStats?.waiting ?? "…"} 条`;

  return (
    <div className="page downloads">
      <PageHeader
        title="下载任务"
        subtitle={liveSubtitle}
        actions={
          tab === "live" ? (
            <>
              <button
                className="ghost-btn"
                onClick={() => void bulk("stop", pauseScope)}
                disabled={!pauseScope.length || bulkBusy || liveActionsDisabled}
                title={`仅暂停当前搜索/筛选后的 ${pauseScope.length} 个未完成且未暂停任务`}
              >
                暂停筛选内 ({pauseScope.length})
              </button>
              <button
                className="ghost-btn"
                onClick={() => void bulk("start", continueScope)}
                disabled={!continueScope.length || bulkBusy || liveActionsDisabled}
                title={`仅继续当前搜索/筛选后的 ${continueScope.length} 个已暂停任务`}
              >
                继续筛选内 ({continueScope.length})
              </button>
              <button
                className="ghost-btn"
                title="按当前「只下视频」设置重新过滤所有任务"
                onClick={() => {
                  if (!window.confirm("按当前「只下视频」设置重新过滤所有任务？可能改变全部任务的下载文件选择。")) return;
                  void act("已重新排队过滤", () => api.filterAll());
                }}
                disabled={liveActionsDisabled}
              >
                重新套用过滤
              </button>
              <button className="icon-btn" title="立即刷新下载任务" onClick={() => void loadLive()}>
                ↻
              </button>
            </>
          ) : (
            <button className="icon-btn" title="立即刷新候补队列" onClick={() => void loadDeferred()}>
              ↻
            </button>
          )
        }
      />

      <div className="dl-statusbar" aria-label="下载页概况">
        <span className={`dl-conn ${liveError ? "bad" : liveGoodAt ? "ok" : ""}`}>
          qBittorrent：{liveConnection}
        </span>
        <span>任务数据更新于：{stamp(liveGoodAt)}</span>
        <span>候补数据更新于：{stamp(deferredGoodAt)}</span>
        <span className={deferredStats && deferredStats.enabled && deferredStats.worker_alive ? "ok" : "warn"}>
          自动补发：{autoText}
        </span>
      </div>

      <div className="dl-tabs" role="tablist" aria-label="下载任务视图">
        <button
          role="tab"
          aria-selected={tab === "live"}
          className={`dl-tab${tab === "live" ? " active" : ""}`}
          onClick={() => setTab("live")}
        >
          实时任务
          <span className="cat-count">{items.length}</span>
        </button>
        <button
          role="tab"
          aria-selected={tab === "deferred"}
          className={`dl-tab${tab === "deferred" ? " active" : ""}`}
          onClick={() => setTab("deferred")}
        >
          候补队列
          <span className="cat-count">{deferredStats?.waiting ?? "…"}</span>
        </button>
      </div>

      {tab === "live" ? (
        <>
          {liveError ? (
            <div className="feed-error" role="alert">
              <span>
                qBittorrent 连接异常：{liveError}
                {liveGoodAt ? `（保留 ${stamp(liveGoodAt)} 的数据，qB 相关操作已停用）` : ""}
              </span>
              <button className="ghost-btn" onClick={() => void loadLive()}>
                重试
              </button>
            </div>
          ) : null}

          <div className="dl-live-controls">
            <input
              type="text"
              value={liveQuery}
              onChange={(event) => setLiveQuery(event.target.value)}
              placeholder="搜索名称 / 番号 / infohash"
              aria-label="搜索下载任务"
            />
            <select
              value={liveSort}
              onChange={(event) => setLiveSort(event.target.value as LiveSort)}
              aria-label="下载任务排序"
            >
              <option value="added_on">加入时间（最新优先）</option>
              <option value="name">名称</option>
              <option value="progress">进度（最高优先）</option>
              <option value="dlspeed">下载速度（最快优先）</option>
            </select>
          </div>

          {items.length > 0 ? (
            <>
              <div className="dl-live-count muted small">
                当前搜索/筛选 {visible.length} 个 / 共 {items.length} 个任务
                {liveQuery.trim() ? ` · 搜索「${liveQuery.trim()}」` : ""}
              </div>
              <div className="dl-filters" role="group" aria-label="任务状态筛选">
                {([
                  ["all", "全部"],
                  ["active", "进行中"],
                  ["done", "已完成"],
                  ["paused", "暂停"],
                  ["error", "错误"],
                  ["waiting", "等待/校验"],
                  ["seeding", "做种"],
                ] as const).map(([key, label]) => (
                  <button
                    key={key}
                    className={`dl-filter${filter === key ? " active" : ""}`}
                    aria-pressed={filter === key}
                    title={LIVE_FILTER_HINTS[key]}
                    onClick={() => setFilter(key)}
                  >
                    {label}
                    <span className="cat-count">{counts[key]}</span>
                  </button>
                ))}
              </div>
            </>
          ) : null}

          {liveLoading && items.length === 0 && !liveError ? (
            <div className="empty-state">
              <p>读取 qBittorrent 任务…</p>
            </div>
          ) : null}
          {!liveLoading && items.length === 0 && !liveError ? (
            <div className="empty-state">
              <p>还没有任务</p>
              <p className="muted small">去种子库点「下载」，任务会出现在这里；没有做种的种子会登记到候补队列。</p>
            </div>
          ) : null}
          {liveError && items.length === 0 ? (
            <div className="empty-state">
              <p>qBittorrent 当前不可用</p>
              <p className="muted small">可切到「候补队列」查看登记与历史记录；恢复连接后任务列表会自动更新。</p>
            </div>
          ) : null}
          {items.length > 0 && visible.length === 0 ? (
            <div className="empty-state">
              {liveQuery.trim() ? (
                <>
                  <p>没有匹配「{liveQuery.trim()}」的任务</p>
                  <p className="muted small">可以清空搜索，或切换状态筛选。</p>
                  <button className="ghost-btn" onClick={() => setLiveQuery("")}>
                    清空搜索
                  </button>
                </>
              ) : (
                <>
                  <p>没有「{LIVE_FILTER_HINTS[filter].split(" ")[0]}」的任务</p>
                  <button className="ghost-btn" onClick={() => setFilter("all")}>
                    查看全部
                  </button>
                </>
              )}
            </div>
          ) : null}

          <div className="download-list">
            {visible.map((item) => {
              const paused = isPaused(item);
              const done = isDone(item);
              const bad = isErrorState(item);
              const disabled = liveActionsDisabled;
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
                      {item.code ? <span className="download-code small">{item.code}</span> : null}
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
                      {item.added_on ? <span>加入于 {dateTime(item.added_on)}</span> : null}
                    </div>

                    <div className="download-actions">
                      <label className="limit-select">
                        <span>限速</span>
                        <select
                          value={String(Math.round((item.dl_limit ?? 0) / 1048576))}
                          disabled={disabled}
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
                        disabled={disabled}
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
                          disabled={disabled}
                          onClick={() => act("已继续", () => api.start(item.infohash))}
                        >
                          继续
                        </button>
                      ) : (
                        <button
                          className="ghost-btn"
                          disabled={disabled}
                          onClick={() => act("已暂停", () => api.stop(item.infohash))}
                        >
                          暂停
                        </button>
                      )}
                      <button
                        className="ghost-btn danger"
                        disabled={disabled}
                        onClick={() => {
                          if (!window.confirm(`从 qBittorrent 移除任务（保留文件）？\n${item.name ?? item.infohash}`)) return;
                          void act("已移除任务", () => api.remove(item.infohash, false));
                        }}
                      >
                        移除
                      </button>
                      <button
                        className="ghost-btn danger"
                        disabled={disabled}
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
        </>
      ) : (
        <DeferredWorkbench
          items={deferred}
          stats={deferredStats}
          total={deferredTotal}
          offset={deferredOffset}
          limit={DEFERRED_LIMIT}
          hasMore={deferredHasMore}
          status={deferredStatus}
          query={deferredQuery}
          sort={deferredSort}
          loading={deferredLoading}
          error={deferredError}
          lastGoodAt={deferredGoodAt}
          stale={Boolean(deferredError)}
          pending={deferredPending}
          onStatus={(next) => {
            setDeferredStatus(next);
            setDeferredOffset(0);
          }}
          onQuery={setDeferredQuery}
          onSort={(next) => {
            setDeferredSort(next);
            setDeferredOffset(0);
          }}
          onPage={setDeferredOffset}
          onRefresh={() => void loadDeferred()}
          onRetry={(item) => void retryDeferred(item)}
          onCancel={(item) => void cancelDeferred(item)}
        />
      )}
    </div>
  );
}

import { useCallback, useEffect, useRef, useState } from "react";
import { api, asset } from "../api";
import { PageHeader } from "./PageHeader";
import { DeferredWorkbench, type DeferredStatusFilter } from "./DeferredWorkbench";
import { SendHistory } from "./SendHistory";
import { bytes, dateTime, eta, percent, speed, stateLabel } from "../format";
import type { DeferredItem, DeferredStats, DownloadItem, SourceOption } from "../types";
import { Modal, Spinner, useToast } from "../ui";

type LiveFilter = "all" | "active" | "done" | "paused" | "error" | "waiting" | "seeding";
type LiveSort = "added_on" | "name" | "progress" | "dlspeed";
type Tab = "live" | "deferred" | "history";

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

export function DownloadsPage({
  active,
  blur,
  focus,
  onGoFeed,
  onViewQbit,
}: {
  active: boolean;
  blur: boolean;
  /** 智能下载结果跳转：按所选版本 infohash 定位 qB 任务，或按 request_id 打开发送记录 */
  focus?: { hash: string; request_id?: string; tab?: "live" | "deferred" | "history"; n: number } | null;
  onGoFeed?: () => void;
  onViewQbit?: (infohash: string) => void;
}) {
  const toast = useToast();
  const [tab, setTab] = useState<Tab>("live");
  const [historyTotal, setHistoryTotal] = useState<number | null>(null);
  const [historyRefresh, setHistoryRefresh] = useState(0);
  const [toolsOpen, setToolsOpen] = useState(false);

  const [items, setItems] = useState<DownloadItem[]>([]);
  const [liveError, setLiveError] = useState("");
  const [liveLoading, setLiveLoading] = useState(true);
  const [liveGoodAt, setLiveGoodAt] = useState(0);
  const liveSeq = useRef(0);

  const [filter, setFilter] = useState<LiveFilter>("all");
  const [liveQuery, setLiveQuery] = useState("");
  const [liveSort, setLiveSort] = useState<LiveSort>("added_on");

  const [deferred, setDeferred] = useState<DeferredItem[]>([]);
  const [deferredStats, setDeferredStats] = useState<DeferredStats | null>(null);
  const [deferredTotal, setDeferredTotal] = useState(0);
  const [deferredHasMore, setDeferredHasMore] = useState(false);
  const [deferredError, setDeferredError] = useState("");
  const [deferredLoading, setDeferredLoading] = useState(true);
  const [deferredGoodAt, setDeferredGoodAt] = useState(0);
  const [deferredStatus, setDeferredStatus] = useState<DeferredStatusFilter>("authorized_waiting");
  const [deferredQuery, setDeferredQuery] = useState("");
  const [deferredSearch, setDeferredSearch] = useState("");
  const [deferredSort, setDeferredSort] = useState("next_at");
  const [deferredOffset, setDeferredOffset] = useState(0);
  const [deferredPending, setDeferredPending] = useState<Set<string>>(new Set());
  const deferredPendingRef = useRef<Set<string>>(new Set());
  const deferredSeq = useRef(0);
  const [fastPoll, setFastPoll] = useState(false);
  const fastTimer = useRef<number | null>(null);
  const [requeue, setRequeue] = useState<{
    item: DeferredItem;
    options: SourceOption[];
    loading: boolean;
    error: string;
    choice: number | null;
    submitting: boolean;
  } | null>(null);

  useEffect(() => {
    if (!active || !focus) return;
    if (focus.tab === "history") {
      setTab("history");
      return;
    }
    if (focus.tab === "deferred") {
      setTab("deferred");
      if (focus.hash) {
        setDeferredStatus("");
        setDeferredQuery(focus.hash);
        setDeferredSearch(focus.hash.trim());
        setDeferredOffset(0);
      }
      return;
    }
    setTab("live");
    if (focus.hash) {
      setFilter("all");
      setLiveQuery(focus.hash);
    }
  }, [active, focus?.n, focus?.hash, focus?.tab]);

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
    if (action === "requeue") {
      // 重新登记必须重新选择来源版本并取得新的授权证据，不能一键复活旧授权。
      setRequeue({ item, options: [], loading: true, error: "", choice: null, submitting: false });
      try {
        const detail = await api.torrent(infohash);
        const options = (detail.source_options ?? []).filter((opt) => opt.enabled);
        setRequeue({
          item,
          options,
          loading: false,
          error: options.length ? "" : "当前没有可用来源版本，无法重新登记；请先在设置页启用来源或等待下次抓取。",
          choice: options.length === 1 ? options[0].source_id : null,
          submitting: false,
        });
      } catch (err) {
        const raw = (err as Error).message || "";
        const error = /not found/i.test(raw)
          ? "该候补对应的种子记录不存在，无法重新登记；可在种子库搜索番号或 infohash 重新选择版本。"
          : raw || "读取可用来源失败";
        setRequeue({
          item,
          options: [],
          loading: false,
          error,
          choice: null,
          submitting: false,
        });
      }
      return;
    }
    setDeferredBusy(infohash, true);
    try {
      await api.retryDeferred(infohash, action);
      toast("ok", "已安排立即复检");
      kickFastPoll();
      void loadDeferred();
    } catch (err) {
      toast("err", (err as Error).message);
      void loadDeferred();
    } finally {
      setDeferredBusy(infohash, false);
    }
  };

  const submitRequeue = async () => {
    if (!requeue || requeue.choice === null || requeue.submitting) return;
    const option = requeue.options.find((opt) => opt.source_id === requeue.choice);
    if (!option) return;
    setRequeue({ ...requeue, submitting: true, error: "" });
    try {
      await api.retryDeferred(requeue.item.infohash, "requeue", {
        source_id: option.source_id,
        evidence_rev: option.evidence_rev,
      });
      toast("ok", `已按来源「${option.name}」重新登记，将立即复检`);
      setRequeue(null);
      kickFastPoll();
      void loadDeferred();
    } catch (err) {
      setRequeue({ ...requeue, submitting: false, error: (err as Error).message });
      void loadDeferred();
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
    ? `只读同步 · 每 5 秒刷新 · ${items.length} 个任务`
    : tab === "deferred"
      ? `本地待发送 · 每 20 秒刷新 · 已授权等待 ${deferredStats?.authorized_waiting ?? deferredStats?.waiting ?? "…"}（需确认 ${deferredStats?.review_required ?? deferredStats?.review ?? "…"}）`
      : `服务端发送记录 · 只读 · 共 ${historyTotal ?? "…"} 条`;

  return (
    <div className="page downloads">
      <PageHeader
        title="下载任务"
        subtitle={tab === "live" ? liveSubtitle : tab === "deferred" ? "Suk 待发送：已授权等待、需确认、已归档或已终止与已发送记录" : "本人发送记录：未确认与处理中优先，可定位请求编号"}
        actions={
          <button
            className="icon-btn"
            title={tab === "live" ? "立即刷新只读任务" : tab === "deferred" ? "立即刷新候补队列" : "立即刷新发送记录"}
            onClick={() => {
              if (tab === "live") void loadLive();
              else if (tab === "deferred") void loadDeferred();
              else setHistoryRefresh((value) => value + 1);
            }}
          >
            ↻
          </button>
        }
      />

      <div className="dl-statusbar" aria-label="下载页概况">
        {tab === "live" ? (
          <>
            <span className={`dl-conn ${liveError ? "bad" : liveGoodAt ? "ok" : ""}`}>
              qBittorrent：{liveConnection}
            </span>
            <span>任务数据更新于：{stamp(liveGoodAt)}</span>
          </>
        ) : tab === "deferred" ? (
          <>
            <span>候补数据更新于：{stamp(deferredGoodAt)}</span>
            <span className={deferredStats && deferredStats.enabled && deferredStats.worker_alive ? "ok" : "warn"}>
              自动补发：{autoText}
            </span>
          </>
        ) : (
          <span>发送记录按更新时间排序；未确认与处理中优先</span>
        )}
      </div>

      <div className="dl-tabs" role="tablist" aria-label="下载任务视图">
        <button
          role="tab"
          aria-selected={tab === "live"}
          className={`dl-tab${tab === "live" ? " active" : ""}`}
          onClick={() => setTab("live")}
        >
          qB 实时任务（只读）
          <span className="cat-count">{items.length}</span>
        </button>
        <button
          role="tab"
          aria-selected={tab === "deferred"}
          className={`dl-tab${tab === "deferred" ? " active" : ""}`}
          onClick={() => setTab("deferred")}
        >
          Suk 待发送
          <span className="cat-count">{deferredStats?.authorized_waiting ?? deferredStats?.waiting ?? "…"}</span>
        </button>
        <button
          role="tab"
          aria-selected={tab === "history"}
          className={`dl-tab${tab === "history" ? " active" : ""}`}
          onClick={() => setTab("history")}
        >
          发送记录
          {historyTotal != null ? <span className="cat-count">{historyTotal}</span> : null}
        </button>
      </div>

      {tab === "live" ? (
        <>
          {liveError ? (
            <div className="feed-error" role="alert">
              <span>
                qBittorrent 连接异常：{liveError}
                {liveGoodAt ? `（保留 ${stamp(liveGoodAt)} 的只读快照）` : ""}
              </span>
              <button className="ghost-btn" onClick={() => void loadLive()}>
                重试
              </button>
            </div>
          ) : null}

          <button
            type="button"
            className="ghost-btn dl-tools-toggle"
            aria-expanded={toolsOpen}
            onClick={() => setToolsOpen((value) => !value)}
          >
            {toolsOpen ? "收起搜索与筛选" : "搜索与筛选"}
          </button>
          <div className={`dl-live-tools${toolsOpen ? " is-open" : ""}`}>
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
          </div>

          {liveLoading && items.length === 0 && !liveError ? (
            <div className="empty-state">
              <p>读取 qBittorrent 任务…</p>
            </div>
          ) : null}
          {!liveLoading && items.length === 0 && !liveError ? (
            <div className="empty-state">
              <p>还没有任务</p>
              <p className="muted small">在种子库点「智能下载」后由服务端选择版本并送入 qB；结果可在「发送记录」查看。发送失败不会自动登记待发送，请先核对再重新选择。</p>
            </div>
          ) : null}
          {liveError && items.length === 0 ? (
            <div className="empty-state">
              <p>qBittorrent 当前不可用</p>
              <p className="muted small">可切到「Suk 待发送」查看本地登记与历史记录；恢复连接后只读任务列表会自动更新。</p>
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
                      <span className={`badge ${done && !paused ? "badge-done" : "badge-state"}`}>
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

                    <div className="download-readonly muted small">下载、暂停、限速、删除等操作请在 qBittorrent 中完成；本页仅展示只读状态。</div>
                  </div>
                </div>
              );
            })}
          </div>
        </>
      ) : tab === "deferred" ? (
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
          onGoFeed={onGoFeed}
        />
      ) : (
        <SendHistory
          active={active && tab === "history"}
          refreshToken={historyRefresh}
          onTotal={setHistoryTotal}
          onViewQbit={onViewQbit}
          onGoFeed={onGoFeed}
          focusRequestId={focus?.tab === "history" ? focus.request_id : undefined}
          focusNonce={focus?.tab === "history" ? focus.n : undefined}
        />
      )}
      {requeue ? (
        <Modal
          title="重新登记来源版本"
          subtitle="重新登记会生成新的单次提交授权；旧授权不会复活，也不会立即写入 qB"
          onClose={() => (requeue.submitting ? undefined : setRequeue(null))}
        >
          <div className="requeue-dialog">
            <p className="small">
              候补：{requeue.item.code || requeue.item.title || requeue.item.infohash.slice(0, 12)}
            </p>
            {requeue.loading ? <Spinner label="正在读取可用来源…" /> : null}
            {requeue.error ? (
              <div className="deferred-banner" role="alert">
                {requeue.error}
              </div>
            ) : null}
            {!requeue.loading && requeue.options.length > 0 ? (
              <>
                <label className="small" htmlFor="requeue-source">
                  选择来源（每个来源有独立证据与大小）
                </label>
                <select
                  id="requeue-source"
                  value={requeue.choice ?? ""}
                  onChange={(event) =>
                    setRequeue({ ...requeue, choice: Number(event.target.value) || null })
                  }
                  disabled={requeue.submitting}
                >
                  <option value="">请选择来源版本</option>
                  {requeue.options.map((opt) => (
                    <option key={opt.source_id} value={opt.source_id}>
                      {opt.name}（#{opt.source_id}）· {bytes(opt.size_bytes ?? 0)}
                    </option>
                  ))}
                </select>
                <p className="muted small">
                  达到做种阈值后只自动提交一次；未确认送达 qB 前仍显示为候补，不创建 qB 任务。
                </p>
              </>
            ) : null}
            <div className="deferred-actions">
              <button
                className="ghost-btn"
                onClick={() => setRequeue(null)}
                disabled={requeue.submitting}
              >
                取消
              </button>
              <button
                className="primary-btn"
                onClick={() => void submitRequeue()}
                disabled={requeue.loading || requeue.choice === null || requeue.submitting}
              >
                {requeue.submitting ? "提交中…" : "确认重新登记"}
              </button>
            </div>
          </div>
        </Modal>
      ) : null}
    </div>
  );
}
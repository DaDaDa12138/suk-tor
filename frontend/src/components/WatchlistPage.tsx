import { useCallback, useEffect, useRef, useState } from "react";
import { api, asset } from "../api";
import type { Torrent, WatchEvent, WatchListResponse, WatchWork } from "../types";
import { bytes, compactDateTime, dateTime, relative } from "../format";
import { useToast } from "../ui";
import { VersionsModal } from "./VersionsModal";

type Tab = "updates" | "all" | "read";

function eventText(e: WatchEvent): string {
  if (e.kind === "new_relation") {
    return `已有版本出现新来源：${e.source_name || "来源 #" + (e.source_id ?? "?")}`;
  }
  return `新增版本：${bytes(e.size_bytes)}${e.size_conflict ? "（来源体积证据冲突）" : ""}`;
}

function eventDetail(e: WatchEvent): string {
  const parts = [
    e.kind_label || (e.kind === "new_relation" ? "新来源" : "新版本"),
    compactDateTime(e.at),
    e.infohash ? `hash ${e.infohash.slice(0, 12)}…` : "",
    e.size_bytes ? bytes(e.size_bytes) : "",
    e.source_name || (e.source_id ? `来源 #${e.source_id}` : ""),
    e.kind === "new_relation" ? "原版本新增来源关系（不是新 hash）" : "首次入库的新 hash",
    e.code_downloaded ? "作品已有下载记录" : e.downloaded ? "该版本已下载/在任务中" : "",
    e.source_enabled === false ? "来源已禁用，仅保留历史记录，不是发送候选" : "",
    e.not_send_candidate_reason || "",
  ];
  return parts.filter(Boolean).join(" · ");
}

export function WatchlistPage({
  active,
  blur,
  onDownload,
  busy,
  onGoFeed,
  onFollowChanged,
}: {
  active: boolean;
  blur: boolean;
  onDownload: (item: Torrent, opts?: { source_id?: number; evidence_rev?: string }) => Promise<boolean | import("../downloadErrors").SendOutcome>;
  busy: Set<string>;
  onGoFeed: () => void;
  onFollowChanged?: () => void;
}) {
  const toast = useToast();
  const [tab, setTab] = useState<Tab>("updates");
  const [q, setQ] = useState("");
  const [sort, setSort] = useState("updated");
  const [data, setData] = useState<WatchListResponse | null>(null);
  const [items, setItems] = useState<WatchWork[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [stale, setStale] = useState(false);
  const [more, setMore] = useState(false);
  const [expanded, setExpanded] = useState<string>("");
  const [events, setEvents] = useState<Record<string, WatchEvent[]>>({});
  const [undo, setUndo] = useState<{ code_key: string; undo_token: string } | null>(null);
  const [versions, setVersions] = useState<WatchWork | null>(null);
  const seq = useRef(0);
  const limit = 12;

  const load = useCallback(
    async (offset = 0, keepLoaded = false) => {
      const id = ++seq.current;
      setLoading(true);
      setError("");
      try {
        const out = await api.watchlist({ tab, q: q.trim(), sort, limit, offset });
        if (id !== seq.current) return;
        setData(out);
        setItems((prev) => {
          if (offset !== 0) return [...prev, ...out.items];
          if (!keepLoaded || prev.length <= limit) return out.items;
          // Low-frequency refresh keeps already-loaded pages: replace the first
          // page in place and retain later items whose code is not in it.
          const fresh = new Set(out.items.map((i) => i.code_key));
          return [...out.items, ...prev.slice(limit).filter((i) => !fresh.has(i.code_key))];
        });
        setStale(false);
      } catch (err) {
        if (id !== seq.current) return;
        setError((err as Error).message);
        setStale(true);
      } finally {
        if (id === seq.current) setLoading(false);
      }
    },
    [tab, q, sort],
  );

  useEffect(() => {
    if (!active) return;
    void load(0);
  }, [active, load]);

  // 低频自动刷新：只在页面可见且本标签激活时刷新，失败保留上次成功数据与时间。
  useEffect(() => {
    if (!active) return;
    const timer = window.setInterval(() => {
      if (document.visibilityState === "visible" && !loading) void load(0, true);
    }, 90000);
    return () => window.clearInterval(timer);
  }, [active, load, loading]);

  const openEvents = async (work: WatchWork) => {
    const key = work.code_key;
    if (expanded === key) {
      setExpanded("");
      return;
    }
    setExpanded(key);
    try {
      const out = await api.watchItem(key);
      setEvents((prev) => ({ ...prev, [key]: out.events }));
    } catch (err) {
      toast("err", (err as Error).message);
    }
  };

  const markRead = async (work: WatchWork) => {
    try {
      // Use the server snapshot; when events are expanded mark exactly the
      // unread events the user can see in the panel. Never guess by timestamp.
      const shown = expanded === work.code_key && events[work.code_key]?.length ? events[work.code_key] : null;
      const out = shown ? { events: shown } : await api.watchItem(work.code_key);
      const unreadEvents = out.events.filter((e) => !e.read && e.key);
      const unread = unreadEvents.map((e) => ({ key: e.key, at: e.at }));
      if (!unread.length) {
        toast("info", "这个作品没有未读更新");
        return;
      }
      const times = unreadEvents.map((e) => e.at);
      const range = `${compactDateTime(Math.min(...times))} – ${compactDateTime(Math.max(...times))}`;
      if (!window.confirm(`将把 ${unread.length} 个未读事件标为已阅（${range}）。
这是固定快照；之后新增的事件仍会保持未读。`)) return;
      const res = await api.watchMarkRead(work.code_key, unread);
      setUndo({ code_key: work.code_key, undo_token: res.undo_token });
      const markedKeys = new Set(unread.map((e) => e.key));
      setEvents((prev) => prev[work.code_key]
        ? { ...prev, [work.code_key]: prev[work.code_key].map((e) => (markedKeys.has(e.key) ? { ...e, read: true } : e)) }
        : prev);
      toast("ok", `已将 ${res.marked ?? unread.length} 个事件标为已阅；之后的新事件仍会提醒`);
      await load(0, true);
      onFollowChanged?.();
    } catch (err) {
      toast("err", (err as Error).message);
    }
  };

  const undoRead = async () => {
    if (!undo) return;
    try {
      await api.watchUndoRead(undo.code_key, undo.undo_token);
      setUndo(null);
      toast("ok", "已恢复之前的已阅状态");
      await load(0, true);
      onFollowChanged?.();
    } catch (err) {
      toast("err", (err as Error).message);
    }
  };

  const unfollow = async (work: WatchWork) => {
    if (!window.confirm(`取消关注 ${work.code}？
历史版本、已下载记录和发送记录都会保留；不会自动下载或删除任何内容。`)) return;
    try {
      await api.watchUnfollow(work.code_key);
      toast("ok", "已取消关注；历史与下载记录保留");
      await load(0);
      onFollowChanged?.();
    } catch (err) {
      toast("err", (err as Error).message);
    }
  };

  const summary = data?.summary;
  return (
    <div className="page watch-page">
      <div className="watch-head">
        <div>
          <h1>我的关注</h1>
          <p className="muted small">
            按番号关注作品。新版本 / 已有版本的新来源进入收件箱；只做发现，不会自动下载。
            {summary ? ` 当前未读 ${summary.events} 个事件（${summary.works} 个作品）。` : ""}
          </p>
        </div>
        <div className="watch-tabs" role="tablist" aria-label="关注筛选">
          <button type="button" role="tab" aria-selected={tab === "updates"} className={tab === "updates" ? "active" : ""} onClick={() => setTab("updates")}>
            有更新{summary ? ` ${summary.works}` : ""}
          </button>
          <button type="button" role="tab" aria-selected={tab === "all"} className={tab === "all" ? "active" : ""} onClick={() => setTab("all")}>
            全部关注
          </button>
          <button type="button" role="tab" aria-selected={tab === "read"} className={tab === "read" ? "active" : ""} onClick={() => setTab("read")}>
            已阅
          </button>
        </div>
      </div>

      <div className="watch-tools">
        <input
          type="search"
          className="watch-search"
          placeholder="搜索番号或标题…"
          value={q}
          onChange={(e) => setQ(e.target.value)}
          aria-label="搜索关注的作品"
        />
        <select value={sort} onChange={(e) => setSort(e.target.value)} aria-label="排序">
          <option value="updated">最近更新</option>
          <option value="followed">关注时间</option>
        </select>
        <button type="button" className="ghost-btn" onClick={() => void load(0)} disabled={loading}>
          {loading ? "刷新中…" : "刷新"}
        </button>
        {undo ? (
          <button type="button" className="ghost-btn" onClick={() => void undoRead()}>
            撤销已阅
          </button>
        ) : null}
      </div>

      {error ? (
        <p className="error" role="alert">
          加载失败：{error}
          {stale && data ? "（当前显示上次成功数据）" : ""}
        </p>
      ) : null}

      {!items.length && !loading && !error ? (
        <div className="empty-state">
          <p>{tab === "updates" ? "暂无未读更新。" : tab === "read" ? "暂无已阅作品。" : "还没有关注任何作品。"}</p>
          <p className="muted small">在种子库卡片或版本面板点「☆ 关注」即可加入；关注只按可靠番号，不按标题合并。</p>
          <button type="button" className="primary-btn" onClick={onGoFeed}>
            去种子库关注作品
          </button>
        </div>
      ) : null}

      <div className="watch-list">
        {items.map((work) => (
          <article key={work.code_key} className="watch-card">
            <div className="watch-cover">
              {work.cover_path ? (
                <img
                  src={asset(work.cover_path.startsWith("covers/") ? work.cover_path : "covers/" + work.cover_path)}
                  alt=""
                  loading="lazy"
                  style={blur ? { filter: "blur(14px)" } : undefined}
                />
              ) : (
                <div className="cover-empty"><span className="cover-empty-text">{work.missing ? "记录已清理" : "无封面"}</span></div>
              )}
            </div>
            <div className="watch-main">
              <div className="watch-title-row">
                <button type="button" className="link-btn watch-code" onClick={() => setVersions(work)}>
                  {work.code || work.code_key}
                </button>
                {work.unread_count > 0 ? <span className="chip badge-new">未读 {work.unread_count}</span> : <span className="chip">已阅</span>}
                {work.code_downloaded ? <span className="chip">已有下载记录</span> : null}
                {work.no_source ? <span className="chip">当前无启用来源</span> : null}
                {work.missing ? <span className="chip">仅关注记录</span> : null}
              </div>
              <h3 title={work.title_zh || work.title} onClick={() => setVersions(work)}>
                {work.title_zh || work.title}
              </h3>
              {work.title_zh && (work.title_original || work.title) && work.title_zh !== (work.title_original || work.title) ? (
                <p className="muted small watch-title-original">原标题：{work.title_original || work.title}</p>
              ) : null}
              <p className="muted small">
                关注于 {dateTime(work.followed_at)} · {work.version_count} 个版本事件 · {work.event_count} 条事件
              </p>
              {work.latest_event ? (
                <p className="watch-latest">
                  最近更新：{eventText(work.latest_event)} · {relative(work.latest_event.at)}
                  {work.unread_count ? `（未读：新增版本 ${work.unread_versions} · 新来源 ${work.unread_relations}）` : ""}
                </p>
              ) : (
                <p className="muted small">暂无已入库的版本/来源事件。</p>
              )}
              <div className="watch-actions">
                <button type="button" className="ghost-btn" onClick={() => setVersions(work)}>
                  查看版本
                </button>
                <button type="button" className="ghost-btn" onClick={() => void openEvents(work)} aria-expanded={expanded === work.code_key}>
                  {expanded === work.code_key ? "收起事件" : "展开事件"}
                </button>
                {work.unread_count > 0 ? (
                  <button type="button" className="ghost-btn" onClick={() => void markRead(work)}>
                    {expanded === work.code_key ? "标为已阅（本次事件）" : "全部标为已阅"}
                  </button>
                ) : null}
                <button type="button" className="ghost-btn danger" onClick={() => void unfollow(work)}>
                  取消关注
                </button>
              </div>
              {expanded === work.code_key ? (
                <ul className="watch-events">
                  {(events[work.code_key] ?? []).map((e) => (
                    <li key={e.key} className={e.read ? "read" : "unread"}>
                      <span className="watch-event-kind">{e.kind_label}</span>
                      <span>{eventDetail(e)}</span>
                      {e.read ? null : <span className="chip badge-new">未读</span>}
                    </li>
                  ))}
                  {!(events[work.code_key] ?? []).length ? <li className="muted">没有保存的事件记录（可能超出保留期）。</li> : null}
                </ul>
              ) : null}
            </div>
          </article>
        ))}
      </div>

      {items.length > 0 && data && items.length < data.total ? (
        <div className="watch-more">
          <button type="button" className="ghost-btn" disabled={more} onClick={async () => {
            setMore(true);
            try { await load(items.length); } finally { setMore(false); }
          }}>
            {more ? "加载中…" : `加载更多（${data.total - items.length}）`}
          </button>
        </div>
      ) : null}

      {versions ? (
        <VersionsModal
          codeKey={versions.code_key}
          current=""
          onClose={() => setVersions(null)}
          onDownload={onDownload}
          busy={busy}
        />
      ) : null}
    </div>
  );
}

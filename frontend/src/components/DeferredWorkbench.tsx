import { useEffect, useMemo, useState } from "react";
import { api } from "../api";
import { bytes, dateTime } from "../format";
import type { DeferredItem, DeferredStats, WorkConfirmResponse, WorkPreviewResponse } from "../types";

export type DeferredStatusFilter =
  | ""
  | "authorized_waiting"
  | "review_required"
  | "archived_terminal"
  | "sent_all"
  | "archived"
  | "sent";

type Props = {
  items: DeferredItem[];
  stats: DeferredStats | null;
  total: number;
  offset: number;
  limit: number;
  hasMore: boolean;
  status: DeferredStatusFilter;
  query: string;
  sort: string;
  loading: boolean;
  error: string;
  lastGoodAt: number;
  stale: boolean;
  pending: Set<string>;
  onStatus: (status: DeferredStatusFilter) => void;
  onQuery: (query: string) => void;
  onSort: (sort: string) => void;
  onPage: (offset: number) => void;
  onRefresh: () => void;
  onRetry: (item: DeferredItem) => void;
  onCancel: (item: DeferredItem) => void;
  onGoFeed?: () => void;
};

const STATUS_LABELS: Record<string, string> = {
  authorized_waiting: "已授权等待",
  waiting: "已授权等待",
  review_required: "需确认",
  archived: "已归档",
  sent: "已发送",
  confirmed_present: "已存在于 qB",
  cancelled: "已取消",
  expired: "已过期",
};

const TAB_LABELS: Record<string, string> = {
  "": "全部",
  authorized_waiting: "已授权等待",
  review_required: "需确认",
  archived_terminal: "已归档或已终止",
  sent_all: "已发送",
};

const CONCLUSION_LABELS: Record<string, string> = {
  ready: "候选已就绪",
  no_live_candidate: "候选实测做种不足",
  no_candidate: "没有可用候选",
  no_enabled_source: "没有启用的采集源",
  already_present: "已有已发送或已存在记录",
  already_authorized: "已有授权等待记录",
  verification_required: "需先只读核对 qBittorrent",
};

function remaining(seconds: number | undefined | null): string {
  if (seconds === undefined || seconds === null) return "—";
  if (seconds <= 0) return "已到期";
  const total = Math.floor(seconds);
  const days = Math.floor(total / 86400);
  const hours = Math.floor((total % 86400) / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const secs = total % 60;
  if (days > 0) return `${days} 天 ${hours} 小时`;
  if (hours > 0) return `${hours} 小时 ${minutes} 分`;
  if (minutes > 0) return `${minutes} 分 ${secs} 秒`;
  return `${secs} 秒`;
}

function statusLabel(item: DeferredItem): string {
  return item.status_label || STATUS_LABELS[item.status] || item.status || "未知";
}

function seedersText(item: DeferredItem): string {
  if (!item.seeders_known) return "做种数未知（tracker 未返回）";
  return `${item.seeders ?? 0} 做种`;
}

function nextText(item: DeferredItem): string {
  if (item.status !== "authorized_waiting" && item.status !== "waiting") return "—";
  const at = item.next_at ? dateTime(item.next_at) : "";
  if (item.next_in === undefined || item.next_in === null) return at || "—";
  if (item.next_in <= 0) return `已到期${at ? `（${at}）` : ""}`;
  return `${remaining(item.next_in)}${at ? `（${at}）` : ""}`;
}

function terminalText(item: DeferredItem): string {
  const at = item.terminal_at ?? item.archived_at ?? item.sent_at ?? null;
  return at ? dateTime(at) : "—";
}

function isActive(item: DeferredItem): boolean {
  return item.status === "authorized_waiting" || item.status === "waiting";
}

function needsReview(item: DeferredItem): boolean {
  if (item.status === "review_required") return true;
  return isActive(item) && Boolean(item.policy_state && item.policy_state !== "authorized");
}

function isUnconfirmedSend(item: DeferredItem): boolean {
  return item.policy_state === "uncertain" || item.terminal_reason === "send_unconfirmed";
}

function batchFailureText(result: {
  ok: boolean;
  error?: string;
  items?: { infohash: string; ok: boolean; error?: string }[];
}): string {
  const failed = (result.items ?? []).filter((item) => !item.ok);
  if (failed.length) {
    return failed
      .map((item) => item.error || `记录 ${item.infohash.slice(0, 12)} 操作失败`)
      .join("；");
  }
  return result.ok ? "" : (result.error || "操作未完成，请刷新后重试");
}

function candidateLine(item: DeferredItem): string {
  if (item.scope === "work_code") {
    return `按番号等待 · 规则 ${item.auth_rule_version || "—"} · 候选源 ${(item.auth_sources ?? []).length} 个 · 实测阈值 ${item.auth_min_seeders ?? "—"}`;
  }
  return "精确版本授权 · 绑定来源、证据版本与 qB 目标，不会换 hash";
}

export function DeferredWorkbench({
  items,
  stats,
  total,
  offset,
  limit,
  hasMore,
  status,
  query,
  sort,
  loading,
  error,
  stale,
  pending,
  onStatus,
  onQuery,
  onSort,
  onPage,
  onRefresh,
  onRetry,
  onCancel,
  onGoFeed,
}: Props) {
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [preview, setPreview] = useState<WorkPreviewResponse | null>(null);
  const [confirmResult, setConfirmResult] = useState<WorkConfirmResponse | null>(null);
  const [busy, setBusy] = useState(false);
  const [actionError, setActionError] = useState("");
  const [narrow, setNarrow] = useState(() =>
    typeof window !== "undefined" && typeof window.matchMedia === "function"
      ? window.matchMedia("(max-width: 640px)").matches
      : false,
  );

  useEffect(() => {
    if (typeof window === "undefined" || typeof window.matchMedia !== "function") return;
    const mq = window.matchMedia("(max-width: 640px)");
    const onChange = () => setNarrow(mq.matches);
    onChange();
    if (typeof mq.addEventListener === "function") mq.addEventListener("change", onChange);
    else if (typeof mq.addListener === "function") mq.addListener(onChange);
    return () => {
      if (typeof mq.removeEventListener === "function") mq.removeEventListener("change", onChange);
      else if (typeof mq.removeListener === "function") mq.removeListener(onChange);
    };
  }, []);

  useEffect(() => {
    setSelected(new Set());
    setPreview(null);
    setConfirmResult(null);
    setActionError("");
  }, [status, offset, query, sort]);

  const counts = stats
    ? {
        "": stats.total ?? (stats.waiting ?? 0) + (stats.review_required ?? stats.review ?? 0) + (stats.archived ?? 0) + (stats.sent ?? 0) + (stats.cancelled ?? 0) + (stats.expired ?? 0),
        authorized_waiting: stats.authorized_waiting ?? stats.waiting ?? 0,
        review_required: stats.review_required ?? stats.review ?? 0,
        archived_terminal: (stats.archived ?? 0) + (stats.cancelled ?? 0) + (stats.expired ?? 0),
        sent_all: (stats.sent ?? 0) + (stats.confirmed_present ?? 0),
      }
    : null;

  const reviewItems = useMemo(
    () => items.filter((item) => needsReview(item) && (item.code || item.code_key)),
    [items],
  );
  const archivedItems = useMemo(() => items.filter((item) => item.status === "archived"), [items]);
  const selectable = status === "review_required" ? reviewItems : status === "archived_terminal" || status === "archived" ? archivedItems : [];

  const toggle = (key: string) => {
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key);
      else if (next.size < 50) next.add(key);
      return next;
    });
  };

  const selectAll = () => {
    if (selected.size >= selectable.length) setSelected(new Set());
    else setSelected(new Set(selectable.slice(0, 50).map((item) => item.infohash)));
  };

  const runPreview = async (codes: string[]) => {
    if (busy || codes.length === 0) return;
    setBusy(true);
    setActionError("");
    setConfirmResult(null);
    try {
      const result = await api.workPreview(codes.slice(0, 50));
      setPreview(result);
    } catch (err) {
      setActionError((err as Error).message || "预览失败");
    } finally {
      setBusy(false);
    }
  };

  const confirmPreview = async () => {
    if (busy || !preview) return;
    const payload = preview.items
      .filter((item) => item.conclusion === "ready" && item.preview_token && item.chosen)
      .map((item) => ({ code: item.code, preview_token: item.preview_token as string }));
    if (payload.length === 0) {
      setActionError("没有可确认的候选，请重新预览");
      return;
    }
    setBusy(true);
    setActionError("");
    try {
      const result = await api.workConfirm(payload);
      setConfirmResult(result);
      setPreview(null);
      onRefresh();
    } catch (err) {
      setActionError((err as Error).message || "确认失败");
    } finally {
      setBusy(false);
    }
  };

  const runArchive = async () => {
    const keys = [...selected].filter((key) => items.some((item) => item.infohash === key && needsReview(item)));
    if (busy || keys.length === 0) return;
    setBusy(true);
    setActionError("");
    try {
      const result = await api.archiveDeferred(keys);
      const failure = batchFailureText(result);
      if (failure) setActionError(failure);
      setSelected(new Set());
      onRefresh();
    } catch (err) {
      setActionError((err as Error).message || "归档失败");
    } finally {
      setBusy(false);
    }
  };

  const runRestore = async () => {
    const keys = [...selected].filter((key) => items.some((item) => item.infohash === key && item.status === "archived"));
    if (busy || keys.length === 0) return;
    setBusy(true);
    setActionError("");
    try {
      const result = await api.restoreDeferred(keys);
      const failure = batchFailureText(result);
      if (failure) setActionError(failure);
      setSelected(new Set());
      onRefresh();
    } catch (err) {
      setActionError((err as Error).message || "恢复失败");
    } finally {
      setBusy(false);
    }
  };

  const pageStart = total === 0 ? 0 : offset + 1;
  const pageEnd = Math.min(offset + items.length, total);

  const controls = (
    <div className="dl-deferred-controls">
      <input
        type="text"
        value={query}
        onChange={(event) => onQuery(event.target.value)}
        placeholder="搜索标题 / 番号 / infohash"
        aria-label="搜索候补记录"
      />
      <select value={sort} onChange={(event) => onSort(event.target.value)} aria-label="候补排序">
        <option value="next_at">下次复检（最近优先）</option>
        <option value="first_at">首次登记（最早优先）</option>
        <option value="last_at">最近检查（最新优先）</option>
        <option value="attempts">复检次数（最多优先）</option>
        <option value="seeders">做种数（最多优先）</option>
      </select>
      <button className="ghost-btn" onClick={onRefresh} disabled={loading}>
        {loading ? "刷新中…" : "刷新候补"}
      </button>
    </div>
  );

  const filters = (
    <div className="dl-filters" role="group" aria-label="候补状态筛选">
      {(["", "authorized_waiting", "review_required", "archived_terminal", "sent_all"] as const).map((key) => (
        <button
          key={key || "all"}
          className={`dl-filter${status === key ? " active" : ""}`}
          aria-pressed={status === key}
          onClick={() => onStatus(key)}
        >
          {TAB_LABELS[key]}
          <span className="cat-count">{counts ? counts[key] ?? "…" : "…"}</span>
        </button>
      ))}
    </div>
  );

  return (
    <section className="deferred-workbench" aria-label="待发送 / 种子候补">
      <header className="deferred-head">
        <div>
          <strong>Suk 待发送（本地候补）</strong>
          <span className="muted small">只有「已授权等待」会在复检达标后自动提交；「需确认」不会自动发送。</span>
        </div>
        <div className="deferred-summary" aria-label="候补全局统计">
          <span>已授权等待 <b>{stats?.authorized_waiting ?? stats?.waiting ?? "…"}</b></span>
          <span>需确认 <b>{stats?.review_required ?? stats?.review ?? "…"}</b></span>
          <span>到期可检查 <b>{stats?.due ?? "…"}</b></span>
        </div>
      </header>

      <details className="deferred-intro">
        <summary>说明 · 账龄分布 · 终止原因</summary>
        <p className="muted small">
          精确版本授权绑定 infohash、来源、证据版本与 qB 目标，不会换 hash；按番号等待只授权番号范围，后台会按本地库候选和实测做种重新选择版本，发送前再次校验。
          「已存在于 qB」不等于下载完成。归档只做软归档，不删除记录。
        </p>
        {stats ? (
          <div className="deferred-history-counts muted small">
            <p>
              账龄：&lt;1 天 <b>{stats.age_buckets?.lt_1d ?? 0}</b> · 1–7 天 <b>{stats.age_buckets?.d1_7 ?? 0}</b> · 8–30 天 <b>{stats.age_buckets?.d8_30 ?? 0}</b> · &gt;30 天 <b>{stats.age_buckets?.gt_30 ?? 0}</b>
              {" "}· 需确认账龄 &lt;1 天 <b>{stats.review_age_buckets?.lt_1d ?? 0}</b> / 1–7 天 <b>{stats.review_age_buckets?.d1_7 ?? 0}</b> / 8–30 天 <b>{stats.review_age_buckets?.d8_30 ?? 0}</b> / &gt;30 天 <b>{stats.review_age_buckets?.gt_30 ?? 0}</b>
            </p>
            <p>
              已归档 <b>{stats.archived ?? 0}</b> · 已发送 <b>{stats.sent}</b> · 已存在于 qB <b>{stats.confirmed_present ?? 0}</b> · 已取消 <b>{stats.cancelled}</b> · 已过期 <b>{stats.expired}</b>
              {stats.by_reason && Object.keys(stats.by_reason).length > 0
                ? ` · 原因：${Object.entries(stats.by_reason).map(([k, v]) => `${k} ${v}`).join(" / ")}`
                : ""}
            </p>
            <p>
              需确认默认 {stats.review_archive_days ?? 30} 天后可软归档（可在设置调整，归档后可恢复）；已归档/已终止记录保留供审计。
            </p>
          </div>
        ) : null}
      </details>

      {stats?.review_required || stats?.review ? (
        <div className="deferred-review-note" role="note">
          需确认 <b>{stats?.review_required ?? stats?.review ?? 0}</b> 条不会自动发送：可查看候选后「按番号等待活跃版本并发送」，或批量软归档。
        </div>
      ) : null}

      {stats && !stats.enabled ? (
        <div className="deferred-banner warn" role="status">
          自动补发已关闭：候补只记录，不会自动复检或发送。可在设置页开启自动补发并启动 worker。
        </div>
      ) : null}
      {stats && stats.enabled && !stats.worker_alive ? (
        <div className="deferred-banner warn" role="status">
          后台 worker 未运行：候补不会自动执行。请检查服务是否以 worker 模式启动（SUK_WORKERS）。
        </div>
      ) : null}
      {stats?.error ? (
        <div className="deferred-banner error" role="alert">
          后台最近一次错误：{stats.error}
        </div>
      ) : null}

      {error ? (
        <div className="feed-error" role="alert">
          <span>{error}（下方保留上次成功获取的候补数据）</span>
          {stale ? <span className="deferred-stale">当前显示上次成功数据</span> : null}
          <button className="ghost-btn" onClick={onRefresh}>
            重试
          </button>
        </div>
      ) : null}

      {narrow ? (
        <details className="deferred-advanced">
          <summary className="muted small">
            搜索与筛选
            {status ? ` · 当前：${TAB_LABELS[status] ?? status}` : ""}
            {query.trim() ? ` · 搜索「${query.trim()}」` : ""}
          </summary>
          {controls}
          {filters}
        </details>
      ) : (
        <>
          {controls}
          {filters}
        </>
      )}

      {selectable.length > 0 ? (
        <div className="deferred-batchbar" role="group" aria-label="批量操作">
          <button className="ghost-btn" onClick={selectAll} disabled={busy}>
            {selected.size >= Math.min(50, selectable.length) && selected.size > 0 ? "取消全选" : "全选本页"}
          </button>
          <span className="muted small">已选 {selected.size} / 最多 50</span>
          {status === "review_required" ? (
            <>
              <button
                className="primary-btn"
                disabled={busy || selected.size === 0}
                onClick={() =>
                  runPreview(
                    reviewItems
                      .filter((item) => selected.has(item.infohash))
                      .map((item) => item.code || item.code_key || "")
                      .filter(Boolean),
                  )
                }
              >
                {busy ? "处理中…" : "预览按番号等待"}
              </button>
              <button className="ghost-btn" disabled={busy || selected.size === 0} onClick={runArchive}>
                批量软归档
              </button>
            </>
          ) : null}
          {status === "archived_terminal" || status === "archived" ? (
            <button className="ghost-btn" disabled={busy || selected.size === 0} onClick={runRestore}>
              恢复所选
            </button>
          ) : null}
        </div>
      ) : null}

      {actionError ? (
        <div className="feed-error" role="alert">
          {actionError}
        </div>
      ) : null}

      {preview ? (
        <div className="deferred-preview" aria-label="按番号等待预览">
          <div className="deferred-preview-head">
            <strong>按番号等待预览（{preview.total} 个番号）</strong>
            <span className="muted small">确认后后台可能选择与预览不同的来源或版本（更大体积 / 更多实测做种）；发送前会再次校验并拒绝变化。</span>
            <button className="ghost-btn" onClick={() => setPreview(null)} disabled={busy}>
              关闭预览
            </button>
          </div>
          <div className="deferred-preview-items">
            {preview.items.map((item) => (
              <article className="deferred-preview-item" key={item.code_key || item.code}>
                <div>
                  <b>{item.code || item.code_key}</b>{" "}
                  <span className={`deferred-badge conclusion-${item.conclusion}`}>
                    {item.conclusion_label || CONCLUSION_LABELS[item.conclusion] || item.conclusion}
                  </span>
                </div>
                {item.chosen ? (
                  <div className="small">
                    预计选择：{item.chosen.title_zh || item.chosen.title || item.chosen.infohash.slice(0, 12)} · {bytes(item.chosen.size_bytes ?? 0)} · 实测 {item.chosen.seeders ?? "未知"} 做种 · 来源 #{item.chosen.source_id}
                    {item.chosen.title_zh && item.chosen.title && item.chosen.title_zh !== item.chosen.title ? (
                      <span className="muted"> · 原标题：{item.chosen.title}</span>
                    ) : null}
                  </div>
                ) : null}
                {item.candidates && item.candidates.length > 0 ? (
                  <details className="deferred-facts-wrap">
                    <summary>候选 {item.candidates.length} 个 · 已探测 {item.probed ?? 0} 个</summary>
                    <ul className="deferred-candidate-list">
                      {item.candidates.slice(0, 12).map((cand) => {
                        const isChosen = Boolean(item.chosen && item.chosen.infohash === cand.infohash
                          && Number(item.chosen.source_id) === Number(cand.source_id));
                        return (
                        <li key={`${cand.source_id}-${cand.infohash}`}>
                          <span>{cand.title_zh || cand.title || cand.infohash.slice(0, 12)}</span>
                          {cand.title_zh && cand.title && cand.title_zh !== cand.title ? (
                            <span className="muted small deferred-title-original">原标题：{cand.title}</span>
                          ) : null}
                          <span className="muted small"> {bytes(cand.size_bytes ?? 0)} · {cand.seeders_known ? `实测 ${cand.seeders ?? 0} 做种` : "实测未知"} · 来源 #{cand.source_id}{isChosen ? " · 预计选择" : (cand.reason_text ? ` · ${cand.reason_text}` : "")}</span>
                        </li>
                        );
                      })}
                    </ul>
                  </details>
                ) : null}
              </article>
            ))}
          </div>
          <div className="deferred-preview-actions">
            <button
              className="primary-btn"
              onClick={confirmPreview}
              disabled={busy || !preview.items.some((item) => item.conclusion === "ready" && item.preview_token)}
            >
              {busy ? "确认中…" : "确认按番号等待并发送"}
            </button>
            <span className="muted small">只确认候选已就绪的番号；没有候选的不会提交授权。</span>
          </div>
        </div>
      ) : null}

      {confirmResult ? (
        <div className="deferred-confirm-result" role="status">
          <strong>确认结果：成功 {confirmResult.ok_count} · 失败 {confirmResult.failed_count}</strong>
          <ul>
            {confirmResult.items.map((item) => (
              <li key={item.code_key || item.code} className={item.ok ? "ok" : "error"}>
                {item.code || item.code_key}：{item.ok ? "已授权等待" : item.error || "未确认"}
              </li>
            ))}
          </ul>
          <button className="ghost-btn" onClick={() => setConfirmResult(null)}>
            关闭
          </button>
        </div>
      ) : null}

      {loading && items.length === 0 ? (
        <div className="empty-state">
          <p>读取候补记录…</p>
        </div>
      ) : null}

      {!loading && items.length === 0 && !error ? (
        <div className="empty-state">
          {query.trim() ? (
            <>
              <p>没有匹配「{query.trim()}」的候补记录</p>
              <p className="muted small">可以清空搜索，或切换状态查看其他记录。</p>
              <button className="ghost-btn" onClick={() => onQuery("")}>
                清空搜索
              </button>
            </>
          ) : (
            <>
              <p>没有{TAB_LABELS[status] ? `「${TAB_LABELS[status]}」的` : "候补"}记录</p>
              <p className="muted small">在种子库点「下载」时，如果做种未确认会登记到候补；只有明确授权的记录才会自动发送。</p>
            </>
          )}
        </div>
      ) : null}

      {items.length > 0 ? (
        <>
          <div className="deferred-pageinfo muted small">
            {total > limit ? `第 ${pageStart}–${pageEnd} 条，共 ${total} 条匹配记录` : `共 ${total} 条匹配记录`}
            {query.trim() ? ` · 搜索「${query.trim()}」` : ""}
          </div>
          <div className="deferred-rows">
            {items.map((item) => {
              const busyRow = pending.has(item.infohash);
              const review = needsReview(item);
              const active = isActive(item);
              const canRetry = Boolean(item.retry_allowed && item.retry_action);
              const retryLabel = item.checking ? "检查中…" : item.retry_action === "requeue" ? "重新选择来源" : "安排复检";
              const canSelect = selectable.some((entry) => entry.infohash === item.infohash);
              return (
                <article className="deferred-row" key={item.infohash}>
                  {canSelect ? (
                    <input
                      type="checkbox"
                      className="deferred-check"
                      aria-label={`选择 ${item.code || item.infohash.slice(0, 8)}`}
                      checked={selected.has(item.infohash)}
                      onChange={() => toggle(item.infohash)}
                    />
                  ) : null}
                  <div className="deferred-main">
                    <div className="deferred-title-row">
                      <span className="deferred-title">{item.title_zh || item.title || item.code || item.infohash.slice(0, 12)}</span>
                      <span className={`deferred-badge status-${item.status}`}>{statusLabel(item)}</span>
                      <span className="deferred-badge scope">{item.scope === "work_code" ? "按番号" : "精确版本"}</span>
                      {item.title_zh && (item.title_original || item.title) && item.title_zh !== (item.title_original || item.title) ? (
                        <span className="muted small deferred-title-original">原标题：{item.title_original || item.title}</span>
                      ) : null}
                    </div>
                    <div className="muted small deferred-sub">
                      {item.code ? `${item.code} · ` : ""}
                      {bytes(item.size_bytes ?? 0)} · {seedersText(item)}
                      {item.attempts ? ` · 已复检 ${item.attempts} 次` : " · 尚未复检"}
                      {active ? ` · 下次复检 ${nextText(item)}` : ""}
                    </div>
                    <div className="muted small deferred-scope">{candidateLine(item)}</div>
                    {review ? (
                      <div className="deferred-reason small">
                        {isUnconfirmedSend(item)
                          ? "需确认：发送结果未确认，不能自动发送或重新登记；请先只读核对 qBittorrent 后人工处理。"
                          : "需确认：不会自动发送。可查看候选后按番号等待，或软归档；精确版本请回种子库重新选择来源与版本。"}
                      </div>
                    ) : null}
                    {item.status_hint && !review ? <div className="deferred-hint small">{item.status_hint}</div> : null}
                    <details className="deferred-facts-wrap">
                      <summary>授权详情 · 时间 · 次数</summary>
                      <dl className="deferred-facts">
                        <div>
                          <dt>首次登记</dt>
                          <dd>{item.first_at ? dateTime(item.first_at) : "尚无记录"}</dd>
                        </div>
                        <div>
                          <dt>最近检查</dt>
                          <dd>{item.last_check_at ? dateTime(item.last_check_at) : "尚无记录"}</dd>
                        </div>
                        <div>
                          <dt>复检次数</dt>
                          <dd>{item.attempts ?? 0}</dd>
                        </div>
                        <div>
                          <dt>{active ? "最近结果时间" : "终态时间"}</dt>
                          <dd>{active ? (item.last_at ? dateTime(item.last_at) : "尚无记录") : terminalText(item)}</dd>
                        </div>
                        <div>
                          <dt>自动执行</dt>
                          <dd>{review ? "未授权（需确认）" : item.auto_execute ? "已开启" : "未运行"}</dd>
                        </div>
                        <div>
                          <dt>授权到期</dt>
                          <dd>{item.auth_expires_at ? dateTime(item.auth_expires_at) : "—"}</dd>
                        </div>
                        <div>
                          <dt>已选版本</dt>
                          <dd>{item.selected_hash ? item.selected_hash.slice(0, 12) : "尚未选择"}{item.selected_source_id ? ` · 来源 #${item.selected_source_id}` : ""}</dd>
                        </div>
                        <div>
                          <dt>终止 / 归档原因</dt>
                          <dd>{item.terminal_reason || item.archive_reason || "—"}</dd>
                        </div>
                      </dl>
                    </details>
                    {item.error ? (
                      <div className={active ? "deferred-error" : "deferred-note"}>
                        <span>{item.error}</span>
                        {item.last_advice ? <span className="deferred-advice">建议：{item.last_advice}</span> : null}
                      </div>
                    ) : null}
                    {!canRetry && item.retry_reason ? (
                      <div className="deferred-reason small">{item.retry_reason}</div>
                    ) : null}
                  </div>
                  <div className="deferred-actions">
                    {item.status === "sent" || item.status === "confirmed_present" ? (
                      <span className="muted small">已确认存在于 qB（不等于下载完成），不会重复提交；下载进度请在只读任务页或 qB 中查看。</span>
                    ) : (
                      <>
                        {review && onGoFeed ? (
                          <button className="ghost-btn" onClick={onGoFeed}>
                            在种子库查看版本
                          </button>
                        ) : null}
                        {review && (item.code || item.code_key) ? (
                          <button
                            className="ghost-btn"
                            onClick={() => runPreview([item.code || item.code_key || ""])}
                            disabled={busy}
                          >
                            预览按番号等待
                          </button>
                        ) : null}
                        {item.status === "archived" ? (
                          <button className="ghost-btn" onClick={() => { setSelected(new Set([item.infohash])); }} disabled={busy}>
                            选中以恢复
                          </button>
                        ) : null}
                        {active || item.status === "cancelled" || item.status === "expired" ? (
                          <button
                            className="ghost-btn"
                            onClick={() => onRetry(item)}
                            disabled={busyRow || !canRetry}
                            title={!canRetry ? (item.retry_reason ?? "当前不可操作") : undefined}
                          >
                            {busyRow ? "提交中…" : retryLabel}
                          </button>
                        ) : null}
                        {active && !isUnconfirmedSend(item) ? (
                          <button
                            className="ghost-btn danger"
                            onClick={() => onCancel(item)}
                            disabled={busyRow}
                            title="取消后不会自动发送；若已确认存在于 qB 则不可取消"
                          >
                            取消候补
                          </button>
                        ) : null}
                      </>
                    )}
                  </div>
                </article>
              );
            })}
          </div>
          {total > limit ? (
            <div className="deferred-pager">
              <button className="ghost-btn" onClick={() => onPage(Math.max(0, offset - limit))} disabled={offset === 0 || loading}>
                上一页
              </button>
              <span className="muted small">第 {Math.floor(offset / limit) + 1} / {Math.max(1, Math.ceil(total / limit))} 页</span>
              <button className="ghost-btn" onClick={() => onPage(offset + limit)} disabled={!hasMore || loading}>
                下一页
              </button>
            </div>
          ) : null}
        </>
      ) : null}
    </section>
  );
}

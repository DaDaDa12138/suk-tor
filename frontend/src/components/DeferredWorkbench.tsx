import { useEffect, useState } from "react";
import { bytes, dateTime } from "../format";
import type { DeferredItem, DeferredStats } from "../types";

export type DeferredStatusFilter = "" | "waiting" | "sent" | "cancelled" | "expired";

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
  waiting: "等待复检",
  sent: "已确认在 qB",
  cancelled: "已取消",
  expired: "已过期",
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
  if (item.status !== "waiting") return "—";
  const at = item.next_at ? dateTime(item.next_at) : "";
  if (item.next_in === undefined || item.next_in === null) return at || "—";
  if (item.next_in <= 0) return `已到期${at ? `（${at}）` : ""}`;
  return `${remaining(item.next_in)}${at ? `（${at}）` : ""}`;
}

function terminalText(item: DeferredItem): string {
  const at = item.terminal_at ?? item.sent_at ?? null;
  return at ? dateTime(at) : "—";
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
  const counts = stats
    ? {
        "": stats.waiting + stats.sent + stats.cancelled + stats.expired,
        waiting: stats.waiting,
        sent: stats.sent,
        cancelled: stats.cancelled,
        expired: stats.expired,
      }
    : null;
  const reviewCount = stats?.review ?? 0;
  const authorizedWaiting = stats ? Math.max(0, stats.waiting - reviewCount) : null;
  const pageStart = total === 0 ? 0 : offset + 1;
  const pageEnd = Math.min(offset + items.length, total);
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
      {([
        ["", "全部"],
        ["waiting", "等待复检"],
        ["sent", "已确认在 qB"],
        ["cancelled", "已取消"],
        ["expired", "已过期"],
      ] as const).map(([key, label]) => (
        <button
          key={key || "all"}
          className={`dl-filter${status === key ? " active" : ""}`}
          aria-pressed={status === key}
          onClick={() => onStatus(key)}
        >
          {label}
          <span className="cat-count">{counts ? counts[key] : "…"}</span>
        </button>
      ))}
    </div>
  );

  return (
    <section className="deferred-workbench" aria-label="待发送 / 种子候补">
      <header className="deferred-head">
        <div>
          <strong>Suk 待发送（本地候补）</strong>
          <span className="muted small">本地候补不占 qB；只有明确授权的记录会在复检达标后自动提交。</span>
        </div>
        <div className="deferred-summary" aria-label="候补全局统计">
          <span>已授权等待 <b>{authorizedWaiting ?? "…"}</b></span>
          <span>需复核 <b>{stats?.review ?? "…"}</b></span>
          <span>到期可检查 <b>{stats?.due ?? "…"}</b></span>
        </div>
      </header>

      <details className="deferred-intro">
        <summary>说明与历史计数</summary>
        <p className="muted small">
          本地发送意向，不占 qB 队列；只有明确授权的候补才会在复检达标后自动提交到 qB。
          「已确认存在于 qB」不等于下载完成，下载进度请看只读任务页或 qB。
        </p>
        <p className="muted small deferred-history-counts">
          历史计数：已送入 <b>{stats?.sent ?? "…"}</b> · 已取消 <b>{stats?.cancelled ?? "…"}</b> · 已过期 <b>{stats?.expired ?? "…"}</b>
        </p>
      </details>

      <div className="deferred-review-note" role="note">
        需复核 <b>{stats?.review ?? 0}</b> 条不会自动发送；需在种子库查看版本、重新选择来源并明确授权。
      </div>

      {stats && !stats.enabled ? (
        <div className="deferred-banner warn" role="status">
          自动补发已关闭：候补只记录，不会自动复检或发送。可在设置页开启自动补发并启动 worker。
        </div>
      ) : null}
      {stats && stats.enabled && !stats.worker_alive ? (
        <div className="deferred-banner warn" role="status">
          后台 worker 未运行：候补不会自动执行。请检查服务是否以 worker 模式启动（SUK_WORKERS）；手动「安排复检」当前也不可用。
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
            {status ? ` · 当前：${STATUS_LABELS[status] ?? status}` : ""}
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
              <p>没有{status ? `「${STATUS_LABELS[status] ?? status}」的` : "候补"}记录</p>
              <p className="muted small">
                在种子库点「下载」时，如果做种未确认会登记到待发送 / 种子候补；只有明确授权的记录才会自动发送。
              </p>
            </>
          )}
        </div>
      ) : null}

      {items.length > 0 ? (
        <>
          <div className="deferred-pageinfo muted small">
            {total > limit
              ? `第 ${pageStart}–${pageEnd} 条，共 ${total} 条匹配记录`
              : `共 ${total} 条匹配记录`}
            {query.trim() ? ` · 搜索「${query.trim()}」` : ""}
          </div>
          <div className="deferred-rows">
            {items.map((item) => {
              const busy = pending.has(item.infohash);
              const canRetry = Boolean(item.retry_allowed && item.retry_action);
              const retryLabel = item.checking
                ? "检查中…"
                : item.retry_action === "requeue"
                  ? "重新选择来源"
                  : "安排复检";
              const showCancel = item.status === "waiting";
              const needsReview = item.status === "waiting" && Boolean(item.policy_state && item.policy_state !== "authorized");
              return (
                <article className="deferred-row" key={item.infohash}>
                  <div className="deferred-main">
                    <div className="deferred-title-row">
                      <span className="deferred-title">
                        {item.title || item.code || item.infohash.slice(0, 12)}
                      </span>
                      <span className={`deferred-badge status-${item.status}`}>{statusLabel(item)}</span>
                      {item.status === "waiting" && item.policy_state && item.policy_state !== "authorized" ? (
                        <span className="deferred-badge policy-review">需复核</span>
                      ) : null}
                    </div>
                    <div className="muted small deferred-sub">
                      {item.code ? `${item.code} · ` : ""}
                      {bytes(item.size_bytes ?? 0)} · {seedersText(item)}
                      {item.attempts ? ` · 已复检 ${item.attempts} 次` : " · 尚未复检"}
                      {item.status === "waiting"
                        ? needsReview
                          ? " · 需复核，不会自动发送"
                          : ` · 下次复检 ${nextText(item)}`
                        : ""}
                    </div>
                    {needsReview ? (
                      <div className="deferred-reason small">
                        需复核：不会自动发送，也没有自动复检倒计时；请在种子库核对版本并选择来源。
                      </div>
                    ) : null}
                    {item.status_hint && !needsReview ? <div className="deferred-hint small">{item.status_hint}</div> : null}
                    <details className="deferred-facts-wrap">
                      <summary>{needsReview ? "复检时间 · 次数 · 授权状态" : "复检时间 · 次数 · 自动执行"}</summary>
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
                        <dt>{item.status === "waiting" ? "最近结果时间" : "终态时间"}</dt>
                        <dd>{item.status === "waiting" ? (item.last_at ? dateTime(item.last_at) : "尚无记录") : terminalText(item)}</dd>
                      </div>
                      <div>
                        <dt>自动执行</dt>
                        <dd>{needsReview ? "未授权（需复核）" : item.auto_execute ? "已开启" : "未运行"}</dd>
                      </div>
                      </dl>
                    </details>
                    {item.error ? (
                      item.status === "waiting" ? (
                        <div className="deferred-error">
                          <span>{item.error}</span>
                          {item.last_advice ? <span className="deferred-advice">建议：{item.last_advice}</span> : null}
                        </div>
                      ) : (
                        <div className="deferred-note">{item.error}</div>
                      )
                    ) : null}
                    {!canRetry && item.retry_reason ? (
                      <div className="deferred-reason small">{item.retry_reason}</div>
                    ) : null}
                  </div>
                  <div className="deferred-actions">
                    {item.status === "sent" ? (
                      <span className="muted small">已确认存在于 qB（不等于下载完成），不能重试或取消；下载进度请在只读任务页或 qB 中查看。</span>
                    ) : (
                      <>
                        {needsReview && onGoFeed ? (
                          <button className="ghost-btn" onClick={onGoFeed}>
                            在种子库查看版本
                          </button>
                        ) : null}
                        {item.status === "waiting" || item.status === "cancelled" || item.status === "expired" ? (
                          <button
                            className="ghost-btn"
                            onClick={() => onRetry(item)}
                            disabled={busy || !canRetry}
                            title={!canRetry ? (item.retry_reason ?? "当前不可操作") : undefined}
                          >
                            {busy ? "提交中…" : retryLabel}
                          </button>
                        ) : null}
                        {showCancel ? (
                          <button
                            className="ghost-btn danger"
                            onClick={() => onCancel(item)}
                            disabled={busy}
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
              <button
                className="ghost-btn"
                onClick={() => onPage(Math.max(0, offset - limit))}
                disabled={offset === 0 || loading}
              >
                上一页
              </button>
              <span className="muted small">
                第 {Math.floor(offset / limit) + 1} / {Math.max(1, Math.ceil(total / limit))} 页
              </span>
              <button
                className="ghost-btn"
                onClick={() => onPage(offset + limit)}
                disabled={!hasMore || loading}
              >
                下一页
              </button>
            </div>
          ) : null}
        </>
      ) : null}
    </section>
  );
}
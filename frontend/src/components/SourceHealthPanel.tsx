import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../api";
import { dateTime } from "../format";
import { Modal, Spinner, useToast } from "../ui";
import type { SourceHealthItem, SourceHealthSnapshot } from "../types";

const AUTO_REFRESH_MS = 30_000;
const FAST_POLL_MS = 2_000;

/** 剩余秒数只用于「退避/间隔还有多久」，不拿来推断上次运行时间。 */
function remaining(seconds: number | null | undefined): string {
  const value = Math.max(0, Math.round(seconds ?? 0));
  if (value < 60) return `${value} 秒`;
  const minutes = Math.floor(value / 60);
  if (minutes < 60) {
    const rest = value % 60;
    return rest ? `${minutes} 分 ${rest} 秒` : `${minutes} 分钟`;
  }
  const hours = Math.floor(minutes / 60);
  const rest = minutes % 60;
  return rest ? `${hours} 小时 ${rest} 分` : `${hours} 小时`;
}

function lastResultText(item: SourceHealthItem): string {
  if (item.last_result === "failed") return "失败";
  if (item.last_result === "partial") return "部分失败（已保留成功条目）";
  if (item.last_result === "ok") return "成功";
  return "尚无记录";
}

function nextRunText(item: SourceHealthItem, workerAlive: boolean): string {
  if (!item.enabled) return "已禁用";
  if (item.status === "running") return "正在抓取";
  if (!workerAlive) return "未知（采集循环未运行）";
  if (!item.next_run_at) return "未知";
  return dateTime(item.next_run_at);
}

function countText(value: number | null): string {
  return value === null || value === undefined ? "尚无记录" : `${value} 条`;
}

function statText(stats: Record<string, number> | null | undefined, key: string): string {
  const value = stats?.[key];
  return typeof value === "number" ? String(value) : "—";
}

/** 未知（缺计数）与真实的 0 分开显示；不把缺失写成 0。 */
function numText(value: number | null | undefined, suffix = ""): string {
  return typeof value === "number" ? `${value}${suffix}` : "未知";
}

export function SourceHealthPanel({ onClose }: { onClose: () => void }) {
  const toast = useToast();
  const [data, setData] = useState<SourceHealthSnapshot | null>(null);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [lastGoodAt, setLastGoodAt] = useState<number | null>(null);
  // id -> 点击「立即检查」前看到的 last_attempt_at；等后端写入新的尝试时间后清掉并提示结果。
  const [checking, setChecking] = useState<Record<number, number | null>>({});
  const [pending, setPending] = useState<number[]>([]);
  const aliveRef = useRef(true);
  const inflightRef = useRef(false);
  const checkingRef = useRef<Record<number, number | null>>({});

  useEffect(() => {
    checkingRef.current = checking;
  }, [checking]);

  const settleChecking = useCallback(
    (snapshot: SourceHealthSnapshot) => {
      const current = checkingRef.current;
      const ids = Object.keys(current).map(Number);
      if (!ids.length) return;
      const next = { ...current };
      let changed = false;
      for (const id of ids) {
        const item = snapshot.items.find((row) => row.id === id);
        if (!item) {
          delete next[id];
          changed = true;
          continue;
        }
        if (item.last_attempt_at === null || item.last_attempt_at === current[id]) continue;
        delete next[id];
        changed = true;
        if (item.last_error || item.last_result === "failed") {
          toast("err", `「${item.name}」检查失败：${item.last_error ?? "未知错误"}`);
        } else {
          toast("ok", `「${item.name}」检查完成，新增 ${item.last_new ?? 0} 条`);
        }
      }
      if (changed) {
        checkingRef.current = next;
        setChecking(next);
      }
    },
    [toast],
  );

  const load = useCallback(
    async (manual = false) => {
      if (inflightRef.current) return;
      inflightRef.current = true;
      if (manual) setRefreshing(true);
      try {
        const snapshot = await api.sourceHealth();
        if (!aliveRef.current) return;
        setData(snapshot);
        setLastGoodAt(snapshot.generated_at * 1000);
        setError(null);
        settleChecking(snapshot);
      } catch (err) {
        if (!aliveRef.current) return;
        // 保留上一次成功的数据与时间，只在顶部提示这次刷新失败。
        setError((err as Error).message || "读取采集源状态失败");
      } finally {
        inflightRef.current = false;
        if (aliveRef.current) {
          setLoading(false);
          if (manual) setRefreshing(false);
        }
      }
    },
    [settleChecking],
  );

  useEffect(() => {
    aliveRef.current = true;
    void load();
    const tick = () => {
      if (document.visibilityState === "visible") void load();
    };
    const timer = window.setInterval(tick, AUTO_REFRESH_MS);
    document.addEventListener("visibilitychange", tick);
    return () => {
      aliveRef.current = false;
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", tick);
    };
  }, [load]);

  const running = Boolean(data?.worker.running_source_id || data?.worker.retrying);
  const checkingCount = Object.keys(checking).length;
  useEffect(() => {
    if (!running && checkingCount === 0) return;
    const timer = window.setInterval(() => {
      if (document.visibilityState === "visible") void load();
    }, FAST_POLL_MS);
    return () => window.clearInterval(timer);
  }, [running, checkingCount, load]);

  const retry = async (item: SourceHealthItem) => {
    if (!item.retry_allowed || pending.includes(item.id) || item.status === "running") return;
    if (item.id in checking) return;
    setPending((list) => [...list, item.id]);
    try {
      await api.retrySource(item.id);
      checkingRef.current = { ...checkingRef.current, [item.id]: item.last_attempt_at };
      setChecking(checkingRef.current);
      toast("ok", `已开始检查「${item.name}」`);
      void load();
    } catch (err) {
      toast("err", (err as Error).message || "未能开始检查");
      void load();
    } finally {
      setPending((list) => list.filter((id) => id !== item.id));
    }
  };

  const worker = data?.worker;
  const counts = data?.summary.counts ?? {};
  const healthy = data?.summary.healthy ?? 0;
  const attention = data?.summary.attention ?? 0;
  const cov = data?.coverage;
  const recent = cov?.recent;
  const currentPending = cov?.current;

  return (
    <Modal
      title="采集源状态"
      subtitle="每个订阅源最近一次抓取结果、下次计划与安全重试"
      onClose={onClose}
      wide
      fixed
    >
      <div className="src-health">
        <div className="src-health-head">
          <div className="src-health-stats" aria-label="采集源状态汇总">
            <span className="chip">
              已启用 {data?.summary.enabled ?? 0} / 共 {data?.summary.total ?? 0} 个源
            </span>
            <span className="chip src-chip-ok">正常 {healthy}</span>
            <span className="chip src-chip-warn">需关注 {attention}</span>
            <span className="chip">正在抓取 {counts.running ?? 0}</span>
            {counts.partial ? <span className="chip">部分失败 {counts.partial}</span> : null}
            {counts.auth ? <span className="chip">认证异常 {counts.auth}</span> : null}
            <span className="chip">已禁用 {counts.disabled ?? 0}</span>
            <span className="chip">尚未运行 {counts.never ?? 0}</span>
          </div>
          <button
            className="ghost-btn"
            onClick={() => void load(true)}
            disabled={refreshing || loading}
          >
            {refreshing ? "刷新中…" : "刷新"}
          </button>
        </div>

        <p className="muted small src-health-meta">
          {lastGoodAt
            ? `状态获取于 ${dateTime(Math.floor(lastGoodAt / 1000))}`
            : "正在读取状态"}
          {" · "}每 30 秒自动刷新（仅页面可见时）
        </p>

        {worker ? (
          <div className="src-health-worker">
            <span className={`src-worker-dot${worker.alive ? " live" : ""}`} aria-hidden />
            <span>
              {worker.alive
                ? worker.running_source_name
                  ? `后台采集运行中 · 正在抓取「${worker.running_source_name}」`
                  : "后台采集循环运行中"
                : "后台采集循环未运行"}
            </span>
            {worker.alive && worker.next_run_at ? (
              <span className="muted">下次计划 {dateTime(worker.next_run_at)}</span>
            ) : null}
            {worker.backoff_remaining > 0 ? (
              <span className="src-worker-backoff">全局退避剩余 {remaining(worker.backoff_remaining)}</span>
            ) : null}
            {worker.retrying ? <span className="muted">手动检查进行中</span> : null}
          </div>
        ) : null}

        {cov && recent && currentPending ? (
          <div className="src-health-coverage" aria-label="抓取覆盖概览">
            <div className="src-health-coverage-item">
              <span className="chip">最近各源轮次汇总（非同一轮）</span>
              <span>扫描 <b>{numText(recent.scanned)}</b></span>
              <span>详情已尝试 <b>{numText(recent.attempted)}</b></span>
              <span>详情已持久化 <b>{numText(recent.persisted)}</b></span>
              <span>轮次内待复检 <b>{numText(recent.round_pending)}</b></span>
              <span>
                完成/扫描 <b>{recent.ratio_pct === null ? "未知" : `${recent.ratio_pct}%`}</b>
              </span>
              <span className="muted">
                参与源：扫描 {recent.participants.scanned} · 尝试 {recent.participants.attempted} · 持久化{" "}
                {recent.participants.persisted}
              </span>
              <span className="muted">{recent.note}</span>
            </div>
            <div className="src-health-coverage-item">
              <span className="chip">当前待复检计划（实时）</span>
              <span>待复检 <b>{numText(currentPending.pending)}</b></span>
              <span>涉及来源 <b>{numText(currentPending.pending_sources)}</b></span>
              <span>已尝试过 <b>{numText(currentPending.pending_attempted)}</b></span>
              {currentPending.pending_oldest_at ? (
                <span className="muted">最早等待 {dateTime(currentPending.pending_oldest_at)}</span>
              ) : null}
              <span className="muted">{currentPending.note}</span>
            </div>
          </div>
        ) : null}

        {worker?.error ? (
          <div className="src-health-banner" role="status">
            最近一轮错误：{worker.error}
          </div>
        ) : null}

        {error ? (
          <div className="src-health-banner is-error" role="alert">
            <span>
              刷新失败：{error}
              {data ? "（下方保留上次成功获取的数据）" : ""}
            </span>
            <button className="ghost-btn" onClick={() => void load(true)} disabled={refreshing}>
              重试
            </button>
          </div>
        ) : null}

        {loading && !data ? <Spinner label="正在读取采集源状态…" /> : null}

        {!loading && !data && !error ? (
          <div className="empty-state">
            <p>还没有读取到采集源状态。</p>
          </div>
        ) : null}

        {data && data.items.length === 0 ? (
          <div className="empty-state">
            <p>还没有配置订阅源。</p>
            <p className="muted small">到「设置」页添加 RSS / 站点订阅源后，这里会显示每个源的抓取状态。</p>
          </div>
        ) : null}

        {data && data.items.length > 0 ? (
          <div className="src-health-list">
            {data.items.map((item) => {
              const isChecking = item.id in checking || item.status === "running";
              const isPending = pending.includes(item.id);
              const canRetry = item.retry_allowed && !isPending && !isChecking;
              const label = isPending ? "提交中…" : isChecking ? "检查中…" : "立即检查";
              return (
                <article
                  key={item.id}
                  className={`src-health-item src-health-${item.status}`}
                  aria-label={`${item.name} 采集状态`}
                >
                  <header className="src-health-item-head">
                    <div className="src-health-name">
                      <strong>{item.name}</strong>
                      <span className="chip">{item.kind_label}</span>
                      <span
                        className={`chip src-health-enabled${item.enabled ? "" : " is-off"}`}
                        title="采集源开关状态"
                      >
                        {item.enabled ? "启用" : "禁用"}
                      </span>
                      <span className={`src-health-badge src-health-badge-${item.status}`}>
                        {item.status_label}
                      </span>
                    </div>
                    <button
                      className="ghost-btn"
                      onClick={() => void retry(item)}
                      disabled={!canRetry}
                      title={canRetry ? "只检查这个源，不绕过退避与刷新间隔" : item.retry_reason ?? item.status_label}
                    >
                      {label}
                    </button>
                  </header>

                  <dl className="src-health-facts">
                    <div>
                      <dt>上次尝试</dt>
                      <dd>{item.last_attempt_at ? dateTime(item.last_attempt_at) : "尚未运行"}</dd>
                    </div>
                    <div>
                      <dt>上次成功</dt>
                      <dd>{item.last_ok_at ? dateTime(item.last_ok_at) : "尚无成功记录"}</dd>
                    </div>
                    <div>
                      <dt>上次结果</dt>
                      <dd>{lastResultText(item)}</dd>
                    </div>
                    <div>
                      <dt>上次抓取</dt>
                      <dd>{countText(item.last_count)}</dd>
                    </div>
                    <div>
                      <dt>最近成功新增</dt>
                      <dd>{countText(item.last_new)}</dd>
                    </div>
                    <div>
                      <dt>下次计划</dt>
                      <dd>{nextRunText(item, Boolean(worker?.alive))}</dd>
                    </div>
                    {item.rate_limit_remaining && item.rate_limit_remaining > 0 ? (
                      <div>
                        <dt>{item.status === "rate_limited" ? "限流等待" : "刷新间隔剩余"}</dt>
                        <dd>{remaining(item.rate_limit_remaining)}</dd>
                      </div>
                    ) : null}
                    {item.backoff_remaining && item.backoff_remaining > 0 ? (
                      <div>
                        <dt>退避剩余</dt>
                        <dd>{remaining(item.backoff_remaining)}</dd>
                      </div>
                    ) : null}
                    {item.status === "rate_limited" &&
                    item.retry_after &&
                    item.retry_after > 0 &&
                    !(item.backoff_remaining && item.backoff_remaining > 0) &&
                    !(item.rate_limit_remaining && item.rate_limit_remaining > 0) ? (
                      <div>
                        <dt>限流冷却</dt>
                        <dd>{remaining(item.retry_after)}</dd>
                      </div>
                    ) : null}
                  </dl>

                  {item.coverage ? (
                    <div className="src-health-coverage-item">
                      {item.coverage.applicable ? (
                        <>
                          <span>本轮扫描 <b>{numText(item.coverage.scanned)}</b></span>
                          <span>本轮详情尝试 <b>{numText(item.coverage.attempted)}</b></span>
                          <span>本轮详情持久化 <b>{numText(item.coverage.persisted)}</b></span>
                          <span>
                            本轮完成/扫描{" "}
                            <b>
                              {item.coverage.coverage_pct === null
                                ? "未知"
                                : `${item.coverage.coverage_pct}%`}
                            </b>
                          </span>
                        </>
                      ) : (
                        <span className="muted">该来源不适用详情复检统计</span>
                      )}
                      <span>
                        当前待复检 <b>{numText(item.coverage.deferred)}</b>
                      </span>
                      {item.coverage.pending_oldest_at ? (
                        <span className="muted">最早等待 {dateTime(item.coverage.pending_oldest_at)}</span>
                      ) : null}
                    </div>
                  ) : null}

                  {item.last_stats ? (
                    <details className="src-health-stats-detail">
                      <summary>最近一轮版本与详情统计（上次运行）</summary>
                      <div className="src-health-stats-grid">
                        <span>列表扫描 <b>{statText(item.last_stats, "lists_scanned")}</b></span>
                        <span>详情已尝试 <b>{statText(item.last_stats, "details_attempted")}</b></span>
                        <span>详情已持久化 <b>{statText(item.last_stats, "details_committed")}</b></span>
                        <span>新作品 <b>{statText(item.last_stats, "works_new")}</b></span>
                        <span>信号变化作品 <b>{statText(item.last_stats, "works_signal_changed")}</b></span>
                        <span>到期复检作品 <b>{statText(item.last_stats, "works_due")}</b></span>
                        <span>待复检计划 <b>{statText(item.last_stats, "pending_total")}</b></span>
                        <span>作品扫描 <b>{statText(item.last_stats, "works_scanned")}</b></span>
                        <span>计划详情 <b>{statText(item.last_stats, "details_planned")}</b></span>
                        <span>详情成功 <b>{statText(item.last_stats, "details_success")}</b></span>
                        <span>详情失败 <b>{statText(item.last_stats, "details_failed")}</b></span>
                        <span>详情无磁力/空 <b>{statText(item.last_stats, "details_empty")}</b></span>
                        <span>解析磁力 <b>{statText(item.last_stats, "magnets_parsed")}</b></span>
                        <span>新增版本 <b>{statText(item.last_stats, "versions_new")}</b></span>
                        <span>更新版本 <b>{statText(item.last_stats, "versions_updated")}</b></span>
                        <span>超出 1–10 GiB <b>{statText(item.last_stats, "out_of_range")}</b></span>
                        <span>大小未知 <b>{statText(item.last_stats, "unknown_size")}</b></span>
                        <span>时间未知 <b>{statText(item.last_stats, "unknown_time")}</b></span>
                        <span>冷却跳过 <b>{statText(item.last_stats, "skipped_cooldown")}</b></span>
                        <span>预算跳过 <b>{statText(item.last_stats, "skipped_budget")}</b></span>
                        <span>已知番号复检 <b>{statText(item.last_stats, "known_rechecks")}</b></span>
                        <span>复检成功 <b>{statText(item.last_stats, "known_recheck_success")}</b></span>
                        <span>复检失败 <b>{statText(item.last_stats, "known_recheck_failed")}</b></span>
                        <span>真实请求 <b>{statText(item.last_stats, "http_requests")}</b></span>
                        <span>详情请求 <b>{statText(item.last_stats, "detail_requests")}</b></span>
                        <span>详情缓存命中 <b>{statText(item.last_stats, "detail_cache_hits")}</b></span>
                        <span>信号变化 <b>{statText(item.last_stats, "signal_changed")}</b></span>
                        <span>磁力行总数 <b>{statText(item.last_stats, "anchors_total")}</b></span>
                        <span>无效磁力 <b>{statText(item.last_stats, "anchors_invalid")}</b></span>
                        <span>重复磁力 <b>{statText(item.last_stats, "anchors_duplicate")}</b></span>
                        <span>截断/未检查 <b>{statText(item.last_stats, "anchors_truncated")}</b></span>
                        <span>提交解析 <b>{statText(item.last_stats, "anchors_submitted")}</b></span>
                        <span>限流/认证提前停止 <b>{statText(item.last_stats, "stopped_early")}</b></span>
                        <span>无变化/重复 <b>{statText(item.last_stats, "versions_unchanged")}</b></span>
                        <span>持久化详情状态 <b>{statText(item.last_stats, "detail_state_committed")}</b></span>
                        <span>旁路元数据请求 <b>{statText(item.last_stats, "backfill_requests")}</b></span>
                      </div>
                      <p className="muted small">统计来自该源最近一轮抓取；缺少的计数显示「—」，不代表 0。</p>
                    </details>
                  ) : null}

                  {item.rounds && item.rounds.length > 0 ? (
                    <details className="src-health-stats-detail">
                      <summary>最近 {item.rounds.length} 轮抓取</summary>
                      <ul className="src-health-rounds">
                        {item.rounds.map((round, index) => (
                          <li key={`${round.at}-${index}`}>
                            <span>{dateTime(round.at)}</span>
                            <span className={round.ok ? "src-round-ok" : "src-round-fail"}>
                              {round.ok ? "成功" : "失败/部分失败"}
                            </span>
                            <span className="muted">
                              扫描 {round.stats.works_scanned ?? round.stats.works_unique ?? "—"} · 尝试{" "}
                              {round.stats.details_attempted ?? round.stats.detail_requests ?? "—"} · 持久化{" "}
                              {round.stats.details_committed ?? round.stats.detail_state_committed ?? "—"} · 待复检{" "}
                              {round.stats.pending_total ?? "—"}
                            </span>
                          </li>
                        ))}
                      </ul>
                    </details>
                  ) : null}

                  {item.last_error ? (
                    <div className="src-health-error">
                      <span className="src-health-error-text">{item.last_error}</span>
                      {item.last_advice ? <p className="muted small">{item.last_advice}</p> : null}
                    </div>
                  ) : null}

                  {!canRetry && !isPending ? (
                    <p className="muted small src-health-reason">
                      {isChecking ? "正在检查，完成后会自动刷新结果。" : item.retry_reason}
                    </p>
                  ) : null}
                </article>
              );
            })}
          </div>
        ) : null}
      </div>
    </Modal>
  );
}
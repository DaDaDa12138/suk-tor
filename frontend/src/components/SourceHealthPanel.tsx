import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../api";
import { dateTime } from "../format";
import { Modal, Spinner, useToast } from "../ui";
import type { SourceEvidenceCounters, SourceHealthItem, SourceHealthSnapshot } from "../types";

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

const EVIDENCE_FIELDS: Array<{ key: keyof SourceEvidenceCounters; label: string }> = [
  { key: "time_trusted", label: "时间可信" },
  { key: "unknown_time", label: "时间未知" },
  { key: "time_conflict", label: "时间证据冲突" },
  { key: "unknown_size", label: "大小未知" },
  { key: "size_conflict", label: "体积证据冲突" },
  { key: "quality_unknown", label: "清晰度未知" },
  { key: "quality_conflict", label: "清晰度冲突" },
  { key: "duplicate_conflict", label: "同 hash 重复冲突" },
  { key: "truncated", label: "磁力行截断/未检查" },
  { key: "detail_structure_unknown", label: "详情结构未知" },
  { key: "detail_permission_denied", label: "权限页/不可读" },
  { key: "rating_saved", label: "评分已保存" },
  { key: "rating_schema_changed", label: "评分结构变化（保留旧值）" },
  { key: "rating_unknown_votes", label: "评分人数未知" },
];

/** 证据质量汇总：缺失字段显示「尚无记录」，不写成 0。 */
function evidenceSumText(
  summary: Partial<Record<keyof SourceEvidenceCounters, { sum: number; participants: number }>> | undefined,
  key: keyof SourceEvidenceCounters,
): string {
  const row = summary?.[key];
  if (!row || typeof row.sum !== "number") return "尚无记录";
  return `${row.sum}（${row.participants} 个源记录）`;
}

export function SourceHealthPanel({ onClose, onViewDiscover }: { onClose: () => void; onViewDiscover?: (sourceId: number) => void }) {
  const toast = useToast();
  const [data, setData] = useState<SourceHealthSnapshot | null>(null);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [lastGoodAt, setLastGoodAt] = useState<number | null>(null);
  const [listFilter, setListFilter] = useState<"all" | "new" | "no_new" | "restricted" | "backlog" | "attention">("all");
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
  const currentPending = cov?.current;
  const plan = currentPending?.plan_known ? currentPending.plan ?? null : null;
  const ATTENTION = new Set(["failed", "partial", "auth", "rate_limited", "unknown"]);
  const RESTRICTED = new Set(["partial", "auth", "rate_limited", "failed", "unknown"]);
  const itemNew = (item: SourceHealthItem): boolean => item.result_kind === "new_versions" || item.result_kind === "new_relation";
  const itemBacklog = (item: SourceHealthItem): number => {
    const p = item.coverage?.plan;
    return p && typeof p.pending_total === "number" ? p.pending_total : 0;
  };
  const filteredItems = (data?.items ?? []).filter((item) => {
    if (listFilter === "new") return itemNew(item);
    if (listFilter === "no_new") return item.result_kind === "no_new" || item.result_kind === "legal_empty";
    if (listFilter === "restricted") return RESTRICTED.has(item.status) || item.result_kind === "partial" || item.result_kind === "identity_pending";
    if (listFilter === "backlog") return itemBacklog(item) > 0;
    if (listFilter === "attention") return ATTENTION.has(item.status);
    return true;
  });
  const backlogCount = (data?.items ?? []).filter((item) => itemBacklog(item) > 0).length;
  const attentionCount = (data?.items ?? []).filter((item) => ATTENTION.has(item.status)).length;
  const newCount = (data?.items ?? []).filter(itemNew).length;
  const noNewCount = (data?.items ?? []).filter((item) => item.result_kind === "no_new" || item.result_kind === "legal_empty").length;
  const restrictedCount = (data?.items ?? []).filter((item) => RESTRICTED.has(item.status) || item.result_kind === "partial" || item.result_kind === "identity_pending").length;
  const disc = data?.discovery;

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

        {data ? (
          <div className="src-health-coverage" aria-label="近 24 小时新增与质量中心">
            <div className="src-health-coverage-item">
              <span className="chip">近 24 小时（本库收录时间）</span>
              <span>新增不同版本 <b>{disc?.new_versions == null ? "未知" : disc.new_versions}</b></span>
              <span>新来源关系 <b>{disc?.categories ? (disc.categories.new_relation ?? 0) : "未知"}</b></span>
              <span>身份待核实源 <b>{numText(data.summary.identity_pending)}</b></span>
              <span>独立新作品 <b>{disc?.categories ? (disc.categories.new_work ?? 0) : "未知"}</b></span>
              <span className="muted">按本库首次收录时间统计，不是来源发布时间；同 hash 多来源全局只算一次。</span>
            </div>
          </div>
        ) : null}

        <div className="src-health-coverage" aria-label="采集可用性与详情积压">
          <div className="src-health-coverage-item">
            <span className="chip">采集可用性（源站/抓取）</span>
            <span>正常 <b>{healthy}</b></span>
            <span>需关注 <b>{attention}</b></span>
            <span>正在抓取 <b>{counts.running ?? 0}</b></span>
            <span>已禁用 <b>{counts.disabled ?? 0}</b></span>
            <span>尚未运行 <b>{counts.never ?? 0}</b></span>
            <span className="muted">可用性正常不代表没有详情积压；两者分开统计。</span>
          </div>
          <div className="src-health-coverage-item">
            <span className="chip">详情待复检积压（实时）</span>
            {plan ? (
              <>
                <span>物理积压 <b>{numText(plan.total_rows ?? currentPending?.pending)}</b></span>
                <span>真实待复检 <b>{numText(plan.total)}</b></span>
                <span>本轮可排期 <b>{numText(plan.actionable)}</b></span>
                <span>冷却中 <b>{numText(plan.cooldown)}</b></span>
                <span>已覆盖待清理 <b>{numText(plan.redundant)}</b></span>
                <span className="muted">
                  真实待复检最早等待 {plan.oldest_at ? dateTime(plan.oldest_at) : "尚无记录"}
                </span>
                {plan.complete === false ? (
                  <span className="src-health-warn">
                    分类不完整：每源最多扫描 5000 行，当前已扫描 {numText(plan.scanned)} / 共 {numText(plan.total_rows)} 行；以上为已扫描前缀计数。
                  </span>
                ) : null}
              </>
            ) : (
              <span>尚无记录（没有 JavDB 计划统计；不代表积压为 0）</span>
            )}
          </div>
          <details className="src-health-detail-fold">
            <summary>采集详情：积压分类、版本证据与最近轮次</summary>
            <div className="src-health-coverage-item">
              <span className="chip">详情积压分类（实时）</span>
              {plan ? (
                <>
                  {plan.physical_oldest_at ? (
                    <span className="muted">
                      物理积压最早 {dateTime(plan.physical_oldest_at)}
                      {plan.redundant_oldest_at ? ` · 已覆盖最早 ${dateTime(plan.redundant_oldest_at)}` : ""}
                    </span>
                  ) : null}
                  <span className="muted">
                    首次 {numText(plan.first)} · 信号变化 {numText(plan.changed)} · 到期 {numText(plan.due)} · 尝试未完成{" "}
                    {numText(plan.incomplete)} · 未知 {numText(plan.unknown)}
                  </span>
                  <span className="muted">
                    超过 1 天 {numText(plan.age_1d)} · 超过 3 天 {numText(plan.age_3d)} · 超过 7 天 {numText(plan.age_7d)}（≥1/3/7 天累计）；可排期还受预算与冷却限制。
                  </span>
                </>
              ) : (
                <span className="muted">尚无记录；不代表积压为 0。</span>
              )}
            </div>
            <div className="src-health-coverage-item" aria-label="版本证据质量汇总">
              <span className="chip">版本证据质量（各源最近一轮合计）</span>
              {EVIDENCE_FIELDS.map((f) => (
                <span key={f.key}>
                  {f.label} <b>{evidenceSumText(data?.summary.evidence, f.key)}</b>
                </span>
              ))}
              <span>
                本轮合法持久化 <b>{numText(cov?.recent?.persisted)}</b>
                <span className="muted">
                  （{cov?.recent?.participants?.persisted ?? 0} 个源有计数；各源最近一轮成功写入详情状态的条目合计，缺计数为未知）
                </span>
              </span>
              <span className="muted">
                口径：各源最近一轮抓取，非同一轮、非全站；缺失字段显示「尚无记录」，不代表 0。时间可信 = 有明确发布时间且无冲突；未知与冲突分开统计。旧记录缺少版本级证据时，清晰度按未知处理，不沿用作品标题。
              </span>
            </div>
          </details>
        </div>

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
          <>
            <div className="src-health-filters" role="group" aria-label="筛选采集源">
              <button
                type="button"
                className={`ghost-btn${listFilter === "all" ? " is-active" : ""}`}
                aria-pressed={listFilter === "all"}
                onClick={() => setListFilter("all")}
              >
                全部 {data.items.length}
              </button>
              <button type="button" className={`ghost-btn${listFilter === "new" ? " is-active" : ""}`}
                aria-pressed={listFilter === "new"} onClick={() => setListFilter("new")}>
                有新发现版本/来源 {newCount}
              </button>
              <button type="button" className={`ghost-btn${listFilter === "no_new" ? " is-active" : ""}`}
                aria-pressed={listFilter === "no_new"} onClick={() => setListFilter("no_new")}>
                正常无新增 {noNewCount}
              </button>
              <button type="button" className={`ghost-btn${listFilter === "restricted" ? " is-active" : ""}`}
                aria-pressed={listFilter === "restricted"} onClick={() => setListFilter("restricted")}>
                受限/待核实 {restrictedCount}
              </button>
              <button
                type="button"
                className={`ghost-btn${listFilter === "backlog" ? " is-active" : ""}`}
                aria-pressed={listFilter === "backlog"}
                onClick={() => setListFilter("backlog")}
              >
                有待复检 {backlogCount}
              </button>
              <button
                type="button"
                className={`ghost-btn${listFilter === "attention" ? " is-active" : ""}`}
                aria-pressed={listFilter === "attention"}
                onClick={() => setListFilter("attention")}
              >
                需关注 {attentionCount}
              </button>
            </div>
          <div className="src-health-list">
            {filteredItems.map((item) => {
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
                      {item.result_kind_label && item.result_kind !== "unknown" ? (
                        <span className="chip" title="最近一轮实际结果分类">
                          {item.result_kind_label}
                        </span>
                      ) : null}
                      {item.diagnosis_label ? (
                        <span className="chip" title={item.diagnosis_advice || "按最近一轮证据给出的诊断分组"}>
                          诊断：{item.diagnosis_label}
                        </span>
                      ) : null}
                      {item.consecutive_failures ? (
                        <span className="chip" title="最近连续失败轮次（最多看最近 5 轮）">
                          连续失败 {item.consecutive_failures} 轮
                        </span>
                      ) : null}
                    </div>
                    <div className="src-health-actions">
                      {onViewDiscover ? (
                        <button className="ghost-btn" onClick={() => onViewDiscover(item.id)} title="打开近 24 小时新发现并带上该来源筛选">
                          查看新增
                        </button>
                      ) : null}
                      <button
                        className="ghost-btn"
                        onClick={() => {
                          window.location.assign(`/?tab=settings&group=sources&source=${item.id}`);
                        }}
                        title="进入该来源的配置（保存前需重新只读预检）"
                      >
                        编辑来源
                      </button>
                      <button
                        className="ghost-btn"
                        onClick={() => void retry(item)}
                        disabled={!canRetry}
                        title={canRetry ? "只检查这个源，不绕过退避与刷新间隔" : item.retry_reason ?? item.status_label}
                      >
                        {label}
                      </button>
                    </div>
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
                        item.coverage.plan ? (
                          <>
                            <span>
                              物理积压 <b>{numText(item.coverage.plan.pending_total_rows)}</b>
                            </span>
                            <span>
                              真实待复检 <b>{numText(item.coverage.plan.pending_total)}</b>
                            </span>
                            <span>可排期 <b>{numText(item.coverage.plan.pending_actionable)}</b></span>
                            <span>冷却中 <b>{numText(item.coverage.plan.pending_cooldown)}</b></span>
                            <span>已覆盖待清理 <b>{numText(item.coverage.plan.pending_redundant)}</b></span>
                            <span className="muted">
                              真实待复检最早等待{" "}
                              {item.coverage.plan.pending_oldest_at
                                ? dateTime(item.coverage.plan.pending_oldest_at)
                                : "尚无记录"}
                            </span>
                            {item.coverage.plan.pending_redundant_oldest_at ? (
                              <span className="muted">已覆盖最早 {dateTime(item.coverage.plan.pending_redundant_oldest_at)}</span>
                            ) : null}
                            {item.coverage.plan.pending_truncated ? (
                              <span className="src-health-warn">
                                分类不完整：已扫描 {numText(item.coverage.plan.pending_scanned)} / 共{" "}
                                {numText(item.coverage.plan.pending_total_rows)} 行（每源上限 5000），以下/以上为前缀计数
                              </span>
                            ) : null}
                            <span className="muted">
                              本轮扫描 {numText(item.coverage.scanned)} · 尝试 {numText(item.coverage.attempted)} · 持久化{" "}
                              {numText(item.coverage.persisted)}
                            </span>
                          </>
                        ) : (
                          <>
                            <span className="muted">详情积压 尚无记录（该来源最近一轮未产出计划统计）</span>
                            <span className="muted">
                              本轮扫描 {numText(item.coverage.scanned)} · 尝试 {numText(item.coverage.attempted)} · 持久化{" "}
                              {numText(item.coverage.persisted)}
                            </span>
                          </>
                        )
                      ) : (
                        <span className="muted">该来源不适用详情复检统计</span>
                      )}
                    </div>
                  ) : null}

                  {item.latest_round || item.last_stats ? (
                    <details className="src-health-stats-detail">
                      <summary>采集详情：版本证据与最近轮次</summary>
                      {item.latest_round ? (
                        <p className="muted small src-health-round-note">
                          最近自然轮次：{dateTime(item.latest_round.at)} ·{" "}
                          {item.latest_round.ok ? "成功" : "失败/部分失败"} · 扫描{" "}
                          {item.latest_round.stats.works_scanned ?? item.latest_round.stats.works_unique ?? "—"} · 尝试{" "}
                          {item.latest_round.stats.details_attempted ?? item.latest_round.stats.detail_requests ?? "—"} ·
                          成功 {item.latest_round.stats.details_success ?? "—"} · 待复检{" "}
                          {item.latest_round.stats.pending_total ?? "—"}
                        </p>
                      ) : null}
                      {item.last_stats ? (
                      <>
                      <div className="src-health-stats-grid">
                        <span>列表扫描 <b>{statText(item.last_stats, "lists_scanned")}</b></span>
                        <span>详情已尝试 <b>{statText(item.last_stats, "details_attempted")}</b></span>
                        <span>详情已持久化 <b>{statText(item.last_stats, "details_committed")}</b></span>
                        <span>新作品 <b>{statText(item.last_stats, "works_new")}</b></span>
                        <span>信号变化作品 <b>{statText(item.last_stats, "works_signal_changed")}</b></span>
                        <span>到期复检作品 <b>{statText(item.last_stats, "works_due")}</b></span>
                        <span>待复检计划 <b>{statText(item.last_stats, "pending_total")}</b></span>
                        <span>首次待复检 <b>{statText(item.last_stats, "pending_first")}</b></span>
                        <span>信号变化待复检 <b>{statText(item.last_stats, "pending_changed")}</b></span>
                        <span>到期待复检 <b>{statText(item.last_stats, "pending_due")}</b></span>
                        <span>尝试未完成 <b>{statText(item.last_stats, "pending_incomplete")}</b></span>
                        <span>未知待复检 <b>{statText(item.last_stats, "pending_unknown")}</b></span>
                        <span>已覆盖待清理 <b>{statText(item.last_stats, "pending_redundant")}</b></span>
                        <span>冷却中待复检 <b>{statText(item.last_stats, "pending_cooldown")}</b></span>
                        <span>本轮可排期 <b>{statText(item.last_stats, "pending_actionable")}</b></span>
                        <span>本次清理冗余 <b>{statText(item.last_stats, "pending_reconciled")}</b></span>
                        <span>作品扫描 <b>{statText(item.last_stats, "works_scanned")}</b></span>
                        <span>计划详情 <b>{statText(item.last_stats, "details_planned")}</b></span>
                        <span>计划-新候选 <b>{statText(item.last_stats, "plan_fresh")}</b></span>
                        <span>计划-待复检 <b>{statText(item.last_stats, "plan_pending")}</b></span>
                        <span>计划-到期 <b>{statText(item.last_stats, "plan_due")}</b></span>
                        <span>详情成功 <b>{statText(item.last_stats, "details_success")}</b></span>
                        <span>成功出队 <b>{statText(item.last_stats, "detail_outqueued")}</b></span>
                        <span>提交持久化 <b>{statText(item.last_stats, "detail_committed")}</b></span>
                        <span>详情失败 <b>{statText(item.last_stats, "details_failed")}</b></span>
                        <span>详情无磁力/空 <b>{statText(item.last_stats, "details_empty")}</b></span>
                        <span>解析磁力 <b>{statText(item.last_stats, "magnets_parsed")}</b></span>
                        <span>新增版本 <b>{statText(item.last_stats, "versions_new")}</b></span>
                        <span>更新版本 <b>{statText(item.last_stats, "versions_updated")}</b></span>
                        <span>超出 1–10 GiB <b>{statText(item.last_stats, "out_of_range")}</b></span>
                        <span>大小未知 <b>{statText(item.last_stats, "unknown_size")}</b></span>
                        <span>时间可信 <b>{statText(item.last_stats, "time_trusted")}</b></span>
                        <span>时间未知 <b>{statText(item.last_stats, "unknown_time")}</b></span>
                        <span>清晰度未知 <b>{statText(item.last_stats, "quality_unknown")}</b></span>
                        <span>清晰度冲突 <b>{statText(item.last_stats, "quality_conflict")}</b></span>
                        <span>体积证据冲突 <b>{statText(item.last_stats, "size_conflict")}</b></span>
                        <span>时间证据冲突 <b>{statText(item.last_stats, "time_conflict")}</b></span>
                        <span>重复证据冲突 <b>{statText(item.last_stats, "duplicate_conflict")}</b></span>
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
                      </>
                      ) : null}
                    </details>
                  ) : null}

                  {item.rounds && item.rounds.length > 0 ? (
                    <details className="src-health-stats-detail">
                      <summary>采集详情：最近 {item.rounds.length} 轮抓取</summary>
                      <ul className="src-health-rounds">
                        {item.rounds.map((round, index) => (
                          <li key={`${round.at}-${index}`}>
                            <span>{dateTime(round.at)}</span>
                            <span className={round.ok ? "src-round-ok" : "src-round-fail"}>
                              {round.ok ? "成功" : "失败/部分失败"}
                            </span>
                            <span className="muted">
                              扫描 {round.stats.works_scanned ?? round.stats.works_unique ?? "—"} · 尝试{" "}
                              {round.stats.details_attempted ?? round.stats.detail_requests ?? "—"} · 成功{" "}
                              {round.stats.details_success ?? "—"} · 出队 {round.stats.detail_outqueued ?? "—"} · 失败{" "}
                              {round.stats.details_failed ?? "—"} · 待复检 {round.stats.pending_total ?? "—"}
                            </span>
                          </li>
                        ))}
                      </ul>
                    </details>
                  ) : null}

                  {item.translation ? (
                    <div className="src-health-coverage-item">
                      <span className="chip">来源标题翻译</span>
                      <span>偏好 <b>{item.translation.preference_label}</b></span>
                      {item.translation.preference === "zh" ? (
                        item.translation.counts ? (
                          <>
                            <span>已完成 <b>{item.translation.counts.ok}</b></span>
                            <span>等待 <b>{item.translation.counts.pending}</b></span>
                            <span>原文更新待重译 <b>{item.translation.counts.stale}</b></span>
                            <span>失败 <b>{item.translation.counts.failed}</b></span>
                            <span>已放弃 <b>{item.translation.counts.giveup}</b></span>
                            <span>无需翻译 <b>{item.translation.counts.skip}</b></span>
                          </>
                        ) : (
                          <span className="muted">翻译状态尚无记录</span>
                        )
                      ) : (
                        <span className="muted">此来源使用原文标题，不请求翻译</span>
                      )}
                    </div>
                  ) : null}

                  {item.last_error ? (
                    <div className="src-health-error">
                      <span className="src-health-error-text">{item.last_error}</span>
                      {item.last_advice ? <p className="muted small">{item.last_advice}</p> : null}
                    </div>
                  ) : null}

                  {item.diagnosis_advice && !item.last_advice ? (
                    <p className="muted small src-health-advice">下一步：{item.diagnosis_advice}</p>
                  ) : null}

                  {!canRetry && !isPending ? (
                    <p className="muted small src-health-reason">
                      {isChecking ? "正在检查，完成后会自动刷新结果。" : item.retry_reason}
                    </p>
                  ) : null}
                </article>
              );
            })}
            {filteredItems.length === 0 ? (
              <div className="empty-state">
                <p>{listFilter === "backlog" ? "当前没有待复检积压的来源。" : "当前没有需关注的来源。"}</p>
              </div>
            ) : null}
          </div>
          </>
        ) : null}
      </div>
    </Modal>
  );
}
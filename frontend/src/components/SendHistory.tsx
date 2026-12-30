import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../api";
import { bytes, dateTime } from "../format";
import { smartFallbackRateLimitText } from "../smart";
import { useToast } from "../ui";
import type { SmartOperation } from "../types";

const PAGE_SIZE = 20;

const STATUS_TEXT: Record<string, string> = {
  in_progress: "处理中",
  sent: "已送入 qB",
  already_present: "qB 中已有该版本",
  uncertain: "未确认，请先核对 qB",
  not_sent: "未提交到 qB",
  duplicate_review: "同番号已有任务，需人工确认",
  no_eligible: "没有符合条件的候选",
  no_live: "实测做种不足",
  unknown: "实测结果未知，未提交",
  failed: "失败",
  unresolved_conflict: "存在未确认发送，已阻止重复提交",
  scope_changed: "筛选范围已变化，未提交",
  target_changed: "qB 目标配置已变化，未提交",
  evidence_changed: "候选证据已变化，未提交",
  busy: "相同请求处理中",
  confirmation_required: "超过 10 GiB，待二次确认",
  oversize_available: "超限版本可用，待确认",
  confirmation_invalid: "确认已失效，请重新选择",
};

const STATUS_TONE: Record<string, string> = {
  sent: "ok",
  already_present: "ok",
  uncertain: "warn",
  in_progress: "info",
  not_sent: "muted",
  duplicate_review: "warn",
  unresolved_conflict: "warn",
  failed: "err",
  target_changed: "warn",
  confirmation_required: "warn",
  oversize_available: "warn",
  confirmation_invalid: "warn",
};

const UNSENT = new Set([
  "not_sent", "no_eligible", "no_live", "unknown", "duplicate_review", "failed",
  "scope_changed", "target_changed", "evidence_changed", "busy", "unresolved_conflict",
  "confirmation_required", "oversize_available", "confirmation_invalid",
]);

const FILTERS: [string, string][] = [
  ["", "全部状态"],
  ["sent", "已送入 qB"],
  ["already_present", "qB 中已有"],
  ["uncertain", "未确认"],
  ["not_sent", "未提交"],
  ["duplicate_review", "需人工确认"],
  ["no_eligible", "无候选"],
  ["no_live", "实测不足"],
  ["unknown", "结果未知"],
  ["failed", "失败"],
];

const VERIFY_TEXT: Record<string, string> = {
  present: "qB 中已确认该精确版本，记录已更新",
  absent: "qB 中未找到该版本，记录仍为未确认；请先在 qB 核对，勿重复提交",
  unavailable: "暂时无法读取 qBittorrent；记录保持未确认，稍后再试",
  target_changed: "qB 目标配置已变化，未用当前配置核对；记录保持未确认",
  target_unverified: "旧记录缺少目标配置指纹，未核对；记录保持未确认",
  not_applicable: "该记录没有保存选中版本，不能按代表 hash 核对",
};

function opStatusText(status: string): string {
  return STATUS_TEXT[status] || status || "未知";
}

function modeText(mode: string): string {
  if (mode === "manual") return "手动发送";
  return mode === "work" ? "按番号自动选版本" : "按指定版本";
}

function timeText(ts: number | null | undefined): string {
  return ts ? dateTime(ts) : "尚无记录";
}

export function SendHistory({
  active,
  onViewQbit,
  onGoFeed,
  onTotal,
  refreshToken = 0,
  focusRequestId,
  focusNonce,
}: {
  active: boolean;
  onViewQbit?: (infohash: string) => void;
  onGoFeed?: () => void;
  onTotal?: (total: number | null) => void;
  refreshToken?: number;
  /** 从种子库跳转定位的请求编号（非第一页也能取回） */
  focusRequestId?: string;
  focusNonce?: number;
}) {
  const toast = useToast();
  const [items, setItems] = useState<SmartOperation[]>([]);
  const [total, setTotal] = useState<number | null>(null);
  const [globalTotal, setGlobalTotal] = useState<number | null>(null);
  const [offset, setOffset] = useState(0);
  const [status, setStatus] = useState("");
  const [query, setQuery] = useState("");
  const [search, setSearch] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [goodAt, setGoodAt] = useState(0);
  const [verifying, setVerifying] = useState<string | null>(null);
  const [checks, setChecks] = useState<Record<string, { text: string; at: number }>>({});
  const [expanded, setExpanded] = useState<string | null>(null);
  const [located, setLocated] = useState<SmartOperation | null>(null);
  const [locatedLoading, setLocatedLoading] = useState(false);
  const [locatedError, setLocatedError] = useState("");
  const seq = useRef(0);
  const locateSeq = useRef(0);
  const alive = useRef(true);

  useEffect(() => {
    alive.current = true;
    return () => { alive.current = false; };
  }, []);

  useEffect(() => {
    const timer = window.setTimeout(() => {
      setSearch(query.trim());
      setOffset(0);
    }, 350);
    return () => window.clearTimeout(timer);
  }, [query]);

  const locate = useCallback(async (requestId: string) => {
    const rid = requestId.trim();
    if (!rid) return;
    const mine = ++locateSeq.current;
    setLocatedLoading(true);
    try {
      const result = await api.smartOperations({ limit: 1, request_ids: rid });
      if (!alive.current || mine !== locateSeq.current) return;
      const row = (result.items ?? []).find((item) => item.request_id === rid) || null;
      setLocated(row);
      setLocatedError(row ? "" : "没有找到该请求（可能已过期或不属于当前账号）");
    } catch (err) {
      if (!alive.current || mine !== locateSeq.current) return;
      setLocatedError((err as Error).message || "定位请求失败");
    } finally {
      if (alive.current && mine === locateSeq.current) setLocatedLoading(false);
    }
  }, []);

  useEffect(() => {
    if (!active) return;
    if (!focusRequestId) {
      setLocated(null);
      setLocatedError("");
      setLocatedLoading(false);
      return;
    }
    setLocated(null);
    setLocatedError("");
    void locate(focusRequestId);
  }, [active, focusRequestId, focusNonce, locate]);

  useEffect(() => {
    if (!located) return;
    const timer = window.setTimeout(() => {
      document.getElementById(`send-${located.request_id}`)?.scrollIntoView({ block: "nearest" });
    }, 0);
    return () => window.clearTimeout(timer);
  }, [located?.request_id]);

  const load = useCallback(async () => {
    if (!active) return;
    const mine = ++seq.current;
    setLoading(true);
    const byRequest = /^(?:s[0-9a-z]{8,47}|manual-[0-9a-f]{8,57})$/i.test(search);
    try {
      const result = await api.smartOperations({
        limit: PAGE_SIZE,
        offset,
        ...(status ? { status } : {}),
        ...(search ? (byRequest ? { request_ids: search } : { code_key: search.toUpperCase() }) : {}),
      });
      if (!alive.current || mine !== seq.current) return;
      const rows = result.items ?? [];
      const filteredTotal = result.total ?? rows.length;
      const allTotal = result.global_total ?? filteredTotal;
      setItems(rows);
      setTotal(filteredTotal);
      setGlobalTotal(allTotal);
      // 顶层计数始终是全部记录数，筛选后的 total 只用于当前列表与分页。
      onTotal?.(allTotal);
      setError("");
      setGoodAt(Date.now());
    } catch (err) {
      if (!alive.current || mine !== seq.current) return;
      setError((err as Error).message || "读取发送记录失败");
    } finally {
      if (alive.current && mine === seq.current) setLoading(false);
    }
  }, [active, offset, status, search, onTotal, refreshToken]);

  useEffect(() => {
    void load();
  }, [load]);

  // 仅在记录页可见且确有处理中记录时低频刷新；隐藏即停。
  const hasRunning = items.some((item) => item.status === "in_progress") || located?.status === "in_progress";
  useEffect(() => {
    if (!active || !hasRunning) return;
    const tick = () => {
      if (document.visibilityState === "visible") void load();
    };
    const timer = window.setInterval(tick, 4000);
    document.addEventListener("visibilitychange", tick);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", tick);
    };
  }, [active, hasRunning, load]);

  const verify = async (item: SmartOperation) => {
    if (verifying) return;
    setVerifying(item.request_id);
    try {
      const result = await api.verifySmartOperation(item.request_id);
      const text = result.error || VERIFY_TEXT[result.status] || "核对完成";
      setChecks((prev) => ({ ...prev, [item.request_id]: { text, at: result.checked_at } }));
      toast(result.status === "present" ? "ok" : "err", text);
      await load();
      if (located?.request_id === item.request_id) void locate(item.request_id);
    } catch (err) {
      const text = (err as Error).message || "核对失败";
      setChecks((prev) => ({ ...prev, [item.request_id]: { text, at: Math.floor(Date.now() / 1000) } }));
      toast("err", text);
    } finally {
      setVerifying(null);
    }
  };

  const pages = Math.max(1, Math.ceil((total ?? items.length) / PAGE_SIZE));
  const page = Math.floor(offset / PAGE_SIZE) + 1;
  const filtered = Boolean(status || search);
  const shown = located ? [located, ...items.filter((item) => item.request_id !== located.request_id)] : items;

  return (
    <div className="send-history">
      <div className="send-history-controls">
        <label className="send-history-search">
          <span className="sr-only">按番号或请求编号搜索发送记录</span>
          <input
            type="search"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="按番号或请求编号搜索，如 ABC-001"
            aria-label="按番号或请求编号搜索发送记录"
          />
        </label>
        <label className="send-history-filter">
          <span className="sr-only">按状态筛选发送记录</span>
          <select
            value={status}
            aria-label="按状态筛选发送记录"
            onChange={(event) => { setStatus(event.target.value); setOffset(0); }}
          >
            {FILTERS.map(([value, label]) => (
              <option key={value || "all"} value={value}>{label}</option>
            ))}
          </select>
        </label>
        <button className="ghost-btn" onClick={() => void load()} disabled={loading}>
          {loading ? "刷新中…" : "刷新记录"}
        </button>
      </div>

      <p className="muted small send-history-meta">
        {goodAt ? `记录更新于 ${dateTime(Math.floor(goodAt / 1000))}` : "正在读取发送记录"}
        {" · "}
        {filtered
          ? `当前筛选 ${total ?? "…"} 条 / 全部 ${globalTotal ?? "…"} 条`
          : `共 ${globalTotal ?? total ?? "…"} 条`}
        {" · "}第 {page} / {pages} 页 · 只读，不会自动重发
      </p>

      {error ? (
        <div className="feed-error" role="alert">
          <span>
            读取发送记录失败：{error}
            {goodAt ? `（保留 ${dateTime(Math.floor(goodAt / 1000))} 的已加载记录）` : ""}
          </span>
          <button className="ghost-btn" onClick={() => void load()}>重试</button>
        </div>
      ) : null}

      {focusRequestId ? (
        <div className="send-located-banner" role="status" aria-live="polite">
          <span>
            {locatedLoading ? `正在定位请求 ${focusRequestId}…`
              : located ? `已定位请求 ${located.request_id}`
                : locatedError ? `定位失败：${locatedError}`
                  : `请求 ${focusRequestId}`}
          </span>
          <button
            className="link-btn"
            onClick={() => { setLocated(null); setLocatedError(""); setLocatedLoading(false); }}
          >
            清除定位
          </button>
        </div>
      ) : null}

      {loading && items.length === 0 && !error && !located ? (
        <div className="empty-state"><p>读取发送记录…</p></div>
      ) : null}
      {!loading && shown.length === 0 && !error ? (
        <div className="empty-state">
          <p>{search || status ? "没有匹配的发送记录" : "还没有发送记录"}</p>
          <p className="muted small">
            在种子库点「智能下载」后，服务端选择版本、提交与核对结果会记录在这里；失败不会自动登记候补。
          </p>
        </div>
      ) : null}

      <div className="send-history-list">
        {shown.map((item) => {
          const selected = item.selected && item.selected.infohash
            ? item.selected
            : item.result?.selected && item.result.selected.infohash
              ? item.result.selected
              : null;
          const hash = String(selected?.infohash || "").toLowerCase();
          const confirmed = item.status === "sent" || item.status === "already_present";
          const check = checks[item.request_id];
          const summary = item.summary && typeof item.summary.included === "number"
            ? item.summary
            : item.result?.candidate_summary && typeof item.result.candidate_summary.included === "number"
              ? item.result.candidate_summary
              : null;
          const open = expanded === item.request_id;
          const tone = STATUS_TONE[item.status] || "muted";
          const rateLimitedText = smartFallbackRateLimitText({
            status: item.status,
            fallback_result: item.result?.fallback_result,
            fallback_reason: item.result?.fallback_reason,
          });
          const errorText = rateLimitedText || item.error;
          return (
            <article
              id={`send-${item.request_id}`}
              className={`send-card${located?.request_id === item.request_id ? " is-located" : ""}`}
              key={item.request_id}
              aria-label={`发送记录 ${item.code_key || item.request_id}`}
            >
              <header className="send-card-head">
                <div className="send-card-title">
                  <strong>{item.code_key || (item.mode === "exact" ? "指定版本" : "未命名番号")}</strong>
                  <span className="chip">{modeText(item.mode)}</span>
                  <span className={`send-badge send-badge-${tone}`}>{opStatusText(item.status)}</span>
                </div>
                <span className="muted small">{dateTime(item.updated_at)}</span>
              </header>

              {selected ? (
                <div className="send-card-selected">
                  <span>{selected.quality_label || "清晰度未知"}</span>
                  <span>{bytes(selected.size_bytes)}</span>
                  <span>实测 {selected.seeders} 做种</span>
                  {selected.source_name ? <span>来源 {selected.source_name}</span> : null}
                  <span className="muted">探测 {timeText(selected.checked_at)}</span>
                  <span className="muted">hash {hash.slice(0, 12)}…</span>
                </div>
              ) : (
                <p className="muted small">这条记录没有保存选中版本（旧记录或未选出候选），不能使用列表代表 hash 操作。</p>
              )}

              {errorText ? <p className="send-card-reason">{errorText}</p> : null}
              <p className="muted small send-card-times">
                最近检查 {timeText(item.check_at || item.updated_at)} · 创建 {timeText(item.created_at)}
                {item.resolved_at ? ` · 结束 ${timeText(item.resolved_at)}` : ""}
              </p>

              <div className="send-card-actions">
                {confirmed && hash && onViewQbit ? (
                  <button className="ghost-btn" onClick={() => onViewQbit(hash)}>查看 qB 任务</button>
                ) : null}
                {item.status === "uncertain" && hash ? (
                  <button
                    className="primary-btn"
                    onClick={() => void verify(item)}
                    disabled={verifying === item.request_id}
                  >
                    {verifying === item.request_id ? "核对中…" : "核对 qB"}
                  </button>
                ) : null}
                {UNSENT.has(item.status) && onGoFeed ? (
                  <button className="ghost-btn" onClick={onGoFeed}>回种子库重新选择</button>
                ) : null}
                <button
                  className="ghost-btn"
                  aria-expanded={open}
                  onClick={() => setExpanded(open ? null : item.request_id)}
                >
                  {open ? "收起详情" : "查看详情"}
                </button>
              </div>

              {check ? (
                <p className="muted small send-card-check" role="status">
                  核对于 {dateTime(check.at)}：{check.text}
                </p>
              ) : null}

              {open ? (
                <div className="send-card-detail">
                  <dl className="send-kv">
                    <div><dt>请求 ID</dt><dd>{item.request_id}</dd></div>
                    <div><dt>阶段</dt><dd>{item.stage || "—"}</dd></div>
                    <div><dt>目标保存路径</dt><dd>{item.target?.savepath || "尚无记录"}</dd></div>
                    <div><dt>目标分类</dt><dd>{item.target?.category || "尚无记录"}</dd></div>
                    {selected?.evidence_rev ? <div><dt>证据版本</dt><dd>{selected.evidence_rev}</dd></div> : null}
                    {selected?.source_id ? <div><dt>来源 ID</dt><dd>#{selected.source_id}</dd></div> : null}
                  </dl>
                  {summary ? (
                    <div className="send-summary">
                      {summary.unique_hashes !== undefined ? <span>唯一 hash {summary.unique_hashes}</span> : null}
                      <span>候选 {summary.included} 个</span>
                      <span>未入选 {summary.excluded}</span>
                      <span>进入实测 {summary.probed}</span>
                      <span>已实测 {summary.verified ?? summary.probed}</span>
                      <span>可发送 {summary.available}</span>
                      {summary.below !== undefined ? <span>实测不足 {summary.below}</span> : null}
                      <span>结果未知 {summary.unknown}</span>
                      <span>未入实测池 {summary.unprobed ?? Math.max(0, summary.included - summary.probed)}</span>
                      {summary.scope_total !== undefined ? (
                        <span>当前范围 {summary.scope_total} 个{summary.scope_truncated ? "（已截断）" : ""}</span>
                      ) : null}
                      <span>{summary.truncated ? "候选池已截断" : "候选池未截断"}</span>
                      {summary.primary_reasons && Object.keys(summary.primary_reasons).length ? (
                        <span className="muted">
                          主要未入选原因：
                          {Object.entries(summary.primary_reasons).map(([code, n]) => `${code} ×${n}`).join("；")}
                        </span>
                      ) : null}
                      {summary.reason && !rateLimitedText ? <span className="muted">{summary.reason}</span> : null}
                    </div>
                  ) : <p className="muted small">这条记录没有候选统计。</p>}
                </div>
              ) : null}
            </article>
          );
        })}
      </div>

      {total !== null && total > PAGE_SIZE ? (
        <div className="send-history-pager">
          <button
            className="ghost-btn"
            disabled={offset <= 0 || loading}
            onClick={() => setOffset(Math.max(0, offset - PAGE_SIZE))}
          >
            上一页
          </button>
          <span className="muted small">第 {page} / {pages} 页</span>
          <button
            className="ghost-btn"
            disabled={page >= pages || loading}
            onClick={() => setOffset(offset + PAGE_SIZE)}
          >
            下一页
          </button>
        </div>
      ) : null}
    </div>
  );
}

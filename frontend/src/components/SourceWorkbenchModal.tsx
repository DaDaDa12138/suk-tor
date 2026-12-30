import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api } from "../api";
import type { SourceWork, SourceWorkDetailResponse, SourceWorksResponse, SourceWorkVersion } from "../types";
import { Modal, Spinner } from "../ui";
import { bytes, dateTime } from "../format";

const PAGE = 20;

const KNOWN_PUBLISH_SOURCE_KINDS = new Set(["nyaa", "knaben", "apibay", "javdb", "rss"]);
const MAX_DATE_MS = 8_640_000_000_000_000;

function positiveFiniteTimestamp(value: unknown): number | null {
  if (typeof value !== "number" || !Number.isFinite(value) || value <= 0) return null;
  // 秒转毫秒后必须仍在 JS Date 可表示范围内，否则 dateTime/Intl 会抛 RangeError。
  const ms = value * 1000;
  if (!Number.isFinite(ms) || ms > MAX_DATE_MS) return null;
  const date = new Date(ms);
  return Number.isFinite(date.getTime()) ? value : null;
}

type VersionTimeDisplay = {
  firstText: string;
  firstTitle: string;
  sourceText: string;
  sourceTitle: string;
};

/**
 * 版本时间拆成两个独立语义：
 * - first_at 只是本来源第一次记录该版本的本地时间，不是上游发布时间或分享时间；
 * - posted_at 只有在 time_kind=source_published 且为有限正数时才是可信来源时间；
 *   JavBus 是分享时间，已知其它来源是来源发布时间，来源类型未知时保持中性，
 *   缺失/回退/非法值一律显示未确认，不拿 first_at 或回退值冒充。
 */
function versionTimeDisplay(
  version: Pick<SourceWorkVersion, "first_at" | "posted_at" | "time_kind">,
  sourceKind?: string | null,
): VersionTimeDisplay {
  const firstAt = positiveFiniteTimestamp(version.first_at);
  const postedAt = positiveFiniteTimestamp(version.posted_at);
  const kind = String(sourceKind ?? "").trim().toLowerCase();
  const firstText = firstAt
    ? `本来源首次收录 ${dateTime(firstAt)}`
    : "本来源首次收录未记录";
  const firstTitle = "本来源第一次记录该版本的时间，不是上游发布时间或分享时间";
  if (String(version.time_kind ?? "").trim() !== "source_published" || postedAt === null) {
    return {
      firstText,
      firstTitle,
      sourceText: "来源时间未确认",
      sourceTitle: "来源未提供可信来源时间（需要 time_kind=source_published 且 posted_at 为有限正数）；不回退到首次收录或缺失时的替代时间",
    };
  }
  if (kind === "javbus") {
    return {
      firstText,
      firstTitle,
      sourceText: `JavBus 分享时间 ${dateTime(postedAt)}`,
      sourceTitle: "JavBus shareDate 分享时间，不是种子发布时间或本来源首次收录时间",
    };
  }
  if (KNOWN_PUBLISH_SOURCE_KINDS.has(kind)) {
    return {
      firstText,
      firstTitle,
      sourceText: `来源发布时间 ${dateTime(postedAt)}`,
      sourceTitle: "来源提供并标记为可信来源时间（source_published），不是本来源首次收录时间",
    };
  }
  return {
    firstText,
    firstTitle,
    sourceText: `来源时间 ${dateTime(postedAt)}`,
    sourceTitle: "来源类型未知，仅显示来源提供的可信时间，不推断是发布时间还是分享时间",
  };
}

const FALLBACK_STATUS_LABELS: Record<string, string> = {
  detail: "详情资料齐全",
  partial: "仅部分详情",
  list_only: "仅列表资料",
  backfill_partial: "回填（仅旧资料）",
  unknown: "未知状态",
};

const FIELD_STATUS_LABELS: Record<string, string> = {
  valid: "有效",
  empty: "明确为空",
  missing: "缺失",
  invalid: "无效",
  conflict: "冲突",
  unknown: "未知",
  excluded: "策略排除",
  not_supported: "不支持",
};

function statusLabel(map: Record<string, string> | undefined, status: string): string {
  return (map ?? FALLBACK_STATUS_LABELS)[status] ?? status ?? "未知";
}

function fieldStatusLabel(status: string): string {
  return FIELD_STATUS_LABELS[status] ?? status ?? "未知";
}

function triState(value: number | null | undefined, yes: string, no: string): string {
  if (value === 1) return yes;
  if (value === 0) return no;
  return "未知";
}

function shorten(value: string | null | undefined, max = 80): string {
  const text = String(value ?? "");
  return text.length > max ? `${text.slice(0, max)}…` : text;
}

/**
 * v2026-12-23aa：来源作品资料工作台（只读）。
 *
 * 三条入口共用这一个视图：来源管理 → 某来源 → 作品资料；种子库卡片 →
 * 来源选择器 → 作品资料；以及作品资料「查看资料为何不完整」的字段证据。
 * 数据全部来自本地库（/api/sources/{id}/works），不触发抓取、不造版本。
 * 宽度 ≥1024 双栏（列表 + 详情）；<1024 单列钻取（列表 → 详情 → 返回）。
 */
export function SourceWorkbenchModal({
  sourceId,
  sourceName,
  sourceKind,
  initialWorkKey,
  onClose,
}: {
  sourceId: number;
  sourceName?: string;
  sourceKind?: string | null;
  initialWorkKey?: string;
  onClose: () => void;
}) {
  const [q, setQ] = useState("");
  const [query, setQuery] = useState({ q: "", status: "", offset: 0 });
  const { status, offset } = query;
  // 切回同一来源或重试相同参数时，也要区分前后两次请求。
  const request = useMemo(() => ({ sourceId, query }), [sourceId, query]);
  const [result, setResult] = useState<{
    request: typeof request;
    data: SourceWorksResponse;
  } | null>(null);
  const [failure, setFailure] = useState<{
    request: typeof request;
    message: string;
    cancelled: boolean;
  } | null>(null);

  const [selectedKey, setSelectedKey] = useState(initialWorkKey ?? "");
  const [mobileDetail, setMobileDetail] = useState(Boolean(initialWorkKey));
  const [detail, setDetail] = useState<SourceWorkDetailResponse | null>(null);
  const [detailKey, setDetailKey] = useState("");
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailError, setDetailError] = useState("");
  const [detailNonce, setDetailNonce] = useState(0);
  const [showEvidence, setShowEvidence] = useState(false);

  const listCtrl = useRef<AbortController | null>(null);
  const detailCtrl = useRef<AbortController | null>(null);

  useEffect(() => {
    const search = q.trim();
    if (search === query.q) return;
    const timer = window.setTimeout(() => {
      setQuery((prev) => ({ ...prev, q: search, offset: 0 }));
    }, 250);
    return () => window.clearTimeout(timer);
  }, [q, query.q]);

  function changeStatus(next: string) {
    if (next !== status) setQuery({ ...query, status: next, offset: 0 });
  }

  function clearFilters() {
    setQ("");
    setQuery({ q: "", status: "", offset: 0 });
  }

  useEffect(() => {
    let active = true;
    const controller = new AbortController();
    listCtrl.current = controller;
    const { sourceId, query } = request;
    api
      .sourceWorks(
        sourceId,
        { q: query.q, status: query.status || undefined, limit: PAGE, offset: query.offset },
        { signal: controller.signal },
      )
      .then((data) => {
        if (active) setResult({ request, data });
      })
      .catch((err: unknown) => {
        if (!active) return;
        const e = err as { code?: string; message?: string };
        const cancelled = e?.code === "cancelled";
        setFailure({
          request, cancelled,
          message: cancelled ? "已取消本次读取" : e?.message || "读取作品资料失败",
        });
      });
    return () => {
      active = false;
      controller.abort();
    };
  }, [request]);

  const detailContext = `${sourceId}|${selectedKey}`;
  useEffect(() => {
    if (!selectedKey) {
      setDetail(null);
      setDetailKey("");
      setDetailLoading(false);
      setDetailError("");
      return;
    }
    let active = true;
    const controller = new AbortController();
    detailCtrl.current = controller;
    setDetailKey(detailContext);
    setDetail(null);
    setDetailError("");
    setDetailLoading(true);
    api
      .sourceWork(sourceId, selectedKey, { signal: controller.signal })
      .then((res) => {
        if (active) setDetail(res);
      })
      .catch((err: unknown) => {
        if (!active) return;
        const e = err as { code?: string; message?: string };
        if (e.code === "cancelled") {
          setDetailError("已取消本次读取");
        } else {
          setDetailError(e.message || "读取作品详情失败");
        }
      })
      .finally(() => {
        if (active) setDetailLoading(false);
      });
    return () => {
      active = false;
      controller.abort();
    };
  }, [sourceId, selectedKey, detailContext, detailNonce]);

  const cancelList = useCallback(() => {
    listCtrl.current?.abort();
  }, []);
  const cancelDetail = useCallback(() => {
    detailCtrl.current?.abort();
  }, []);

  const openWork = useCallback((work: SourceWork) => {
    setSelectedKey(work.work_key);
    setMobileDetail(true);
    setShowEvidence(false);
  }, []);

  const backToList = useCallback(() => {
    setMobileDetail(false);
  }, []);

  // 同一来源可沿用状态选项和来源总数；列表、筛选条数和页码只显示本次请求的结果。
  const sourceData = result?.request.sourceId === sourceId ? result.data : null;
  const data = result?.request === request ? result.data : null;
  const listError = failure?.request === request ? failure : null;
  const listLoading = !data && !listError;
  const labels = sourceData?.status_labels ?? {};
  const statusOptions = sourceData?.status_options ?? [];
  const summary = sourceData?.summary;
  const items = data?.items ?? [];
  const total = data?.total ?? 0;
  const filtered = Boolean(query.q || status);
  const pageStart = total === 0 ? 0 : Math.min(offset + 1, total);
  const pageEnd = Math.min(offset + items.length, total);
  const activeDetail = detailKey === detailContext ? detail : null;
  const activeDetailError = detailKey === detailContext ? detailError : "";
  const detailWaiting = Boolean(selectedKey) && (detailKey !== detailContext || detailLoading);
  const work = activeDetail?.work ?? null;
  const fields = activeDetail?.fields ?? work?.fields ?? {};
  const fieldLabels = activeDetail?.field_labels ?? sourceData?.field_labels ?? {};
  const detailStatusLabels = activeDetail?.status_labels ?? labels;

  return (
    <Modal
      title="来源作品资料工作台"
      subtitle={`${sourceName ?? `来源 #${sourceId}`} · 只读本地库资料 · 不触发抓取、不伪造版本`}
      onClose={onClose}
      wide
      fixed
    >
      <div className="wk">
        <div className="wk-toolbar">
          <label className="wk-search">
            <span className="sr-only">搜索作品资料</span>
            <input
              type="search"
              placeholder="按作品标题或番号搜索（本地库）"
              value={q}
              onChange={(event) => setQ(event.target.value)}
            />
          </label>
          <div className="wk-status-tabs" role="group" aria-label="按作品资料状态筛选">
            <button
              type="button"
              className={`ghost-btn${status === "" ? " is-active" : ""}`}
              aria-pressed={status === ""}
              onClick={() => changeStatus("")}
            >
              全部 {summary ? summary.total : "—"}
            </button>
            {statusOptions.map((key) => (
              <button
                key={key}
                type="button"
                className={`ghost-btn${status === key ? " is-active" : ""}`}
                aria-pressed={status === key}
                onClick={() => changeStatus(key)}
              >
                {statusLabel(labels, key)} {summary?.by_status?.[key] ?? 0}
              </button>
            ))}
          </div>
        </div>

        {summary ? (
          <p className="muted small wk-summary">
            本来源作品 {summary.total} 条 · 有版本 {summary.with_versions} · 仅资料 {summary.metadata_only}
            {data && summary.total > 0 ? ` · 当前筛选 ${total} 条` : ""}
            {" · "}资料来自已完成的 JavBus 详情观测；没有观测到的字段显示「缺失」，不会伪造。
          </p>
        ) : null}

        <div className={`wk-grid${mobileDetail ? " is-detail" : ""}`}>
          <nav className="wk-list" aria-label="作品资料列表">
            {listLoading && !sourceData ? <Spinner label="读取作品资料…" /> : null}
            {listError ? (
              <div className="wk-error" role="alert">
                <p className="error">{listError.message}</p>
                <div className="wk-error-actions">
                  <button
                    type="button"
                    className="ghost-btn"
                    onClick={() => setQuery({ ...listError.request.query })}
                  >
                    重试
                  </button>
                  {listError.cancelled && filtered ? (
                    <button type="button" className="ghost-btn" onClick={clearFilters}>
                      清空筛选
                    </button>
                  ) : null}
                </div>
              </div>
            ) : null}
            {listLoading && sourceData ? (
              <p className="muted small wk-updating">
                正在读取作品资料…{" "}
                <button type="button" className="ghost-btn" onClick={cancelList}>
                  取消
                </button>
              </p>
            ) : null}
            {data && items.length === 0 ? (
              <div className="wk-empty">
                <p>{filtered ? "没有符合条件的作品资料。" : "该来源暂无作品资料。"}</p>
                {filtered ? (
                  <button type="button" className="ghost-btn" onClick={clearFilters}>
                    清空筛选
                  </button>
                ) : (
                  <p className="muted small">
                    资料来自已完成的来源观测；没有资料时不会编造作品或版本。
                  </p>
                )}
              </div>
            ) : null}
            {items.length ? (
              <ul className="wk-items">
                {items.map((item) => {
                  const active = item.work_key === selectedKey;
                  return (
                    <li key={item.work_key}>
                      <button
                        type="button"
                        className={`wk-item${active ? " is-active" : ""}`}
                        aria-pressed={active}
                        onClick={() => openWork(item)}
                      >
                        <span className="wk-item-title">{item.title || item.work_id}</span>
                        <span className="wk-item-meta">
                          {item.work_id} · {item.release_date || "日期未知"} ·{" "}
                          {statusLabel(labels, item.metadata_status || "unknown")}
                          {item.version_count ? ` · 版本 ${item.version_count}` : " · 仅资料"}
                        </span>
                      </button>
                    </li>
                  );
                })}
              </ul>
            ) : null}
            {total > PAGE ? (
              <div className="wk-pager">
                <button
                  type="button"
                  className="ghost-btn"
                  disabled={offset === 0}
                  onClick={() => setQuery({ ...query, offset: Math.max(0, offset - PAGE) })}
                >
                  上一页
                </button>
                <span className="muted small">
                  {pageStart}–{pageEnd} / 共 {total} 条
                </span>
                <button
                  type="button"
                  className="ghost-btn"
                  disabled={offset + PAGE >= total}
                  onClick={() => setQuery({ ...query, offset: offset + PAGE })}
                >
                  下一页
                </button>
              </div>
            ) : null}
          </nav>

          <section className="wk-detail" aria-label="作品资料详情">
            <button type="button" className="ghost-btn wk-back" onClick={backToList}>
              ← 返回作品列表
            </button>
            {!selectedKey ? (
              <div className="wk-empty">
                <p>选择一条作品查看字段证据与本地版本。</p>
                <p className="muted small">
                  「查看资料为何不完整」会列出每个字段的状态、原因、最近观测与最近一次尝试。
                </p>
              </div>
            ) : detailWaiting ? (
              <Spinner label="读取作品详情…" />
            ) : activeDetailError ? (
              <div className="wk-error" role="alert">
                <p className="error">{activeDetailError}</p>
                <div className="wk-error-actions">
                  <button
                    type="button"
                    className="ghost-btn"
                    onClick={() => setDetailNonce((n) => n + 1)}
                    disabled={detailLoading}
                  >
                    重试
                  </button>
                  {detailLoading ? (
                    <button type="button" className="ghost-btn" onClick={cancelDetail}>
                      取消
                    </button>
                  ) : null}
                </div>
              </div>
            ) : work ? (
              <>
                <div className="wk-detail-head">
                  <h3>{work.title || work.work_id}</h3>
                  <div className="wk-chips">
                    <span className="chip">
                      {statusLabel(detailStatusLabels, work.metadata_status || "unknown")}
                    </span>
                    <span className="chip">{work.work_id}</span>
                    <span className="chip">修订 {work.metadata_revision ?? 1}</span>
                    {work.version_count ? (
                      <span className="chip">本地版本 {work.version_count}</span>
                    ) : (
                      <span className="chip">仅资料 · 无版本</span>
                    )}
                  </div>
                </div>

                <dl className="wk-facts">
                  <div><dt>发售日期</dt><dd>{work.release_date || "缺失"}</dd></div>
                  <div><dt>时长</dt><dd>{work.duration_min != null ? `${work.duration_min} 分钟` : "缺失"}</dd></div>
                  <div>
                    <dt>封面引用</dt>
                    <dd>
                      {work.cover_status === "reference_only"
                        ? `仅引用${work.cover_width ? ` · ${work.cover_width}×${work.cover_height}` : ""}`
                        : work.cover_status || "无"}
                    </dd>
                  </div>
                  <div><dt>最近观测</dt><dd>{work.observed_at ? dateTime(work.observed_at) : "未知"}</dd></div>
                  <div><dt>标题来源</dt><dd>{work.title_source || "未知"}</dd></div>
                </dl>

                <div className="wk-section">
                  <h4>稳定属性</h4>
                  {work.properties.length ? (
                    <ul className="wk-prop-list">
                      {work.properties.map((p) => (
                        <li key={`${p.role}:${p.property_id}:${p.name}`}>
                          <span className="chip">{p.role}</span> {p.name}
                          {p.legacy ? <span className="muted small"> · 旧格式（无稳定 ID）</span> : null}
                        </li>
                      ))}
                    </ul>
                  ) : (
                    <p className="muted small">没有可用的稳定属性。</p>
                  )}
                </div>

                {work.tags.length ? (
                  <div className="wk-section">
                    <h4>标签</h4>
                    <p className="wk-tags">
                      {work.tags.map((tag) => (
                        <span key={tag} className="chip">{tag}</span>
                      ))}
                    </p>
                  </div>
                ) : null}

                {work.similar && work.similar.length ? (
                  <div className="wk-section">
                    <h4>关联作品（本地）</h4>
                    <p className="wk-tags">
                      {work.similar.slice(0, 24).map((key) => (
                        <span key={key} className="chip">{key}</span>
                      ))}
                      {work.similar.length > 24 ? (
                        <span className="muted small">等 {work.similar.length} 个</span>
                      ) : null}
                    </p>
                  </div>
                ) : null}

                <div className="wk-section">
                  <div className="wk-section-head">
                    <h4>字段证据</h4>
                    <button
                      type="button"
                      className="ghost-btn"
                      aria-expanded={showEvidence}
                      onClick={() => setShowEvidence((v) => !v)}
                    >
                      {showEvidence ? "收起字段证据" : "查看资料为何不完整"}
                    </button>
                  </div>
                  {showEvidence ? (
                    <div className="dh-table-wrap">
                      <table className="download-history-table wk-evidence">
                        <thead>
                          <tr>
                            <th>字段</th>
                            <th>当前状态</th>
                            <th>原因 / 原始值</th>
                            <th>最近观测</th>
                            <th>最近一次尝试</th>
                          </tr>
                        </thead>
                        <tbody>
                          {Object.entries(fields).map(([field, ev]) => (
                            <tr key={field}>
                              <td>
                                {fieldLabels[field] ?? field}
                                <div className="muted small">{field}</div>
                              </td>
                              <td>
                                <span className={`wk-fstatus wk-fstatus-${ev.status}`}>
                                  {fieldStatusLabel(ev.status)}
                                </span>
                                {ev.truncated ? <div className="muted small">列表被截断（已与旧值合并）</div> : null}
                              </td>
                              <td>
                                {ev.reason ? <div>{ev.reason}</div> : null}
                                {ev.raw_value ? (
                                  <div className="muted small wk-raw" title={String(ev.raw_value)}>
                                    {shorten(ev.raw_value)}
                                  </div>
                                ) : null}
                                {!ev.reason && !ev.raw_value ? <span className="muted">—</span> : null}
                              </td>
                              <td>{ev.observed_at ? dateTime(ev.observed_at) : "—"}</td>
                              <td>
                                {ev.attempt_status ? (
                                  <>
                                    <span>{fieldStatusLabel(ev.attempt_status)}</span>
                                    {ev.attempt_at ? (
                                      <div className="muted small">{dateTime(ev.attempt_at)}</div>
                                    ) : null}
                                  </>
                                ) : (
                                  <span className="muted">—</span>
                                )}
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  ) : (
                    <p className="muted small">
                      展开后列出每个字段的当前值来源、为什么缺失或无效、最近观测时间与最近一次尝试。
                    </p>
                  )}
                </div>

                <div className="wk-section">
                  <h4>本地版本记录</h4>
                  <p className="muted small">
                    首次收录仅表示本来源第一次记录该版本；来源时间按来源类型与可信时间字段单独展示，缺失、回退或非法值不冒充来源时间。
                  </p>
                  {activeDetail?.versions.length ? (
                    <ul className="wk-versions">
                      {activeDetail.versions.map((v) => {
                        const times = versionTimeDisplay(v, sourceKind);
                        return (
                          <li key={v.infohash}>
                            <div className="wk-version-top">
                              <b>{v.title || v.version_title_raw || "未命名版本"}</b>
                              <span className="muted small">{v.infohash.slice(0, 12)}…</span>
                            </div>
                            <div className="muted small wk-version-meta">
                              {bytes(v.size_bytes)} · {v.magnet_id ? `磁力 ID ${v.magnet_id}` : "无磁力 ID"} ·{" "}
                              {triState(v.is_hd, "HD", "非 HD")} ·{" "}
                              {triState(v.has_subtitle, "有字幕", "无字幕")}
                              {" · "}
                              <span title={times.firstTitle}>{times.firstText}</span>
                              {" · "}
                              <span title={times.sourceTitle}>{times.sourceText}</span>
                            </div>
                          </li>
                        );
                      })}
                    </ul>
                  ) : (
                    <p className="muted small">暂无本地版本记录；该作品只有资料，不伪造版本行。</p>
                  )}
                </div>
              </>
            ) : null}
          </section>
        </div>
      </div>
    </Modal>
  );
}

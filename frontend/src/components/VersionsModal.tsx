import { useEffect, useMemo, useRef, useState } from "react";
import { api } from "../api";
import type { CodeLive, CodeVersions, DeferredItem, LiveVersion, SourceOption, Torrent } from "../types";
import { bytes, compactDateTime, dateTime, formatEvidenceTime, issueTimeOf, precisionLabel, relative, workReleaseOf } from "../format";
import { Modal, Spinner, useToast } from "../ui";
import { useSmart, smartFallbackRateLimitText, smartLimited, smartMaxLabel, smartResultLine, smartSuccess } from "../smart";

/**
 * 同一番号的多版本选择器。
 *
 * 每条独立 infohash 是一行；同一 hash 有多个来源时只算一个版本，
 * 由用户显式选择来源，发送/等待都带同一组 {infohash, source_id, evidence_rev}。
 * 多来源未选择时不给发送入口；禁用/缺失/冲突只显示原因。
 */
type VersionRow = Torrent & Partial<LiveVersion> & {
  selectedOption?: SourceOption | null;
  availableOptions?: SourceOption[];
  staticBest?: boolean;
  liveRecommended?: boolean;
  liveFresh?: boolean;
  /** 库内记录的做种数；live 探测后 item.seeders 被实测值覆盖，原值保留用于并排对比 */
  collectedSeeders?: number;
};

type WaitRecord = DeferredItem & {
  source_id?: number | null;
  auth_source_id?: number | null;
  evidence_rev?: string | null;
  selected_rev?: string | null;
};

type WaitState =
  | { status: "authorized"; key: string }
  | { status: "blocked"; reason: string }
  | { status: "protected"; reason: string }
  | { status: "unsynced"; reason: string };

function waitItemBelongsToHash(raw: DeferredItem, hash: string): boolean {
  const item = raw as WaitRecord;
  const target = hash.toLowerCase();
  const itemHash = String(item.infohash || "").toLowerCase();
  if (itemHash === target) return true;
  if (String(item.selected_hash || "").toLowerCase() !== target) return false;
  return item.scope === "work_code" || itemHash.startsWith("wc:");
}

const REASON_LABELS: Record<string, string> = {
  invalid_hash: "哈希无效",
  evidence_missing: "来源证据缺失",
  size_conflict: "来源体积证据冲突",
  size_unknown: "体积未知",
  size_out_of_range: "大小不在 1–10 GiB 范围",
  source_or_code_mismatch: "来源或番号不匹配",
  sample_or_trailer: "样片或预告",
  unrelated_collection: "合集或无关内容",
  seeders_below_threshold: "实测做种低于阈值",
  not_probed: "尚未实测（不视为死种）",
  probe_expired: "探测已过期，需重新检测",
  quality_conflict: "清晰度证据冲突",
  quality_unknown: "清晰度未知",
  time_conflict: "时间证据冲突",
  excluded: "不符合发送条件",
};
function reasonLabel(code: string): string {
  return REASON_LABELS[code] || code;
}

const LIVE_TTL_SEC = 300;

function waitKey(infohash: string, sourceId?: number, evidenceRev?: string): string {
  return `${infohash}:${sourceId ?? 0}:${evidenceRev ?? ""}`;
}

function usableOptions(item: Torrent, sourceId?: number): SourceOption[] {
  const opts = item.source_options ?? [];
  return sourceId ? opts.filter((o) => o.source_id === sourceId) : opts;
}

function optionLabel(opt: SourceOption): string {
  return `${opt.name}（#${opt.source_id}）${opt.enabled ? "" : " · 已禁用"}`;
}

function availabilityText(row: VersionRow, threshold: number): string {
  switch (row.availability) {
    case "available":
      return `已实测可发送（做种 ${row.seeders ?? 0}，阈值 ${threshold}）`;
    case "insufficient":
      return `实测做种不足（做种 ${row.seeders ?? 0}，阈值 ${threshold}）`;
    case "expired":
      return "上次探测已过期（不视为死种，可重新检测）";
    case "unprobed":
    default:
      return "尚未实测（不视为死种）";
  }
}

function timeOf(row: VersionRow) {
  const issue = issueTimeOf(row);
  const first = row.first_seen;
  const firstLabel = first ? formatEvidenceTime(first, "second", null, true) || compactDateTime(first) : "";
  if (issue.kind === "javbus_share") {
    if (issue.timestamp && issue.compact) {
      return {
        label: issue.compact,
        note: `JavBus 分享 ${issue.compact}（${issue.precisionLabel}）`,
        trusted: true,
        issue,
        firstLabel,
      };
    }
    return {
      label: firstLabel || "未确认",
      note: `JavBus 分享未确认${firstLabel ? " · 首次发现 " + firstLabel : ""}`,
      trusted: false,
      issue,
      firstLabel,
    };
  }
  if (issue.kind === "torrent_published") {
    return {
      label: issue.compact || firstLabel || "未确认",
      note: `种子发布 ${issue.compact}（${issue.precisionLabel}）`,
      trusted: true,
      issue,
      firstLabel,
    };
  }
  if (issue.conflict) {
    return {
      label: firstLabel || "未确认",
      note: `时间证据冲突，${issue.expectedKind === "javbus_share" ? "JavBus 分享未确认" : "发布时间未确认"}${firstLabel ? " · 首次发现 " + firstLabel : ""}`,
      trusted: false,
      issue,
      firstLabel,
    };
  }
  return {
    label: firstLabel || "未确认",
    note: firstLabel ? `发布时间未确认 · 首次发现 ${firstLabel}` : "发布时间未确认",
    trusted: false,
    issue,
    firstLabel,
  };
}

function buildRow(
  item: Torrent,
  choice: Record<string, number>,
  live: CodeLive | null,
  liveExpired: boolean,
  sourceId?: number,
): VersionRow {
  const options = usableOptions(item, sourceId);
  const enabled = options.filter((o) => o.enabled);
  const selectedOption =
    options.find((o) => o.source_id === choice[item.infohash]) ?? (enabled.length === 1 ? enabled[0] : undefined);
  const row: VersionRow = {
    ...item,
    availableOptions: options,
    selectedOption: selectedOption ?? null,
    staticBest: Boolean(item.recommended),
    liveRecommended: false,
    liveFresh: false,
    collectedSeeders: item.seeders,
  };
  if (selectedOption) {
    row.source_id = selectedOption.source_id;
    row.source_kind = selectedOption.kind || item.source_kind;
    row.evidence_rev = selectedOption.evidence_rev;
    row.evidence_source = selectedOption.evidence_source;
    row.title = selectedOption.title || item.title;
    row.work_title = selectedOption.work_title || item.work_title;
    row.version_tags = selectedOption.version_tags || "";
    row.size_bytes = selectedOption.size_bytes;
    row.size_conflict = Boolean(selectedOption.size_conflict);
    const sameSourceContext = options.length === 1;
    const has = (key: keyof SourceOption) => Object.prototype.hasOwnProperty.call(selectedOption, key);
    row.time_kind = selectedOption.time_kind ?? null;
    row.time_precision = selectedOption.time_precision ?? null;
    row.torrent_posted_at = selectedOption.torrent_posted_at ?? null;
    row.source_published_at = selectedOption.source_published_at ?? null;
    row.first_seen = selectedOption.first_seen ?? undefined;
    // 新契约按来源整体替换时间证据；旧接口缺字段时只有“唯一来源上下文”才保守
    // 沿用行级证据，多来源/混合上下文一律清空，绝不用全局或别源冲突填本源。
    if (has("time_source")) row.time_source = selectedOption.time_source ?? null;
    else if (!sameSourceContext) row.time_source = undefined;
    if (has("time_conflict")) row.time_conflict = Boolean(selectedOption.time_conflict);
    else if (!sameSourceContext) row.time_conflict = false;
    if (has("time_date")) row.time_date = selectedOption.time_date ?? null;
    else if (!sameSourceContext) row.time_date = undefined;
    if (has("time_tz")) row.time_tz = selectedOption.time_tz ?? null;
    else if (!sameSourceContext) row.time_tz = undefined;
    if (has("time_raw")) row.time_raw = selectedOption.time_raw ?? null;
    else if (!sameSourceContext) row.time_raw = undefined;
    if (has("time_is_proxy")) row.time_is_proxy = selectedOption.time_is_proxy ?? undefined;
    else if (!sameSourceContext) row.time_is_proxy = undefined;
    const hasReleaseEvidence = has("site_release_at") || has("release_date") || has("work");
    if (hasReleaseEvidence) {
      row.site_release_at = selectedOption.site_release_at ?? null;
      row.release_date = selectedOption.release_date ?? null;
      const optWork = selectedOption.work;
      row.work = optWork
        ? ({
            ...(item.work ?? {}),
            release_date: optWork.release_date ?? null,
            release_precision: optWork.release_precision ?? null,
          } as Torrent["work"])
        : null;
    } else if (!sameSourceContext) {
      row.site_release_at = null;
      row.release_date = null;
      row.work = null;
    }
    row.quality_label = selectedOption.quality_label;
    row.quality_tier = selectedOption.quality_tier;
    row.quality_evidence = selectedOption.quality_evidence;
    row.quality_confidence = selectedOption.quality_confidence;
    row.eligible = selectedOption.eligible;
    row.sendable = selectedOption.sendable;
    row.availability = selectedOption.availability;
    row.checked_at = selectedOption.checked_at;
    row.reasons = selectedOption.reasons;
    row.reason_text = selectedOption.reason_text;
  }
  const liveItem = live?.items.find((l) => l.infohash === item.infohash);
  if (liveItem && !liveExpired) {
    row.seeders = liveItem.seeders;
    row.leechers = liveItem.leechers;
    row.completed = liveItem.completed;
    row.liveFresh = true;
    if (selectedOption) {
      // 只接受同一来源且同一证据版本的实测结果；旧响应/别的来源不覆盖当前证据。
      const liveOpt = (liveItem.source_options ?? []).find(
        (o) => o.source_id === selectedOption.source_id && o.evidence_rev === selectedOption.evidence_rev,
      );
      if (liveOpt) {
        row.quality_label = liveOpt.quality_label;
        row.quality_tier = liveOpt.quality_tier;
        row.quality_evidence = liveOpt.quality_evidence;
        row.quality_confidence = liveOpt.quality_confidence;
        row.eligible = liveOpt.eligible;
        row.sendable = liveOpt.sendable;
        row.availability = liveOpt.availability;
        row.checked_at = liveOpt.checked_at;
        row.reasons = liveOpt.reasons;
        row.reason_text = liveOpt.reason_text;
        row.liveRecommended = Boolean(sourceId && liveItem.recommended);
      }
    } else if (!selectedOption) {
      row.eligible = liveItem.eligible ?? item.eligible;
      row.reason_text = liveItem.reason_text ?? item.reason_text;
      row.reasons = liveItem.reasons ?? item.reasons;
    }
  }
  if (liveExpired && selectedOption) {
    row.sendable = false;
    row.availability = "expired";
    row.reason_text = "上次探测已过期，请重新检测活跃度";
    row.liveRecommended = false;
  }
  return row;
}

export function VersionsModal({
  codeKey,
  current,
  onClose,
  onDownload,
  busy,
  sourceId,
  discover,
  scope,
  followed = false,
  onToggleFollow,
}: {
  codeKey: string;
  current: string;
  onClose: () => void;
  onDownload: (item: Torrent, opts?: { source_id?: number; evidence_rev?: string }) => Promise<boolean | import("../downloadErrors").SendOutcome>;
  busy: Set<string>;
  /** 当前来源视图：只参与该来源见过的版本与推荐 */
  sourceId?: number;
  /** 从新发现视图打开时带入的窗口范围；只影响“本窗口版本”查看，不静默放宽 */
  discover?: { category: string; days: number; anchor: number };
  /** 与列表完全一致的筛选范围（发现分类/时间窗口/来源/搜索/大小/评分/历史等） */
  scope?: Record<string, string | number | boolean | undefined | null>;
  followed?: boolean;
  onToggleFollow?: (codeKey: string) => void;
}) {
  const toast = useToast();
  const liveSeq = useRef(0);
  const waitEpochRef = useRef(0);
  const waitSeqRef = useRef<Record<string, number>>({});
  const [data, setData] = useState<CodeVersions | null>(null);
  const [error, setError] = useState("");
  const [live, setLive] = useState<CodeLive | null>(null);
  const [threshold, setThreshold] = useState<number | undefined>(undefined);
  const [checking, setChecking] = useState(false);
  const [checkedAt, setCheckedAt] = useState(0);
  const [waiting, setWaiting] = useState<Set<string>>(new Set());
  const [waitingBusy, setWaitingBusy] = useState<Set<string>>(new Set());
  const [waitStates, setWaitStates] = useState<Record<string, WaitState>>({});
  const [waitChecking, setWaitChecking] = useState("");
  const waitingRef = useRef(waiting);
  waitingRef.current = waiting;
  const [choice, setChoice] = useState<Record<string, number>>({});
  const [selected, setSelected] = useState<string | null>(null);
  const [filter, setFilter] = useState<"eligible" | "all" | "excluded">("eligible");
  const [sentKey, setSentKey] = useState<string>("");
  const [nowSec, setNowSec] = useState(() => Math.floor(Date.now() / 1000));
  const [scopeView, setScopeView] = useState<"hit" | "window" | "all">("hit");
  const [compare, setCompare] = useState<string[]>([]);
  const discKey = discover ? `${discover.category}:${discover.days}:${discover.anchor}` : "";
  const scopeKey = scope ? JSON.stringify(scope) : "";

  useEffect(() => {
    let alive = true;
    liveSeq.current += 1;
    waitEpochRef.current += 1;
    waitSeqRef.current = {};
    setLive(null);
    setCheckedAt(0);
    setData(null);
    setError("");
    setSelected(null);
    setFilter("eligible");
    setSentKey("");
    setWaiting(new Set());
    setWaitingBusy(new Set());
    setWaitStates({});
    setWaitChecking("");
    setCompare([]);
    setScopeView("hit");
    api
      .codeVersions(codeKey, sourceId, discover, scope)
      .then((result) => {
        if (alive) {
          setData(result);
          setThreshold(result.threshold);
          // 始终默认「当前筛选命中」；没有命中就显示空，不回退到全部版本。
          setScopeView("hit");
        }
      })
      .catch((err: Error) => {
        if (alive) setError(err.message);
      });
    return () => {
      alive = false;
      liveSeq.current += 1;
      waitEpochRef.current += 1;
    };
    // discKey captures discover category/days/anchor; discover object identity is not stable
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [codeKey, sourceId, discKey, scopeKey, current]);

  useEffect(() => {
    if (!data) return;
    setChoice((prev) => {
      const next: Record<string, number> = {};
      for (const item of data.items) {
        const opts = usableOptions(item, sourceId).filter((o) => o.enabled);
        const kept = prev[item.infohash];
        if (kept && opts.some((o) => o.source_id === kept)) next[item.infohash] = kept;
        else if (opts.length === 1) next[item.infohash] = opts[0].source_id;
      }
      return next;
    });
  }, [data, sourceId]);

  useEffect(() => {
    if (!checkedAt) return;
    setNowSec(Math.floor(Date.now() / 1000));
    const timer = window.setInterval(() => setNowSec(Math.floor(Date.now() / 1000)), 30000);
    return () => window.clearInterval(timer);
  }, [checkedAt]);

  const workSmart = useSmart(`c:${String(codeKey).toUpperCase()}`);
  const exactSmart = useSmart(`h:${current}`);
  const smart =
    workSmart && exactSmart
      ? (exactSmart.startedAt || 0) > (workSmart.startedAt || 0) ? exactSmart : workSmart
      : workSmart || exactSmart;
  const smartResult = smart?.result;
  const smartSel = smartResult?.selected;
  const smartOk = smartSuccess(smartResult);

  useEffect(() => {
    if (!data || !smartSel?.infohash) return;
    if (!data.items.some((item) => item.infohash === smartSel.infohash)) return;
    setScopeView("hit");
    setSelected(smartSel.infohash);
    if (smartSel.source_id) {
      setChoice((prev) => ({ ...prev, [smartSel.infohash]: smartSel.source_id as number }));
    }
  }, [data, smartSel?.infohash, smartSel?.source_id, smart?.requestId]);

  const liveExpired = Boolean(checkedAt) && nowSec - checkedAt >= LIVE_TTL_SEC;

  const checkLive = async () => {
    if (checking) return;
    if (browseOnly) {
      toast("info", "浏览范围不发起探测；请切回「当前筛选命中」后再检测");
      return;
    }
    setChecking(true);
    const requestId = ++liveSeq.current;
    try {
      // 5 分钟内复用后端缓存，频繁点击不会放大公共 tracker 探测。
      const out: CodeLive = await api.codeLive(codeKey, false, sourceId);
      if (requestId !== liveSeq.current) return;
      setLive(out);
      setCheckedAt(out.checked_at);
      setThreshold(out.threshold);
      // 探测按整作品执行（后端按番号+来源缓存，有限候选、不绕过冷却）。
      // 结果按当前命中范围分别计数，避免把范围外版本说成「可发送」。
      const hitHashes = new Set(rows.map((row) => row.infohash));
      const availableAll = out.items.filter((item) => item.sendable).length;
      const availableHit = out.items.filter((item) => item.sendable && hitHashes.has(item.infohash)).length;
      const source = out.cached ? "整作品探测（缓存结果）" : "整作品探测";
      if (availableHit > 0) toast("ok", `${source}：当前范围 ${availableHit} 个版本达到做种阈值，可发送`);
      else if (availableAll > 0) toast("info", `${source}：整作品有 ${availableAll} 个可发送版本，但不在当前筛选范围；切换范围后查看`);
      else if (out.items.length) toast("info", `${source}：整作品暂无达到做种阈值的版本；可登记等待`);
      else toast("info", `${source}：1–10 GiB 范围内暂无可发送版本`);
    } catch (err) {
      if (requestId === liveSeq.current) toast("err", (err as Error).message);
    } finally {
      if (requestId === liveSeq.current) setChecking(false);
    }
  };

  const aliasVerified = Boolean(data?.identity && data.identity.status === "verified" && data.identity.keys.length > 1);
  const browseOnly = scopeView !== "hit";
  const baseItems = useMemo(() => {
    if (!data) return [];
    if (scopeView === "window") return data.window_items ?? [];
    if (scopeView === "all") return data.all_items ?? data.items;
    return data.hit_items ?? data.items;
  }, [data, scopeView]);
  const rows = useMemo<VersionRow[]>(() => {
    if (!data) return [];
    const out = baseItems.map((item) => buildRow(item, choice, live, liveExpired, sourceId));
    // 浏览层只读：不提供可发送选择，避免用弹窗里的旧选择去发送范围外版本。
    return browseOnly ? out.map((row) => ({ ...row, sendable: false })) : out;
  }, [data, baseItems, choice, live, liveExpired, sourceId, browseOnly]);

  const windowScoped = Boolean(discover && data?.discover);
  const scopedRows = rows;
  const eligible = scopedRows.filter((item) => item.eligible);
  const excluded = scopedRows.filter((item) => !item.eligible);
  const selectedRow = scopeView === "hit" ? rows.find((r) => r.infohash === selected) ?? null : null;
  const selectedOption = selectedRow?.selectedOption ?? null;
  const workTitle = rows.find((r) => r.work_title)?.work_title || "";
  const staticPick = scopedRows.find((r) => r.staticBest && r.eligible) ?? null;
  const liveVerified = scopedRows.filter((r) => r.liveFresh).length;
  const liveAvailable = scopedRows.filter((r) => r.sendable).length;
  const shownRows = filter === "excluded" ? excluded : filter === "all" ? [...eligible, ...excluded] : eligible;
  const compareRows = rows.filter((r) => compare.includes(r.infohash));
  const toggleCompare = (hash: string) => {
    setCompare((prev) => {
      if (prev.includes(hash)) return prev.filter((h) => h !== hash);
      if (prev.length >= 3) {
        toast("info", "最多并排对比 3 个版本，请先移出一个");
        return prev;
      }
      return [...prev, hash];
    });
  };

  const approximate = useMemo(() => {
    const marked = new Set<string>();
    for (let i = 0; i < rows.length; i += 1) {
      for (let j = i + 1; j < rows.length; j += 1) {
        const a = rows[i];
        const b = rows[j];
        if (!a.size_bytes || !b.size_bytes) continue;
        const diff = Math.abs(a.size_bytes - b.size_bytes);
        const tolerance = Math.max(1024 * 1024, Math.max(a.size_bytes, b.size_bytes) * 0.01);
        if (diff <= tolerance) {
          marked.add(a.infohash);
          marked.add(b.infohash);
        }
      }
    }
    return marked;
  }, [rows]);

  const nextWaitSeq = (hash: string) => {
    const next = (waitSeqRef.current[hash] ?? 0) + 1;
    waitSeqRef.current[hash] = next;
    return next;
  };
  const isWaitCurrent = (hash: string, seq: number, epoch: number) =>
    epoch === waitEpochRef.current && waitSeqRef.current[hash] === seq;
  const replaceWaitingForHash = (hash: string, key: string | null) => {
    const prefix = `${hash}:`;
    setWaiting((prev) => {
      const next = new Set([...prev].filter((waitingKey) => !waitingKey.startsWith(prefix)));
      if (key) next.add(key);
      return next;
    });
  };
  const applyWaitItem = (hash: string, raw: DeferredItem): WaitState => {
    const item = raw as WaitRecord;
    if (!waitItemBelongsToHash(raw, hash)) {
      const state: WaitState = { status: "unsynced", reason: "返回的候补记录与当前版本不匹配" };
      replaceWaitingForHash(hash, null);
      setWaitStates((prev) => ({ ...prev, [hash]: state }));
      return state;
    }
    const scope = item.scope;
    if (scope && scope !== "exact_hash") {
      const state: WaitState = {
        status: "protected",
        reason: item.retry_reason || item.policy_reason || "该番号已有按番号等待授权，不能按单版本更改来源",
      };
      replaceWaitingForHash(hash, null);
      setWaitStates((prev) => ({ ...prev, [hash]: state }));
      return state;
    }
    const active = item.status === "authorized_waiting" || item.status === "waiting";
    const policy = item.policy_state ?? "authorized";
    const authorized = active && policy === "authorized" && item.auth_state !== "review";
    if (authorized) {
      const sid = item.selected_source_id ?? item.auth_source_id ?? item.source_id;
      const rev = item.evidence_rev ?? item.selected_rev;
      if (sid == null || !rev) {
        const state: WaitState = { status: "unsynced", reason: "候补记录缺少来源或证据版本，无法确认等待归属" };
        replaceWaitingForHash(hash, null);
        setWaitStates((prev) => ({ ...prev, [hash]: state }));
        return state;
      }
      const key = waitKey(hash, Number(sid), String(rev));
      const state: WaitState = { status: "authorized", key };
      replaceWaitingForHash(hash, key);
      setWaitStates((prev) => ({ ...prev, [hash]: state }));
      return state;
    }
    const terminal = item.status === "sent" || item.status === "confirmed_present";
    const uncertain = item.policy_state === "uncertain" || item.terminal_reason === "send_unconfirmed";
    const protectedState = item.retry_allowed === false || uncertain || terminal || (item.checking === true && !authorized);
    if (protectedState) {
      const state: WaitState = {
        status: "protected",
        reason: item.retry_reason || item.policy_reason || item.error || "当前候补状态不允许重新登记",
      };
      replaceWaitingForHash(hash, null);
      setWaitStates((prev) => ({ ...prev, [hash]: state }));
      return state;
    }
    const state: WaitState = {
      status: "blocked",
      reason: item.retry_reason || item.policy_reason || "原授权已失效，请重新选择来源与版本后确认",
    };
    replaceWaitingForHash(hash, null);
    setWaitStates((prev) => ({ ...prev, [hash]: state }));
    return state;
  };
  const readWaitState = async (hash: string): Promise<{ ok: true; item: WaitRecord | null } | { ok: false }> => {
    const deferredApi = (api as unknown as {
      deferred?: (params: { status?: string; limit?: number; offset?: number; q?: string; sort?: string }) => Promise<{ ok: boolean; items?: DeferredItem[] }>;
    }).deferred;
    if (typeof deferredApi !== "function") return { ok: false };
    const query = async (q: string) => {
      try {
        const result = await deferredApi({ status: "", limit: 200, offset: 0, q, sort: "last_at" });
        if (!result || result.ok === false) return { ok: false as const };
        const items = Array.isArray(result.items) ? result.items : [];
        return { ok: true as const, items };
      } catch {
        return { ok: false as const };
      }
    };
    const target = hash.toLowerCase();
    const exactOf = (items: DeferredItem[]) =>
      items.find((item) => waitItemBelongsToHash(item, hash));
    const byHash = await query(hash);
    if (!byHash.ok) return { ok: false };
    const found = exactOf(byHash.items);
    if (found) return { ok: true, item: found as WaitRecord };
    if (codeKey && codeKey.toLowerCase() !== target) {
      const byCode = await query(codeKey);
      if (!byCode.ok) return { ok: false };
      const foundByCode = exactOf(byCode.items);
      if (foundByCode) return { ok: true, item: foundByCode as WaitRecord };
    }
    return { ok: true, item: null };
  };
  const markWaitUnsynced = (hash: string) => {
    const state: WaitState = {
      status: "unsynced",
      reason: "等待状态未同步，无法确认原来源授权是否仍有效",
    };
    replaceWaitingForHash(hash, null);
    setWaitStates((prev) => ({ ...prev, [hash]: state }));
  };
  const reconcileFailedWait = async (hash: string, seq: number, epoch: number, err: unknown) => {
    const error = err as { message?: string; code?: string; body?: unknown; item?: DeferredItem };
    const bodyItem = error && typeof error.body === "object" && error.body
      ? (error.body as { item?: DeferredItem }).item
      : undefined;
    const returned = bodyItem ?? error.item;
    if (returned && waitItemBelongsToHash(returned, hash)) {
      if (!isWaitCurrent(hash, seq, epoch)) return;
      applyWaitItem(hash, returned);
      return;
    }
    const read = await readWaitState(hash);
    if (!isWaitCurrent(hash, seq, epoch)) return;
    if (read.ok && read.item) {
      applyWaitItem(hash, read.item);
      return;
    }
    if (read.ok && !read.item) {
      // 空列表或只有其他 hash 都不能证明旧授权已不存在：按未同步处理，不伪装成正常放行。
      markWaitUnsynced(hash);
      return;
    }
    if (error.code === "verification_required" || error.code === "already_sent") {
      const state: WaitState = {
        status: "protected",
        reason: error.message || "当前候补状态不允许重新登记",
      };
      replaceWaitingForHash(hash, null);
      setWaitStates((prev) => ({ ...prev, [hash]: state }));
      return;
    }
    if (error.code === "checking") {
      const existingKey = [...waitingRef.current].find((waitingKey) => waitingKey.startsWith(`${hash}:`));
      if (existingKey) {
        setWaitStates((prev) => ({ ...prev, [hash]: { status: "authorized", key: existingKey } }));
        return;
      }
    }
    markWaitUnsynced(hash);
  };
  const recheckWaitState = async (hash: string) => {
    if (waitChecking === hash) return;
    const epoch = waitEpochRef.current;
    const seq = nextWaitSeq(hash);
    setWaitChecking(hash);
    try {
      const read = await readWaitState(hash);
      if (!isWaitCurrent(hash, seq, epoch)) return;
      if (read.ok && read.item) {
        applyWaitItem(hash, read.item);
      } else {
        markWaitUnsynced(hash);
      }
    } finally {
      if (epoch === waitEpochRef.current) {
        setWaitChecking((prev) => (prev === hash ? "" : prev));
      }
    }
  };

  const waitFor = async () => {
    if (!selectedRow || !selectedOption) return;
    const hash = selectedRow.infohash;
    const sourceId = selectedOption.source_id;
    const evidenceRev = selectedOption.evidence_rev || "";
    const key = waitKey(hash, sourceId, evidenceRev);
    const hashPrefix = `${hash}:`;
    if (waitStates[hash]?.status === "protected") return;
    if (waiting.has(key) || [...waitingBusy].some((busyKey) => busyKey.startsWith(hashPrefix))) return;
    const epoch = waitEpochRef.current;
    const seq = nextWaitSeq(hash);
    setWaitingBusy((prev) => new Set(prev).add(key));
    try {
      const result = await api.waitDeferred(hash, {
        source_id: sourceId,
        evidence_rev: evidenceRev,
      });
      if (!isWaitCurrent(hash, seq, epoch)) return;
      if (result && result.ok === false) throw new Error("登记候补失败");
      if (result?.item) {
        const applied = applyWaitItem(hash, result.item);
        if (applied.status !== "authorized") {
          toast("err", applied.status === "blocked" || applied.status === "protected" || applied.status === "unsynced" ? applied.reason : "登记候补失败");
          return;
        }
      } else {
        // 后端按单条候补记录更新授权：成功后清除同一 hash 的旧等待标记，只保留本次提交的来源/证据。
        replaceWaitingForHash(hash, key);
        setWaitStates((prev) => ({ ...prev, [hash]: { status: "authorized", key } }));
      }
      toast("ok", "已登记等待此版本：达到做种阈值后只会自动提交一次，不会先创建 qB 任务");
    } catch (err) {
      if (!isWaitCurrent(hash, seq, epoch)) return;
      setWaitingBusy((prev) => {
        if (!isWaitCurrent(hash, seq, epoch)) return prev;
        const next = new Set(prev);
        next.delete(key);
        return next;
      });
      toast("err", (err as Error).message);
      await reconcileFailedWait(hash, seq, epoch, err);
    } finally {
      if (isWaitCurrent(hash, seq, epoch)) {
        setWaitingBusy((prev) => {
          const next = new Set(prev);
          next.delete(key);
          return next;
        });
      }
    }
  };

  const send = async () => {
    if (browseOnly || !selectedRow || !selectedOption || !selectedRow.sendable) return;
    const hash = selectedRow.infohash;
    if (busy.has(hash)) return;
    const ok = window.confirm(
      `确认把此版本发送到 qBittorrent？\n${bytes(selectedRow.size_bytes)} · ${selectedRow.quality_label ?? "清晰度未知"}（不影响发送） · 来源 ${selectedOption.name}（#${selectedOption.source_id}）`,
    );
    if (!ok) return;
    const done = await onDownload(selectedRow, {
      source_id: selectedOption.source_id,
      evidence_rev: selectedOption.evidence_rev,
    });
    if (done === true || (typeof done === "object" && (done.kind === "sent" || done.kind === "already_present"))) setSentKey(`${hash}:${selectedOption.evidence_rev}`);
  };

  const row = (item: VersionRow, excludedRow = false) => {
    const isCurrent = item.infohash === current;
    const time = timeOf(item);
    const release = workReleaseOf(item);
    const opts = item.availableOptions ?? [];
    const enabledCount = opts.filter((o) => o.enabled).length;
    const evidence = item.quality_evidence?.length ? item.quality_evidence.join("、") : "无";
    const why = item.reason_text || (item.reasons?.length ? item.reasons.map(reasonLabel).join("；") : "");
    const isSelected = selected === item.infohash;
    return (
      <div
        key={item.infohash}
        className={`version${isCurrent ? " current" : ""}${excludedRow ? " excluded" : ""}${isSelected ? " selected" : ""}`}
      >
        <div className="version-pick">
          <button
            type="button"
            className={isSelected ? "primary-btn" : "ghost-btn"}
            onClick={() => setSelected(item.infohash)}
            aria-pressed={isSelected}
            aria-label={`选择版本 ${item.infohash.slice(0, 8)}`}
          >
            {isSelected ? "已选" : "选择"}
          </button>
          <button
            type="button"
            className="ghost-btn version-compare-btn"
            onClick={() => toggleCompare(item.infohash)}
            aria-pressed={compare.includes(item.infohash)}
            aria-label={`${compare.includes(item.infohash) ? "移出" : "加入"}对比 ${item.infohash.slice(0, 8)}`}
          >
            {compare.includes(item.infohash) ? "移出对比" : "对比"}
          </button>
        </div>
        <div className="version-main">
          <div className="version-title" title={item.title_original || item.title}>
            {item.quality_label ? <span className="chip chip-res">{item.quality_label}</span> : null}
            {item.staticBest ? <span className="chip chip-live">库内最大候选</span> : null}
            {item.liveRecommended ? <span className="chip chip-live">实测推荐</span> : null}
            {item.sendable ? <span className="chip chip-live">实测可发送</span> : null}
            {isCurrent ? <span className="chip">当前查看</span> : null}
            {item.title_zh || item.title}
          </div>
          {item.title_zh && (item.title_original || item.title) !== item.title_zh ? (
            <div className="version-title-original muted small" title={item.title_original || item.title}>
              原标题：{item.title_original || item.title}
            </div>
          ) : null}
          {["not_needed", "pending", "failed", "giveup", "stale"].includes(item.translation_status || item.title_zh_status || "") ? (
            <span className={`translation-badge status-${item.translation_status || item.title_zh_status}`}>
              {(() => {
                const st = item.translation_status || item.title_zh_status;
                return st === "not_needed" ? "无需翻译" : st === "pending" ? "待翻译" : st === "failed" ? "翻译失败" : st === "giveup" ? "已放弃翻译" : "翻译已过期";
              })()}
            </span>
          ) : null}
          <div className="version-meta muted small">
            {bytes(item.size_bytes)} · {item.source_kind || "来源未知"} · {time.note}
            {release ? ` · 作品发售 ${release.date}` : ""}
            {item.source_code_key ? ` · 来源原始番号 ${item.source_code_key}` : " · 来源原始番号未记录"}
            {item.projection_changed ? " · 全局展示番号已被其他来源改写" : ""}
            {item.magnet_id ? ` · 磁力记录 ${item.magnet_id}` : ""}
            {item.is_hd != null ? ` · ${item.is_hd ? "HD" : "非 HD"}` : " · HD 未知"}
            {item.has_subtitle != null ? ` · ${item.has_subtitle ? "有字幕" : "无字幕"}` : " · 字幕未知"}
          </div>
          <div className="version-meta muted small">
            质量依据：{evidence}
            {item.quality_confidence ? ` · 置信 ${item.quality_confidence}` : ""}
            {item.quality_label === "未知" ? " · 清晰度未确认，不影响发送" : ""}
          </div>
          <div className="version-meta muted small">
            活跃度：{availabilityText(item, threshold ?? 0)}
            {item.checked_at || checkedAt
              ? ` · 检测于 ${compactDateTime(item.checked_at || checkedAt)}（${relative(item.checked_at || checkedAt)}）`
              : ""}
            {item.liveFresh ? ` · 实测 ▲ ${item.seeders ?? 0} · ▼ ${item.leechers ?? 0} · ✓ ${item.completed ?? 0}` : ""}
          </div>
          <details className="version-detail">
            <summary className="muted small">证据与时间精度</summary>
            <div className="version-detail-body muted small">
              <div>infohash {item.infohash}</div>
              <div>
                清晰度依据：{evidence}
                {item.quality_confidence ? ` · 置信 ${item.quality_confidence}` : ""}
              </div>
              <div>
                时间依据：
                {time.issue.conflict
                  ? "时间证据冲突，按未确认处理（不影响发送）"
                  : time.issue.kind === "javbus_share"
                    ? time.issue.timestamp
                      ? "JavBus 分享时间（不是种子发布时间）"
                      : "JavBus 分享时间未确认"
                    : time.issue.kind === "torrent_published"
                      ? time.issue.precision === "day"
                        ? "可信种子发布时间（日期精度，不伪造时刻）"
                        : "可信种子发布时间（源站绝对时间，含时区）"
                      : "首次发现代理（不是种子发布时间）"}
                {time.issue.precision !== "unknown" ? ` · 精度 ${precisionLabel(time.issue.precision)}` : ""}
                {item.time_source ? ` · 来源 ${item.time_source}` : ""}
              </div>
              <div>
                原始时间证据：{item.time_raw || "无"}
                {item.time_date ? ` · 来源地日期 ${item.time_date}（${item.time_tz || "源站时区"}）` : ""}
              </div>
              <div>
                首次发现：{item.first_seen ? dateTime(item.first_seen) : "无记录"}
                {release
                  ? ` · 作品发售 ${release.date}`
                  : " · 作品发售日期未知"}
              </div>
              <div>
                来源：{item.selectedOption ? optionLabel(item.selectedOption) : "未选择来源"}
                {item.selectedOption?.evidence_rev ? ` · 证据 ${item.selectedOption.evidence_rev}` : ""}
              </div>
              {item.reasons?.length ? <div>原始原因码：{item.reasons.join(", ")}</div> : null}
            </div>
          </details>
          <div className="version-sources">
            <label className="muted small">
              来源{" "}
              <select
                value={item.selectedOption?.source_id ?? ""}
                onChange={(e) => {
                  const value = Number(e.target.value);
                  setChoice((prev) => ({ ...prev, [item.infohash]: value }));
                }}
                disabled={enabledCount <= 1}
                aria-label={`版本 ${item.infohash.slice(0, 8)} 的来源`}
              >
                {!item.selectedOption ? <option value="">请选择来源（{enabledCount} 个可用）</option> : null}
                {opts.map((opt) => (
                  <option key={opt.source_id} value={opt.source_id} disabled={!opt.enabled}>
                    {optionLabel(opt)}
                  </option>
                ))}
              </select>
            </label>
            {item.selectedOption ? (
              <span className="muted small">
                证据版本 {item.selectedOption.evidence_rev || "—"} · 来源 #{item.selectedOption.source_id}
              </span>
            ) : enabledCount > 1 ? (
              <span className="deferred-reason">多个来源都有此 hash，请先选择一个来源；发送与等待使用同一来源证据。</span>
            ) : (
              <span className="deferred-reason">没有启用来源可授权此版本（仅可查看详情）。</span>
            )}
          </div>
          {opts.some((o) => !o.enabled) ? (
            <details className="version-sources-disabled">
              <summary className="muted small">已禁用的来源（{opts.filter((o) => !o.enabled).length}）</summary>
              <ul className="muted small">
                {opts.filter((o) => !o.enabled).map((o) => (
                  <li key={o.source_id}>{optionLabel(o)} · 不参与发送或等待</li>
                ))}
              </ul>
            </details>
          ) : null}
          {item.downloaded || item.code_downloaded ? (
            <div className="version-meta muted small">同番号已下载过（仅提示，不影响选择）</div>
          ) : null}
          {approximate.has(item.infohash) ? (
            <div className="version-meta muted small">
              可能重复：与其它版本体积相近但 infohash 不同（仅提示，不做强去重）
            </div>
          ) : null}
          {excludedRow || !item.eligible ? (
            <div className="version-meta muted small">
              未入选：{why || "不满足 1–10 GiB、来源关系或番号规则"}
            </div>
          ) : null}
        </div>
      </div>
    );
  };

  const sent = selectedRow && selectedOption
    ? sentKey === `${selectedRow.infohash}:${selectedOption.evidence_rev}`
    : false;
  const selectedWaitKey = selectedRow && selectedOption
    ? waitKey(selectedRow.infohash, selectedOption.source_id, selectedOption.evidence_rev)
    : "";
  const selectedWaitPrefix = selectedRow ? `${selectedRow.infohash}:` : "";
  const isWaiting = Boolean(selectedWaitKey && waiting.has(selectedWaitKey));
  const waitingElsewhere = Boolean(
    selectedWaitKey
    && [...waiting].some((key) => key.startsWith(selectedWaitPrefix) && key !== selectedWaitKey),
  );
  const waitBusy = Boolean(selectedWaitKey && waitingBusy.has(selectedWaitKey));
  const otherWaitBusy = Boolean(
    selectedWaitKey
    && [...waitingBusy].some((key) => key.startsWith(selectedWaitPrefix) && key !== selectedWaitKey),
  );
  const canSend = Boolean(!browseOnly && selectedRow && selectedOption && selectedRow.sendable && selectedOption.enabled);
  const selectedWaitState = selectedRow ? waitStates[selectedRow.infohash] : undefined;
  const waitBlocked = selectedWaitState?.status === "blocked";
  const waitUnsynced = selectedWaitState?.status === "unsynced";
  const waitProtected = selectedWaitState?.status === "protected";
  const canWait = Boolean(selectedRow && selectedOption && selectedOption.enabled && selectedRow.eligible && !waitProtected);
  const selReason = selectedRow?.reason_text || (selectedRow?.reasons?.length ? selectedRow.reasons.map(reasonLabel).join("；") : "") || "";

  const actionBar = data ? (
    <div className="version-action-bar" role="region" aria-label="已选版本操作">
      {!selectedRow ? (
        <span className="muted small">先选择一个版本；发送与等待都不会默认使用推荐版本。</span>
      ) : (
        <>
        <div className="version-action-info">
          <strong>
            {selectedRow.quality_label ?? "清晰度未知"} · {bytes(selectedRow.size_bytes)}
          </strong>
          <span className="muted small">
            {selectedOption
              ? `来源 ${selectedOption.name}（#${selectedOption.source_id}） · 证据 ${selectedOption.evidence_rev}`
              : "尚未选择来源"}
            {selectedRow.availability === "available" ? " · 实测可发送" : selectedRow.eligible ? " · 可登记等待" : " · 未入选"}
          </span>
          {!selectedOption && (selectedRow.availableOptions?.filter((o) => o.enabled).length ?? 0) > 1 ? (
            <span className="deferred-reason">此 hash 有多个启用来源，请在上方选择来源后再操作。</span>
          ) : null}
          {selectedOption && !selectedRow.eligible ? (
            <span className="deferred-reason">不可发送：{selReason || "不满足发送政策"}</span>
          ) : null}
          {selectedOption && selectedRow.eligible && !selectedRow.sendable && selReason && selectedRow.availability !== "unprobed" ? (
            <span className="deferred-reason">{selReason}</span>
          ) : null}
          <span className="muted small">
            等待只登记此版本的未来单次提交授权，不会创建 qB 任务；立即发送被拒绝也不会自动登记。
          </span>
          {waitingElsewhere ? (
            <span className="deferred-reason">
              当前版本正在其他来源等待；再次提交会按既有安全流程把这条候补授权更改为当前所选来源/证据，不会创建第二份授权。
            </span>
          ) : null}
          {waitBlocked ? (
            <span className="deferred-reason">
              原等待授权已失效，需重新登记：{selectedWaitState.reason}
            </span>
          ) : null}
          {waitUnsynced ? (
            <>
              <span className="deferred-reason" role="status">
                等待状态未同步：无法确认原来源授权是否仍有效；可点击下方按钮按当前来源明确重新登记（不会自动提交，后端仍会校验）。
              </span>
              <span className="deferred-reason">
                也可先点击下方「重新核对等待状态」只读确认当前候补状态。
              </span>
              <button
                type="button"
                className="ghost-btn small"
                onClick={() => void recheckWaitState(selectedRow.infohash)}
                disabled={waitChecking === selectedRow.infohash}
              >
                {waitChecking === selectedRow.infohash ? "核对中…" : "重新核对等待状态"}
              </button>
            </>
          ) : null}
          {waitProtected ? (
            <span className="deferred-reason">
              当前候补状态不允许重新登记：{selectedWaitState.reason}
            </span>
          ) : null}
        </div>
        <div className="version-action-buttons">
          {canSend ? (
            <button className="primary-btn" onClick={send} disabled={busy.has(selectedRow.infohash) || sent}>
              {sent ? "已发送至 qB" : busy.has(selectedRow.infohash) ? "发送中…" : "发送此版本至 qB"}
            </button>
          ) : canWait ? (
            <button className="ghost-btn" onClick={waitFor} disabled={isWaiting || waitBusy || otherWaitBusy}>
              {isWaiting
                ? "已登记等待"
                : waitBusy
                  ? "登记中…"
                  : otherWaitBusy
                    ? "正在登记其他来源…"
                    : waitingElsewhere
                      ? "更改等待来源并发送"
                      : "等待此版本可用并发送"}
            </button>
          ) : (
            <button className="primary-btn" disabled>
              不可发送
            </button>
          )}
        </div>
        </>
      )}
    </div>
  ) : null;

  return (
    <Modal
      title={data?.code ?? codeKey}
      subtitle={`${eligible.length} 个符合 1–10 GiB · 共 ${scopedRows.length} 个独立 infohash${windowScoped ? (scopeView === "hit" ? (aliasVerified ? " · 当前筛选命中（含已确认别名，只读）" : " · 当前筛选命中（当前原始组）") : scopeView === "window" ? " · 本窗口全部事件（只读）" : " · 全部已知（只读）") : ""}${browseOnly ? " · 浏览只读，不参与发送" : ""}${sourceId ? " · 仅当前来源" : " · 多来源需先选择"} · 做种阈值 ${threshold ?? "—"}`}
      onClose={onClose}
      wide
      fixed
      footer={actionBar}
    >
      {error ? <p className="error">{error}</p> : null}
      {!data && !error ? <Spinner label="加载版本列表…" /> : null}
      {aliasVerified ? (
        <p className="muted small">
          已确认同一作品别名：{data?.identity?.keys.join(" / ")}。当前原始组 {data?.identity?.requested_key}；
          别名版本仅做只读合并展示，原始记录与番号不变；浏览不会扩大发送范围或改变授权。
        </p>
      ) : null}
      {data?.identity && data.identity.status === "ambiguous" ? (
        <p className="muted small">
          可能重复，待核验：{data.identity.requested_key} 只按原始番号查询，未自动合并。
        </p>
      ) : null}
      {data ? (
        <div className="versions-tools">
          <button className="ghost-btn" onClick={checkLive} disabled={checking || browseOnly}>
            {checking ? "探测中…" : "实测整作品做种"}
          </button>
          {data.code_key && onToggleFollow ? (
            <button
              type="button"
              className={`ghost-btn follow-btn${followed ? " on" : ""}`}
              aria-pressed={followed}
              onClick={() => onToggleFollow(data.code_key as string)}
              title="关注作品：新版本/新来源进入我的关注收件箱；不会自动下载"
            >
              {followed ? "★ 已关注" : "☆ 关注作品"}
            </button>
          ) : null}
          <span className="muted small">
            {checkedAt
              ? `实时做种 · ${compactDateTime(checkedAt)}（${relative(checkedAt)}）· ${
                  liveExpired
                    ? "已过期，请重新检测（过期结果不视为可发送）"
                    : `约 ${Math.max(1, Math.ceil((LIVE_TTL_SEC - (nowSec - checkedAt)) / 60))} 分钟内有效`
                }`
              : "默认仅展示库内元数据；探测后按实测做种标出可发送版本。未探测不视为死种。"}
          </span>
        </div>
      ) : null}

      {data ? (
        <div className="versions-workbench" role="group" aria-label="版本对比工作台">
          <div className="versions-work-head">
            <div className="versions-work-title">
              <strong>{data.code}</strong>
              {workTitle ? <span className="muted small"> {workTitle}</span> : null}
            </div>
            <div className="muted small">
              符合 {eligible.length} · 未入选 {excluded.length} · 共 {scopedRows.length} 个独立 infohash
              {windowScoped ? (scopeView === "hit" ? "（当前筛选命中）" : scopeView === "window" ? "（本窗口全部事件，只读）" : "（全部已知，只读）") : ""}
            </div>
            <div className="versions-work-status muted small">
              <span className="chip">静态：库内元数据，不是实测</span>
              {checkedAt ? (
                <span className="chip chip-live">
                  实测：已核验 {liveVerified} · 可发送 {liveAvailable}
                  {liveExpired ? "（已过期）" : ""}
                </span>
              ) : (
                <span>尚未检测活跃度（未探测不视为死种）</span>
              )}
              {staticPick ? (
                <span>
                  静态建议：{bytes(staticPick.size_bytes)} · {staticPick.quality_label ?? "清晰度未知"}（不影响发送） · {staticPick.infohash.slice(0, 8)}
                  （库内推荐，不代表可发送）
                </span>
              ) : null}
              {smartSel?.infohash ? (
                <span>
                  最近一次智能选择：{bytes(smartSel.size_bytes)} · {smartSel.quality_label || "清晰度未知"}（不影响发送） · 来源{" "}
                  {smartSel.source_name}（#{smartSel.source_id ?? "?"}）
                </span>
              ) : null}
            </div>
          </div>
          {data ? (
            <div className="version-scope-row">
              <div className="view-seg version-scope" role="group" aria-label="版本范围">
                <button
                  type="button"
                  className={scopeView === "hit" ? "view-seg-btn active" : "view-seg-btn"}
                  aria-pressed={scopeView === "hit"}
                  onClick={() => setScopeView("hit")}
                >
                  当前筛选命中 {data.hit_count ?? data.items.length}
                </button>
                {windowScoped ? (
                  <button
                    type="button"
                    className={scopeView === "window" ? "view-seg-btn active" : "view-seg-btn"}
                    aria-pressed={scopeView === "window"}
                    onClick={() => setScopeView("window")}
                  >
                    本窗口全部事件 {data.window_count ?? 0}
                  </button>
                ) : null}
                <button
                  type="button"
                  className={scopeView === "all" ? "view-seg-btn active" : "view-seg-btn"}
                  aria-pressed={scopeView === "all"}
                  onClick={() => setScopeView("all")}
                >
                  全部已知版本 {data.all_count ?? data.all_items?.length ?? 0}
                </button>
              </div>
              <span className="muted small">
                {scopeView === "hit"
                  ? "当前筛选命中与列表、一键发送使用同一范围；命中为空时不回退到其它版本。"
                  : "浏览层只读：可以查看证据和对比，不参与发送授权；切回「当前筛选命中」后才可选择来源并发送。"}
              </span>
            </div>
          ) : null}

          {compareRows.length >= 2 ? (
            <div className="version-compare" role="region" aria-label="版本并排对比">
              <div className="version-compare-head">
                <strong>并排对比（{compareRows.length}/3）</strong>
                <span className="muted small">只比较已加载的数据，不发起网络探测；与发送选择互不影响。</span>
              </div>
              <div className="compare-scroll">
                <table className="compare-table">
                  <thead>
                    <tr>
                      <th>项目</th>
                      {compareRows.map((item) => (
                        <th key={item.infohash}>
                          {item.infohash.slice(0, 8)}
                          {item.infohash === current ? " · 当前" : ""}
                        </th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    <tr>
                      <th>体积</th>
                      {compareRows.map((item) => (
                        <td key={item.infohash}>
                          {bytes(item.size_bytes)}
                          {item.size_bytes === Math.max(...compareRows.map((x) => x.size_bytes)) ? " · 最大" : ""}
                        </td>
                      ))}
                    </tr>
                    <tr>
                      <th>实测做种</th>
                      {compareRows.map((item) => (
                        <td key={item.infohash}>{item.liveFresh ? item.seeders ?? 0 : "未实测"}</td>
                      ))}
                    </tr>
                    <tr>
                      <th>收录做种</th>
                      {compareRows.map((item) => (
                        <td key={item.infohash}>{item.seeders_known === false ? "未知" : item.collectedSeeders ?? "—"}</td>
                      ))}
                    </tr>
                    <tr>
                      <th>时间</th>
                      {compareRows.map((item) => {
                        const t = timeOf(item);
                        return <td key={item.infohash}>{t.trusted ? t.label : "未确认"}</td>;
                      })}
                    </tr>
                    <tr>
                      <th>来源</th>
                      {compareRows.map((item) => (
                        <td key={item.infohash}>
                          {item.selectedOption
                            ? optionLabel(item.selectedOption)
                            : (item.availableOptions ?? []).filter((o) => o.enabled).length
                              ? `${(item.availableOptions ?? []).filter((o) => o.enabled).length} 个可用，未选择`
                              : "无启用来源"}
                        </td>
                      ))}
                    </tr>
                    <tr>
                      <th>下载历史</th>
                      {compareRows.map((item) => (
                        <td key={item.infohash}>{item.downloaded || item.code_downloaded ? "已下载过" : "无记录"}</td>
                      ))}
                    </tr>
                    <tr>
                      <th>推荐/可发送</th>
                      {compareRows.map((item) => (
                        <td key={item.infohash}>
                          {item.sendable
                            ? "实测可发送"
                            : item.liveRecommended
                              ? "实测推荐"
                              : item.staticBest
                                ? "库内最大候选"
                                : "—"}
                        </td>
                      ))}
                    </tr>
                  </tbody>
                </table>
              </div>
              <p className="muted small">
                体积差（最大−最小）：{bytes(Math.max(...compareRows.map((x) => x.size_bytes)) - Math.min(...compareRows.map((x) => x.size_bytes)))}
                {" "}· 对比中的版本保持各自来源与证据，发送时仍需在下方明确选择一个版本。
              </p>
            </div>
          ) : null}

          <div className="view-seg versions-filter" role="group" aria-label="版本筛选">
            <button
              type="button"
              className={filter === "eligible" ? "view-seg-btn active" : "view-seg-btn"}
              aria-pressed={filter === "eligible"}
              onClick={() => setFilter("eligible")}
            >
              符合 {eligible.length}
            </button>
            <button
              type="button"
              className={filter === "all" ? "view-seg-btn active" : "view-seg-btn"}
              aria-pressed={filter === "all"}
              onClick={() => setFilter("all")}
            >
              全部 {rows.length}
            </button>
            <button
              type="button"
              className={filter === "excluded" ? "view-seg-btn active" : "view-seg-btn"}
              aria-pressed={filter === "excluded"}
              onClick={() => setFilter("excluded")}
            >
              未入选 {excluded.length}
            </button>
          </div>
          <div className="versions">
            {shownRows.length ? (
              shownRows.map((item) => row(item, !item.eligible))
            ) : (
              <p className="muted">
                {windowScoped && scopeView === "window"
                  ? "本窗口内没有符合条件的版本；可切到「全部已知版本」查看，或返回列表扩大时间范围。"
                  : filter === "eligible"
                    ? "没有符合 1–10 GiB、来源与番号有效的版本；未入选记录保留在下方。"
                    : "当前筛选下没有版本。"}
              </p>
            )}
          </div>
          {filter !== "excluded" && excluded.length ? (
            <details className="version-excluded">
              <summary>未入选（{excluded.length}）· 超出 1–10 GiB、大小未知、来源不符或证据冲突</summary>
              <div className="versions">{excluded.map((item) => row(item, true))}</div>
            </details>
          ) : null}
        </div>
      ) : null}

      {smartResult ? (
        <details className="smart-decision" open={!smartOk}>
          <summary>
            展开版本决定 · 已核验 {smartResult.candidate_summary?.verified ?? smartResult.candidate_summary?.probed ?? 0} / 候选{" "}
            {smartResult.candidate_summary?.included ?? 0}
            {smartResult.candidate_summary && smartLimited(smartResult.candidate_summary)
              ? `（${smartMaxLabel(smartResult.candidate_summary) || "有限比较"}）`
              : ""}
          </summary>
          <p className="smart-policy">
            智能下载按可信体积优先：在 1–10 GiB 内先取体积最大，同体积比较实测做种，再按 hash、来源决胜；清晰度只展示，不影响选择。体积未知或冲突、来源不符、实测低于阈值的候选不会被自动发送。
          </p>
          <p className={smartOk ? "smart-decision-ok" : "smart-decision-err"}>
            {smartOk ? smartResultLine(smartResult) : smartFallbackRateLimitText(smartResult) || smartResult.error || smartResultLine(smartResult)}
          </p>
          {smartSel && smartSel.infohash ? (
            <p className="muted small">
              本次服务端选择：{smartSel.code} · {bytes(smartSel.size_bytes)} · {smartSel.quality_label || "清晰度未知"}（不影响发送） · 实测{" "}
              {smartSel.seeders} 做种 · 来源 {smartSel.source_name}（#{smartSel.source_id ?? "?"}） · 证据 {smartSel.evidence_rev}
              {" "}·{" "}
              {smartResult.status === "sent"
                ? "本次已发送至 qB"
                : smartResult.status === "already_present"
                  ? "本次确认 qB 中已存在"
                  : smartResult.status === "uncertain"
                    ? "本次发送结果未确认，请到发送记录核对"
                    : "本次未发送"}
            </p>
          ) : null}
          {smartResult.candidate_summary ? (
            <p className="muted small">
              候选漏斗：唯一 hash {smartResult.candidate_summary.unique_hashes ?? "—"} · 符合{" "}
              {smartResult.candidate_summary.included} · 未入选 {smartResult.candidate_summary.excluded} · 进入实测{" "}
              {smartResult.candidate_summary.probed} · 已核验{" "}
              {smartResult.candidate_summary.verified ?? smartResult.candidate_summary.probed} · 实测达标{" "}
              {smartResult.candidate_summary.available} · 实测不足 {smartResult.candidate_summary.below ?? "—"} · 未知{" "}
              {smartResult.candidate_summary.unknown} · 符合但未入池 {smartResult.candidate_summary.unprobed ?? "—"}
              {smartLimited(smartResult.candidate_summary) ? " · 有限比较" : smartResult.candidate_summary.maximum_confirmed ? " · 已确认最大候选" : ""}
            </p>
          ) : null}
          {smartResult.candidate_summary?.primary_reasons && Object.keys(smartResult.candidate_summary.primary_reasons).length ? (
            <p className="muted small">
              主要未入选原因（按 hash 计数）：
              {Object.entries(smartResult.candidate_summary.primary_reasons)
                .map(([code, n]) => `${reasonLabel(code)} ×${n}`)
                .join("；")}
            </p>
          ) : null}
          {smartResult.candidate_summary?.reason && !smartFallbackRateLimitText(smartResult) ? (
            <p className="muted small">候选说明：{smartResult.candidate_summary.reason}</p>
          ) : null}
          {smartLimited(smartResult.candidate_summary) ? (
            <p className="muted small">本次为有限比较：仍有更大或同体积候选未取得有效实测，或候选范围被有界读取截断，不声称找到全局最优；可缩小筛选范围后重试。</p>
          ) : null}
          {smartOk ? (
            <p className="muted small">以上是最近一次智能下载的核验与提交结果；下方仍可手动选择来源与版本（手动发送会再次确认）。</p>
          ) : null}
        </details>
      ) : null}

      {data ? (
        <p className="muted small smart-modal-note">
          手动模式：下方逐版本选择来源后发送或登记等待；智能下载的自动选择不会在这里替你直接发送。
        </p>
      ) : null}

    </Modal>
  );
}

/** 卡片上显示用：番号 + 版本数。 */
export function codeLabel(item: Torrent): string | null {
  if (!item.code) return null;
  const variants = item.version_count ?? item.variants ?? 0;
  return variants > 1 ? `${item.code} ×${variants}` : item.code;
}
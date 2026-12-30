import { useSyncExternalStore } from "react";
import { bytes } from "./format";
import type { SmartCandidateSummary, SmartDisposition, SmartOperation, SmartResult, SmartStatus, Torrent } from "./types";

export type SmartPhase = "checking" | "verifying";
export type SmartState = {
  key: string;
  requestId: string;
  status: SmartPhase | SmartStatus;
  result?: SmartResult;
  startedAt: number;
  stage?: string;
  error?: string;
};

const states = new Map<string, SmartState>();
const listeners = new Set<() => void>();
const MAX_STATES = 60;
const STATE_TTL_MS = 24 * 3600 * 1000;
const REFS_KEY = "suk.smart.refs.v1";
const REF_TTL_MS = 24 * 3600 * 1000;
const MAX_REFS = 40;

export type SmartRef = {
  request_id: string;
  user: string;
  key: string;
  mode: "work" | "exact";
  code_key: string;
  infohash: string;
  created_at: number;
  /** false 仅表示本次发送在本地/合同上确定未进入 POST；旧引用缺省视为已尝试。 */
  submit_attempted?: boolean;
  /** 明确选源时记录来源，恢复时只接受同来源结果。 */
  source_id?: number | null;
  /** 预提交未提交的本地说明，仅用于恢复时展示。 */
  error?: string;
};

export function smartUserScope(user?: string | null): string {
  return String(user || "").trim() || "anonymous";
}

function pruneStates(now = Date.now()): void {
  states.forEach((state, key) => {
    const startedMs = state.startedAt < 1e12 ? state.startedAt * 1000 : state.startedAt;
    if (!isSmartBusy(state) && state.status !== "in_progress" && now - startedMs > STATE_TTL_MS) {
      states.delete(key);
    }
  });
  while (states.size > MAX_STATES) {
    let oldest: [string, SmartState] | null = null;
    states.forEach((state, key) => {
      if (!oldest || state.startedAt < oldest[1].startedAt) oldest = [key, state];
    });
    if (!oldest) break;
    states.delete(oldest[0]);
  }
}

function readRefs(): SmartRef[] {
  try {
    const raw = localStorage.getItem(REFS_KEY);
    if (!raw) return [];
    const parsed = JSON.parse(raw);
    if (!Array.isArray(parsed)) return [];
    const now = Date.now();
    return parsed.filter((item): item is SmartRef => {
      return !!item && typeof item.request_id === "string" && typeof item.key === "string"
        && typeof item.user === "string" && now - Number(item.created_at || 0) <= REF_TTL_MS;
    }).slice(0, MAX_REFS);
  } catch {
    return [];
  }
}

function writeRefs(refs: SmartRef[]): void {
  try {
    localStorage.setItem(REFS_KEY, JSON.stringify(refs.slice(0, MAX_REFS)));
  } catch {
    /* 本地存储不可用时仅保留内存态 */
  }
}

/** 只存 request_id 与展示所需的键，不存 scope token、口令或任何配置。 */
export function rememberSmartRef(input: Omit<SmartRef, "user"> & { user?: string | null }): void {
  const ref: SmartRef = { ...input, user: smartUserScope(input.user) };
  // 同一账号同一列表范围只保留最新引用；其它账号/范围的历史引用继续保留供各自恢复。
  const refs = readRefs().filter(
    (item) => item.request_id !== ref.request_id && !(item.user === ref.user && item.key === ref.key),
  );
  refs.unshift(ref);
  writeRefs(refs);
}

export function loadSmartRefs(user?: string | null): SmartRef[] {
  const scope = smartUserScope(user);
  return readRefs().filter((item) => item.user === scope);
}

export function forgetSmartRefs(user?: string | null): void {
  const scope = smartUserScope(user);
  writeRefs(readRefs().filter((item) => item.user !== scope));
}

/** 只清理同一账号、同一范围键下明确的单个请求引用；其它账号、范围和历史引用保持不变。 */
export function forgetSmartRef(user: string | null | undefined, key: string, requestId: string): void {
  const scope = smartUserScope(user);
  writeRefs(readRefs().filter(
    (item) => !(item.user === scope && item.key === key && item.request_id === requestId),
  ));
}

/** 与后端 _norm_code 对齐的普通展示编号归一；无法按番号识别的值保守回退为原值大写。 */
export function smartNormalizeCodeKey(value?: string | null): string {
  const raw = String(value || "").trim();
  if (!raw) return "";
  if (/^[A-Za-z0-9 _-]{4,24}$/.test(raw)) {
    let key = raw.toUpperCase().replace(/[^A-Z0-9]/g, "");
    if (key.startsWith("FC2PPV") && /^\d+$/.test(key.slice(6))) key = `FC2${key.slice(6)}`;
    if (key.length >= 5 && /[A-Z]/.test(key) && /\d/.test(key)) return key;
  }
  return raw.toUpperCase();
}

function smartOperationIdentityMatches(ref: SmartRef, op: SmartOperation, requireKnownSource: boolean): boolean {
  if (!op || !op.request_id) return false;
  // 手动发送不确定记录也进入共享账本（mode="manual"）；只允许本端 work/exact 引用匹配同模式操作。
  if (op.mode !== "work" && op.mode !== "exact") return false;
  if (op.mode !== ref.mode) return false;
  const runtime = op as SmartOperation & { user?: string; source_id?: number | null };
  // 账号隔离由当前账号引用读取、按账号的只读端点与回复前的账号代际守卫保证；
  // 公共 operation 响应本身不承诺 user 字段，不能用测试替身里的附带字段误拒合法结果。
  if (ref.mode === "work") {
    const refCode = smartNormalizeCodeKey(ref.code_key);
    const opCode = smartNormalizeCodeKey(op.code_key || op.selected?.code_key || "");
    if (!refCode || !opCode || refCode !== opCode) return false;
  } else {
    const refHash = String(ref.infohash || "").toLowerCase();
    const opHash = String(op.infohash || op.selected?.infohash || "").toLowerCase();
    if (!refHash || !opHash || refHash !== opHash) return false;
  }
  if (ref.source_id != null && Number(ref.source_id) > 0) {
    const opSource = op.selected?.source_id ?? runtime.source_id ?? null;
    if (opSource != null) {
      if (Number(opSource) !== Number(ref.source_id)) return false;
    } else if (requireKnownSource) {
      return false;
    }
  }
  return true;
}

/**
 * 为一条本机引用选择服务器回查结果：精确 request_id 优先；仅当缺少精确项时，
 * 才接受后端 legacy_lowercase_fallback 唯一返回的小写规范编号，且必须同账号、
 * 同模式/番号或 hash、同来源。重复或歧义结果一律不写入。
 */
export function smartMatchOperation(
  ref: SmartRef,
  items: SmartOperation[],
  allRefs: SmartRef[] = [ref],
): SmartOperation | null {
  const exact = items.filter((item) => item.request_id === ref.request_id);
  if (exact.length > 1) return null;
  let candidate: SmartOperation | null = null;
  let alias = false;
  if (exact.length === 1) {
    candidate = exact[0];
  } else {
    const lower = ref.request_id.toLowerCase();
    if (!lower || lower === ref.request_id) return null;
    if (allRefs.some((other) => other.request_id === lower && other !== ref)) return null;
    const lowerMatches = items.filter((item) => item.request_id === lower);
    if (lowerMatches.length !== 1) return null;
    candidate = lowerMatches[0];
    alias = true;
  }
  if (!smartOperationIdentityMatches(ref, candidate, alias)) return null;
  return candidate;
}

export function smartStateFromOperation(op: SmartOperation, _user?: string | null): SmartState | null {
  const codeKey = String(op.code_key || "").toUpperCase();
  const selectedHash = String(op.selected?.infohash || op.infohash || "").toLowerCase();
  const key = op.mode === "work" && codeKey ? `c:${codeKey}` : selectedHash ? `h:${selectedHash}` : "";
  if (!key) return null;
  const status = (op.status || "unknown") as SmartState["status"];
  const result: SmartResult = {
    ...(op.result || {}),
    ok: status === "sent" || status === "already_present",
    request_id: op.request_id,
    status: status as SmartStatus,
    error: op.error || op.result?.error || undefined,
    selected: op.selected || op.result?.selected || undefined,
    candidate_summary: op.summary || op.result?.candidate_summary || undefined,
    submit_disposition: op.submit_disposition || op.result?.submit_disposition || "",
    policy_version: op.policy_version,
  };
  return {
    key,
    requestId: op.request_id,
    status,
    result,
    startedAt: Number(op.created_at || 0) * 1000 || Date.now(),
    stage: op.stage || undefined,
    error: op.error || undefined,
  };
}

function emit(): void {
  listeners.forEach((listener) => listener());
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export function getSmart(key: string): SmartState | undefined {
  return states.get(key);
}

export function setSmart(key: string, state: SmartState): void {
  states.set(key, state);
  pruneStates();
  emit();
}

export function clearSmart(key: string): void {
  states.delete(key);
  emit();
}

export function resetSmartStore(): void {
  states.clear();
  emit();
}

function resolveSmartStateKey(key: string): string | null {
  if (states.has(key)) return key;
  if (!key.startsWith("c:")) return null;
  const norm = smartNormalizeCodeKey(key.slice(2));
  if (!norm) return null;
  const matches: string[] = [];
  states.forEach((_state, candidate) => {
    if (candidate.startsWith("c:") && smartNormalizeCodeKey(candidate.slice(2)) === norm) matches.push(candidate);
  });
  return matches.length === 1 ? matches[0] : null;
}

export function useSmart(key: string): SmartState | undefined {
  const read = () => {
    const resolved = resolveSmartStateKey(key);
    return resolved ? states.get(resolved) : undefined;
  };
  return useSyncExternalStore(subscribe, read, read);
}

/** 工作模式以番号分组为键；按版本模式以具体 infohash 为键。 */
export function smartTarget(item: Torrent, allVersions: boolean): { key: string; mode: "work" | "exact" } {
  if (!allVersions && item.code_key) {
    return { key: `c:${item.code_key}`, mode: "work" };
  }
  return { key: `h:${item.infohash}`, mode: "exact" };
}

export function smartCodeKey(item: Torrent): string {
  return String(item.code_key || "").toUpperCase();
}

export function newRequestId(): string {
  const c = (globalThis as { crypto?: Crypto }).crypto;
  const raw =
    c && typeof c.randomUUID === "function"
      ? c.randomUUID().replace(/-/g, "")
      : `${Date.now().toString(36)}${Math.random().toString(36).slice(2)}${Math.random().toString(36).slice(2)}`;
  return `s${raw}`.slice(0, 48);
}

export function isSmartBusy(state: SmartState | undefined): boolean {
  return !!state && (state.status === "checking" || state.status === "verifying" || state.status === "in_progress");
}

/** 卡片上只展示三段：核验候选 / 检测活跃度 / 提交至 qB */
export function smartStageText(stage?: string): string {
  switch (stage) {
    case "preparing": return "核验候选";
    case "probing": return "检测活跃度";
    case "selecting": return "核验候选";
    case "before_submit": return "提交至 qB";
    case "submitting": return "提交至 qB";
    default: return "核验候选";
  }
}

export const SMART_STATUS_TEXT: Record<SmartStatus, string> = {
  in_progress: "正在处理，请稍候",
  sent: "已送入 qB",
  not_sent: "未提交到 qB",
  already_present: "qB 中已有该版本",
  no_eligible: "没有符合条件的候选",
  no_live: "实测做种均低于阈值",
  unknown: "实测结果未知，未提交",
  evidence_changed: "候选证据已变化，未提交",
  duplicate_review: "同番号已有任务或历史，需人工确认",
  unresolved_conflict: "存在未确认的发送记录，已阻止重复提交",
  scope_changed: "筛选范围已变化，请刷新后重试",
  target_changed: "qBittorrent 目标配置已变化，未提交",
  confirmation_required: "超过默认 10 GiB，需要再次确认后才会发送",
  oversize_available: "只有超过 10 GiB 的候选，需明确选择具体版本",
  confirmation_invalid: "超大发送确认已过期或无效，未提交",
  busy: "相同请求正在处理中",
  uncertain: "发送结果未确认，请先检查 qB",
  failed: "提交失败",
};

export function smartSuccess(result: SmartResult | undefined): boolean {
  return !!result && (result.status === "sent" || result.status === "already_present");
}

const SMART_FALLBACK_RATE_LIMITED_TEXT = "JavBus 上游限流，暂时无法获取候选；未发送，请稍后重试";

type SmartFallbackStatusFields = Pick<SmartResult, "status" | "fallback_result" | "fallback_reason">;

/** 仅结构化字段明确限流且确为无合格候选时，覆盖通用兜底文案；不根据 error 文本推断。 */
export function smartFallbackRateLimitText(
  result?: Partial<SmartFallbackStatusFields> | null,
): string | null {
  if (!result || result.status !== "no_eligible") return null;
  if (result.fallback_result !== "rate_limited" && result.fallback_reason !== "rate_limited") return null;
  return SMART_FALLBACK_RATE_LIMITED_TEXT;
}

export function smartResultLine(result: SmartResult): string {
  const rateLimited = smartFallbackRateLimitText(result);
  if (rateLimited) return rateLimited;
  const s = result.selected;
  if (!s) return result.error || SMART_STATUS_TEXT[result.status] || "未提交";
  const head = result.status === "sent" ? "已送入 qB" : result.status === "already_present" ? "qB 中已有该版本" : SMART_STATUS_TEXT[result.status];
  const parts = [
    head,
    bytes(s.size_bytes),
    `实测 ${s.seeders} 做种`,
    s.source_name ? `来源 ${s.source_name}` : "",
    s.quality_label ? `${s.quality_label.startsWith("清晰度") ? s.quality_label : `清晰度 ${s.quality_label}`}（不影响发送）` : "",
  ].filter(Boolean);
  return parts.join(" · ");
}

export function smartError(result: SmartResult | undefined, fallback?: string): string {
  if (!result) return fallback || "提交失败";
  return smartFallbackRateLimitText(result) || result.error || result.detail || SMART_STATUS_TEXT[result.status] || fallback || "提交失败";
}

const DISPOSITIONS: SmartDisposition[] = ["not_attempted", "confirmed_not_sent", "may_have_submitted", "confirmed_present"];

export function smartDisposition(result?: SmartResult): SmartDisposition {
  const value = String(result?.submit_disposition || "");
  return (DISPOSITIONS as string[]).includes(value) ? (value as SmartDisposition) : "";
}

/** 只有服务端持久化的 disposition 才能证明未进入 qB 添加调用；状态文本本身不算证据 */
export function smartProvenNotSent(result?: SmartResult): boolean {
  if (!result || smartSuccess(result)) return false;
  const d = smartDisposition(result);
  return d === "not_attempted" || d === "confirmed_not_sent";
}

/** 可能已进入 qB 添加（旧记录缺少去向也按可能已提交处理）：只允许查看发送记录/只读核对 */
export function smartMayHaveSubmitted(result?: SmartResult): boolean {
  if (!result || smartSuccess(result)) return false;
  const d = smartDisposition(result);
  if (d) return d === "may_have_submitted";
  return true;
}

/** 是否缺少持久化的提交去向（历史记录）：界面显示「提交去向未记录」并禁止重发 */
export function smartDispositionUnknown(result?: SmartResult): boolean {
  return !!result && !smartSuccess(result) && !smartDisposition(result);
}

export function smartCanRetry(result?: SmartResult): boolean {
  if (!result || smartSuccess(result)) return false;
  const status = result.status;
  if (["in_progress", "busy", "duplicate_review", "unresolved_conflict", "scope_changed", "target_changed", "uncertain"].includes(status)) return false;
  if (!smartProvenNotSent(result)) return false;
  return ["failed", "no_live", "no_eligible", "evidence_changed", "not_sent", "unknown"].includes(status);
}

/** 主按钮文案：可证明未提交时明确是「重新核验/重试发送」，只有显式点击才生成新 request_id */
export function smartRetryLabel(result?: SmartResult): string {
  return result?.status === "unknown" ? "重新核验" : "重试发送";
}

/** 紧凑结果行：状态 + 体积 + 实测做种（最多两行），完整说明放可展开详情 */
export function smartCompactLine(result: SmartResult, withHead = true): string {
  const rateLimited = smartFallbackRateLimitText(result);
  if (rateLimited) return rateLimited;
  const head = result.status === "sent" ? "已发送"
    : result.status === "already_present" ? "已有"
      : smartProvenNotSent(result) ? "未提交"
        : "待确认";
  const s = result.selected;
  if (!s) return result.error || result.detail || SMART_STATUS_TEXT[result.status] || head;
  const body = `${bytes(s.size_bytes)} · 实测 ${s.seeders} 做种`;
  return withHead ? `${head} · ${body}` : body;
}

export function smartBadgeText(result: SmartResult): string {
  switch (result.status) {
    case "sent": return "已发送";
    case "already_present": return "已有";
    case "duplicate_review": return "需确认";
    case "unresolved_conflict": return "需核对";
    case "scope_changed":
    case "target_changed": return "需刷新";
    default:
      if (smartProvenNotSent(result)) return "未提交";
      return "待确认";
  }
}

/** 新后端字段优先；旧记录回退到 truncated */
export function smartLimited(summary?: SmartCandidateSummary | null): boolean {
  if (!summary) return false;
  if (typeof summary.limited_comparison === "boolean") return summary.limited_comparison;
  return Boolean(summary.truncated || summary.scope_truncated);
}

export function smartMaxLabel(summary?: SmartCandidateSummary | null): string {
  if (!summary) return "";
  if (summary.maximum_confirmed === true) return "已确认最大候选";
  if (smartLimited(summary)) return "有限比较";
  if (summary.all_below_threshold === true) return "已核验全部候选，实测均低于阈值";
  return "";
}

import { useSyncExternalStore } from "react";
import { bytes } from "./format";
import type { SmartOperation, SmartResult, SmartStatus, Torrent } from "./types";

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
  const refs = readRefs().filter((item) => item.request_id !== ref.request_id && item.key !== ref.key);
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

export function smartStateFromOperation(op: SmartOperation, _user?: string | null): SmartState | null {
  const codeKey = String(op.code_key || "").toUpperCase();
  const selectedHash = String(op.selected?.infohash || op.infohash || "").toLowerCase();
  const key = op.mode === "work" && codeKey ? `c:${codeKey}` : selectedHash ? `h:${selectedHash}` : "";
  if (!key) return null;
  const status = (op.status || "unknown") as SmartState["status"];
  const result: SmartResult = {
    ok: status === "sent" || status === "already_present",
    request_id: op.request_id,
    status: status as SmartStatus,
    error: op.error || undefined,
    selected: op.selected || op.result?.selected || undefined,
    candidate_summary: op.summary || op.result?.candidate_summary || undefined,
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

export function useSmart(key: string): SmartState | undefined {
  return useSyncExternalStore(
    subscribe,
    () => states.get(key),
    () => states.get(key),
  );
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

export function smartStageText(stage?: string): string {
  switch (stage) {
    case "preparing": return "准备中";
    case "probing": return "正在核验并实测做种";
    case "selecting": return "正在选择版本";
    case "before_submit": return "提交前复核";
    case "submitting": return "正在提交到 qBittorrent";
    default: return "正在处理";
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
  busy: "相同请求正在处理中",
  uncertain: "发送结果未确认，请先检查 qB",
  failed: "提交失败",
};

export function smartSuccess(result: SmartResult | undefined): boolean {
  return !!result && (result.status === "sent" || result.status === "already_present");
}

export function smartResultLine(result: SmartResult): string {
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
  return result.error || result.detail || SMART_STATUS_TEXT[result.status] || fallback || "提交失败";
}

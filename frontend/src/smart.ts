import { useSyncExternalStore } from "react";
import { bytes } from "./format";
import type { SmartResult, SmartStatus, Torrent } from "./types";

export type SmartPhase = "checking" | "verifying";
export type SmartState = {
  key: string;
  requestId: string;
  status: SmartPhase | SmartStatus;
  result?: SmartResult;
  startedAt: number;
  error?: string;
};

const states = new Map<string, SmartState>();
const listeners = new Set<() => void>();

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
  return !!state && (state.status === "checking" || state.status === "verifying");
}

export const SMART_STATUS_TEXT: Record<SmartStatus, string> = {
  sent: "已送入 qB",
  already_present: "qB 中已有该版本",
  no_eligible: "没有符合条件的候选",
  no_live: "实测做种均低于阈值",
  unknown: "实测结果未知，未提交",
  evidence_changed: "候选证据已变化，未提交",
  duplicate_review: "同番号已有任务或历史，需人工确认",
  scope_changed: "筛选范围已变化，请刷新后重试",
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
    s.quality_label || "清晰度未知",
    bytes(s.size_bytes),
    `实测 ${s.seeders} 做种`,
    s.source_name ? `来源 ${s.source_name}` : "",
  ].filter(Boolean);
  return parts.join(" · ");
}

export function smartError(result: SmartResult | undefined, fallback?: string): string {
  if (!result) return fallback || "提交失败";
  return result.error || result.detail || SMART_STATUS_TEXT[result.status] || fallback || "提交失败";
}

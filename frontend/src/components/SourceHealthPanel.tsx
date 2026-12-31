import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, appPath } from "../api";
import { dateTime } from "../format";
import { javbusRoundShare } from "../javbusRoundShare";
import { Modal, Spinner, useToast } from "../ui";
import { ExternalApiCandidateBar } from "./ExternalApiCandidate";
import { SourceWorkbenchModal } from "./SourceWorkbenchModal";
import type { SourceAttemptStats, SourceCoverageReport, SourceEvidenceCounters, SourceHealthItem, SourceHealthSnapshot, SourceQualitySummary, SourceRound, SourceWorksResponse } from "../types";

const AUTO_REFRESH_MS = 30_000;
const FAST_POLL_MS = 2_000;
const FAST_POLL_SLOW_MS = 10_000;
const FAST_POLL_BURST_MS = 14_000;
const MANUAL_CHECK_TIMEOUT_MS = 10_000;
const MANUAL_CHECK_ACTIVE_HARD_TIMEOUT_MS = 900_000;
const HEALTH_REQUEST_TIMEOUT_MS = 10_000;
const ROUND_PAGE = 10;
// 后端健康快照每个来源最多附带最近 5 轮；轮次表每个来源保留最近 50 轮。
const SNAPSHOT_ROUND_LIMIT = 5;
const ROUND_RETENTION_LIMIT = 50;

type RoundPage = {
  items: SourceRound[];
  total: number;
  loading: boolean;
  error: string | null;
  firstPageRequest: number;
  nextOffset: number;
  needsRefresh: boolean;
  keepSnapshotItems?: boolean;
  latestKnownRoundId?: number | null;
  staleRetryForId?: number | null;
  totalUnverified?: boolean;
};

function roundId(round: SourceRound | null | undefined): number | null {
  return round?.id != null && Number.isFinite(round.id) ? round.id : null;
}

function mergeRoundItems(...groups: Array<Array<SourceRound | null | undefined>>): SourceRound[] {
  const byId = new Map<number, SourceRound>();
  const withoutId: SourceRound[] = [];
  for (const group of groups) {
    for (const round of group) {
      if (!round) continue;
      const id = roundId(round);
      if (id == null) {
        withoutId.push(round);
        continue;
      }
      if (!byId.has(id)) byId.set(id, round);
    }
  }
  return [
    ...Array.from(byId.values()).sort((a, b) => (roundId(b) ?? 0) - (roundId(a) ?? 0)),
    ...withoutId,
  ];
}

function maxRoundId(a: number | null | undefined, b: number | null | undefined): number | null {
  if (a == null) return b ?? null;
  if (b == null) return a;
  return Math.max(a, b);
}

function snapshotRoundsFor(item: SourceHealthItem): { rounds: SourceRound[]; windowFull: boolean } {
  const raw = (item.rounds ?? []).filter((round) => round && roundId(round) != null);
  const rounds = mergeRoundItems(raw, item.latest_round ? [item.latest_round] : []);
  return { rounds, windowFull: raw.length >= SNAPSHOT_ROUND_LIMIT };
}

// 快照与分页可能乱序到达。按接口 id 降序并入快照已知轮次；若可能超出快照窗口或触及后端
// 保留上限，不猜测缺失轮次，只标记 needsRefresh，由现有 rounds 首页接口做一次有限校准。
function applySnapshotRounds(page: RoundPage, item: SourceHealthItem): RoundPage {
  const { rounds, windowFull } = snapshotRoundsFor(item);
  if (!rounds.length) return page;
  const currentFirstId = roundId(page.items[0]);
  const snapshotFirstId = roundId(rounds[0]);
  const knownId = maxRoundId(maxRoundId(page.latestKnownRoundId, currentFirstId), snapshotFirstId);
  if (snapshotFirstId == null || (currentFirstId != null && snapshotFirstId <= currentFirstId)) {
    return knownId === (page.latestKnownRoundId ?? null) ? page : { ...page, latestKnownRoundId: knownId };
  }
  const pageIds = new Set(
    page.items.map((round) => roundId(round)).filter((id): id is number => id != null),
  );
  const added = rounds.filter((round) => {
    const id = roundId(round);
    return id != null && !pageIds.has(id);
  });
  if (!added.length) {
    return knownId === (page.latestKnownRoundId ?? null) ? page : { ...page, latestKnownRoundId: knownId };
  }
  const overlaps = rounds.some((round) => {
    const id = roundId(round);
    return id != null && pageIds.has(id);
  });
  const oldestSnapshotId = roundId(rounds[rounds.length - 1]);
  const autoRetryBlocked = page.staleRetryForId === knownId;
  const emptyFullWindow = windowFull && !overlaps && currentFirstId == null;
  if (emptyFullWindow) {
    // 空页只有满 5 条快照时无法判断服务端是否还有更早轮次：先展示快照并有限校准首页 total/偏移。
    return {
      ...page,
      items: mergeRoundItems(rounds, page.items),
      total: rounds.length,
      nextOffset: rounds.length,
      needsRefresh: !autoRetryBlocked,
      keepSnapshotItems: autoRetryBlocked ? (page.keepSnapshotItems ?? false) : true,
      latestKnownRoundId: knownId,
      totalUnverified: true,
    };
  }
  const possibleGap = windowFull && !overlaps && currentFirstId != null
    && oldestSnapshotId != null && oldestSnapshotId > currentFirstId;
  const crossesRetention = page.total + added.length > ROUND_RETENTION_LIMIT;
  if (possibleGap || crossesRetention) {
    return {
      ...page,
      needsRefresh: !autoRetryBlocked,
      latestKnownRoundId: knownId,
    };
  }
  const unknownTotalNeedsRecovery = Boolean(page.totalUnverified)
    && page.staleRetryForId !== knownId;
  return {
    ...page,
    items: mergeRoundItems(rounds, page.items),
    total: page.total + added.length,
    nextOffset: (page.nextOffset ?? page.items.length) + added.length,
    needsRefresh: unknownTotalNeedsRecovery ? true : false,
    latestKnownRoundId: knownId,
    totalUnverified: page.totalUnverified ?? false,
  };
}

function mergeNewerKnown(page: RoundPage, known: SourceRound[]): RoundPage {
  const firstId = roundId(page.items[0]) ?? 0;
  const pageIds = new Set(
    page.items.map((round) => roundId(round)).filter((id): id is number => id != null),
  );
  const newer = known.filter((round) => {
    const id = roundId(round);
    return id != null && id > firstId && !pageIds.has(id);
  });
  if (!newer.length) return page;
  return {
    ...page,
    items: mergeRoundItems(newer, page.items),
    total: page.total + newer.length,
    nextOffset: page.nextOffset + newer.length,
  };
}

const QUALITY_STATUS_LABELS: Record<string, string> = {
  ok: "正常", ok_empty: "正常但无新结果", failed: "失败", rate_limited: "被限流或退避",
  auth: "认证异常", partial: "部分失败", metadata_only: "仅元数据", unknown: "尚无记录",
  never: "尚未运行", disabled: "已禁用", running: "正在抓取",
};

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

function num(value: unknown): string {
  return typeof value === "number" && Number.isFinite(value) ? String(value) : "未记录";
}

/** 新诊断字段：旧轮次缺值显示“未知”，真实 0 仍显示 0。 */
function counterNum(value: unknown): string {
  return typeof value === "number" && Number.isFinite(value) ? String(value) : "未知";
}

function funnelNum(value: unknown): string {
  return value == null ? "不适用" : num(value);
}

function statNum(stats: SourceRound["stats"] | undefined, key: string): number | null {
  const value = stats?.[key];
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function roundDeltaText(round: SourceRound | null | undefined): string {
  const s = round?.stats;
  if (!s) return "本轮未记录";
  const parts: string[] = [];
  const add = (label: string, key: string) => {
    const value = statNum(s, key);
    if (value !== null) parts.push(`${label} ${value}`);
  };
  add("新 hash", "ingest_new_hashes");
  add("新来源关系", "ingest_new_relations");
  add("已有关系更新", "ingest_updated");
  add("无变化", "ingest_unchanged");
  return parts.length ? parts.join(" · ") : "本轮未记录";
}

function roundEvidenceText(round: SourceRound | null | undefined): string {
  const s = round?.stats;
  if (!s) return "本轮未记录";
  const parts: string[] = [];
  const pair = (label: string, okKey: string, badKey: string) => {
    const ok = statNum(s, okKey);
    const bad = statNum(s, badKey);
    if (ok !== null || bad !== null) {
      parts.push(`${label} 可解析/一致 ${ok ?? "未记录"} · 异常/冲突 ${bad ?? "未记录"}`);
    }
  };
  pair("体积", "javbus_size_consistent", "javbus_size_mismatch");
  pair("时间", "javbus_time_ok", "javbus_time_invalid");
  pair("元数据", "javbus_meta_ok", "javbus_meta_invalid");
  const missingMeta = statNum(s, "javbus_meta_missing");
  if (missingMeta !== null) parts.push(`元数据缺失 ${missingMeta}`);
  const unknownPeers = statNum(s, "javbus_seeders_unknown");
  if (unknownPeers !== null) parts.push(`活跃度未知 ${unknownPeers}`);
  return parts.length ? parts.join("；") : "本轮未记录";
}

function outcomeText(round: SourceRound | null | undefined, item?: SourceHealthItem): string {
  if (round) {
    if (round.legacy || round.outcome === "unknown") return "未知（旧记录缺少结果分类）";
    if (round.gate_blocked) return "未尝试（闸门拦截）";
    if (round.outcome_label) return round.outcome_label;
    return round.ok ? "成功" : "失败";
  }
  if (item?.outcome_label) return item.outcome_label;
  if (item?.last_result === "failed") return "失败";
  if (item?.last_result === "partial") return "部分失败";
  if (item?.last_result === "ok") return "成功";
  return "尚无记录";
}

// 手动重试完成提示：按当前结果合同字段分类，明确 blocked/failed/partial/成功优先于
// 旧 last_error；前端不根据计数推断产出或改写后端状态。
function retryOutcomeKind(item: SourceHealthItem): "ok" | "partial" | "failed" | "blocked" {
  if (
    item.gate_blocked
    || item.latest_record_kind === "gate_blocked"
    || item.outcome === "blocked"
    || item.latest_round?.gate_blocked
    || item.latest_round?.record_kind === "gate_blocked"
    || item.latest_round?.outcome === "blocked"
    || item.last_attempt_round?.gate_blocked
    || item.last_attempt_round?.outcome === "blocked"
  ) return "blocked";
  if (
    item.status === "failed"
    || item.last_result === "failed"
    || item.outcome === "failed"
    || item.latest_round?.outcome === "failed"
    || item.last_attempt_round?.outcome === "failed"
  ) return "failed";
  const successOutcomes = new Set(["ok_new", "ok_no_new", "ok_legal_empty", "ok_metadata"]);
  if (
    item.status === "metadata_only"
    || item.outcome === "ok_metadata"
    || item.latest_round?.outcome === "ok_metadata"
    || item.last_attempt_round?.outcome === "ok_metadata"
  ) return "ok";
  if (
    item.status === "partial"
    || item.last_result === "partial"
    || item.outcome === "partial"
    || item.latest_round?.outcome === "partial"
    || item.last_attempt_round?.outcome === "partial"
  ) return "partial";
  if (
    item.status === "ok"
    || item.status === "ok_empty"
    || item.last_result === "ok"
    || (item.outcome != null && successOutcomes.has(item.outcome))
    || (item.latest_round?.outcome != null && successOutcomes.has(item.latest_round.outcome))
    || (item.last_attempt_round?.outcome != null && successOutcomes.has(item.last_attempt_round.outcome))
    || item.latest_round?.ok === true
    || item.last_attempt_round?.ok === true
  ) return "ok";
  return item.last_error ? "failed" : "ok";
}

const ATTEMPT_REASON_LABELS: Record<string, string> = {
  rate_limited: "被限流",
  auth_fail: "登录态/访问被拒绝",
  detail_permission_denied: "详情页要求登录或权限不足",
  timeout: "请求超时",
  network_error: "网络/连接失败",
  list_layout: "列表结构无法解析",
  identity_mismatch: "详情页番号不匹配",
  parse_error: "页面解析失败",
  detail_structure_unknown: "详情页结构未知",
  response_too_large: "响应超过大小上限",
  response_too_many: "响应条目超过上限",
  detail_partial: "详情页结果不完整",
  persist_failed: "写入数据库失败",
  authorization_revoked: "授权已撤销",
  address_rejected: "地址被安全策略拒绝",
  contract_mismatch: "上游契约不符",
  unknown_result: "未知失败",
};

const ATTEMPT_STAGE_LABELS: Record<string, string> = {
  list: "列表页",
  detail: "详情页",
  "metadata-rating": "元数据/评分",
  persist: "持久化",
  auth: "认证/授权",
  config: "配置/地址校验",
  parse: "解析",
  magnet: "磁力",
};

type AttemptOutcomeKind = "ok" | "partial" | "failed" | "blocked" | "unknown";

type AttemptHistoryInfo = {
  unrecorded: boolean;
  reason: "no-round" | "newer-time" | "outcome-mismatch" | "not-recorded" | "same-time" | null;
  attemptAt: number | null;
  recordedAt: number | null;
  rowKind: AttemptOutcomeKind;
  roundKind: AttemptOutcomeKind;
  zeroOutputFailure: boolean;
};

function finiteTime(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function sourceRowOutcomeKind(item: SourceHealthItem): AttemptOutcomeKind {
  if (item.status === "metadata_only") return "ok";
  if (item.status === "failed" || item.last_result === "failed") return "failed";
  if (item.status === "partial" || item.last_result === "partial") return "partial";
  if (item.status === "ok" || item.status === "ok_empty" || item.last_result === "ok") return "ok";
  return "unknown";
}

function attemptStatsOf(item: SourceHealthItem): SourceAttemptStats | null {
  return item.last_stats && typeof item.last_stats === "object" ? item.last_stats : null;
}

function attemptReasonText(item: SourceHealthItem): string {
  const stats = attemptStatsOf(item);
  const rawReasons = stats?.reasons;
  const parts: string[] = [];
  if (rawReasons && typeof rawReasons === "object" && !Array.isArray(rawReasons)) {
    for (const [code, count] of Object.entries(rawReasons as Record<string, unknown>)) {
      if (typeof count === "number" && Number.isFinite(count) && count > 0) {
        parts.push(`${ATTEMPT_REASON_LABELS[code] ?? code} × ${count}`);
      }
    }
  }
  if (!parts.length) {
    const stopReason = typeof stats?.stop_reason === "string" ? stats.stop_reason : null;
    if (stopReason) parts.push(`${ATTEMPT_REASON_LABELS[stopReason] ?? stopReason} × 1`);
  }
  return parts.length ? parts.join("、") : "未记录（本次尝试未写入轮次历史）";
}

function attemptStageText(item: SourceHealthItem): string {
  const stats = attemptStatsOf(item);
  const stage = typeof stats?.stop_stage === "string" ? stats.stop_stage : null;
  if (stage) return ATTEMPT_STAGE_LABELS[stage] ?? stage;
  return "未记录（本次尝试未写入轮次历史）";
}

function roundOutcomeKind(round: SourceRound | null | undefined): AttemptOutcomeKind {
  if (!round) return "unknown";
  if (round.gate_blocked || round.record_kind === "gate_blocked" || round.outcome === "blocked") return "blocked";
  if (round.legacy || round.outcome === "unknown") return "unknown";
  if (round.outcome === "partial") return "partial";
  if (round.outcome === "failed") return "failed";
  if (round.outcome === "ok_new" || round.outcome === "ok_no_new"
      || round.outcome === "ok_legal_empty" || round.outcome === "ok_metadata" || round.ok) return "ok";
  return "unknown";
}

function hasZeroOutputFailure(item: SourceHealthItem): boolean {
  if (!item.last_error) return false;
  const stats = item.last_stats;
  const returned = stats && typeof stats.items_returned === "number" && Number.isFinite(stats.items_returned)
    ? stats.items_returned : null;
  if (returned !== null) return returned === 0;
  return item.last_count === 0 && item.last_new == null && sourceRowOutcomeKind(item) === "failed";
}

function attemptHistoryInfo(item: SourceHealthItem | null | undefined): AttemptHistoryInfo {
  if (!item) {
    return {
      unrecorded: false, reason: null, attemptAt: null, recordedAt: null,
      rowKind: "unknown", roundKind: "unknown", zeroOutputFailure: false,
    };
  }
  const latestRound = item.latest_round ?? null;
  const actualRound = item.last_attempt_round ?? null;
  const effectiveRound = actualRound
    ?? (latestRound && !latestRound.gate_blocked && latestRound.record_kind !== "gate_blocked" ? latestRound : null);
  const recordedAt = finiteTime(latestRound?.at) ?? finiteTime(actualRound?.at);
  const lastRun = finiteTime(item.last_recorded_run_at);
  const lastAttempt = finiteTime(item.last_attempt_at);
  const gateLatest = Boolean(
    item.gate_blocked
    || item.latest_record_kind === "gate_blocked"
    || item.outcome === "blocked"
    || latestRound?.gate_blocked
    || latestRound?.record_kind === "gate_blocked"
    || latestRound?.outcome === "blocked"
  );
  const rowKind = sourceRowOutcomeKind(item);
  const roundKind = roundOutcomeKind(effectiveRound ?? latestRound);
  const zeroOutputFailure = hasZeroOutputFailure(item);
  const hasRound = Boolean(latestRound || actualRound || item.latest_round_id != null);
  let unrecorded = false;
  let reason: AttemptHistoryInfo["reason"] = null;
  let attemptAt: number | null = null;

  const recordedSignal = item.last_attempt_recorded;
  if (recordedSignal === true || recordedSignal === null) {
    return { unrecorded: false, reason: null, attemptAt: null, recordedAt, rowKind, roundKind, zeroOutputFailure };
  }
  if (recordedSignal === false) {
    unrecorded = true;
    if (!hasRound) {
      reason = "no-round";
      attemptAt = lastRun ?? lastAttempt;
    } else if (lastRun != null && recordedAt != null && lastRun > recordedAt) {
      reason = "newer-time";
      attemptAt = lastRun;
    } else if (!["rate_limited", "auth", "running", "disabled", "never"].includes(item.status)
      && rowKind !== "unknown" && roundKind !== "unknown" && roundKind !== "blocked"
      && rowKind !== roundKind) {
      reason = "outcome-mismatch";
      attemptAt = lastRun ?? lastAttempt ?? recordedAt;
    } else {
      reason = "same-time";
      attemptAt = lastRun ?? lastAttempt ?? recordedAt;
    }
    return { unrecorded, reason, attemptAt, recordedAt, rowKind, roundKind, zeroOutputFailure };
  }

  // 兼容没有 last_attempt_recorded 的旧接口：仅在缺少字段时使用保守启发式。
  if (!gateLatest) {
    if (!hasRound) {
      if (lastRun != null) {
        unrecorded = true;
        reason = "no-round";
        attemptAt = lastRun;
      }
    } else if (lastRun != null && recordedAt != null && lastRun > recordedAt) {
      unrecorded = true;
      reason = "newer-time";
      attemptAt = lastRun;
    } else if (lastRun != null && recordedAt == null) {
      unrecorded = true;
      reason = "newer-time";
      attemptAt = lastRun;
    } else if (lastRun != null
      && item.status !== "metadata_only"
      && item.outcome !== "ok_metadata"
      && latestRound?.outcome !== "ok_metadata"
      && actualRound?.outcome !== "ok_metadata"
      && !["rate_limited", "auth", "running", "disabled", "never"].includes(item.status)
      && rowKind !== "unknown" && roundKind !== "unknown" && roundKind !== "blocked"
      && rowKind !== roundKind) {
      unrecorded = true;
      reason = "outcome-mismatch";
      attemptAt = lastRun ?? lastAttempt ?? recordedAt;
    }
  }
  return { unrecorded, reason, attemptAt, recordedAt, rowKind, roundKind, zeroOutputFailure };
}

function currentAttemptStatusLabel(item: SourceHealthItem, info: AttemptHistoryInfo): string {
  if (!info.unrecorded) return item.status_label;
  if (info.zeroOutputFailure || info.rowKind === "failed") return "失败（本次尝试未写入轮次历史）";
  if (info.rowKind === "partial") return "部分失败（本次尝试未写入轮次历史）";
  if (info.rowKind === "ok") return "结果未确认（本次尝试未写入轮次历史）";
  return "本次尝试未写入轮次历史";
}

function currentAttemptOutcomeLabel(item: SourceHealthItem, info: AttemptHistoryInfo): string {
  if (!info.unrecorded) return outcomeText(null, item);
  if (info.zeroOutputFailure || info.rowKind === "failed") return "失败（本次尝试未写入轮次历史）";
  if (info.rowKind === "partial") return "未完整（本次尝试未写入轮次历史）";
  if (info.rowKind === "ok") return "结果未确认（本次尝试未写入轮次历史）";
  return "本次尝试未写入轮次历史";
}

type CheckingBaseline = {
  latestRoundId: number | null;
  lastAttemptAt: number | null;
  lastRecordedRunAt: number | null;
  startedAt: number;
};

function checkingBaselineFor(item: SourceHealthItem): CheckingBaseline {
  const latestRoundId = item.latest_round_id ?? item.latest_round?.id ?? item.last_attempt_round?.id ?? null;
  return {
    latestRoundId: typeof latestRoundId === "number" && Number.isFinite(latestRoundId) ? latestRoundId : null,
    lastAttemptAt: finiteTime(item.last_attempt_at),
    lastRecordedRunAt: finiteTime(item.last_recorded_run_at),
    startedAt: Date.now(),
  };
}

function hasNewAttemptForCheck(item: SourceHealthItem, baseline: CheckingBaseline): boolean {
  const nextLatestId = item.latest_round_id ?? item.latest_round?.id ?? item.last_attempt_round?.id ?? null;
  const hasRoundIdentity = baseline.latestRoundId != null || nextLatestId != null;
  if (hasRoundIdentity) {
    if (baseline.latestRoundId != null && nextLatestId != null && nextLatestId < baseline.latestRoundId) return false;
    if (nextLatestId != null && (baseline.latestRoundId == null || nextLatestId > baseline.latestRoundId)) return true;
    const nextRun = finiteTime(item.last_recorded_run_at);
    if (baseline.lastRecordedRunAt != null && nextRun != null && nextRun < baseline.lastRecordedRunAt) return false;
    if (nextRun != null && (baseline.lastRecordedRunAt == null || nextRun > baseline.lastRecordedRunAt)) return true;
    return false;
  }
  // 兼容完全没有结构化轮次身份的旧来源。
  const nextRun = finiteTime(item.last_recorded_run_at);
  if (baseline.lastRecordedRunAt != null && nextRun != null && nextRun < baseline.lastRecordedRunAt) return false;
  if (nextRun != null && (baseline.lastRecordedRunAt == null || nextRun > baseline.lastRecordedRunAt)) return true;
  const nextAttempt = finiteTime(item.last_attempt_at);
  if (baseline.lastAttemptAt != null && nextAttempt != null && nextAttempt < baseline.lastAttemptAt) return false;
  if (nextAttempt != null && (baseline.lastAttemptAt == null || nextAttempt > baseline.lastAttemptAt)) return true;
  return item.last_attempt_at !== null && item.last_attempt_at !== baseline.lastAttemptAt;
}

function statusRank(item: SourceHealthItem): number {
  if (item.enabled === false || item.status === "disabled") return 9;
  if (["failed", "rate_limited", "auth", "unknown"].includes(item.status)) return 0;
  if (item.status === "partial" || item.status === "metadata_only") return 1;
  if (item.status === "running") return 2;
  if (item.status === "never") return 3;
  if (item.status === "ok" || item.status === "ok_empty") return 4;
  return 5;
}

function sortItems(items: SourceHealthItem[]): SourceHealthItem[] {
  return [...items].sort((a, b) => {
    const r = statusRank(a) - statusRank(b);
    if (r !== 0) return r;
    const g = Number(a.gate_remaining ?? 0) > 0 ? 0 : 1;
    const h = Number(b.gate_remaining ?? 0) > 0 ? 0 : 1;
    if (g !== h) return g - h;
    return a.id - b.id;
  });
}

function nextStep(item: SourceHealthItem): string {
  if (!item.enabled) return "在设置页启用该来源后再检查；禁用期间不会自动抓取。";
  if (item.status === "running") return "正在抓取，请等待本轮结束，无需重复提交。";
  if (item.status === "rate_limited") return "触发限流：等退避或同站冷却结束后再试，不要连续手动检查。";
  if (item.status === "auth") return "需要登录或权限不足：在设置页更新登录态/来源配置后再检查。";
  if (item.status === "metadata_only") return "订阅只有文章元数据，缺少可验证身份字段，未入库；检查来源输出格式，元数据不能直接发送。";
  if (item.status === "failed") return item.diagnosis_advice || item.last_advice || "先查看当前错误与建议，修复后再手动检查。";
  if (item.status === "never") return item.retry_allowed ? "尚未运行，可立即检查一次。" : item.retry_reason || "等待调度。";
  if (item.diagnosis_advice || item.last_advice) return item.diagnosis_advice || item.last_advice || "";
  return "无需操作，保持自动轮询即可。";
}

function stageSummary(round: SourceRound | null | undefined) {
  const s = round?.stats;
  const planned = statNum(s, "details_planned");
  const attempted = statNum(s, "details_attempted") ?? statNum(s, "detail_requests");
  const cache = statNum(s, "detail_cache_hits");
  const unattempted = statNum(s, "details_unattempted");
  const success = statNum(s, "details_success");
  const empty = statNum(s, "details_empty");
  const failed = statNum(s, "details_failed");
  const confirmed = success !== null || empty !== null ? (success ?? 0) + (empty ?? 0) : null;
  return { planned, attempted, cache, unattempted, success, empty, failed, confirmed };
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

const TECHNICAL_STATS: Array<[string, string]> = [
  ["lists_scanned", "列表扫描"], ["works_scanned", "作品扫描"], ["details_planned", "计划详情"],
  ["details_attempted", "详情已尝试"], ["details_success", "详情成功"], ["details_empty", "详情无磁力/空"],
  ["details_failed", "详情失败"], ["details_unattempted", "详情未尝试"], ["detail_cache_hits", "详情缓存命中"],
  ["detail_requests", "详情请求"], ["http_requests", "真实请求"], ["lists_failed", "列表失败"],
  ["details_committed", "详情已持久化"], ["detail_state_committed", "持久化详情状态"], ["versions_new", "新增版本"],
  ["versions_updated", "更新版本"], ["versions_unchanged", "无变化/重复"], ["out_of_range", "超出 1–10 GiB"],
  ["unknown_size", "大小未知"], ["unknown_time", "时间未知"], ["time_trusted", "时间可信"],
  ["quality_unknown", "清晰度未知"], ["quality_conflict", "清晰度冲突"], ["size_conflict", "体积证据冲突"],
  ["time_conflict", "时间证据冲突"], ["duplicate_conflict", "重复证据冲突"], ["stopped_early", "访问限制提前停止"],
  ["backfill_requests", "旁路元数据请求"], ["backfill_stopped", "元数据被同站冷却停止"], ["backfill_attempted", "元数据尝试"],
  ["backfill_success", "元数据成功"], ["backfill_failed", "元数据失败"], ["pending_total", "待复检计划"],
  ["pending_actionable", "本轮可排期"], ["pending_cooldown", "冷却中待复检"], ["pending_redundant", "已覆盖待清理"],
  ["anchors_total", "磁力行总数"], ["anchors_submitted", "提交解析"], ["anchors_truncated", "截断/未检查"],
  ["known_rechecks", "已知番号复检"], ["signal_changed", "信号变化"], ["detail_outqueued", "成功出队"],
  ["identity_matched", "身份一致"], ["identity_mismatched", "身份不一致"], ["identity_unreadable", "身份无法确认"],
  ["identity_evidence_panel_label", "证据：番号面板"], ["identity_evidence_title_prefix", "证据：标题前缀"],
  ["identity_evidence_canonical", "证据：Canonical"], ["identity_evidence_structured_attribute", "证据：结构化属性"],
  ["ingest_new_hashes", "入库：新 hash"], ["ingest_new_relations", "入库：已有 hash 新来源关系"],
  ["ingest_existing_relations", "入库：已有来源关系"], ["ingest_updated", "入库：更新"],
  ["ingest_unchanged", "入库：重复/无变化"],
  ["feed_entries_seen", "RSS 原始条目"], ["feed_items_kept", "RSS 去重保留"],
  ["feed_items_dropped", "RSS 泛丢弃量（同页+跨页重复）"],
  ["feed_cross_page_overlap", "RSS 跨页重叠（泛丢弃量子集）"],
  ["javbus_lists", "JavBus 列表"], ["javbus_pages_read", "JavBus 已读页"], ["javbus_movies", "JavBus 作品"],
  ["javbus_movies_rejected", "JavBus 作品被拒"], ["javbus_details_attempted", "JavBus 详情尝试"],
  ["javbus_details_ok", "JavBus 详情成功"], ["javbus_details_failed", "JavBus 详情失败"],
  ["javbus_versions_blocked", "JavBus 缺磁力索引（仅资料）"],
  ["javbus_magnets", "JavBus 磁力"], ["javbus_magnets_rejected", "JavBus 磁力被拒"],
  ["javbus_magnets_failed", "JavBus 磁力失败"], ["javbus_items", "JavBus 入库条目"],
  ["javbus_cursor_hit", "JavBus 续跑命中"], ["javbus_cursor_reset", "JavBus 游标重置"],
  ["javbus_cursor_wrapped", "JavBus 回绕"], ["javbus_cursor_save_failed", "JavBus 游标保存失败"],
  ["javbus_cursor_realigned", "JavBus 游标重对齐"], ["javbus_cursor_anchor_miss", "JavBus 游标缺锚点"],
  ["javbus_size_text_ok", "JavBus 文本体积可解析"], ["javbus_size_text_invalid", "JavBus 文本体积非法"],
  ["javbus_size_missing", "JavBus 体积缺失"], ["javbus_size_number_invalid", "JavBus numberSize 非法"],
  ["javbus_size_consistent", "JavBus 体积一致"], ["javbus_size_mismatch", "JavBus 体积冲突"],
  ["javbus_size_text_only", "JavBus 仅文本体积"], ["javbus_size_number_only", "JavBus 仅 numberSize"],
  ["javbus_size_unknown", "JavBus 体积未知"],
  ["javbus_time_ok", "JavBus 时间可解析"], ["javbus_time_unknown", "JavBus 时间缺失"],
  ["javbus_time_invalid", "JavBus 时间非法"], ["javbus_time_day", "JavBus 日精度"],
  ["javbus_time_minute", "JavBus 分钟精度"], ["javbus_time_second", "JavBus 秒精度"],
  ["javbus_date_ok", "JavBus 作品日期可解析"], ["javbus_date_unknown", "JavBus 作品日期缺失"],
  ["javbus_date_invalid", "JavBus 作品日期非法"],
  ["javbus_meta_ok", "JavBus 元数据可解析"], ["javbus_meta_invalid", "JavBus 元数据非法"],
  ["javbus_meta_missing", "JavBus 元数据缺失"], ["javbus_meta_legacy", "JavBus 旧字符串元数据"],
  ["javbus_seeders_unknown", "JavBus 活跃度未知"],
];

/**
 * 按后端实际产出条件筛选技术统计键，而不是把所有 feed_* 都绑到同一种采集类型：
 * - kind=nyaa 的分页 RSS 路径产出 entries_seen/items_kept/items_dropped 与
 *   cross_page_overlap；其中 cross_page_overlap 是分页专属。
 * - kind=rss 的通用 RSS 解析路径产出 entries_seen/items_kept/items_dropped
 *   以及 feedparse 的 seeders/time 证据键，但不产出 cross_page_overlap。
 * - 其他来源不产出 feed_*；javbus_* 只由 JavBus 适配器产出。
 */
function technicalStatApplicable(key: string, kind: string): boolean {
  if (key.startsWith("javbus_")) return kind === "javbus";
  if (key === "feed_cross_page_overlap") return kind === "nyaa";
  if (key === "feed_entries_seen" || key === "feed_items_kept" || key === "feed_items_dropped") {
    return kind === "nyaa" || kind === "rss";
  }
  if (key.startsWith("feed_")) return kind === "rss";
  return true;
}

function technicalStatLabel(key: string, fallback: string, kind: string): string {
  if (kind === "rss") {
    if (key === "feed_items_kept") return "RSS 保留条目";
    if (key === "feed_items_dropped") return "RSS 丢弃量（含重复或无法识别身份）";
  }
  return fallback;
}

function identitySummary(round: SourceRound | null | undefined) {
  const s = round?.stats;
  const matched = statNum(s, "identity_matched");
  const mismatched = statNum(s, "identity_mismatched");
  const unreadable = statNum(s, "identity_unreadable");
  const hasAny = (matched ?? 0) + (mismatched ?? 0) + (unreadable ?? 0) > 0;
  if (!hasAny) return null;
  const evidenceOf = (key: string) => statNum(s, key);
  const panel = evidenceOf("identity_evidence_panel_label");
  const title = evidenceOf("identity_evidence_title_prefix");
  const canonical = evidenceOf("identity_evidence_canonical");
  const structured = evidenceOf("identity_evidence_structured_attribute");
  const advice = [
    (mismatched ?? 0) > 0
      ? "页面出现了另一个合法番号，与候选不一致；不会改用页面上的番号，也不会提交种子或保存评分。先确认来源列表链接是否指向错误作品。"
      : "",
    (unreadable ?? 0) > 0
      ? "页面可读但缺少足够身份证据，无法确认是否同一作品；这不是合法空结果。先确认是否遇到页面结构变化、登录/权限页或未识别的标签写法。"
      : "",
    (mismatched ?? 0) === 0 && (unreadable ?? 0) === 0 && (matched ?? 0) > 0
      ? "页面身份证据与候选一致；只有一致时才继续核验磁力并保存评分。"
      : "",
  ].filter(Boolean);
  return { matched, mismatched, unreadable, panel, title, canonical, structured, advice };
}

export function SourceHealthPanel({
  onClose,
  onViewDiscover,
  onViewSource,
  onCoveragePreferred,
  coverageFilters,
  initialSourceId,
}: {
  onClose: () => void;
  onViewDiscover?: (sourceId: number) => void;
  onViewSource?: (sourceId: number) => void;
  onCoveragePreferred?: (value: "preferred" | "all" | "excluded") => void;
  coverageFilters?: Record<string, string | number | boolean | undefined>;
  initialSourceId?: number | null;
}) {
  const toast = useToast();
  const [data, setData] = useState<SourceHealthSnapshot | null>(null);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [lastGoodAt, setLastGoodAt] = useState<number | null>(null);
  const [filter, setFilter] = useState<"all" | "attention" | "backlog" | "ok" | "metadata" | "disabled">("all");
  const [query, setQuery] = useState("");
  const [selectedId, setSelectedId] = useState<number | null>(initialSourceId ?? null);
  const [mobileDetail, setMobileDetail] = useState(initialSourceId != null);
  const [history, setHistory] = useState<{ sourceId: number; round: SourceRound } | null>(null);
  const [historyUnverified, setHistoryUnverified] = useState(false);
  const [rounds, setRounds] = useState<Record<number, RoundPage>>({});
  const [moreRequest, setMoreRequest] = useState<{ sourceId: number; req: number } | null>(null);
  const [coverage, setCoverage] = useState<SourceCoverageReport | null>(null);
  const [coverageLoading, setCoverageLoading] = useState(false);
  const [coverageError, setCoverageError] = useState<string | null>(null);
  const [coverageNonce, setCoverageNonce] = useState(0);
  const [works, setWorks] = useState<SourceWorksResponse | null>(null);
  const [worksLoading, setWorksLoading] = useState(false);
  const [worksError, setWorksError] = useState<string | null>(null);
  const [showWorks, setShowWorks] = useState(false);
  const [workbench, setWorkbench] = useState<{ sourceId: number; sourceName: string; sourceKind?: string; workKey?: string } | null>(null);
  const [expiredNotice, setExpiredNotice] = useState(false);
  const [cacheNotice, setCacheNotice] = useState<string | null>(null);
  const [checking, setChecking] = useState<Record<number, CheckingBaseline>>({});
  const [unconfirmedChecks, setUnconfirmedChecks] = useState<Record<number, { baseline: CheckingBaseline; at: number }>>({});
  const [pending, setPending] = useState<number[]>([]);
  const aliveRef = useRef(true);
  const inflightRef = useRef(false);
  const healthReqRef = useRef(0);
  const healthAbortRef = useRef<AbortController | null>(null);
  const [fastPollPaused, setFastPollPaused] = useState(false);
  const fastPollPausedRef = useRef(false);
  const workerPollRef = useRef<{ key: string; startedAt: number } | null>(null);
  const checkingRef = useRef<Record<number, CheckingBaseline>>({});
  const roundsAbortRef = useRef<AbortController | null>(null);
  const roundsReqRef = useRef(0);
  const worksReqRef = useRef(0);
  const selectedIdRef = useRef<number | null>(selectedId);
  const dataRef = useRef<SourceHealthSnapshot | null>(null);
  selectedIdRef.current = selectedId;
  dataRef.current = data;

  useEffect(() => {
    checkingRef.current = checking;
  }, [checking]);

  const settleChecking = useCallback((snapshot: SourceHealthSnapshot) => {
    const current = checkingRef.current;
    const ids = Object.keys(current).map(Number);
    if (!ids.length) return;
    const next = { ...current };
    let changed = false;
    for (const id of ids) {
      const item = snapshot.items.find((row) => row.id === id);
      if (!item) { delete next[id]; changed = true; continue; }
      const baseline = current[id];
      if (!baseline || !hasNewAttemptForCheck(item, baseline)) continue;
      delete next[id];
      changed = true;
      const attempt = attemptHistoryInfo(item);
      if (attempt.unrecorded) {
        if (attempt.zeroOutputFailure || attempt.rowKind === "failed" || item.last_error) {
          toast("err", `「${item.name}」检查失败或未完整：${item.last_error ?? "未观察到成功的轮次记录"}；本次尝试未写入轮次历史`);
        } else {
          toast("info", `「${item.name}」检查结果未确认：本次尝试未写入轮次历史`);
        }
        continue;
      }
      const kind = retryOutcomeKind(item);
      if (kind === "blocked") {
        const reason = item.last_error ?? item.stop_reason_label ?? item.latest_round?.stop_reason_label ?? "同站访问限制冷却中";
        toast("info", `「${item.name}」检查未尝试（闸门拦截）：${reason}`);
      } else if (kind === "failed") {
        toast("err", `「${item.name}」检查失败：${item.last_error ?? "未知错误"}`);
      } else if (kind === "partial") {
        toast("info", `「${item.name}」检查部分成功，新增 ${item.last_new ?? 0} 条${item.last_error ? `：${item.last_error}` : ""}`);
      } else {
        toast("ok", `「${item.name}」检查完成，新增 ${item.last_new ?? 0} 条`);
      }
    }
    if (changed) { checkingRef.current = next; setChecking(next); }
  }, [toast]);

  const expireChecking = useCallback(() => {
    const current = checkingRef.current;
    const ids = Object.keys(current).map(Number);
    if (!ids.length) return;
    const now = Date.now();
    const snapshot = dataRef.current;
    const next = { ...current };
    let changed = false;
    for (const id of ids) {
      const baseline = current[id];
      if (!baseline || now - baseline.startedAt < MANUAL_CHECK_TIMEOUT_MS) continue;
      const item = snapshot?.items.find((row) => row.id === id);
      const worker = snapshot?.worker;
      const active = item?.status === "running"
        || worker?.running_source_id === id
        || Boolean(worker?.retrying && (!worker.running_source_id || worker.running_source_id === id));
      if (active && now - baseline.startedAt < MANUAL_CHECK_ACTIVE_HARD_TIMEOUT_MS) continue;
      delete next[id];
      changed = true;
      setUnconfirmedChecks((prev) => ({ ...prev, [id]: { baseline, at: Date.now() } }));
      if (active) {
        toast("err", `「${item?.name ?? `来源 #${id}`}」检查结果未确认：后台运行信号持续超过 ${Math.round(MANUAL_CHECK_ACTIVE_HARD_TIMEOUT_MS / 1000)} 秒等待上限，已停止等待，可手动刷新后重试`);
      } else {
        toast("err", `「${item?.name ?? `来源 #${id}`}」检查结果未确认：未观察到新的轮次或来源记录，已停止等待，可手动刷新后重试`);
      }
    }
    if (changed) { checkingRef.current = next; setChecking(next); }
  }, [toast]);

  const loadRounds = useCallback(async (sourceId: number, offset = 0, append = false, force = false) => {
    if (!append) roundsAbortRef.current?.abort();
    const req = ++roundsReqRef.current;
    if (!append) {
      setMoreRequest(null);
      const controller = new AbortController();
      roundsAbortRef.current = controller;
      setRounds((prev) => {
        const cur = prev[sourceId];
        return {
          ...prev,
          [sourceId]: {
            items: cur?.items ?? [],
            total: cur?.total ?? 0,
            loading: true,
            error: null,
            firstPageRequest: req,
            nextOffset: cur?.nextOffset ?? 0,
            needsRefresh: false,
            keepSnapshotItems: force ? false : (cur?.keepSnapshotItems ?? false),
            latestKnownRoundId: cur?.latestKnownRoundId ?? null,
            staleRetryForId: force ? null : (cur?.staleRetryForId ?? null),
            totalUnverified: cur?.totalUnverified ?? false,
          },
        };
      });
      try {
        const res = await api.sourceRounds(sourceId, ROUND_PAGE, offset, controller.signal);
        if (req !== roundsReqRef.current || selectedIdRef.current !== sourceId) return;
        const resOffset = typeof res.offset === "number" ? res.offset : offset;
        setRounds((prev) => {
          const cur = prev[sourceId];
          const responseFirstId = roundId(res.items[0]);
          const knownNewestId = maxRoundId(cur?.latestKnownRoundId, roundId(cur?.items[0]));
          const staleAgainstSnapshot = knownNewestId != null
            && (responseFirstId == null || responseFirstId < knownNewestId);
          if (staleAgainstSnapshot) {
            // 校准在途时快照已带来更新轮次：旧响应不能覆盖快照/历史/total/offset，
            // 仅对同一最新快照做至多一次有界重校准，避免循环刷新。
            const alreadyRetried = cur?.staleRetryForId === knownNewestId;
            return {
              ...prev,
              [sourceId]: {
                items: cur?.items ?? [],
                total: cur?.total ?? 0,
                loading: false,
                error: null,
                firstPageRequest: req,
                nextOffset: cur?.nextOffset ?? 0,
                needsRefresh: !alreadyRetried,
                keepSnapshotItems: cur?.keepSnapshotItems ?? false,
                latestKnownRoundId: knownNewestId,
                staleRetryForId: alreadyRetried ? cur?.staleRetryForId ?? null : knownNewestId,
                totalUnverified: cur?.totalUnverified ?? false,
              },
            };
          }
          const nextKnownId = maxRoundId(knownNewestId, responseFirstId);
          const page: RoundPage = {
            items: res.items,
            total: res.total,
            loading: false,
            error: null,
            firstPageRequest: req,
            nextOffset: resOffset + res.items.length,
            needsRefresh: false,
            latestKnownRoundId: nextKnownId,
            staleRetryForId: null,
            totalUnverified: false,
          };
          if (cur?.keepSnapshotItems && cur.items.length && res.items.length) {
            const snapshotFirstId = roundId(cur.items[0]);
            const newerFromResponse = res.items.filter((round) => {
              const id = roundId(round);
              return id != null && snapshotFirstId != null && id > snapshotFirstId;
            });
            const items = mergeRoundItems(newerFromResponse, cur.items);
            const oldestDisplayedId = roundId(items[items.length - 1]);
            const oldestIndex = oldestDisplayedId == null
              ? -1
              : res.items.findIndex((round) => roundId(round) === oldestDisplayedId);
            if (oldestIndex >= 0) {
              return {
                ...prev,
                [sourceId]: {
                  ...page,
                  items,
                  nextOffset: resOffset + oldestIndex + 1,
                  keepSnapshotItems: false,
                },
              };
            }
          }
          const merged = res.items.length && cur ? mergeNewerKnown(page, cur.items) : page;
          return { ...prev, [sourceId]: merged };
        });
      } catch (err) {
        if ((err as Error).name === "AbortError" || req !== roundsReqRef.current || selectedIdRef.current !== sourceId) return;
        setRounds((prev) => {
          const cur = prev[sourceId];
          const knownId = maxRoundId(cur?.latestKnownRoundId, roundId(cur?.items[0]));
          return {
            ...prev,
            [sourceId]: {
              items: cur?.items ?? [],
              total: cur?.total ?? 0,
              loading: false,
              error: (err as Error).message || "读取轮次失败",
              firstPageRequest: cur?.firstPageRequest ?? req,
              nextOffset: cur?.nextOffset ?? 0,
              needsRefresh: false,
              keepSnapshotItems: cur?.keepSnapshotItems ?? false,
              latestKnownRoundId: knownId,
              staleRetryForId: knownId ?? cur?.staleRetryForId ?? null,
              totalUnverified: cur?.totalUnverified ?? false,
            },
          };
        });
      }
    } else {
      setMoreRequest({ sourceId, req });
      try {
        const res = await api.sourceRounds(sourceId, ROUND_PAGE, offset);
        if (req !== roundsReqRef.current || selectedIdRef.current !== sourceId) return;
        setRounds((prev) => {
          const cur = prev[sourceId];
          if (!cur) return prev;
          if (cur.needsRefresh) {
            // 快照已要求校准（窗口缺口/50 轮滚动）时，旧 append 响应不能改动页面状态。
            return prev;
          }
          const oldestId = [...cur.items].reverse()
            .map((round) => roundId(round))
            .find((id): id is number => id != null) ?? null;
          const overlap = oldestId != null && res.items.some((round) => {
            const id = roundId(round);
            return id != null && id >= oldestId;
          });
          if (overlap) {
            // 服务端插入新轮次造成 offset 漂移/淘汰重叠；保留现有有效页面，做一次有界首页校准。
            return {
              ...prev,
              [sourceId]: {
                ...cur,
                loading: false,
                error: null,
                needsRefresh: true,
                staleRetryForId: null,
                keepSnapshotItems: false,
                latestKnownRoundId: maxRoundId(cur.latestKnownRoundId, roundId(res.items[0])),
              },
            };
          }
          const mergedItems = mergeRoundItems(cur.items, res.items);
          const addedCount = mergedItems.length - cur.items.length;
          // 响应 total 若落后于快照推进后的 cur.total，说明这是旧页；保留当前 total，
          // nextOffset 从当前页面位置继续前进，不能回退成旧 resOffset+len。
          const total = res.total < cur.total ? cur.total : res.total;
          return {
            ...prev,
            [sourceId]: {
              ...cur,
              items: mergedItems,
              total,
              loading: false,
              error: null,
              nextOffset: (cur.nextOffset ?? offset) + addedCount,
              needsRefresh: false,
              keepSnapshotItems: false,
              latestKnownRoundId: maxRoundId(cur.latestKnownRoundId, roundId(cur.items[0])),
            },
          };
        });
      } catch (err) {
        if (req !== roundsReqRef.current || selectedIdRef.current !== sourceId) return;
        toast("err", (err as Error).message || "读取更早轮次失败");
      } finally {
        setMoreRequest((current) => current?.req === req ? null : current);
      }
    }
  }, [toast]);

  const load = useCallback(async (manual = false) => {
    if (inflightRef.current) return;
    if (fastPollPausedRef.current) {
      fastPollPausedRef.current = false;
      setFastPollPaused(false);
    }
    inflightRef.current = true;
    const reqId = ++healthReqRef.current;
    const controller = new AbortController();
    healthAbortRef.current?.abort();
    healthAbortRef.current = controller;
    setLoading(true);
    if (manual) setRefreshing(true);
    let timedOut = false;
    let timeoutId: number | undefined;
    const timeoutError = () => new Error(`读取采集源状态超时（超过 ${Math.round(HEALTH_REQUEST_TIMEOUT_MS / 1000)} 秒）`);
    try {
      const timeoutPromise = new Promise<never>((_, reject) => {
        timeoutId = window.setTimeout(() => {
          timedOut = true;
          controller.abort();
          reject(timeoutError());
        }, HEALTH_REQUEST_TIMEOUT_MS);
      });
      const snapshot = await Promise.race([
        api.sourceHealth(controller.signal, manual),
        timeoutPromise,
      ]);
      if (!aliveRef.current || reqId !== healthReqRef.current) return;
      const stale = snapshot.stale || snapshot.cache?.stale;
      setData(snapshot);
      setLastGoodAt(snapshot.generated_at * 1000);
      setError(null);
      if (manual) {
        setCacheNotice(snapshot.cache?.refresh_blocked
          ? `缓存仍在 ${Math.round(snapshot.cache.ttl_remaining_sec)} 秒有效期内，未重新聚合；调度、退避与闸门字段已实时更新。`
          : stale
            ? "刷新失败，当前显示上次成功数据。"
            : "已重新聚合最新状态（未触发采集）。");
      }
      settleChecking(snapshot);
      setUnconfirmedChecks((prev) => {
        if (!Object.keys(prev).length) return prev;
        const next = { ...prev };
        let changed = false;
        for (const id of Object.keys(prev).map(Number)) {
          const item = snapshot.items.find((row) => row.id === id);
          if (!item || hasNewAttemptForCheck(item, prev[id].baseline)) {
            delete next[id];
            changed = true;
          }
        }
        return changed ? next : prev;
      });
      if (!stale) {
        setRounds((prev) => {
          const next = { ...prev };
          for (const row of snapshot.items) {
            if (prev[row.id]) next[row.id] = applySnapshotRounds(prev[row.id], row);
          }
          return next;
        });
      }
    } catch (err) {
      if (!aliveRef.current || reqId !== healthReqRef.current) return;
      if (timedOut) {
        fastPollPausedRef.current = true;
        setFastPollPaused(true);
      }
      setError(timedOut ? timeoutError().message : ((err as Error).message || "读取采集源状态失败"));
    } finally {
      if (timeoutId !== undefined) window.clearTimeout(timeoutId);
      if (reqId === healthReqRef.current) {
        inflightRef.current = false;
        if (healthAbortRef.current === controller) healthAbortRef.current = null;
        if (aliveRef.current) { setLoading(false); if (manual) setRefreshing(false); }
      }
    }
  }, [settleChecking]);

  useEffect(() => {
    aliveRef.current = true;
    void load();
    const tick = () => { if (document.visibilityState === "visible") void load(); };
    const timer = window.setInterval(tick, AUTO_REFRESH_MS);
    document.addEventListener("visibilitychange", tick);
    return () => {
      aliveRef.current = false;
      worksReqRef.current += 1;
      healthReqRef.current += 1;
      healthAbortRef.current?.abort();
      healthAbortRef.current = null;
      inflightRef.current = false;
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", tick);
      roundsAbortRef.current?.abort();
    };
  }, [load]);

  const running = Boolean(data?.worker.running_source_id || data?.worker.retrying);
  const checkingCount = Object.keys(checking).length;
  const checkingStart = Object.values(checking).reduce<number | null>(
    (min, baseline) => min == null ? baseline.startedAt : Math.min(min, baseline.startedAt),
    null,
  );
  const workerSignalKey = `${data?.worker.running_source_id ?? ""}:${data?.worker.running_since ?? ""}:${data?.worker.retrying ? 1 : 0}`;
  useEffect(() => {
    const now = Date.now();
    if (!running) {
      workerPollRef.current = null;
    } else if (!workerPollRef.current || workerPollRef.current.key !== workerSignalKey) {
      workerPollRef.current = { key: workerSignalKey, startedAt: now };
    }
    if ((!running && checkingCount === 0) || fastPollPaused) return;
    const activeStarts = (current: number) => {
      const starts: number[] = [];
      if (fastPollPausedRef.current) return starts;
      if (running && workerPollRef.current
        && current - workerPollRef.current.startedAt < MANUAL_CHECK_ACTIVE_HARD_TIMEOUT_MS) {
        starts.push(workerPollRef.current.startedAt);
      }
      if (checkingStart != null && current - checkingStart < MANUAL_CHECK_ACTIVE_HARD_TIMEOUT_MS) {
        starts.push(checkingStart);
      }
      return starts;
    };
    if (!activeStarts(now).length) return;
    let stopped = false;
    let timer: number | undefined;
    const schedule = () => {
      if (stopped) return;
      const current = Date.now();
      const starts = activeStarts(current);
      if (!starts.length) return;
      const earliest = Math.min(...starts);
      const hardDeadline = earliest + MANUAL_CHECK_ACTIVE_HARD_TIMEOUT_MS;
      if (current >= hardDeadline) return;
      const inBurst = starts.some((start) => current - start < FAST_POLL_BURST_MS);
      const delay = inBurst ? FAST_POLL_MS : FAST_POLL_SLOW_MS;
      if (current + delay >= hardDeadline) return;
      timer = window.setTimeout(() => {
        if (stopped || fastPollPausedRef.current) return;
        if (document.visibilityState === "visible") void load();
        schedule();
      }, delay);
    };
    schedule();
    return () => {
      stopped = true;
      if (timer !== undefined) window.clearTimeout(timer);
    };
  }, [running, workerSignalKey, checkingCount, checkingStart, load, fastPollPaused]);
  useEffect(() => {
    if (checkingCount === 0) return;
    const timer = window.setInterval(expireChecking, 1000);
    return () => window.clearInterval(timer);
  }, [checkingCount, expireChecking]);

  const items = useMemo(() => sortItems(data?.items ?? []), [data]);
  const itemBacklog = (item: SourceHealthItem) => {
    const p = item.coverage?.plan;
    return p && typeof p.pending_total === "number" ? p.pending_total : 0;
  };
  const ATTENTION = new Set(["failed", "partial", "auth", "rate_limited", "unknown", "metadata_only"]);
  const filtered = items.filter((item) => {
    if (filter === "attention" && !ATTENTION.has(item.status)) return false;
    if (filter === "backlog" && itemBacklog(item) <= 0) return false;
    if (filter === "ok" && !(item.status === "ok" || item.status === "ok_empty")) return false;
    if (filter === "metadata" && item.status !== "metadata_only") return false;
    if (filter === "disabled" && item.enabled) return false;
    const q = query.trim().toLowerCase();
    if (q && !`${item.name} ${item.kind_label}`.toLowerCase().includes(q)) return false;
    return true;
  });
  const counts = data?.summary.counts ?? {};
  const attentionCount = items.filter((i) => ATTENTION.has(i.status)).length;
  const backlogCount = items.filter((i) => itemBacklog(i) > 0).length;
  const okCount = items.filter((i) => i.status === "ok" || i.status === "ok_empty").length;
  const metadataCount = items.filter((i) => i.status === "metadata_only").length;
  const disabledCount = items.filter((i) => !i.enabled).length;

  // 首次/数据变化时选一个默认来源（异常优先），但绝不覆盖用户当前选择。
  useEffect(() => {
    if (!data) return;
    if (selectedIdRef.current != null && data.items.some((x) => x.id === selectedIdRef.current)) return;
    const first = filtered[0] ?? items[0];
    if (first) setSelectedId(first.id);
  }, [data, items, filtered]);

  const selected = data?.items.find((x) => x.id === selectedId) ?? null;
  const parserCoverage = selected?.coverage?.parser;
  const sourceKind = selected?.kind ?? "";
  // kind=nyaa 只表示后端的分页 RSS 采集类型，不能据此推断主机是 Sukebei；
  // kind=rss 是通用 RSS，两者都产出 parser 统计，但只有分页路径有跨页重叠。
  const isPaginatedFeed = sourceKind === "nyaa";
  const isGenericRss = sourceKind === "rss";
  const showParserPanel = isPaginatedFeed || isGenericRss;
  const visibleTechnicalStats = TECHNICAL_STATS
    .filter(([key]) => technicalStatApplicable(key, sourceKind))
    .map(([key, label]) => [key, technicalStatLabel(key, label, sourceKind)] as [string, string]);
  const coverageKey = JSON.stringify(coverageFilters ?? {});
  useEffect(() => {
    if (!selected) { setCoverage(null); setCoverageError(null); return; }
    let alive = true;
    setCoverage(null);
    setCoverageLoading(true);
    setCoverageError(null);
    api.sourceCoverage(selected.id, coverageFilters ?? {})
      .then((report) => { if (alive) { setCoverage(report); setCoverageError(null); } })
      .catch((err) => { if (alive) { setCoverage(null); setCoverageError((err as Error).message || "覆盖统计读取失败"); } })
      .finally(() => { if (alive) setCoverageLoading(false); });
    return () => { alive = false; };
  }, [selected?.id, coverageKey, coverageNonce]);
  useEffect(() => {
    worksReqRef.current += 1;
    setWorks(null);
    setWorksError(null);
    setShowWorks(false);
    setWorksLoading(false);
  }, [selected?.id]);
  const loadWorks = useCallback(async () => {
    if (!selected) return;
    const sourceId = selected.id;
    const request = ++worksReqRef.current;
    setWorksLoading(true);
    setWorksError(null);
    try {
      const res = await api.sourceWorks(sourceId, { metadata_only: true, limit: 50 });
      if (request !== worksReqRef.current || selectedIdRef.current !== sourceId) return;
      setWorks(res);
    } catch (err) {
      if (request !== worksReqRef.current || selectedIdRef.current !== sourceId) return;
      if ((err as { code?: string }).code === "cancelled") return;
      setWorksError((err as Error).message || "仅元数据作品读取失败");
    } finally {
      if (request === worksReqRef.current && selectedIdRef.current === sourceId) {
        setWorksLoading(false);
      }
    }
  }, [selected?.id]);
  const currentPref = coverageFilters?.preferred === "preferred"
    ? "preferred"
    : coverageFilters?.preferred === "excluded" ? "excluded" : "all";

  useEffect(() => {
    // 切到已有缓存的来源时也要使上一来源的分页请求失效。
    ++roundsReqRef.current;
    setMoreRequest(null);
    setHistory(null);
    if (selectedId == null) return;
    setExpiredNotice(false);
    const existing = rounds[selectedId];
    if (!existing || existing.loading || existing.items.length === 0) void loadRounds(selectedId, 0, false);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectedId]);

  const roundState = selectedId != null ? rounds[selectedId] : undefined;
  const roundsLoadingMore = moreRequest?.sourceId === selectedId;
  const selectedRoundId = history?.sourceId === selectedId ? history.round.id ?? null : null;
  const roundNeedsRefresh = selectedId != null && Boolean(rounds[selectedId]?.needsRefresh)
    && !rounds[selectedId]?.loading;
  useEffect(() => {
    if (selectedId == null || !roundNeedsRefresh) return;
    void loadRounds(selectedId, 0, false);
  }, [selectedId, roundNeedsRefresh, loadRounds]);
  const selectRound = (round: SourceRound | null) => {
    setHistory(selectedId != null && round?.id != null ? { sourceId: selectedId, round } : null);
    setExpiredNotice(false);
  };

  // 独立核对只跟随首页重读和所选轮次是否在列表中。健康快照合入其他轮次时无需重查。
  const firstPageRequest = roundState?.firstPageRequest;
  const needsHistoryLookup = selectedRoundId != null && roundState != null && !roundState.loading && !roundState.error
    && !roundState.items.some((r) => r.id === selectedRoundId);
  useEffect(() => {
    setHistoryUnverified(false);
    if (selectedId == null || selectedRoundId == null || !needsHistoryLookup) return;
    const controller = new AbortController();
    api.sourceRound(selectedRoundId, selectedId, controller.signal)
      .then((round) => {
        if (controller.signal.aborted) return;
        if (round.id !== selectedRoundId || round.source_id !== selectedId) {
          setHistoryUnverified(true);
          return;
        }
        setHistory({ sourceId: selectedId, round });
      })
      .catch((err) => {
        if (controller.signal.aborted) return;
        if (err?.status !== 404) {
          setHistoryUnverified(true);
          return;
        }
        setHistory(null);
        setExpiredNotice(true);
      });
    return () => controller.abort();
  }, [selectedId, selectedRoundId, firstPageRequest, needsHistoryLookup]);

  const retry = async (item: SourceHealthItem) => {
    if (!item.retry_allowed || pending.includes(item.id) || item.status === "running") return;
    if (item.id in checking) return;
    setPending((list) => [...list, item.id]);
    try {
      await api.retrySource(item.id);
      if (!aliveRef.current) return;
      checkingRef.current = { ...checkingRef.current, [item.id]: checkingBaselineFor(item) };
      setChecking(checkingRef.current);
      setUnconfirmedChecks((prev) => {
        if (!(item.id in prev)) return prev;
        const next = { ...prev };
        delete next[item.id];
        return next;
      });
      toast("ok", `已开始检查「${item.name}」`);
      void load();
    } catch (err) {
      if (!aliveRef.current) return;
      toast("err", (err as Error).message || "未能开始检查");
      void load();
    } finally {
      if (aliveRef.current) setPending((list) => list.filter((id) => id !== item.id));
    }
  };

  const worker = data?.worker;
  const cov = data?.coverage;
  const currentPending = cov?.current;
  const plan = currentPending?.plan_known ? currentPending.plan ?? null : null;
  const roundList = roundState?.items ?? [];
  const selectedRound = selectedRoundId != null ? roundList.find((r) => r.id === selectedRoundId) ?? history?.round : null;
  const activeRound = selectedRound ?? roundList[0] ?? selected?.latest_round ?? null;
  const activeIndex = activeRound ? roundList.findIndex((r) => r.id === activeRound.id) : -1;
  const viewingHistory = selectedRoundId != null && selectedRound != null;
  const selectedAttempt = attemptHistoryInfo(selected);
  const unrecordedAttempt = selectedAttempt.unrecorded;
  const selectedUnconfirmed = selected ? unconfirmedChecks[selected.id] ?? null : null;
  const snapshotStale = data?.stale || data?.cache?.stale;
  const latestShareUnavailable = sourceKind === "javbus" && !viewingHistory
    && (error || snapshotStale) && (!roundState || roundState.loading || roundState.error);
  const roundLabel = viewingHistory ? "历史轮次"
    : latestShareUnavailable ? "缓存轮次"
      : unrecordedAttempt ? "最近已记录轮次（非本次尝试）" : "最新轮次";
  const share = sourceKind === "javbus" && activeRound && !(unrecordedAttempt && !viewingHistory)
    ? latestShareUnavailable ? "最新轮次暂不可用" : javbusRoundShare(activeRound)
    : null;
  const summary = stageSummary(activeRound);
  const identity = identitySummary(activeRound);
  const activeReasons = activeRound ? (activeRound.reasons ?? []) : (selected?.reasons ?? []);
  const lastActualAttemptAt = unrecordedAttempt
    ? (selectedAttempt.attemptAt ?? selected?.last_recorded_run_at ?? selected?.last_attempt_at ?? null)
    : (selected?.last_attempt_round?.at ?? selected?.last_attempt_at ?? null);
  const showActiveRoundTime = Boolean(activeRound) && activeRound.at !== lastActualAttemptAt;
  const isChecking = selected ? selected.id in checking || selected.status === "running" : false;
  const isPending = selected ? pending.includes(selected.id) : false;
  const canRetry = Boolean(selected?.retry_allowed && !isPending && !isChecking);

  const listScrollRef = useRef(0);
  const openDetail = (id: number) => {
    const body = document.querySelector<HTMLElement>(".modal .modal-body");
    listScrollRef.current = body?.scrollTop ?? 0;
    setSelectedId(id);
    setMobileDetail(true);
    window.requestAnimationFrame(() => {
      const next = document.querySelector<HTMLElement>(".modal .modal-body");
      if (next) next.scrollTop = 0;
    });
  };
  const backToList = () => {
    setMobileDetail(false);
    window.requestAnimationFrame(() => {
      const body = document.querySelector<HTMLElement>(".modal .modal-body");
      if (body) body.scrollTop = listScrollRef.current;
    });
  };

  return (
    <>
    <Modal title="采集源状态" subtitle="每个来源当前结果、失败证据与最近轮次" onClose={onClose} wide fixed>
      <div className="src-health src-workbench">
        <div className="src-health-head">
          {data ? (
            <div className="src-health-stats" aria-label="采集源状态汇总">
              <span className="chip">已启用 {data.summary.enabled} / 共 {data.summary.total} 个源</span>
              <button type="button" className={`chip src-chip-ok src-chip-btn${filter === "ok" ? " is-active" : ""}`} aria-pressed={filter === "ok"} onClick={() => setFilter("ok")}>正常 {data.summary.healthy}</button>
              <button type="button" className={`chip src-chip-warn src-chip-btn${filter === "attention" ? " is-active" : ""}`} aria-pressed={filter === "attention"} onClick={() => setFilter("attention")}>需关注 {data.summary.attention}</button>
              <button type="button" className={`chip src-chip-btn${filter === "backlog" ? " is-active" : ""}`} aria-pressed={filter === "backlog"} onClick={() => setFilter("backlog")}>有待复检 {backlogCount}</button>
              <button type="button" className={`chip src-chip-btn${filter === "metadata" ? " is-active" : ""}`} aria-pressed={filter === "metadata"} onClick={() => setFilter("metadata")}>仅元数据 {metadataCount}</button>
              <span className="chip">正在抓取 {counts.running ?? 0}</span>
              {counts.partial ? <button type="button" className={`chip src-chip-btn${filter === "attention" ? " is-active" : ""}`} onClick={() => setFilter("attention")}>部分失败 {counts.partial}</button> : null}
              {counts.auth ? <span className="chip">认证异常 {counts.auth}</span> : null}
              {counts.disabled ? <button type="button" className={`chip src-chip-btn${filter === "disabled" ? " is-active" : ""}`} aria-pressed={filter === "disabled"} onClick={() => setFilter("disabled")}>已禁用 {counts.disabled}</button> : null}
              {counts.never ? <span className="chip">尚未运行 {counts.never}</span> : null}
            </div>
          ) : null}
          <button className="ghost-btn" onClick={() => { setUnconfirmedChecks({}); void load(true); if (selectedId != null) void loadRounds(selectedId, 0, false, true); }} disabled={refreshing || loading}>
            {refreshing ? "刷新中…" : "刷新状态"}
          </button>
        </div>

        <p className="muted small src-health-meta">
          {lastGoodAt != null ? `状态获取于 ${dateTime(Math.floor(lastGoodAt / 1000))}` : loading ? "正在读取状态" : "尚未获取状态"}
          {data?.cache ? ` · 缓存 ${data.cache.age_sec} 秒（TTL ${data.cache.ttl_sec} 秒，版本 ${data.cache.version}）` : ""}
          {data?.data_as_of ? ` · 聚合于 ${dateTime(data.data_as_of)}` : ""}
          {" · "}调度字段实时重算 · 每 30 秒自动刷新（仅页面可见时）
        </p>
        <ExternalApiCandidateBar refreshKey={data?.generated_at ?? 0} />
        {cacheNotice ? (
          <div className="src-health-banner" role="status">
            <span>{cacheNotice}</span>
            <button className="ghost-btn" onClick={() => setCacheNotice(null)}>知道了</button>
          </div>
        ) : null}
        {snapshotStale ? (
          <div className="src-health-banner is-error" role="alert">
            当前显示上次成功聚合的数据（版本 {data.cache?.version ?? "—"}，聚合于 {data.data_as_of ? dateTime(data.data_as_of) : "未知"}）。
            {data.stale_error ? ` 上次刷新失败：${data.stale_error}` : ""}
          </div>
        ) : null}

        {worker ? (
          <div className="src-health-worker">
            <span className={`src-worker-dot${worker.alive ? " live" : ""}`} aria-hidden />
            <span>{worker.alive ? (worker.running_source_name ? `后台采集运行中 · 正在抓取「${worker.running_source_name}」` : "后台采集循环运行中") : "后台采集循环未运行"}</span>
            {worker.alive ? (
              <span className="muted">
                {worker.next_run_at ? `下次计划 ${dateTime(worker.next_run_at)}` : "计划待调度"}
              </span>
            ) : null}
            {worker.backoff_remaining > 0 ? <span className="src-worker-backoff">全局退避剩余 {remaining(worker.backoff_remaining)}</span> : null}
            {worker.retrying ? <span className="muted">手动检查进行中</span> : null}
          </div>
        ) : null}

        {data?.summary.quality ? <QualitySummary quality={data.summary.quality} cache={data.cache} /> : null}

        {worker?.error ? <div className="src-health-banner" role="status">最近一轮错误：{worker.error}</div> : null}
        {error && (data || !loading) ? (
          <div className="src-health-banner is-error" role="alert">
            <span>{data ? "刷新失败" : "读取失败"}：{error}{data ? "（下方保留上次成功获取的数据）" : ""}</span>
            <button className="ghost-btn" onClick={() => void load(true)} disabled={refreshing}>重试</button>
          </div>
        ) : null}
        {loading && !data ? <Spinner label="正在读取采集源状态…" /> : null}
        {!loading && !data && !error ? <div className="empty-state"><p>还没有读取到采集源状态。</p></div> : null}
        {data && data.items.length === 0 ? (
          <div className="empty-state">
            <p>还没有配置订阅源。</p>
            <p className="muted small">到「设置」页添加 RSS / 站点订阅源后，这里会显示每个源的抓取状态。</p>
          </div>
        ) : null}

        {data && data.items.length > 0 ? (
          <>
            <div className="src-workbench-tools">
              <div className="src-health-filters" role="group" aria-label="筛选采集源">
                {([
                  ["all", `全部 ${items.length}`],
                  ["attention", `需关注 ${attentionCount}`],
                  ["backlog", `有待复检 ${backlogCount}`],
                  ["ok", `正常 ${okCount}`],
                  ["metadata", `仅元数据 ${metadataCount}`],
                  ["disabled", `已禁用 ${disabledCount}`],
                ] as Array<[typeof filter, string]>).map(([key, label]) => (
                  <button key={key} type="button" className={`ghost-btn${filter === key ? " is-active" : ""}`} aria-pressed={filter === key} onClick={() => setFilter(key)}>
                    {label}
                  </button>
                ))}
              </div>
              <label className="src-workbench-search">
                <span className="sr-only">搜索来源</span>
                <input type="search" placeholder="搜索来源名称或类型" value={query} onChange={(e) => setQuery(e.target.value)} />
              </label>
            </div>

            <div className={`src-workbench-grid${mobileDetail ? " is-detail" : ""}`}>
              <nav className="src-master" aria-label="采集源列表">
                {filtered.map((item) => {
                  const active = item.id === selectedId;
                  const attempt = attemptHistoryInfo(item);
                  const statusLabel = currentAttemptStatusLabel(item, attempt);
                  const outcomeLabel = attempt.unrecorded ? currentAttemptOutcomeLabel(item, attempt) : outcomeText(null, item);
                  const attemptAt = attempt.unrecorded
                    ? (attempt.attemptAt ?? item.last_recorded_run_at ?? item.last_attempt_at)
                    : item.last_attempt_at;
                  return (
                    <button
                      key={item.id}
                      type="button"
                      className={`src-master-item src-health-${item.status}${active ? " is-active" : ""}`}
                      aria-pressed={active}
                      onClick={() => openDetail(item.id)}
                    >
                      <span className="src-master-top">
                        <strong>{item.name}</strong>
                        <span className={`src-health-badge src-health-badge-${item.status}`}>{statusLabel}</span>
                      </span>
                      <span className="src-master-meta">
                        {item.kind_label} · {item.enabled ? "启用" : "禁用"}
                        {attemptAt ? ` · 尝试 ${dateTime(attemptAt)}` : " · 尚未运行"}
                      </span>
                      <span className="src-master-meta">
                        最近结果 {outcomeLabel}
                        {typeof item.last_new === "number" && !attempt.unrecorded ? ` · 新增 ${item.last_new}` : ""}
                        {itemBacklog(item) > 0 ? ` · 待复检 ${itemBacklog(item)}` : ""}
                      </span>
                    </button>
                  );
                })}
                {filtered.length === 0 ? <div className="empty-state"><p>没有匹配的来源。</p></div> : null}
              </nav>

              {selected ? (
                <section className="src-detail" aria-label={`${selected.name} 采集状态`}>
                  <button type="button" className="ghost-btn src-back" onClick={backToList}>← 返回来源列表</button>
                  <header className="src-detail-head">
                    <div>
                      <h3>{selected.name}</h3>
                      <div className="src-detail-chips">
                        <span className="chip">{selected.kind_label}</span>
                        <span className={`chip src-health-enabled${selected.enabled ? "" : " is-off"}`}>{selected.enabled ? "启用" : "禁用"}</span>
                        <span className={`src-health-badge src-health-badge-${selected.status}`}>{currentAttemptStatusLabel(selected, selectedAttempt)}</span>
                        {selected.gate_remaining ? <span className="chip">同站冷却 {remaining(selected.gate_remaining)}</span> : null}
                      </div>
                    </div>
                    <div className="src-health-actions">
                      {onViewSource ? <button className="ghost-btn" onClick={() => onViewSource(selected.id)}>查看该来源</button> : null}
                      {onViewDiscover ? <button className="ghost-btn" onClick={() => onViewDiscover(selected.id)}>查看新增</button> : null}
                      <button className="ghost-btn" onClick={() => window.location.assign(appPath(`?tab=settings&group=sources&source=${selected.id}`))}>编辑来源</button>
                      <button
                        className="ghost-btn primary-outline"
                        onClick={() => void retry(selected)}
                        disabled={!canRetry}
                        title={canRetry ? "只检查这个源，不绕过退避、同站冷却与刷新间隔" : selected.retry_reason ?? selected.status_label}
                      >
                        {isPending ? "提交中…" : isChecking ? "刷新中…" : "刷新"}
                      </button>
                    </div>
                  </header>
                  {!canRetry && !isPending ? <p className="muted small src-health-reason">{isChecking ? "正在检查，完成后会自动刷新结果。" : selected.retry_reason}</p> : null}

                  <div className="src-detail-current" role="group" aria-label="当前状态">
                    <h4>当前结果</h4>
                    {selectedUnconfirmed ? (
                      <p className="src-health-warn src-unconfirmed-check" role="status">
                        上次手动检查未确认：在限定等待内未观察到新的轮次或来源记录，当前仍可能显示旧结果，不代表本次检查成功或已入库；请手动刷新状态后重试。
                      </p>
                    ) : null}
                    {unrecordedAttempt ? (
                      <p className="src-health-warn src-unrecorded-attempt" role="status">
                        <b>当前尝试未写入轮次历史</b>
                        {selectedAttempt.attemptAt ? `：来源记录时间 ${dateTime(selectedAttempt.attemptAt)}` : ""}
                        {selectedAttempt.reason === "newer-time" && selectedAttempt.recordedAt
                          ? `，晚于最近已记录轮次${activeRound?.id != null ? ` #${activeRound.id}` : ""}（${dateTime(selectedAttempt.recordedAt)}）`
                          : selectedAttempt.reason === "outcome-mismatch" && selectedAttempt.recordedAt
                            ? `，与同时间已记录轮次${activeRound?.id != null ? ` #${activeRound.id}` : ""}（${dateTime(selectedAttempt.recordedAt)}）结果不一致`
                            : selectedAttempt.reason === "same-time" && selectedAttempt.recordedAt
                              ? `，同时间最近已记录轮次${activeRound?.id != null ? ` #${activeRound.id}` : ""}（${dateTime(selectedAttempt.recordedAt)}）仅作历史，不代表本次尝试`
                              : selectedAttempt.reason === "not-recorded" ? "，本次尝试未进入轮次记录"
                                : selectedAttempt.reason === "no-round" ? "，没有对应的轮次记录" : ""}
                        。下方轮次列表仅代表历史记录，不代表本次尝试结果；当前结果未知或未完整，不能据此判定成功或已入库。
                      </p>
                    ) : null}
                    <div className="src-round-summary" aria-label="本轮摘要">
                      <span>最近真实尝试 <b>{lastActualAttemptAt ? dateTime(lastActualAttemptAt) : "尚无记录"}{unrecordedAttempt ? "（本次尝试未写入轮次历史）" : ""}</b></span>
                      {showActiveRoundTime && activeRound ? (
                        <span>{viewingHistory ? "所选历史轮次" : unrecordedAttempt ? "最近已记录轮次时间" : activeRound.gate_blocked ? "闸门拦截时间" : "最新轮次时间"} <b>{dateTime(activeRound.at)}{viewingHistory && activeRound.id != null ? ` · #${activeRound.id}` : ""}</b></span>
                      ) : null}
                      <span>最近成功 <b>{selected.last_ok_at ? dateTime(selected.last_ok_at) : "尚无成功记录"}</b></span>
                      <span>本轮实际新增/更新 <b>{unrecordedAttempt && !viewingHistory ? "本次尝试未写入轮次历史" : roundDeltaText(activeRound)}</b></span>
                      <span>下次最早允许 <b>{selected.next_allowed_at ? dateTime(selected.next_allowed_at) : "无额外限制"}</b></span>
                      <span>下次计划 <b>{!selected.enabled ? "已禁用" : selected.next_run_at ? dateTime(selected.next_run_at) : selected.next_allowed_at ? `最早可尝试 ${dateTime(selected.next_allowed_at)}，计划待调度` : "计划待调度"}</b></span>
                      <span>当前阻塞 <b>{selected.retry_reason ?? "无"}</b></span>
                      <span>本轮证据质量 <b>{unrecordedAttempt && !viewingHistory ? "本次尝试未写入轮次历史" : roundEvidenceText(activeRound)}</b></span>
                      {share && activeRound ? (
                        <span>{roundLabel}{activeRound.id != null ? ` #${activeRound.id}` : ""} · 本轮最新分享日（上海） <b>{share}</b></span>
                      ) : null}
                    </div>
                    <dl className="src-health-facts">
                      <div><dt>当前状态</dt><dd>{currentAttemptStatusLabel(selected, selectedAttempt)}{selectedUnconfirmed ? "（本次手动检查未确认）" : ""}</dd></div>
                      <div><dt>最近结果</dt><dd>{unrecordedAttempt
                        ? currentAttemptOutcomeLabel(selected, selectedAttempt)
                        : outcomeText(roundList[0] ?? selected.latest_round, selected)}{selectedUnconfirmed ? "（本次手动检查未确认）" : ""}</dd></div>
                      <div><dt>最近轮次类型</dt><dd>{unrecordedAttempt
                        ? `未写入轮次历史（最近历史：${selected.latest_record_kind_label ?? (roundList[0]?.record_kind_label ?? "尚无记录")}）`
                        : (selected.latest_record_kind_label ?? (roundList[0]?.record_kind_label ?? "尚无记录"))}</dd></div>
                      <div><dt>最近真实尝试</dt><dd>{unrecordedAttempt
                        ? (lastActualAttemptAt ? `${dateTime(lastActualAttemptAt)} · 本次尝试未写入轮次历史` : "尚无记录")
                        : (selected.last_attempt_round
                          ? `${dateTime(selected.last_attempt_round.at)} · ${outcomeText(selected.last_attempt_round)}`
                          : (selected.last_attempt_at ? `${dateTime(selected.last_attempt_at)}（仅有旧运行时间，无结构化轮次）` : "尚无记录"))}</dd></div>
                      <div><dt>阶段</dt><dd>{unrecordedAttempt
                        ? (selected.last_attempt_recorded === false ? attemptStageText(selected) : "未记录（本次尝试未写入轮次历史）")
                        : (selected.stop_stage_label ?? "无（未在失败阶段停止）")}</dd></div>
                      <div><dt>原因</dt><dd>{unrecordedAttempt
                        ? (selected.last_attempt_recorded === false ? attemptReasonText(selected) : "未记录（本次尝试未写入轮次历史）")
                        : (selected.stop_reason_label ?? (selected.reasons?.length ? selected.reasons.map((r) => r.label).join("、") : "尚无明确失败原因"))}</dd></div>
                      <div><dt>上次尝试</dt><dd>{unrecordedAttempt
                        ? (lastActualAttemptAt ? `${dateTime(lastActualAttemptAt)}（本次尝试未写入轮次历史）` : "尚未运行")
                        : (selected.last_attempt_at ? dateTime(selected.last_attempt_at) : "尚未运行")}</dd></div>
                      <div><dt>上次成功</dt><dd>{selected.last_ok_at ? dateTime(selected.last_ok_at) : "尚无成功记录"}</dd></div>
                      <div><dt>最近成功提交</dt><dd>{selected.last_valid_commit_at ? dateTime(selected.last_valid_commit_at) : "尚无记录"}</dd></div>
                      <div><dt>下次允许</dt><dd>{selected.next_allowed_at ? dateTime(selected.next_allowed_at) : (selected.retry_reason ? "受刷新间隔/退避限制，见下" : "无额外限制")}</dd></div>
                      <div><dt>下次计划</dt><dd>{!selected.enabled ? "已禁用" : selected.status === "running" ? "正在抓取" : !worker?.alive ? "未知（采集循环未运行）" : selected.next_run_at ? dateTime(selected.next_run_at) : selected.next_allowed_at ? `最早可尝试 ${dateTime(selected.next_allowed_at)}，计划待调度` : "计划待调度"}</dd></div>
                      <div><dt>最近新增</dt><dd>{unrecordedAttempt
                        ? "本次尝试未写入轮次历史"
                        : (typeof selected.last_new === "number" ? `${selected.last_new} 条` : (roundList[0] ?? selected.latest_round) ? "本轮未记录" : "尚无记录")}</dd></div>
                      <div><dt>上次抓取</dt><dd>{unrecordedAttempt
                        ? "本次尝试未写入轮次历史"
                        : (typeof selected.last_count === "number" ? `${selected.last_count} 条` : (roundList[0] ?? selected.latest_round) ? "本轮未记录" : "尚无记录")}</dd></div>
                      {selected.consecutive_failures ? <div><dt>连续失败</dt><dd>{selected.consecutive_failures} 轮</dd></div> : null}
                      {selected.gate_remaining ? <div><dt>同站冷却剩余</dt><dd>{remaining(selected.gate_remaining)}</dd></div> : null}
                      {selected.rate_limit_remaining ? <div><dt>限流/间隔剩余</dt><dd>{remaining(selected.rate_limit_remaining)}</dd></div> : null}
                      {selected.backoff_remaining ? <div><dt>退避剩余</dt><dd>{remaining(selected.backoff_remaining)}</dd></div> : null}
                    </dl>
                    <p className="src-detail-next"><b>建议下一步：</b>{unrecordedAttempt
                      ? "本次尝试未写入轮次历史，无法确认结果；请先按错误信息排查，再手动刷新状态或等待下一轮记录。"
                      : nextStep(selected)}</p>
                    {selected.evidence_quality === "missing" ? (
                      <p className="src-health-warn">当前失败轮次只记录了通用错误，缺少结构化原因/阶段（旧记录）；无法据此判断是限流、权限还是解析失败。</p>
                    ) : null}
                    {selected.last_error ? (
                      <div className="src-health-error">
                        <span className="src-health-error-text">{selected.last_error}</span>
                        {selected.last_advice ? <p className="muted small">{selected.last_advice}</p> : null}
                      </div>
                    ) : null}
                  </div>

                  <div className="src-detail-coverage" role="group" aria-label="数据覆盖">
                    <div className="src-rounds-head">
                      <h4>数据覆盖</h4>
                      <span className="muted small">来源关系 / 独立版本 / 原始组 / 逻辑组 / 当前命中，分开计数</span>
                    </div>
                    {coverageLoading && !coverage ? <p className="muted small">正在读取覆盖数据…</p> : coverageError ? (
                      <p className="muted small">覆盖数据暂不可用：{coverageError} <button type="button" className="ghost-btn" onClick={() => setCoverageNonce((n) => n + 1)}>重试</button></p>
                    ) : coverage ? (
                      <>
                        <div className="src-health-coverage-item">
                          <span>来源关系 <b>{num(coverage.relations)}</b></span>
                          <span>独立版本 <b>{num(coverage.distinct_hashes)}</b></span>
                          <span>来源原始组 <b>{num(coverage.source_groups)}</b></span>
                          <span>全局投影组 <b>{num(coverage.groups)}</b></span>
                          <span>逻辑组（全来源）<b>{num(coverage.logical_groups ?? coverage.groups)}</b></span>
                          <span>当前筛选命中 <b>{num(coverage.views.selected)}</b></span>
                        </div>
                        <p className="muted small">
                          当前筛选命中按全局番号键折叠；来源原始组按本源保存的番号，不随其他来源更新。
                          {coverage.projection_changed_relations ? ` 有 ${coverage.projection_changed_relations} 条关系的全局番号投影已被其他来源改写。` : ""}
                          {coverage.as_of ? ` 统计更新于 ${dateTime(coverage.as_of)}。` : ""}
                        </p>
                        <div className="src-coverage-pref">
                          {(["preferred", "all", "excluded"] as const).map((value) => (
                            <button
                              key={value}
                              type="button"
                              className={"ghost-btn" + (currentPref === value ? " on" : "")}
                              aria-pressed={currentPref === value}
                              onClick={() => onCoveragePreferred?.(value)}
                            >
                              {value === "preferred" ? "优选" : value === "all" ? "全部" : "未入选"}
                            </button>
                          ))}
                          <span className="muted small">同一快照由服务端过滤，切换后保留当前来源</span>
                        </div>
                        <details className="src-coverage-funnel">
                          <summary>展开证据与过滤漏斗</summary>
                          <div className="src-health-coverage-item">
                            <span>体积区间内 <b>{num(coverage.size.in_range)}</b></span>
                            <span>区间外 <b>{num(coverage.size.out_of_range)}</b></span>
                            <span>体积未知 <b>{num(coverage.size.unknown)}</b></span>
                            <span>体积冲突 <b>{num(coverage.size.conflict)}</b></span>
                          </div>
                          <div className="src-health-coverage-item">
                            <span>时间可信 <b>{num(coverage.time.trusted)}</b></span>
                            <span>时间未知 <b>{num(coverage.time.unknown)}</b></span>
                            <span>时间冲突 <b>{num(coverage.time.conflict)}</b></span>
                            <span>活跃度未知 <b>{num(coverage.availability.unknown)}</b></span>
                          </div>
                          <div className="src-health-coverage-item">
                            <span>缺种子行 <b>{num(coverage.missing_torrents)}</b></span>
                            <span>身份问题 <b>{num(coverage.identity_issue)}</b></span>
                            <span>默认视图 <b>{num(coverage.views.default)}</b></span>
                            <span>全部 <b>{num(coverage.views.total)}</b></span>
                            <span>含已下载 <b>{num(coverage.views.with_downloaded)}</b></span>
                            <span>优选 <b>{num(coverage.views.preferred)}</b></span>
                            <span>未入选 <b>{num(coverage.views.excluded)}</b></span>
                            {coverage.views_consistent === false ? <span className="src-health-warn">优选 + 未入选 ≠ 全部</span> : null}
                          </div>
                          {coverage.funnel ? (
                            <div className="src-health-coverage-item">
                              <span>用户筛选排除 <b>{funnelNum(coverage.funnel.user_filtered_groups)}</b> 组</span>
                              <span>隐藏已下载 <b>{funnelNum(coverage.funnel.downloaded_hidden_groups)}</b> 组</span>
                              <span>优选口径排除 <b>{funnelNum(coverage.funnel.preferred_excluded_groups)}</b> 组</span>
                              <span>当前视图与全部差异 <b>{funnelNum(coverage.funnel.view_excluded_groups)}</b> 组</span>
                              {coverage.funnel.notes?.length ? <span className="muted">{coverage.funnel.notes.join("；")}</span> : null}
                              {coverage.identity ? (
                                <span className="muted">
                                  身份别名：已确认 {num(coverage.identity.verified_alias_relations)} 条关系 /
                                  歧义 {num(coverage.identity.ambiguous_relations)} 条 /
                                  缺番号 {num(coverage.identity.missing_code_relations)} 条
                                </span>
                              ) : null}
                            </div>
                          ) : null}
                        </details>
                      </>
                    ) : <p className="muted small">覆盖数据暂不可用（只读查询失败，不影响采集状态）。</p>}
                    {coverage?.metadata ? (
                      <div className="src-metadata" role="group" aria-label="作品元数据">
                        <h4>作品元数据 <span className="muted small">· 作品不是版本，metadata-only 不进入发送候选</span></h4>
                        <div className="src-health-coverage-item">
                          <span>作品 <b>{num(coverage.metadata.works)}</b></span>
                          <span>仅元数据 <b>{num(coverage.metadata.metadata_only)}</b></span>
                          <span>有版本 <b>{num(coverage.metadata.with_versions)}</b></span>
                          <span>稳定属性 <b>{Object.values(coverage.metadata.properties ?? {}).reduce((a, b) => a + b, 0)}</b></span>
                        </div>
                        {coverage.metadata.capabilities?.length ? (
                          <p className="muted small">
                            公开 API 能力：{coverage.metadata.capabilities.map((c) => `${c.route} ${c.status}`).join(" · ")}
                          </p>
                        ) : null}
                        <details className="src-coverage-funnel">
                          <summary>字段完整度与证据状态</summary>
                          <div className="src-field-grid">
                            {Object.entries(coverage.metadata.fields ?? {}).map(([field, statuses]) => (
                              <span key={field} className="muted small">
                                {coverage.metadata?.field_labels?.[field] ?? field}：
                                {Object.entries(statuses).map(([status, count]) => `${status} ${count}`).join(" / ")}
                              </span>
                            ))}
                          </div>
                        </details>
                        <div className="src-metadata-actions">
                          <button
                            type="button"
                            className="ghost-btn"
                            aria-expanded={showWorks}
                            onClick={() => {
                              const next = !showWorks;
                              setShowWorks(next);
                              if (next && !works && !worksLoading) void loadWorks();
                            }}
                          >
                            {showWorks ? "收起仅元数据作品" : "查看仅元数据作品"}
                          </button>
                          {works ? <span className="muted small">共 {works.total} 条，最多显示 50 条</span> : null}
                          <button
                            type="button"
                            className="ghost-btn"
                            onClick={() => setWorkbench({
                              sourceId: selected.id,
                              sourceName: selected.name,
                              sourceKind: selected.kind,
                            })}
                          >
                            打开作品资料工作台
                          </button>
                        </div>
                        {showWorks ? (
                          worksLoading ? <Spinner label="读取仅元数据作品…" /> : worksError ? (
                            <p className="muted small">读取失败：{worksError} <button type="button" className="ghost-btn" onClick={() => void loadWorks()}>重试</button></p>
                          ) : works?.items.length ? (
                            <ul className="src-metadata-list">
                              {works.items.map((work) => (
                                <li key={work.work_key}>
                                  <b>{work.title || work.work_id}</b>
                                  <span className="muted small"> · {work.work_id} · {work.release_date || "日期未知"} · {work.metadata_status || "状态未知"}</span>
                                  {work.properties.length ? (
                                    <span className="muted small"> · {work.properties.slice(0, 4).map((p) => `${p.role}:${p.name}`).join(" / ")}</span>
                                  ) : null}
                                  <span className="chip">仅元数据</span>
                                  <button
                                    type="button"
                                    className="ghost-btn src-work-open"
                                    onClick={() => setWorkbench({
                                      sourceId: selected.id,
                                      sourceName: selected.name,
                                      sourceKind: selected.kind,
                                      workKey: work.work_key,
                                    })}
                                  >
                                    查看作品资料
                                  </button>
                                </li>
                              ))}
                            </ul>
                          ) : (
                            <p className="muted small">当前没有仅元数据作品；没有版本的作品不会伪造版本行。</p>
                          )
                        ) : null}
                      </div>
                    ) : null}
                  </div>

                  <div className="src-detail-rounds" role="group" aria-label="最近抓取轮次">
                    <div className="src-rounds-head">
                      <h4>{viewingHistory ? "查看历史轮次（非当前状态）" : "最近抓取轮次"}</h4>
                      <div className="src-round-nav">
                        <button type="button" className="ghost-btn" disabled={activeIndex < 0 || activeIndex + 1 >= roundList.length} onClick={() => {
                          const next = roundList[activeIndex + 1];
                          if (next?.id != null) selectRound(next);
                        }}>← 更早一轮</button>
                        <button type="button" className="ghost-btn" disabled={activeIndex <= 0} onClick={() => {
                          const prev = roundList[activeIndex - 1];
                          if (prev?.id != null) selectRound(prev);
                        }}>更新一轮 →</button>
                        {selectedRoundId != null ? (
                          <button type="button" className="ghost-btn" onClick={() => selectRound(null)}>返回最新</button>
                        ) : null}
                      </div>
                    </div>
                    {expiredNotice ? (
                      <div className="src-health-banner" role="status">所选历史轮次已过期或被清理，已切换回最新轮次。</div>
                    ) : null}
                    {unrecordedAttempt && !viewingHistory ? (
                      <p className="src-health-warn">以下为已记录的历史轮次，不代表本次未写入历史的尝试。</p>
                    ) : null}
                    {viewingHistory && historyUnverified ? (
                      <div className="src-health-banner" role="status">暂时无法核对所选历史轮次，保留上次读取的详情。</div>
                    ) : null}
                    {roundState?.error ? <div className="src-health-banner is-error" role="alert">读取轮次失败：{roundState.error}</div> : null}
                    {!roundState || roundState.loading ? <Spinner label="正在读取轮次…" /> : null}
                    {roundState && !roundState.loading && !roundState.error && !viewingHistory && roundList.length === 0 ? (
                      <p className="muted small">尚无轮次记录（旧版本可能未写入轮次，或该来源尚未运行）。</p>
                    ) : null}
                    {roundList.length > 1 ? (
                      <div className="src-round-compare" aria-label="最近轮次对比">
                        <h5>最近 {Math.min(3, roundList.length)} 轮对比</h5>
                        <ul>
                          {roundList.slice(0, 3).map((round) => (
                            <li key={round.id ?? round.at}>
                              <span>{dateTime(round.at)} · {outcomeText(round)}</span>
                              <span className="muted">{roundDeltaText(round)}</span>
                            </li>
                          ))}
                        </ul>
                      </div>
                    ) : null}
                    <ul className="src-round-list">
                      {roundList.map((round) => {
                        const active = activeRound?.id != null && round.id === activeRound.id;
                        return (
                          <li key={round.id ?? round.at}>
                            <button
                              type="button"
                              className={`src-round-item${active ? " is-active" : ""}`}
                              aria-pressed={active}
                              onClick={() => { if (round.id != null) selectRound(round); }}
                            >
                              <span>{dateTime(round.at)}</span>
                              <span className={round.ok ? "src-round-ok" : "src-round-fail"}>{outcomeText(round)}</span>
                              {round.record_kind && round.record_kind !== "actual" ? (
                                <span className="chip">{round.record_kind_label ?? (round.gate_blocked ? "未尝试·闸门拦截" : "旧记录")}</span>
                              ) : null}
                              <span className="muted">
                                {round.stop_stage_label ? `${round.stop_stage_label} · ` : ""}
                                {round.stop_reason_label ?? (round.reasons?.length ? round.reasons.map((r) => r.label).join("、") : "无停止原因")}
                              </span>
                            </button>
                          </li>
                        );
                      })}
                    </ul>
                    {roundState?.totalUnverified ? (
                      <p className="src-health-warn">
                        轮次总数未知（校准未完成，当前已合并 {roundList.length} 条，列表可能不完整）；请点击上方“刷新状态”重试校准。
                      </p>
                    ) : roundState && roundList.length < roundState.total ? (
                      <button type="button" className="ghost-btn" disabled={roundState.loading || roundsLoadingMore} onClick={() => void loadRounds(selected.id, roundState.nextOffset ?? roundList.length, true)}>
                        {roundsLoadingMore ? "加载中…" : `加载更早轮次（已显示 ${roundList.length} / ${roundState.total}）`}
                      </button>
                    ) : null}

                    {activeRound ? (
                      <div className="src-round-detail" aria-label="所选轮次详情">
                        <p className="muted small">
                          {roundLabel}：{dateTime(activeRound.at)} · {outcomeText(activeRound)}
                          {activeRound.id != null ? ` · #${activeRound.id}` : ""}
                        </p>
                        {share ? <p>本轮最新分享日（上海） <b>{share}</b></p> : null}
                        {activeRound.stop_stage_label || activeRound.stop_reason_label ? (
                          <p><b>停止阶段：</b>{activeRound.stop_stage_label ?? "未记录"}　<b>原因：</b>{activeRound.stop_reason_label ?? "未记录"}</p>
                        ) : null}
                        {activeReasons.length > 0 ? (
                          <div className="src-round-reasons">
                            {activeReasons.map((r) => <span key={r.code} className="chip">{r.label} × {r.count}</span>)}
                          </div>
                        ) : activeRound && !activeRound.ok ? (
                          <p className="src-health-warn">该轮未记录结构化原因（旧记录或仅有通用错误），不能把通用失败文本当成确定的限流/权限结论。</p>
                        ) : null}
                        <div className="src-identity-summary" aria-label="身份核验摘要">
                          <h4>身份核验摘要</h4>
                          {identity ? (
                            <>
                              <div className="src-identity-counts">
                                <span>一致 <b>{num(identity.matched)}</b></span>
                                <span>不一致 <b>{num(identity.mismatched)}</b></span>
                                <span>无法确认 <b>{num(identity.unreadable)}</b></span>
                              </div>
                              <p className="muted small">
                                证据：番号面板 {num(identity.panel)} · 标题前缀 {num(identity.title)} · Canonical {num(identity.canonical)} · 结构化属性 {num(identity.structured)}
                              </p>
                              {identity.advice.map((line) => <p key={line} className="src-identity-advice">{line}</p>)}
                            </>
                          ) : (
                            <p className="muted small">未记录（旧轮次或本轮未进入详情身份校验）；不能当作 0 一致 / 0 不一致。</p>
                          )}
                        </div>
                        <div className="src-conservation">
                          <span>计划 <b>{num(summary.planned)}</b></span>
                          <span>= 已尝试 <b>{num(summary.attempted)}</b></span>
                          <span>+ 缓存 <b>{num(summary.cache)}</b></span>
                          <span>+ 未尝试 <b>{num(summary.unattempted)}</b></span>
                          {summary.planned != null && summary.attempted != null && summary.cache != null && summary.unattempted != null && summary.planned !== summary.attempted + summary.cache + summary.unattempted ? (
                            <span className="src-health-warn">计数不守恒：记录值不一致，请以原始技术统计为准。</span>
                          ) : null}
                        </div>
                        <div className="src-conservation">
                          <span>已尝试 <b>{num(summary.attempted)}</b></span>
                          <span>= 已确认 <b>{num(summary.confirmed)}</b></span>
                          <span>+ 失败 <b>{num(summary.failed)}</b></span>
                          <span className="muted">（已确认 = 成功 + 无磁力/空）</span>
                        </div>
                        {activeRound ? (
                          <details className="src-health-stats-detail">
                            <summary>技术统计（原始计数，缺失显示“未知”而不是 0）</summary>
                            <div className="src-health-stats-grid">
                              {visibleTechnicalStats.map(([key, label]) => (
                                <span key={key}>{label} <b>{statNum(activeRound.stats, key) ?? "未知"}</b></span>
                              ))}
                            </div>
                          </details>
                        ) : null}
                      </div>
                    ) : null}
                  </div>

                  {selected.formal ? (
                    <div className="src-detail-backlog">
                      <h4>正式 API 授权与连接</h4>
                      <div className="src-health-coverage-item">
                        <span>状态 <b>{selected.formal.state_label}</b></span>
                        <span>授权 <b>{selected.formal.auth_label}</b></span>
                        <span>连接 <b>{selected.formal.connection.label}</b></span>
                        <span className="muted">凭据版本 {selected.formal.credential_revision}</span>
                        <span className="muted">每轮上限 {selected.formal.max_pages} 页 / {selected.formal.max_details} 详情</span>
                      </div>
                      <p className="muted small">{selected.formal.next_step}</p>
                    </div>
                  ) : null}

                  {selected.coverage?.external?.applicable ? (
                    <div className="src-detail-backlog">
                      <h4>最近一轮 JavBus API 采集</h4>
                      <div className="src-health-coverage-item">
                        <span>列表页 <b>{num(selected.coverage.external.lists)}</b></span>
                        <span>列表作品 <b>{num(selected.coverage.external.movies)}</b></span>
                        <span>详情成功 <b>{num(selected.coverage.external.details_ok)}</b></span>
                        <span>详情失败 <b>{num(selected.coverage.external.details_failed)}</b></span>
                        <span>磁力 <b>{num(selected.coverage.external.magnets)}</b></span>
                        <span>拒绝磁力 <b>{num(selected.coverage.external.magnets_rejected)}</b></span>
                        <span>可入库条目 <b>{num(selected.coverage.external.items)}</b></span>
                        <span title="external.cursor_realigned / 轮次 javbus_cursor_realigned：保存的预期锚点或上一条 ID 定位到的位置与保存偏移不同">
                          游标重对齐 <b>{counterNum(selected.coverage.external.cursor_realigned)}</b>
                        </span>
                        <span title="external.cursor_anchor_miss / 轮次 javbus_cursor_anchor_miss：保存的预期锚点未在当前页找到；上一条 ID 若仍在当前页，会用它下一位重对齐（并可能同时计入游标重对齐），两者都找不到时保留原偏移">
                          游标缺锚点 <b>{counterNum(selected.coverage.external.cursor_anchor_miss)}</b>
                        </span>
                      </div>
                      <p className="muted small">
                        按后端契约 external.applicable 仅 JavBus 显示；字段 external.cursor_realigned / external.cursor_anchor_miss 来自健康接口 coverage.external（最近实际轮次）。游标缺锚点表示预期锚点未找到，不一定会阻断：上一条 ID 仍在当前页时仍会用它重对齐，两者都找不到才保留原偏移。下方所选轮次技术统计可对照 javbus_cursor_realigned / javbus_cursor_anchor_miss，旧轮次缺值显示“未知”，实际 0 显示 0。
                      </p>
                    </div>
                  ) : null}

                  {selected && showParserPanel ? (
                    <div className="src-detail-backlog">
                      <h4>{isPaginatedFeed ? "最近一轮分页 RSS 解析" : "最近一轮通用 RSS 解析"}</h4>
                      <div className="src-health-coverage-item">
                        <span>原始条目 <b>{counterNum(parserCoverage?.entries_seen)}</b></span>
                        {isPaginatedFeed ? (
                          <>
                            <span>去重保留 <b>{counterNum(parserCoverage?.items_kept)}</b></span>
                            <span title="parser.items_dropped / 轮次 feed_items_dropped：entries_seen - kept，含同页与跨页重复">
                              泛丢弃量（含同页与跨页重复） <b>{counterNum(parserCoverage?.items_dropped)}</b>
                            </span>
                            <span title="parser.cross_page_overlap / 轮次 feed_cross_page_overlap：仅落在前序页已见集合里的重复条目">
                              跨页重叠（泛丢弃量子集） <b>{counterNum(parserCoverage?.cross_page_overlap)}</b>
                            </span>
                          </>
                        ) : (
                          <>
                            <span>保留条目 <b>{counterNum(parserCoverage?.items_kept)}</b></span>
                            <span title="parser.items_dropped / 轮次 feed_items_dropped：entries_seen - kept，可能包含重复或缺少可验证身份字段的条目">
                              丢弃量（含重复或无法识别身份的条目） <b>{counterNum(parserCoverage?.items_dropped)}</b>
                            </span>
                          </>
                        )}
                      </div>
                      <p className="muted small">
                        {isPaginatedFeed
                          ? "仅后端 kind=nyaa 的分页 RSS 采集显示；字段 parser.cross_page_overlap / parser.items_dropped（轮次 feed_cross_page_overlap / feed_items_dropped）：跨页重叠只统计落在前序页已见集合里的重复，泛丢弃量含同页与跨页重复，二者不可混用；旧轮次缺值显示“未知”，实际 0 显示 0。"
                          : "仅后端 kind=rss 的通用 RSS 采集显示；字段 parser.entries_seen / parser.items_kept / parser.items_dropped（轮次 feed_entries_seen / feed_items_kept / feed_items_dropped）：丢弃量包含重复及无法识别身份的条目；通用 RSS 不分页，不显示分页专属指标；旧轮次缺值显示“未知”，实际 0 显示 0。"}
                      </p>
                    </div>
                  ) : null}

                  <div className="src-detail-backlog">
                    <h4>当前待复检积压（实时，不是历史轮次）</h4>
                    {selected.coverage?.applicable === false ? (
                      <p className="muted small">该来源不适用详情复检统计。</p>
                    ) : selected.coverage?.plan ? (
                      <div className="src-health-coverage-item">
                        <span>真实待复检 <b>{num(selected.coverage.plan.pending_total)}</b></span>
                        <span>可排期 <b>{num(selected.coverage.plan.pending_actionable)}</b></span>
                        <span>冷却中 <b>{num(selected.coverage.plan.pending_cooldown)}</b></span>
                        <span>已覆盖待清理 <b>{num(selected.coverage.plan.pending_redundant)}</b></span>
                        <span>物理积压 <b>{num(selected.coverage.plan.pending_total_rows)}</b></span>
                        <span className="muted">真实待复检最早等待 {selected.coverage.plan.pending_oldest_at ? dateTime(selected.coverage.plan.pending_oldest_at) : "尚无记录"}</span>
                        {selected.coverage.plan.pending_truncated ? (
                          <span className="src-health-warn">分类不完整：已扫描 {num(selected.coverage.plan.pending_scanned)} / 共 {num(selected.coverage.plan.pending_total_rows)} 行（每源上限 5000）。</span>
                        ) : null}
                        <span className="muted">最近一轮扫描 {num(selected.coverage.scanned)} · 尝试 {num(selected.coverage.attempted)} · 持久化 {num(selected.coverage.persisted)}</span>
                      </div>
                    ) : (
                      <p className="muted small">尚无记录（该来源最近一轮未产出计划统计）；这不代表积压为 0。</p>
                    )}
                  </div>

                  {selected.translation ? (
                    <details className="src-health-stats-detail">
                      <summary>来源标题翻译</summary>
                      <div className="src-health-coverage-item">
                        <span>偏好 <b>{selected.translation.preference_label}</b></span>
                        {selected.translation.preference === "zh" ? (
                          selected.translation.counts ? (
                            <>
                              <span>已完成 <b>{selected.translation.counts.ok}</b></span>
                              <span>等待 <b>{selected.translation.counts.pending}</b></span>
                              <span>原文更新待重译 <b>{selected.translation.counts.stale}</b></span>
                              <span>失败 <b>{selected.translation.counts.failed}</b></span>
                              <span>已放弃 <b>{selected.translation.counts.giveup}</b></span>
                              <span>无需翻译 <b>{selected.translation.counts.skip}</b></span>
                            </>
                          ) : <span className="muted">翻译状态尚无记录</span>
                        ) : <span className="muted">此来源使用原文标题，不请求翻译</span>}
                      </div>
                    </details>
                  ) : null}
                </section>
              ) : null}
            </div>

            <details className="src-health-detail-fold src-global-details">
              <summary>全局统计口径与版本证据质量</summary>
              {data ? (
                <div className="src-health-coverage">
                  <div className="src-health-coverage-item">
                    <span className="chip">近 24 小时（本库收录时间）</span>
                    <span>新增 hash <b>{data.discovery?.new_hashes == null ? "未知" : data.discovery.new_hashes}</b></span>
                    <span>独立新作品 <b>{data.discovery?.categories ? (data.discovery.categories.new_work ?? 0) : "未知"}</b></span>
                    <span>已有作品新版本 <b>{data.discovery?.new_versions == null ? "未知" : data.discovery.new_versions}</b></span>
                    <span>已有 hash 新来源 <b>{data.discovery?.categories ? (data.discovery.categories.new_relation ?? 0) : "未知"}</b></span>
                    <span>翻译待处理 <b>{data.summary.quality?.translation ? ((data.summary.quality.translation.pending ?? 0) + (data.summary.quality.translation.stale ?? 0) + (data.summary.quality.translation.failed ?? 0)) : "未知"}</b></span>
                    <span>身份待核实源 <b>{num(data.summary.identity_pending)}</b></span>
                    <span className="muted">按本库首次收录时间统计，不是来源发布时间；同 hash 多来源全局只算一次。翻译待处理=等待+原文更新待重译+失败。</span>
                  </div>
                  <div className="src-health-coverage-item">
                    <span className="chip">采集可用性（源站/抓取）</span>
                    <span>正常 <b>{data.summary.healthy}</b></span>
                    <span>需关注 <b>{data.summary.attention}</b></span>
                    <span>正在抓取 <b>{counts.running ?? 0}</b></span>
                    <span>已禁用 <b>{counts.disabled ?? 0}</b></span>
                    <span>尚未运行 <b>{counts.never ?? 0}</b></span>
                    <span className="muted">可用性正常不代表没有详情积压；两者分开统计。</span>
                  </div>
                  <div className="src-health-coverage-item">
                    <span className="chip">详情待复检积压（实时）</span>
                    {plan ? (
                      <>
                        <span>物理积压 <b>{num(plan.total_rows ?? currentPending?.pending)}</b></span>
                        <span>真实待复检 <b>{num(plan.total)}</b></span>
                        <span>本轮可排期 <b>{num(plan.actionable)}</b></span>
                        <span>冷却中 <b>{num(plan.cooldown)}</b></span>
                        <span>已覆盖待清理 <b>{num(plan.redundant)}</b></span>
                        <span className="muted">真实待复检最早等待 {plan.oldest_at ? dateTime(plan.oldest_at) : "尚无记录"}</span>
                        {plan.complete === false ? <span className="src-health-warn">分类不完整：每源最多扫描 5000 行，当前已扫描 {num(plan.scanned)} / 共 {num(plan.total_rows)} 行；以上为已扫描前缀计数。</span> : null}
                      </>
                    ) : <span>尚无记录（没有 JavDB 计划统计；不代表积压为 0）</span>}
                  </div>
                  <div className="src-health-coverage-item" aria-label="版本证据质量汇总">
                    <span className="chip">版本证据质量（各源最近一轮合计）</span>
                    {EVIDENCE_FIELDS.map((f) => {
                      const row = data.summary.evidence?.[f.key];
                      return <span key={f.key}>{f.label} <b>{row && typeof row.sum === "number" ? `${row.sum}（${row.participants} 个源记录）` : "尚无记录"}</b></span>;
                    })}
                    <span>本轮合法持久化 <b>{num(cov?.recent?.persisted)}</b></span>
                    <span className="muted">口径：各源最近一轮抓取，非同一轮、非全站；缺失字段显示「尚无记录」，不代表 0。</span>
                  </div>
                </div>
              ) : null}
            </details>
          </>
        ) : null}
      </div>
    </Modal>
    {workbench ? (
      <SourceWorkbenchModal
        key={workbench.sourceId}
        sourceId={workbench.sourceId}
        sourceName={workbench.sourceName}
        sourceKind={workbench.sourceKind}
        initialWorkKey={workbench.workKey}
        onClose={() => setWorkbench(null)}
      />
    ) : null}
    </>
  );
}
function QualitySummary({ quality, cache }: { quality: SourceQualitySummary; cache?: SourceHealthSnapshot["cache"] }) {
  const src = quality.configured_sources;
  const rec = quality.records;
  const tr = quality.translation;
  const lastCounts = Object.entries(quality.last_actual.counts || {}).filter(([, n]) => n > 0);
  const recVal = (v: number | null | undefined) => (rec.available && typeof v === "number" ? v.toLocaleString("en-US") : "暂无统计");
  const [open, setOpen] = useState(false);
  const trCompact = tr.coverage_pct != null ? `${tr.coverage_pct}%` : "暂无统计";
  return (
    <section className="src-quality" aria-label="来源覆盖及质量摘要">
      <button type="button" className="src-quality-head" aria-expanded={open} onClick={() => setOpen((v) => !v)}>
        <span className="src-quality-title">
          <b>来源覆盖及质量摘要</b>
          <span className="src-quality-compact">
            配置来源 {src.total} · 正常 {src.healthy} · 需关注 {src.attention} · 已知记录 {recVal(rec.known_records)} · 翻译 {trCompact}
          </span>
        </span>
        <span className="muted small">{cache ? `缓存 ${cache.age_sec}s / ${cache.ttl_sec}s` : ""} {open ? "收起" : "展开"}</span>
      </button>
      {open ? <div className="src-quality-grid">
        <div className="src-quality-item">
          <span className="src-quality-label">配置来源</span>
          <span><b>{src.total}</b> 个来源 · 启用 <b>{src.enabled}</b> · 正常 <b>{src.healthy}</b> · 需关注 <b>{src.attention}</b></span>
          <span className="muted small">配置来源=已配置的来源条数，不是独立站点数 · 同站分组 {src.same_site_groups} 组 · 共享冷却 {quality.shared_gates.length} 组</span>
        </div>
        <div className="src-quality-item">
          <span className="src-quality-label">已知记录</span>
          <span>种子记录 <b>{recVal(rec.known_records)}</b> 条 · 近 7 天新记录 <b>{recVal(rec.known_records_7d)}</b></span>
          <span>来源关系 <b>{recVal(rec.known_relations)}</b> 条 · 近 7 天关系观测 <b>{recVal(rec.relation_events_7d)}</b></span>
          <span className="muted small">本地入库记录与来源关系是两个口径；无事件日志，不代表站点全部变化。</span>
        </div>
        <div className="src-quality-item">
          <span className="src-quality-label">未知证据</span>
          <span><b>{quality.unknown_evidence.sum == null ? "尚无记录" : quality.unknown_evidence.sum}</b>（最近轮次计数汇总）</span>
          <span className="muted small">与来源/记录单位不同，不可相加或互算比例。</span>
        </div>
        <div className="src-quality-item">
          <span className="src-quality-label">最近实际结果</span>
          <span>{lastCounts.length ? lastCounts.map(([k, n]) => `${QUALITY_STATUS_LABELS[k] ?? k} ${n}`).join(" · ") : "尚无记录"}</span>
          <span className="muted small">按每源最近一次真实尝试；被共享冷却拦下的排期不计为抓取失败。</span>
        </div>
        <div className="src-quality-item">
          <span className="src-quality-label">标题翻译</span>
          <span>已完成 <b>{tr.complete}</b> / 可翻译关系 <b>{tr.total}</b>{tr.coverage_pct != null ? `（${tr.coverage_pct}%）` : "（暂无统计）"}</span>
          <span>等待 <b>{tr.pending}</b> · 异常 <b>{tr.exceptions}</b>（失败 {tr.failed} / 放弃 {tr.giveup} / 过期 {tr.stale}）</span>
          {tr.provider_rate_limited ? <span className="src-health-warn">翻译服务限流中，约 {remaining(tr.provider_pause_remaining)} 后恢复</span> : null}
        </div>
        {quality.shared_gates.length ? (
          <div className="src-quality-item src-quality-gates">
            <span className="src-quality-label">同站共享冷却</span>
            {quality.shared_gates.map((g) => (
              <span key={g.kind}>{g.kind_label}：{g.gate_reason_label ?? g.gate_reason} · 剩余 {remaining(g.gate_remaining)} · 涉及 {g.total} 个来源</span>
            ))}
            <span className="muted small">共享冷却只限制该站排期，不改变各来源最近一次真实结果。</span>
          </div>
        ) : null}
      </div> : null}
      {open ? <p className="muted small src-quality-note">{quality.units_note}</p> : null}
    </section>
  );
}

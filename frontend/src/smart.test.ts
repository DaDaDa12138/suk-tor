import { beforeEach, describe, expect, it } from "vitest";
import type { SmartResult, Torrent } from "./types";
import {
  getSmart,
  loadSmartRefs,
  rememberSmartRef,
  isSmartBusy,
  newRequestId,
  resetSmartStore,
  setSmart,
  smartBadgeText,
  smartCanRetry,
  smartCompactLine,
  smartError,
  smartFallbackRateLimitText,
  smartLimited,
  smartMaxLabel,
  smartMayHaveSubmitted,
  smartProvenNotSent,
  smartResultLine,
  smartRetryLabel,
  smartStageText,
  smartSuccess,
  smartTarget,
} from "./smart";

const row = { infohash: "a".repeat(40), code_key: "ABC001", code: "ABC-001" } as Torrent;

describe("smart download state", () => {
  beforeEach(() => resetSmartStore());

  it("work 模式按番号分组，全部版本与无番号按精确 hash 分组", () => {
    expect(smartTarget(row, false)).toEqual({ key: "c:ABC001", mode: "work" });
    expect(smartTarget(row, true)).toEqual({ key: "h:" + row.infohash, mode: "exact" });
    expect(smartTarget({ ...row, code_key: "" }, false)).toEqual({ key: "h:" + row.infohash, mode: "exact" });
  });

  it("请求编号满足服务端约束，且重复请求编号不会复用", () => {
    const a = newRequestId();
    const b = newRequestId();
    expect(a).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
    expect(b).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
    expect(a).not.toBe(b);
  });

  it("状态按 group key 隔离，busy 判定只覆盖 checking/verifying", () => {
    setSmart("c:ABC001", { key: "c:ABC001", requestId: "req-1", status: "checking", startedAt: 1 });
    setSmart("h:abc", { key: "h:abc", requestId: "req-2", status: "sent", startedAt: 2 });
    expect(isSmartBusy(getSmart("c:ABC001"))).toBe(true);
    expect(isSmartBusy(getSmart("h:abc"))).toBe(false);
    expect(isSmartBusy(undefined)).toBe(false);
  });

  it("成功结果只来自 sent/already_present，文案带清晰度、体积、实测做种与来源", () => {
    const result: SmartResult = {
      ok: true, request_id: "req-1", status: "sent",
      selected: {
        code: "ABC-001", code_key: "ABC001", infohash: row.infohash, source_id: 1,
        evidence_rev: "rev", source_name: "JavDB 主源", quality_label: "4K",
        size_bytes: 6 * 1024 ** 3, seeders: 7, checked_at: 1_800_000_000,
      },
    };
    expect(smartSuccess(result)).toBe(true);
    expect(smartResultLine(result)).toBe("已送入 qB · 6.0 GiB · 实测 7 做种 · 来源 JavDB 主源 · 清晰度 4K（不影响发送）");
    expect(smartSuccess({ ...result, status: "no_live" })).toBe(false);
    expect(smartSuccess({ ...result, status: "uncertain" })).toBe(false);
  });

  it("未提交语义只由服务端 disposition 决定：not_attempted 可重新核验，旧 unknown 只能查记录", () => {
    const base: SmartResult = { ok: false, request_id: "req-1", status: "unknown", error: "实测结果未知" };
    expect(smartProvenNotSent({ ...base, submit_disposition: "not_attempted" })).toBe(true);
    expect(smartCanRetry({ ...base, submit_disposition: "not_attempted" })).toBe(true);
    expect(smartRetryLabel({ ...base, submit_disposition: "not_attempted" })).toBe("重新核验");
    expect(smartMayHaveSubmitted({ ...base, submit_disposition: "not_attempted" })).toBe(false);
    expect(smartProvenNotSent(base)).toBe(false);
    expect(smartCanRetry(base)).toBe(false);
    expect(smartMayHaveSubmitted(base)).toBe(true);
    expect(smartCanRetry({ ...base, status: "uncertain", submit_disposition: "may_have_submitted" })).toBe(false);
    expect(smartMayHaveSubmitted({ ...base, status: "uncertain", submit_disposition: "may_have_submitted" })).toBe(true);
    expect(smartProvenNotSent({ ...base, status: "not_sent", submit_disposition: "confirmed_not_sent" })).toBe(true);
    expect(smartCanRetry({ ...base, status: "not_sent", submit_disposition: "confirmed_not_sent" })).toBe(true);
    const preSubmitNotAttempted = { ...base, status: "not_sent" as const, submit_disposition: "not_attempted" };
    expect(smartProvenNotSent(preSubmitNotAttempted)).toBe(true);
    expect(smartCanRetry(preSubmitNotAttempted)).toBe(true);
    expect(smartMayHaveSubmitted(preSubmitNotAttempted)).toBe(false);
    expect(smartCanRetry({ ...base, status: "sent", submit_disposition: "confirmed_present" })).toBe(false);
    expect(smartCanRetry({ ...base, status: "already_present", submit_disposition: "confirmed_present" })).toBe(false);
  });

  it("紧凑结果行、阶段与最大证明文案", () => {
    const result: SmartResult = {
      ok: true, request_id: "req-1", status: "already_present",
      selected: {
        code: "ABC-001", code_key: "ABC001", infohash: row.infohash, source_id: 1,
        evidence_rev: "rev", source_name: "JavDB 主源", quality_label: "4K",
        size_bytes: 6 * 1024 ** 3, seeders: 7, checked_at: 1_800_000_000,
      },
    };
    expect(smartCompactLine(result)).toBe("已有 · 6.0 GiB · 实测 7 做种");
    expect(smartCompactLine(result, false)).toBe("6.0 GiB · 实测 7 做种");
    expect(smartCompactLine({ ok: false, request_id: "r", status: "unknown", error: "原因" })).toBe("原因");
    expect(smartBadgeText(result)).toBe("已有");
    expect(smartBadgeText({ ok: false, request_id: "r", status: "unknown" })).toBe("待确认");
    expect(smartStageText("preparing")).toBe("核验候选");
    expect(smartStageText("probing")).toBe("检测活跃度");
    expect(smartStageText("before_submit")).toBe("提交至 qB");
    expect(smartStageText("submitting")).toBe("提交至 qB");
    const summary = { included: 24, excluded: 0, probed: 24, verified: 24, available: 1, unknown: 0, truncated: false };
    expect(smartMaxLabel({ ...summary, maximum_confirmed: true, limited_comparison: false })).toBe("已确认最大候选");
    expect(smartLimited({ ...summary, maximum_confirmed: true, limited_comparison: false })).toBe(false);
    expect(smartMaxLabel({ ...summary, maximum_confirmed: false, limited_comparison: true })).toBe("有限比较");
    expect(smartLimited({ ...summary, maximum_confirmed: false, limited_comparison: true })).toBe(true);
    expect(smartMaxLabel({ ...summary, all_below_threshold: true, limited_comparison: false })).toBe("已核验全部候选，实测均低于阈值");
    expect(smartLimited({ ...summary, truncated: true })).toBe(true);
  });

  it("仅 no_eligible + fallback rate_limited 覆盖通用错误，覆盖早期与磁力阶段且保留其它语义", () => {
    const generic = "原来源没有合格候选，JavBus 兜底暂时不可用；未发送";
    const magnet: SmartResult = {
      ok: false, request_id: "r1", status: "no_eligible", error: generic,
      fallback_attempted: true, fallback_result: "rate_limited", fallback_reason: "rate_limited",
    };
    const early: SmartResult = {
      ...magnet, request_id: "r2", fallback_result: "unavailable", fallback_reason: "rate_limited",
    };
    expect(smartFallbackRateLimitText(magnet)).toMatch(/上游.*限流/);
    expect(smartFallbackRateLimitText(early)).toMatch(/上游.*限流/);
    expect(smartError(magnet)).toMatch(/上游.*限流/);
    expect(smartResultLine(magnet)).toMatch(/上游.*限流/);
    expect(smartCompactLine(magnet)).toMatch(/上游.*限流/);
    expect(smartError(early)).toMatch(/上游.*限流/);

    expect(smartFallbackRateLimitText({ status: "sent", fallback_result: "rate_limited", fallback_reason: "rate_limited" })).toBeNull();
    expect(smartFallbackRateLimitText({ status: "no_eligible", fallback_result: "no_magnet", fallback_reason: "no_magnet" })).toBeNull();
    expect(smartFallbackRateLimitText({ status: "no_eligible", fallback_result: "unavailable" })).toBeNull();
    expect(smartError({ ok: false, request_id: "r3", status: "no_eligible", error: generic, fallback_result: "no_magnet", fallback_reason: "no_magnet" })).toBe(generic);
    expect(smartError({ ok: false, request_id: "r4", status: "scope_changed", error: "筛选范围已失效", fallback_result: "rate_limited", fallback_reason: "rate_limited" })).toBe("筛选范围已失效");
    expect(smartError({ ok: false, request_id: "r5", status: "no_eligible", error: generic })).toBe(generic);
    expect(smartResultLine({ ok: true, request_id: "ok", status: "sent", fallback_result: "rate_limited", fallback_reason: "rate_limited" })).toBe("已送入 qB");
  });

  it("引用按账号+范围隔离，保存新引用保留其它账号与历史范围", () => {
    window.localStorage.clear();
    resetSmartStore();
    const base = {
      infohash: row.infohash, mode: "work" as const, code_key: "ABC001", created_at: Date.now(),
    };
    rememberSmartRef({ ...base, request_id: "sreq-alice-work", user: "alice", key: "c:ABC001" });
    rememberSmartRef({ ...base, request_id: "sreq-bob-work", user: "bob", key: "c:ABC001" });
    rememberSmartRef({ ...base, request_id: "sreq-alice-exact", user: "alice", key: "h:" + row.infohash, mode: "exact" });
    expect(loadSmartRefs("alice").map((ref) => ref.request_id)).toEqual(["sreq-alice-exact", "sreq-alice-work"]);
    expect(loadSmartRefs("bob").map((ref) => ref.request_id)).toEqual(["sreq-bob-work"]);

    rememberSmartRef({ ...base, request_id: "sreq-alice-work-2", user: "alice", key: "c:ABC001" });
    expect(loadSmartRefs("alice").map((ref) => ref.request_id)).toEqual(["sreq-alice-work-2", "sreq-alice-exact"]);
    expect(loadSmartRefs("bob").map((ref) => ref.request_id)).toEqual(["sreq-bob-work"]);
  });

});

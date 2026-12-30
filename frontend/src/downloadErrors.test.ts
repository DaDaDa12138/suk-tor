import { describe, expect, it } from "vitest";
import { ApiError } from "./api";
import { downloadErrorNotice, sendOutcomeFromError } from "./downloadErrors";

describe("downloadErrorNotice", () => {
  it("按机器码提示下一步，不依赖中文文案", () => {
    for (const code of ["availability_insufficient", "probe_unknown", "duplicate_check_unavailable"]) {
      const msg = downloadErrorNotice(new ApiError("任意服务端文案", 409, code));
      expect(msg).toBeTruthy();
      expect(msg).toContain("未发送");
    }
  });

  it("普通错误交给调用方，不伪造候补登记提示", () => {
    expect(downloadErrorNotice(new ApiError("已按这个原始 infohash 登记候补", 409))).toBeNull();
    expect(downloadErrorNotice(new Error("network"))).toBeNull();
  });

  it("pre_submit_failed 409 视为确认未发送，5xx 仍按结果未确认处理", () => {
    expect(sendOutcomeFromError(new ApiError(
      "发送前检查失败，未提交种子：分类不存在",
      409,
      "pre_submit_failed",
    ))).toEqual({
      kind: "confirmed_not_sent",
      message: "发送前检查失败，未提交种子：分类不存在",
    });
    expect(sendOutcomeFromError(new ApiError("上游 502", 502, "add_failed")).kind).toBe("uncertain");
  });

  it("504 submit_uncertain 保留 request_id 与未确认保护，普通 5xx 不伪造请求编号", () => {
    const out = sendOutcomeFromError(new ApiError("发送结果未确认", 504, "submit_uncertain", {
      request_id: "manual-abc1234567890",
      history_available: true,
      persistence_state: "operation_ledger",
      verify_mode: "operation",
      verify_endpoint: "/should-not-be-used",
      retryable: false,
    }));
    expect(out.kind).toBe("uncertain");
    expect(out.requestId).toBe("manual-abc1234567890");
    expect(out.reconciliationRequired).toBeUndefined();
    expect(out.historyAvailable).toBe(true);
    expect(out.message).toContain("勿重复提交");
    expect(sendOutcomeFromError(new ApiError("上游 502", 502, "add_failed")).requestId).toBeUndefined();
  });

  it("504 fallback/insufficient 不暴露不可用历史编号，保留回退元信息且不执行 verify_endpoint", () => {
    const fallback = sendOutcomeFromError(new ApiError("发送结果未确认", 504, "submit_uncertain", {
      request_id: null, history_available: false, persistence_state: "download_log_fallback",
      persisted: true, verify_mode: "reconcile", verify_endpoint: "/api/downloads/reconcile",
      persistence_warning: "发送历史未写入；请使用既有下载对账核对 qBittorrent 任务列表",
    }));
    expect(fallback.kind).toBe("uncertain");
    expect(fallback.requestId).toBeUndefined();
    expect(fallback.reconciliationRequired).toBe(true);
    expect(fallback.historyAvailable).toBe(false);
    expect(fallback.persistenceState).toBe("download_log_fallback");
    expect(fallback.persisted).toBe(true);
    const insufficient = sendOutcomeFromError(new ApiError("发送结果未确认", 504, "submit_uncertain", {
      request_id: "manual-should-not-be-used-even-if-safe", history_available: false,
      persistence_state: "insufficient", persisted: false, verify_mode: "reconcile",
      verify_endpoint: "https://attacker.invalid/execute",
    }));
    expect(insufficient.requestId).toBeUndefined();
    expect(insufficient.reconciliationRequired).toBe(true);
    expect(insufficient.persistenceState).toBe("insufficient");
    expect(insufficient.persisted).toBe(false);
    expect(JSON.stringify(insufficient)).not.toContain("attacker.invalid");
  });

  it("已知无编号 409 unresolved_operation 保持可见确认未发送但禁用安全重试入口", () => {
    const message = "存在未确认的发送记录，请先在 qBittorrent 或下载对账中核对，未提交种子";
    const out = sendOutcomeFromError(new ApiError(message, 409, "unresolved_operation", {
      ok: false, code: "unresolved_operation", error: message,
    }));
    expect(out).toEqual({
      kind: "confirmed_not_sent",
      message,
      retryDisabled: true,
      reconciliationRequired: true,
    });
  });
});

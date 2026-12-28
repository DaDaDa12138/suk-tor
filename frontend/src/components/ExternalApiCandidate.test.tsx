import { StrictMode } from "react";
import { act, cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ToastHost } from "../ui";
import type { ExternalApiCandidate } from "../types";

const getCandidate = vi.fn();
const saveCandidate = vi.fn();
const clearCredential = vi.fn();
const clearCandidate = vi.fn();
const checkCandidate = vi.fn();
const activateFormal = vi.fn();
const checkFormal = vi.fn();
const setFormalEnabled = vi.fn();
const revokeFormal = vi.fn();

vi.mock("../api", () => ({
  appPath: (search = "") => { const u = new URL(String(search || "").startsWith("?") ? String(search) : `?${search}`, document.baseURI); return `${u.pathname}${u.search}${u.hash}`; },
  api: {
    externalApiCandidate: (...args: unknown[]) => getCandidate(...args),
    saveExternalApiCandidate: (...args: unknown[]) => saveCandidate(...args),
    clearExternalApiCredential: (...args: unknown[]) => clearCredential(...args),
    clearExternalApiCandidate: (...args: unknown[]) => clearCandidate(...args),
    checkExternalApiCandidate: (...args: unknown[]) => checkCandidate(...args),
    activateExternalApiFormal: (...args: unknown[]) => activateFormal(...args),
    checkExternalApiFormal: (...args: unknown[]) => checkFormal(...args),
    setExternalApiFormalEnabled: (...args: unknown[]) => setFormalEnabled(...args),
    revokeExternalApiFormal: (...args: unknown[]) => revokeFormal(...args),
  },
}));

import { ExternalApiCandidateBar, ExternalApiCandidatePanel } from "./ExternalApiCandidate";

function candidate(over: Partial<ExternalApiCandidate> = {}): ExternalApiCandidate {
  return {
    configured: true,
    name: "候选 API",
    service_type: "javbus_api",
    service_type_label: "JavBus API",
    service_version: "1.0",
    origin: "https://api.example.test",
    role: "candidate_only",
    role_label: "候选",
    authorization_status: "unknown",
    authorization_label: "授权待确认",
    authorization_verified_at: null,
    health_contract: "metadata_health_v1",
    health_contract_label: "元数据健康检查 v1（仅固定 /healthz）",
    credential_set: true,
    credential_revision: 1,
    evidence_version: 1,
    production_enabled: false,
    service_instance: "candidate-connection",
    upstream_identity: null,
    updated_at: 1_800_000_000,
    last_check: {
      at: 0, result: "not_checked", result_label: "未验证",
      transport_status: "unknown", transport_label: "连接未验证",
      auth_status: "unknown", auth_label: "鉴权未验证",
      scope_status: "unknown", scope_label: "授权范围未验证",
      http_status: null, message: "尚未执行连接检查", advice: "", duration_ms: null,
    },
    authorization_scope: "",
    authorization_evidence: "",
    formal_sources: [],
    summary_line: "外部 API：候选／未验证／授权待确认",
    next_step: "可手动检查非内容健康状态",
    can_check: true,
    check_blocked_reason: null,
    cooldown_remaining: 0,
    limits: "候选连接不参与采集、不生成来源、不写种子库、不计入可用来源统计；仅管理员可见。",
    ...over,
  };
}

function renderPanel() {
  return render(<ToastHost><ExternalApiCandidatePanel /></ToastHost>);
}

describe("ExternalApiCandidateBar", () => {
  const empty = candidate({ configured: false, summary_line: "外部 API：未配置", credential_set: false });
  const emptyHint = "未配置；不会发起任何外部请求";

  function pendingRead() {
    let resolve!: (value: ExternalApiCandidate) => void;
    let reject!: (reason: Error) => void;
    getCandidate.mockReturnValueOnce(new Promise<ExternalApiCandidate>((ok, fail) => {
      resolve = ok;
      reject = fail;
    }));
    return { resolve, reject };
  }

  beforeEach(() => {
    vi.useFakeTimers();
    getCandidate.mockReset();
  });

  afterEach(() => {
    cleanup();
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it("首读期间不推断未配置，成功后展示已有候选", async () => {
    const first = pendingRead();
    render(<ExternalApiCandidateBar />);
    expect(screen.getByText("外部 API：读取中…")).toBeInTheDocument();
    expect.soft(screen.queryByText(/未配置/)).not.toBeInTheDocument();
    await act(async () => first.resolve(candidate()));
    expect(screen.getByText(candidate().summary_line)).toBeInTheDocument();
    expect(screen.getByText("候选连接不参与采集，仅管理员可见")).toBeInTheDocument();
    expect(screen.queryByText(/读取中|未配置/)).not.toBeInTheDocument();
    expect(getCandidate).toHaveBeenCalledTimes(1);
  });

  it("首读明确返回未配置时显示空态", async () => {
    getCandidate.mockResolvedValueOnce(empty);
    await act(async () => { render(<ExternalApiCandidateBar />); });
    expect(screen.getByText(empty.summary_line)).toBeInTheDocument();
    expect(screen.getByText(emptyHint)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "查看设置" })).toBeInTheDocument();
  });

  it("首读失败满 30 秒自动重试，重试中提示进度，成功后清除错误并显示空态", async () => {
    getCandidate.mockRejectedValueOnce(new Error("首次读取异常"));
    const retry = pendingRead();
    await act(async () => { render(<ExternalApiCandidateBar />); });
    expect(screen.getByText("外部 API：状态读取失败")).toBeInTheDocument();
    expect(screen.getByText("首次读取异常")).toBeInTheDocument();
    expect(screen.queryByText(/未配置|正在重试/)).not.toBeInTheDocument();
    await act(async () => { vi.advanceTimersByTime(29_999); });
    expect(getCandidate).toHaveBeenCalledTimes(1);
    await act(async () => { vi.advanceTimersByTime(1); });
    expect(getCandidate).toHaveBeenCalledTimes(2);
    expect.soft(screen.queryByText(/正在重试/)).toBeInTheDocument();
    expect.soft(screen.queryByText("首次读取异常")).not.toBeInTheDocument();
    expect(screen.queryByText(/未配置/)).not.toBeInTheDocument();
    await act(async () => retry.resolve(empty));
    expect(screen.getByText(empty.summary_line)).toBeInTheDocument();
    expect(screen.getByText(emptyHint)).toBeInTheDocument();
    expect(screen.queryByText(/正在重试|失败|异常/)).not.toBeInTheDocument();
  });

  it("重试再次失败只显示本次错误，下一轮可恢复已有候选", async () => {
    getCandidate.mockRejectedValueOnce(new Error("首次异常"))
      .mockRejectedValueOnce(new Error("本次异常"))
      .mockResolvedValueOnce(candidate());
    await act(async () => { render(<ExternalApiCandidateBar />); });
    await act(async () => { vi.advanceTimersByTime(30_000); });
    expect(screen.getByText("外部 API：状态读取失败")).toBeInTheDocument();
    expect(screen.getByText("本次异常")).toBeInTheDocument();
    expect(screen.queryByText(/首次异常|正在重试|未配置/)).not.toBeInTheDocument();
    await act(async () => { vi.advanceTimersByTime(30_000); });
    expect(screen.getByText(candidate().summary_line)).toBeInTheDocument();
    expect(screen.queryByText(/失败|异常|正在重试/)).not.toBeInTheDocument();
    expect(getCandidate).toHaveBeenCalledTimes(3);
  });

  it("每次读取耗时 35 秒时仍发布每轮成功摘要，最多一条在途", async () => {
    let active = 0;
    let peak = 0;
    let completed = 0;
    getCandidate.mockImplementation(() => new Promise((resolve) => {
      peak = Math.max(peak, ++active);
      setTimeout(() => {
        active--;
        resolve(candidate({ summary_line: `慢响应 ${++completed}` }));
      }, 35_000);
    }));
    await act(async () => { render(<ExternalApiCandidateBar />); });
    for (let round = 1; round <= 3; round++) {
      await act(async () => { await vi.advanceTimersByTimeAsync(35_000); });
      expect(completed).toBe(round);
      expect.soft(screen.queryByText(`慢响应 ${round}`)).toBeInTheDocument();
      expect(getCandidate).toHaveBeenCalledTimes(round + 1);
    }
    expect(peak).toBe(1);
  });

  it("隐藏挂载、轮询及父刷新均不读，恢复时只补读一次，随后只响应变化的非零 key", async () => {
    const visibility = vi.spyOn(document, "visibilityState", "get").mockReturnValue("hidden");
    getCandidate.mockResolvedValue(candidate());
    const { rerender } = render(<ExternalApiCandidateBar refreshKey={1} />);
    await act(async () => { await vi.advanceTimersByTimeAsync(60_000); });
    rerender(<ExternalApiCandidateBar refreshKey={2} />);
    expect(getCandidate).not.toHaveBeenCalled();
    visibility.mockReturnValue("visible");
    await act(async () => { document.dispatchEvent(new Event("visibilitychange")); });
    expect(getCandidate).toHaveBeenCalledTimes(1);
    expect(screen.getByText(candidate().summary_line)).toBeInTheDocument();
    rerender(<ExternalApiCandidateBar refreshKey={2} />);
    rerender(<ExternalApiCandidateBar refreshKey={0} />);
    expect(getCandidate).toHaveBeenCalledTimes(1);
    await act(async () => { rerender(<ExternalApiCandidateBar refreshKey={3} />); });
    expect(getCandidate).toHaveBeenCalledTimes(2);
  });

  it("在途有待刷新时隐藏，失败结算和隐藏期间不追加读取，恢复后重试成功", async () => {
    const visibility = vi.spyOn(document, "visibilityState", "get").mockReturnValue("visible");
    const first = pendingRead();
    const retry = pendingRead();
    const { rerender } = render(<ExternalApiCandidateBar />);
    await act(async () => { await vi.advanceTimersByTimeAsync(30_000); });
    visibility.mockReturnValue("hidden");
    document.dispatchEvent(new Event("visibilitychange"));
    rerender(<ExternalApiCandidateBar refreshKey={1} />);
    await act(async () => first.reject(new Error("慢请求失败")));
    await act(async () => { vi.advanceTimersByTime(60_000); });
    expect(getCandidate).toHaveBeenCalledTimes(1);
    expect(screen.getByText("慢请求失败")).toBeInTheDocument();
    visibility.mockReturnValue("visible");
    await act(async () => { document.dispatchEvent(new Event("visibilitychange")); });
    expect(screen.getByText(/正在重试/)).toBeInTheDocument();
    await act(async () => retry.resolve(empty));
    expect(screen.getByText(emptyHint)).toBeInTheDocument();
    expect(getCandidate).toHaveBeenCalledTimes(2);
  });

  it("严格模式首读不重复，未完成时只留一次待刷新，卸载后旧响应不影响新实例", async () => {
    const old = pendingRead();
    const current = pendingRead();
    const { unmount } = render(<StrictMode><ExternalApiCandidateBar refreshKey={1} /></StrictMode>);
    await act(async () => { await vi.advanceTimersByTimeAsync(180_000); });
    expect(getCandidate).toHaveBeenCalledTimes(1);
    expect(screen.getByText("外部 API：读取中…")).toBeInTheDocument();
    unmount();
    render(<StrictMode><ExternalApiCandidateBar refreshKey={2} /></StrictMode>);
    await act(async () => current.resolve(candidate()));
    await act(async () => old.resolve(empty));
    expect(screen.getByText(candidate().summary_line)).toBeInTheDocument();
    expect(getCandidate).toHaveBeenCalledTimes(2);
  });

  it("刷新保留已有摘要，忽略迟到结果，卸载后停止轮询和可见性刷新", async () => {
    vi.spyOn(document, "visibilityState", "get").mockReturnValue("visible");
    const first = pendingRead();
    const poll = pendingRead();
    const refresh = pendingRead();
    const last = pendingRead();
    const { rerender, unmount } = render(<ExternalApiCandidateBar />);
    await act(async () => first.resolve(candidate()));
    await act(async () => { vi.advanceTimersByTime(30_000); });
    expect(screen.getByText(candidate().summary_line)).toBeInTheDocument();
    act(() => { document.dispatchEvent(new Event("visibilitychange")); });
    rerender(<ExternalApiCandidateBar refreshKey={1} />);
    expect(getCandidate).toHaveBeenCalledTimes(2);
    await act(async () => poll.resolve(candidate()));
    expect(getCandidate).toHaveBeenCalledTimes(3);
    await act(async () => refresh.reject(new Error("刷新异常")));
    expect(screen.getByText(candidate().summary_line)).toBeInTheDocument();
    expect(screen.getByText("刷新异常")).toBeInTheDocument();
    await act(async () => { vi.advanceTimersByTime(30_000); });
    expect(getCandidate).toHaveBeenCalledTimes(4);
    expect(screen.getByText(candidate().summary_line)).toBeInTheDocument();
    expect(screen.getByText(/正在重试/)).toBeInTheDocument();
    unmount();
    await act(async () => {
      last.resolve(empty);
      document.dispatchEvent(new Event("visibilitychange"));
      vi.advanceTimersByTime(30_000);
    });
    expect(getCandidate).toHaveBeenCalledTimes(4);
  });
});

describe("ExternalApiCandidatePanel", () => {
  beforeEach(() => {
    getCandidate.mockReset();
    saveCandidate.mockReset();
    clearCredential.mockReset();
    clearCandidate.mockReset();
    checkCandidate.mockReset();
    activateFormal.mockReset();
    checkFormal.mockReset();
    setFormalEnabled.mockReset();
    revokeFormal.mockReset();
  });
  afterEach(() => { cleanup(); vi.restoreAllMocks(); });

  it("未配置时给出空状态，保存空白令牌不会发送 token", async () => {
    const empty = candidate({ configured: false, summary_line: "外部 API：未配置", credential_set: false, can_check: false, check_blocked_reason: "尚未配置候选连接" });
    getCandidate.mockResolvedValue(empty);
    saveCandidate.mockResolvedValue(candidate());
    const user = userEvent.setup();
    renderPanel();
    expect(await screen.findByText("外部 API：未配置")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "检查健康状态" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "配置候选连接" }));
    await user.type(screen.getByLabelText(/API 源站/), "https://api.example.test");
    await user.click(screen.getByRole("button", { name: "保存候选" }));
    await waitFor(() => expect(saveCandidate).toHaveBeenCalled());
    expect(saveCandidate.mock.calls[0][0]).not.toHaveProperty("token");
  });

  it("展示紧凑状态并可手动检查，只调用非内容检查接口", async () => {
    const initial = candidate();
    const checked = candidate({ last_check: { ...initial.last_check, result: "ok", result_label: "连接可用", transport_status: "available", transport_label: "连接可用", http_status: 200, message: "健康契约响应有效；未访问资源接口" } });
    getCandidate.mockResolvedValue(initial);
    checkCandidate.mockResolvedValue(checked);
    const user = userEvent.setup();
    renderPanel();
    expect(await screen.findByText("外部 API：候选／未验证／授权待确认")).toBeInTheDocument();
    const button = screen.getByRole("button", { name: "检查健康状态" });
    expect(button).toBeEnabled();
    await user.click(button);
    await waitFor(() => expect(checkCandidate).toHaveBeenCalledTimes(1));
    expect(await screen.findByText(/健康契约响应有效/)).toBeInTheDocument();
    expect(screen.getByText(/不参与调度、不计入可用来源/)).toBeInTheDocument();
    expect(getCandidate).toHaveBeenCalledTimes(1);
  });

  it("JavBus 契约使用连接检查入口，不改变候选隔离", async () => {
    const initial = candidate({
      health_contract: "javbus_api_v1",
      health_contract_label: "JavBus API 列表检查 v1（仅固定 /api/movies）",
      next_step: "可手动检查 JavBus API 列表接口（固定 /api/movies）",
    });
    getCandidate.mockResolvedValue(initial);
    checkCandidate.mockResolvedValue(candidate({ ...initial, last_check: { ...initial.last_check, result: "ok", result_label: "连接可用", transport_status: "available", transport_label: "连接可用", auth_status: "verified", auth_label: "鉴权已验证", http_status: 200, message: "JavBus API 列表响应有效（第 1 页，30 条）；未访问详情或磁力接口" } }));
    const user = userEvent.setup();
    renderPanel();
    expect(await screen.findByText("JavBus API 列表检查 v1（仅固定 /api/movies）")).toBeInTheDocument();
    const button = screen.getByRole("button", { name: "检查连接" });
    expect(button).toBeEnabled();
    await user.click(button);
    await waitFor(() => expect(checkCandidate).toHaveBeenCalledTimes(1));
    expect(await screen.findByText(/JavBus API 列表响应有效/)).toBeInTheDocument();
  });

  it("满足授权与连接条件时可显式确认创建默认停用的正式源", async () => {
    const ready = candidate({
      role: "authorized_metadata",
      authorization_status: "verified",
      authorization_scope: "仅用于本地最小化验证",
      authorization_evidence: "测试授权记录",
      health_contract: "javbus_api_v1",
      last_check: { ...candidate().last_check, result: "ok", result_label: "连接可用", auth_status: "verified", auth_label: "鉴权已验证", http_status: 200, message: "JavBus API 列表响应有效" },
    });
    getCandidate.mockResolvedValue(ready);
    const created = { ...ready, formal_sources: [{ id: 7, name: "JavBus API 正式源", kind: "javbus", kind_label: "JavBus API 正式源", enabled: false, origin: ready.origin, contract: "javbus_api_v1", auth_status: "verified", auth_label: "授权已确认", auth_scope: ready.authorization_scope, auth_evidence: ready.authorization_evidence, auth_verified_at: 1_800_000_000, credential_revision: 1, evidence_version: 1, connection: { result: "ok", label: "连接可用", at: 1_800_000_000, http_status: 200, message: "JavBus API 列表响应有效", credential_revision: 1 }, service_instance: "javbus-api", upstream_identity: null, enabled_at: null, max_pages: 1, max_details: 12, state: "disabled", state_label: "已停用", next_step: "确认后可启用正式源", can_check: true, can_enable: true, check_blocked_reason: null }] };
    activateFormal.mockResolvedValue({ candidate: created, formal: created.formal_sources[0] });
    const user = userEvent.setup();
    renderPanel();
    await user.click(await screen.findByRole("button", { name: "创建正式采集源" }));
    await user.click(screen.getByRole("checkbox"));
    await user.click(screen.getByRole("button", { name: "确认创建（默认停用）" }));
    await waitFor(() => expect(activateFormal).toHaveBeenCalledWith(expect.objectContaining({ confirm_authorization: true, max_pages: 1, max_details: 12 })));
    expect(await screen.findByText("JavBus API 正式源")).toBeInTheDocument();
  });

  it("正式源启用态可停用，撤销需逐源确认", async () => {
    const formal = { id: 7, name: "JavBus API 正式源", kind: "javbus" as const, kind_label: "JavBus API 正式源", enabled: true, origin: "https://api.example.test", contract: "javbus_api_v1", auth_status: "verified" as const, auth_label: "授权已确认", auth_scope: "仅用于本地最小化验证", auth_evidence: "测试授权记录", auth_verified_at: 1_800_000_000, credential_revision: 1, evidence_version: 1, connection: { result: "ok", label: "连接可用", at: 1_800_000_000, http_status: 200, message: "JavBus API 列表响应有效", credential_revision: 1 }, service_instance: "javbus-api", upstream_identity: null, enabled_at: 1_800_000_000, max_pages: 1, max_details: 12, state: "enabled" as const, state_label: "已启用", next_step: "可停用或撤销", can_check: true, can_enable: true, check_blocked_reason: null };
    const ready = candidate({ role: "authorized_metadata", authorization_status: "verified", authorization_scope: "仅用于本地最小化验证", authorization_evidence: "测试授权记录", health_contract: "javbus_api_v1", formal_sources: [formal] });
    getCandidate.mockResolvedValue(ready);
    const disabled = { ...ready, formal_sources: [{ ...formal, enabled: false, state: "disabled", state_label: "已停用", enabled_at: null }] };
    setFormalEnabled.mockResolvedValue({ candidate: disabled, formal: disabled.formal_sources[0] });
    revokeFormal.mockResolvedValue({ candidate: ready, formal });
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(true);
    const user = userEvent.setup();
    renderPanel();
    await user.click(await screen.findByRole("button", { name: "停用" }));
    await waitFor(() => expect(setFormalEnabled).toHaveBeenCalledWith(7, false));
    await user.click(screen.getByRole("button", { name: "撤销授权" }));
    await waitFor(() => expect(revokeFormal).toHaveBeenCalledWith(7, true));
    expect(confirm).toHaveBeenCalledTimes(2);
  });

  it("检查被阻止时按钮禁用并显示原因；清除凭据需确认", async () => {
    getCandidate.mockResolvedValue(candidate({ can_check: false, check_blocked_reason: "尚未设置访问令牌" }));
    clearCredential.mockResolvedValue(candidate({ credential_set: false }));
    const confirm = vi.spyOn(window, "confirm").mockReturnValueOnce(false).mockReturnValueOnce(true);
    const user = userEvent.setup();
    renderPanel();
    expect(await screen.findByText(/检查不可用：尚未设置访问令牌/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "检查健康状态" })).toBeDisabled();
    await user.click(screen.getByRole("button", { name: "编辑候选" }));
    await user.click(screen.getByRole("button", { name: "清除访问令牌" }));
    expect(clearCredential).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "清除访问令牌" }));
    await waitFor(() => expect(clearCredential).toHaveBeenCalledWith(true));
    expect(confirm).toHaveBeenCalledTimes(2);
  });
});

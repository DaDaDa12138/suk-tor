import { cleanup, render, screen, waitFor } from "@testing-library/react";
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

import { ExternalApiCandidatePanel } from "./ExternalApiCandidate";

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

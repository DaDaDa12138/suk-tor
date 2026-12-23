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

vi.mock("../api", () => ({
  api: {
    externalApiCandidate: (...args: unknown[]) => getCandidate(...args),
    saveExternalApiCandidate: (...args: unknown[]) => saveCandidate(...args),
    clearExternalApiCredential: (...args: unknown[]) => clearCredential(...args),
    clearExternalApiCandidate: (...args: unknown[]) => clearCandidate(...args),
    checkExternalApiCandidate: (...args: unknown[]) => checkCandidate(...args),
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

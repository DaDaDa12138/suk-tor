import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ToastHost } from "../ui";
import type { SmartOperation } from "../types";

const smartOperations = vi.fn();
const verifySmartOperation = vi.fn();

vi.mock("../api", () => ({
  api: {
    smartOperations: (...args: unknown[]) => smartOperations(...args),
    verifySmartOperation: (...args: unknown[]) => verifySmartOperation(...args),
  },
}));

import { SendHistory } from "./SendHistory";

const NOW = 1_800_000_000;
const HASH = "a".repeat(40);

function op(over: Partial<SmartOperation>): SmartOperation {
  return {
    request_id: "req-00000001",
    status: "sent",
    stage: "done",
    mode: "work",
    code_key: "ABC001",
    infohash: HASH,
    created_at: NOW - 60,
    updated_at: NOW,
    check_at: NOW,
    resolved_at: NOW,
    selected: {
      code: "ABC-001", code_key: "ABC001", infohash: HASH, source_id: 1,
      evidence_rev: "rev-a", source_name: "JavDB 主源", quality_label: "1080p",
      size_bytes: 5 * 1024 ** 3, seeders: 9, checked_at: NOW,
    },
    target: { savepath: "/downloads", category: "suk" },
    summary: { included: 3, excluded: 1, probed: 2, verified: 2, available: 1, unknown: 0, truncated: false, unprobed: 1, scope_total: 4 },
    ...over,
  };
}

describe("SendHistory", () => {
  beforeEach(() => {
    smartOperations.mockReset();
    verifySmartOperation.mockReset();
  });
  afterEach(cleanup);

  it("空状态是真实空记录且不伪造发送", async () => {
    smartOperations.mockResolvedValue({ ok: true, items: [], total: 0, limit: 20, offset: 0 });
    render(<ToastHost><SendHistory active /></ToastHost>);
    await waitFor(() => expect(screen.getByText("还没有发送记录")).toBeTruthy());
    expect(screen.getByText(/不会自动重发/)).toBeTruthy();
    expect(screen.getByText(/失败不会自动登记候补/)).toBeTruthy();
  });

  it("区分已发送、未确认与旧记录，只给精确 hash 操作", async () => {
    const onView = vi.fn();
    smartOperations.mockResolvedValue({
      ok: true, total: 3, limit: 20, offset: 0,
      items: [
        op({}),
        op({ request_id: "req-00000002", status: "uncertain", selected: { ...op({}).selected!, infohash: HASH } }),
        op({ request_id: "req-00000003", status: "not_sent", selected: undefined, infohash: "b".repeat(40) }),
      ],
    });
    render(<ToastHost><SendHistory active onViewQbit={onView} onGoFeed={() => {}} /></ToastHost>);
    await waitFor(() => expect(screen.getAllByText("ABC001").length).toBeGreaterThan(0));
    expect(screen.getAllByText("已送入 qB").length).toBeGreaterThan(0);
    expect(screen.getByText("未确认，请先核对 qB")).toBeTruthy();
    expect(screen.getAllByText("未提交到 qB").length).toBeGreaterThan(0);
    expect(screen.getByText(/没有保存选中版本/)).toBeTruthy();
    expect(screen.getAllByRole("button", { name: "查看 qB 任务" })).toHaveLength(1);
    expect(screen.getAllByRole("button", { name: "核对 qB" })).toHaveLength(1);
    await userEvent.click(screen.getByRole("button", { name: "查看 qB 任务" }));
    expect(onView).toHaveBeenCalledWith(HASH);
  });

  it("筛选时仍保留全局记录总数，不用筛选结果覆盖", async () => {
    const onTotal = vi.fn();
    smartOperations
      .mockResolvedValueOnce({ ok: true, total: 1, global_total: 26, limit: 20, offset: 0, items: [op({})] })
      .mockResolvedValueOnce({ ok: true, total: 0, global_total: 26, limit: 20, offset: 0, items: [] });
    render(<ToastHost><SendHistory active onTotal={onTotal} /></ToastHost>);
    await waitFor(() => expect(screen.getByText(/共 26 条/)).toBeTruthy());
    expect(onTotal).toHaveBeenLastCalledWith(26);
    await userEvent.type(screen.getByLabelText("按番号或请求编号搜索发送记录"), "ZZZ-999");
    await waitFor(() => expect(screen.getByText(/当前筛选 0 条 \/ 全部 26 条/)).toBeTruthy(), { timeout: 5000 });
    expect(onTotal).toHaveBeenLastCalledWith(26);
  });

  it("核对只调用只读 verify 并显示结果", async () => {
    smartOperations.mockResolvedValue({
      ok: true, total: 1, limit: 20, offset: 0,
      items: [op({ request_id: "req-00000004", status: "uncertain", resolved_at: null })],
    });
    verifySmartOperation.mockResolvedValue({
      ok: true, request_id: "req-00000004", infohash: HASH, checked_at: NOW, read_only: true,
      target_changed: false, status: "present",
    });
    render(<ToastHost><SendHistory active /></ToastHost>);
    await waitFor(() => expect(screen.getByRole("button", { name: "核对 qB" })).toBeTruthy());
    await userEvent.click(screen.getByRole("button", { name: "核对 qB" }));
    await waitFor(() => expect(verifySmartOperation).toHaveBeenCalledWith("req-00000004"));
    await waitFor(() => expect(screen.getAllByText(/qB 中已确认该精确版本/).length).toBeGreaterThan(0));
  });
});

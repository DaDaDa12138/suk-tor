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

  it("发送历史按 manual 请求编号精确传 request_ids，保留旧智能编号与番号搜索，并显示手动发送", async () => {
    const manualId = "manual-abc1234567890";
    smartOperations.mockResolvedValue({
      ok: true, total: 1, limit: 20, offset: 0,
      items: [op({ request_id: manualId, mode: "manual", status: "uncertain", selected: { ...op({}).selected!, infohash: HASH } })],
    });
    render(<ToastHost><SendHistory active /></ToastHost>);
    expect(await screen.findByText("手动发送")).toBeInTheDocument();
    const search = screen.getByLabelText("按番号或请求编号搜索发送记录");
    await userEvent.type(search, manualId);
    await waitFor(() => expect(smartOperations.mock.calls.some((c) => {
      const p = c[0] as { request_ids?: string };
      return p.request_ids === manualId;
    })).toBe(true), { timeout: 1500 });
    smartOperations.mockClear();
    await userEvent.clear(search);
    await userEvent.type(search, "sabcdef12345678");
    await waitFor(() => expect(smartOperations.mock.calls.some((c) => {
      const p = c[0] as { request_ids?: string };
      return p.request_ids === "sabcdef12345678";
    })).toBe(true), { timeout: 1500 });
    smartOperations.mockClear();
    await userEvent.clear(search);
    await userEvent.type(search, "abc-001");
    await waitFor(() => expect(smartOperations.mock.calls.some((c) => {
      const p = c[0] as { code_key?: string; request_ids?: string };
      return p.code_key === "ABC-001" && !p.request_ids;
    })).toBe(true), { timeout: 1500 });
  });

  it("持久化记录 result.fallback rate_limited 显示明确上游限流，不覆盖 no_magnet/直接错误/旧记录", async () => {
    const generic = "原来源没有合格候选，JavBus 兜底暂时不可用；未发送";
    smartOperations.mockResolvedValue({
      ok: true, total: 4, limit: 20, offset: 0,
      items: [
        op({
          request_id: "req-rate-magnet", code_key: "RATE001", status: "no_eligible",
          selected: undefined, error: generic,
          result: {
            ok: false, request_id: "req-rate-magnet", status: "no_eligible", error: generic,
            submit_disposition: "not_attempted",
            fallback_attempted: true, fallback_result: "rate_limited", fallback_reason: "rate_limited",
          },
        }),
        op({
          request_id: "req-rate-early", code_key: "RATE002", status: "no_eligible",
          selected: undefined, error: generic,
          result: {
            ok: false, request_id: "req-rate-early", status: "no_eligible", error: generic,
            submit_disposition: "not_attempted",
            fallback_attempted: true, fallback_result: "unavailable", fallback_reason: "rate_limited",
          },
        }),
        op({
          request_id: "req-no-magnet", code_key: "NOMAG001", status: "no_eligible",
          selected: undefined, error: "找到页面信息，但没有可核验的磁链/Hash；未发送",
          result: {
            ok: false, request_id: "req-no-magnet", status: "no_eligible",
            error: "找到页面信息，但没有可核验的磁链/Hash；未发送",
            fallback_result: "no_magnet", fallback_reason: "no_magnet",
          },
        }),
        op({
          request_id: "req-legacy", code_key: "LEGACY01", status: "no_eligible",
          selected: undefined, error: generic, result: null,
        }),
      ],
    });
    render(<ToastHost><SendHistory active /></ToastHost>);
    await waitFor(() => expect(document.querySelectorAll(".send-card")).toHaveLength(4));
    const cards = [...document.querySelectorAll(".send-card")];
    const card = (key: string) => cards.find((el) => el.getAttribute("aria-label")?.includes(key)) as HTMLElement;
    expect(card("RATE001").querySelector(".send-card-reason")?.textContent).toMatch(/上游.*限流/);
    expect(card("RATE002").querySelector(".send-card-reason")?.textContent).toMatch(/上游.*限流/);
    expect(card("NOMAG001").textContent).toContain("没有可核验的磁链");
    expect(card("NOMAG001").textContent).not.toMatch(/限流/);
    expect(card("LEGACY01").querySelector(".send-card-reason")?.textContent).toBe(generic);
  });

  it("展开详情在限流记录中隐藏旧通用候选说明，普通/无字段旧记录保留", async () => {
    const generic = "原来源没有合格候选，JavBus 兜底暂时不可用；未发送";
    const normalReason = "有限比较：已核验 2 / 候选 3";
    const candidateSummary = {
      unique_hashes: 1, included: 1, excluded: 2, probed: 1, verified: 1,
      available: 0, below: 1, unknown: 0, truncated: false, unprobed: 0,
      scope_total: 3, primary_reasons: { below: 1 },
    };
    smartOperations.mockResolvedValue({
      ok: true, total: 3, limit: 20, offset: 0,
      items: [
        op({
          request_id: "req-detail-rate", code_key: "RATED01", status: "no_eligible",
          selected: undefined, error: generic, summary: undefined,
          result: {
            ok: false, request_id: "req-detail-rate", status: "no_eligible", error: generic,
            submit_disposition: "not_attempted",
            fallback_attempted: true, fallback_result: "rate_limited", fallback_reason: "rate_limited",
            candidate_summary: { ...candidateSummary, reason: generic },
          },
        }),
        op({
          request_id: "req-detail-normal", code_key: "NORM01", status: "no_eligible",
          selected: undefined, error: "没有符合大小和来源要求的候选", summary: undefined,
          result: {
            ok: false, request_id: "req-detail-normal", status: "no_eligible",
            error: "没有符合大小和来源要求的候选",
            candidate_summary: { ...candidateSummary, reason: normalReason },
          },
        }),
        op({
          request_id: "req-detail-legacy", code_key: "LEG01", status: "no_eligible",
          selected: undefined, error: generic, result: null,
          summary: { ...candidateSummary, reason: "旧记录普通候选说明" },
        }),
      ],
    });
    render(<ToastHost><SendHistory active /></ToastHost>);
    await waitFor(() => expect(document.querySelectorAll(".send-card")).toHaveLength(3));
    const cards = [...document.querySelectorAll(".send-card")];
    const card = (key: string) => cards.find((el) => el.getAttribute("aria-label")?.includes(key)) as HTMLElement;
    const openDetail = async (key: string) => {
      await userEvent.click(card(key).querySelector("button[aria-expanded]") as HTMLElement);
      return card(key).querySelector(".send-summary") as HTMLElement;
    };

    expect(card("RATED01").querySelector(".send-card-reason")?.textContent).toMatch(/上游.*限流/);
    const rateSummary = await openDetail("RATED01");
    expect(rateSummary.textContent).not.toContain(generic);
    expect((card("RATED01").textContent?.match(/JavBus 上游限流/g) ?? []).length).toBe(1);
    expect(rateSummary.textContent).toContain("候选 1 个");
    expect(rateSummary.textContent).toContain("主要未入选原因");
    expect(rateSummary.textContent).toContain("below ×1");
    expect((await openDetail("NORM01")).textContent).toContain(normalReason);
    expect((await openDetail("LEG01")).textContent).toContain("旧记录普通候选说明");
  });
});

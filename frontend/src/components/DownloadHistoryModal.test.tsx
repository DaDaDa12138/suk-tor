import { render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

const downloadHistory = vi.fn();

vi.mock("../api", () => ({
  api: { downloadHistory: (...args: unknown[]) => downloadHistory(...args) },
}));

import { DownloadHistoryModal } from "./DownloadHistoryModal";

describe("DownloadHistoryModal", () => {
  beforeEach(() => {
    downloadHistory.mockReset();
  });

  it("展示只读台账记录：当前版本/仅台账 chip 与状态文案", async () => {
    downloadHistory.mockResolvedValue({
      ok: true,
      readonly: true,
      requested: { code_key: "ABC-001", infohash: "b".repeat(40) },
      ambiguous: false,
      count: 2,
      items: [
        {
          infohash: "b".repeat(40), status: "completed", added_at: 1_800_000_000, finished_at: 1_800_000_100,
          current: true, ledger_only: false, code: "ABC-001", code_key: "ABC-001", size_bytes: 5 * 1024 ** 3,
          source_id: 14, source_name: "JavBus 正式源",
        },
        {
          infohash: "c".repeat(40), status: "removed", added_at: 1_700_000_000, current: false,
          ledger_only: true, code: "ABC-001", code_key: "ABC-001",
        },
      ],
    });
    render(<DownloadHistoryModal codeKey="ABC-001" infohash={"b".repeat(40)} onClose={() => {}} />);
    expect(screen.getByText(/只读本地发送台账/)).toBeTruthy();
    await waitFor(() => expect(screen.getByText("已完成")).toBeTruthy());
    expect(screen.getByText("已从 qB 移除")).toBeTruthy();
    expect(screen.getAllByText(/当前版本/).length).toBeGreaterThan(0);
    expect(screen.getByText("仅台账")).toBeTruthy();
    expect(screen.getByText("JavBus 正式源")).toBeTruthy();
    expect(screen.getByText(/共 2 条本地历史记录/)).toBeTruthy();
    // 分组：当前版本 / 其他已核实版本 / 仅台账
    expect(screen.getByRole("heading", { name: /当前版本/ })).toBeTruthy();
    expect(screen.getByRole("heading", { name: /仅台账（版本未核实）/ })).toBeTruthy();
    expect(downloadHistory).toHaveBeenCalledWith({ code_key: "ABC-001", infohash: "b".repeat(40), limit: 50 });
  });

  it("歧义时显示「可能存在同番号历史」并只按原始 key 展示", async () => {
    downloadHistory.mockResolvedValue({
      ok: true, readonly: true, requested: { code_key: "XYZ-001", infohash: "" },
      ambiguous: true, count: 0, items: [],
    });
    render(<DownloadHistoryModal codeKey="XYZ-001" onClose={() => {}} />);
    await waitFor(() => expect(screen.getByText(/身份待核实：番号身份尚未核验/)).toBeTruthy());
    expect(screen.getByText(/没有找到这个版本或番号的下载历史/)).toBeTruthy();
  });

  it("读取失败显示错误", async () => {
    downloadHistory.mockRejectedValue(new Error("网络错误"));
    render(<DownloadHistoryModal codeKey="ABC-001" onClose={() => {}} />);
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("网络错误"));
  });
});

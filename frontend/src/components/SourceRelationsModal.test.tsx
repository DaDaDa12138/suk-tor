import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

const torrentRelations = vi.fn();

vi.mock("../api", () => ({
  api: { torrentRelations: (...args: unknown[]) => torrentRelations(...args) },
}));

import { SourceRelationsModal } from "./SourceRelationsModal";

const HASH = "a".repeat(40);

describe("SourceRelationsModal", () => {
  beforeEach(() => {
    torrentRelations.mockReset();
  });

  it("列出当前 hash 的来源关系，区分静态预检与实时做种", async () => {
    torrentRelations.mockResolvedValue({
      infohash: HASH,
      total: 2,
      limit: 20,
      offset: 0,
      evidence_basis: "static",
      items: [
        {
          source_id: 14,
          display_name: "JavBus 正式源",
          kind: "javbus",
          enabled: true,
          via: "owner",
          has_magnet: true,
          size_bytes: 12 * 1024 ** 3,
          evidence_status: "verified",
          can_send: true,
          selected: true,
          reason: "",
          needs_confirmation: true,
          first_at: 1_800_000_000,
        },
        {
          source_id: 2,
          display_name: "Real Life",
          kind: "javdb",
          enabled: false,
          via: "relation",
          has_magnet: false,
          size_bytes: 0,
          evidence_status: "unavailable",
          can_send: false,
          selected: false,
          reason: "该来源没有磁链",
        },
      ],
    });
    render(<SourceRelationsModal infohash={HASH} codeLabel="ABC-001" selectedSourceId={14} onClose={() => {}} />);
    await waitFor(() => expect(screen.getByText("JavBus 正式源")).toBeTruthy());
    expect(screen.getByText(/只列/)).toBeTruthy();
    expect(screen.getByText(/当前 hash/)).toBeTruthy();
    expect(screen.getByText(/不代表实时做种/)).toBeTruthy();
    expect(screen.getByText(/静态预检可发送（超过 10 GiB，需二次确认）/)).toBeTruthy();
    expect(screen.getAllByText(/静态证据，非实时做种/).length).toBe(2);
    expect(screen.getByText("该来源没有磁链")).toBeTruthy();
    expect(screen.getByText("停用")).toBeTruthy();
    expect(screen.getByText("当前选择")).toBeTruthy();
    expect(torrentRelations).toHaveBeenCalledWith(HASH, 14, 20, 0);
  });

  it("超过一页时显示分页并翻页", async () => {
    const first = Array.from({ length: 20 }, (_, i) => ({
      source_id: i + 1,
      display_name: `来源 ${i + 1}`,
      kind: "javbus",
      enabled: true,
      via: "relation",
      has_magnet: true,
      size_bytes: 2 * 1024 ** 3,
      evidence_status: "verified",
      can_send: false,
      selected: false,
      reason: "当前不可发送",
    }));
    torrentRelations.mockResolvedValueOnce({ infohash: HASH, total: 25, limit: 20, offset: 0, items: first });
    torrentRelations.mockResolvedValueOnce({ infohash: HASH, total: 25, limit: 20, offset: 20, items: first.slice(0, 5) });
    render(<SourceRelationsModal infohash={HASH} onClose={() => {}} />);
    await waitFor(() => expect(screen.getByText(/共 25 条/)).toBeTruthy());
    expect(screen.getByText(/第 1–20 条/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "下一页" }));
    await waitFor(() => expect(screen.getByText(/第 21–25 条/)).toBeTruthy());
    expect(torrentRelations).toHaveBeenLastCalledWith(HASH, undefined, 20, 20);
  });

  it("当前来源没有可发送候选时给出其他来源与只读版本入口", async () => {
    torrentRelations.mockResolvedValue({
      infohash: HASH,
      total: 1,
      limit: 20,
      offset: 0,
      items: [
        {
          source_id: 14,
          display_name: "JavBus 正式源",
          kind: "javbus",
          enabled: true,
          via: "owner",
          has_magnet: true,
          size_bytes: 2 * 1024 ** 3,
          evidence_status: "verified",
          can_send: false,
          selected: true,
          reason: "当前不可发送",
        },
      ],
    });
    const openVersions = vi.fn();
    render(
      <SourceRelationsModal
        infohash={HASH}
        selectedSourceId={14}
        sources={[
          { id: 14, name: "JavBus 正式源", kind: "javbus", enabled: true } as never,
          { id: 2, name: "Real Life", kind: "javdb", enabled: true } as never,
          { id: 9, name: "已停用源", kind: "javdb", enabled: false } as never,
        ]}
        onClose={() => {}}
        onOpenVersions={openVersions}
      />,
    );
    await waitFor(() => expect(screen.getByText(/没有静态预检可发送的候选/)).toBeTruthy());
    expect(screen.getByText(/已启用的其它来源：Real Life/)).toBeTruthy();
    expect(screen.queryByText(/已停用源/)).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "查看其他来源版本（只读）" }));
    expect(openVersions).toHaveBeenCalledTimes(1);
  });

  it("读取失败显示错误并可关闭提示", async () => {
    torrentRelations.mockRejectedValue(new Error("网络错误"));
    render(<SourceRelationsModal infohash={HASH} onClose={() => {}} />);
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("网络错误"));
    fireEvent.click(screen.getByRole("button", { name: "关闭提示" }));
    expect(screen.queryByRole("alert")).toBeNull();
  });
  it("关系表包在横向滚动容器里（窄屏 4 列不裁切）", async () => {
    torrentRelations.mockResolvedValue({
      infohash: HASH,
      total: 1,
      limit: 20,
      offset: 0,
      evidence_basis: "static",
      items: [
        {
          source_id: 14,
          display_name: "JavBus 正式源",
          kind: "javbus",
          enabled: true,
          via: "owner",
          has_magnet: true,
          size_bytes: 3 * 1024 ** 3,
          evidence_status: "verified",
          can_send: true,
          selected: true,
          reason: "",
          needs_confirmation: false,
        },
      ],
    });
    render(<SourceRelationsModal infohash={HASH} codeLabel="ABC-001" selectedSourceId={14} onClose={() => {}} />);
    await waitFor(() => expect(document.querySelector(".source-relations-table")).toBeTruthy());
    const table = document.querySelector(".source-relations-table");
    expect(table?.parentElement?.className).toContain("dh-table-wrap");
    expect(screen.getByText(/左右滑动查看全部列/)).toBeTruthy();
  });
});

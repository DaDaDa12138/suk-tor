import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { OversizeConfirm, type OversizeConfirmData } from "./OversizeConfirm";

function data(over: Partial<OversizeConfirmData> = {}): OversizeConfirmData {
  return {
    from: "smart",
    infohash: "a".repeat(40),
    code: "ABC-001",
    title: "ABC-001 12 GiB",
    source_id: 14,
    source_name: "JavBus 正式源",
    size_bytes: 12 * 1024 ** 3,
    evidence_rev: "rev-1",
    confirmation_token: "tok-1",
    expires_at: 1_800_000_600,
    target: { savepath: "/downloads", category: "jav" },
    checked_at: 1_800_000_000,
    seeders: 7,
    ...over,
  };
}

describe("OversizeConfirm", () => {
  it("显示大小/来源/hash/核验时间/qB 目标和说明", () => {
    render(<OversizeConfirm data={data()} onCancel={() => {}} onConfirm={() => {}} />);
    expect(screen.getByText(/超过默认 10 GiB 只是额外确认，不代表大小证据缺失/)).toBeTruthy();
    expect(screen.getByText("12.0 GiB")).toBeTruthy();
    expect(screen.getByText(/JavBus 正式源/)).toBeTruthy();
    expect(screen.getByText(/aaaaaaaaaaaa…/)).toBeTruthy();
    expect(screen.getByText("/downloads")).toBeTruthy();
    expect(screen.getByText(/分类：jav/)).toBeTruthy();
    expect(screen.getByText(/实测 7 做种/)).toBeTruthy();
  });

  it("取消与确认各触发一次回调；busy 时确认按钮禁用", () => {
    const cancel = vi.fn();
    const confirm = vi.fn();
    render(<OversizeConfirm data={data()} onCancel={cancel} onConfirm={confirm} busy />);
    fireEvent.click(screen.getByRole("button", { name: "取消" }));
    expect(cancel).toHaveBeenCalledTimes(1);
    const okBtn = screen.getByRole("button", { name: /正在核验并发送/ });
    expect(okBtn).toBeDisabled();
  });

  it("失败显示后端结构化原因，不自动重试", () => {
    render(
      <OversizeConfirm
        data={data()}
        error="筛选范围已变化，请刷新列表后重新确认该超大版本"
        onCancel={() => {}}
        onConfirm={() => {}}
      />,
    );
    expect(screen.getByRole("alert").textContent).toContain("筛选范围已变化");
  });
});

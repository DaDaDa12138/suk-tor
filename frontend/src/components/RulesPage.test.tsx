import { act, cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ToastHost } from "../ui";
import type { Rule } from "../types";

const rules = vi.fn();
const scanRules = vi.fn();
const updateRule = vi.fn();
const deleteRule = vi.fn();
const previewRule = vi.fn();
const createRule = vi.fn();

vi.mock("../api", () => ({
  api: {
    rules: (...args: unknown[]) => rules(...args),
    scanRules: (...args: unknown[]) => scanRules(...args),
    updateRule: (...args: unknown[]) => updateRule(...args),
    deleteRule: (...args: unknown[]) => deleteRule(...args),
    previewRule: (...args: unknown[]) => previewRule(...args),
    createRule: (...args: unknown[]) => createRule(...args),
  },
}));

import { RulesPage } from "./RulesPage";

function rule(name: string): Rule {
  return {
    id: 1,
    name,
    pattern: "SIRO",
    exclude: "",
    min_size: 0,
    max_size: 0,
    min_seeders: 0,
    want_tags: "",
    exclude_tags: "",
    want_maker: "",
    min_score: 0,
    min_votes: 0,
    max_per_run: 3,
    category: "suk",
    savepath: "",
    tags: "",
    start_paused: null,
    enabled: true,
    dry_run: false,
    last_match: null,
  } as unknown as Rule;
}

function renderPage() {
  return render(
    <ToastHost>
      <RulesPage />
    </ToastHost>,
  );
}

describe("RulesPage 加载与轮询错误处理", () => {
  beforeEach(() => {
    rules.mockReset();
    vi.useRealTimers();
  });
  afterEach(() => {
    cleanup();
    vi.useRealTimers();
  });

  it("首次加载失败显示持久错误与重试，不伪装成空规则库", async () => {
    const user = userEvent.setup();
    rules
      .mockRejectedValueOnce(new Error("合成读取失败"))
      .mockResolvedValueOnce({ items: [], hits: [] });
    renderPage();
    expect(await screen.findByRole("alert")).toHaveTextContent("读取规则失败：合成读取失败");
    expect(screen.queryByText(/还没有规则/)).toBeNull();
    await user.click(screen.getByRole("button", { name: "重试" }));
    expect(await screen.findByText(/还没有规则/)).toBeInTheDocument();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("轮询失败保留已有规则与命中，重试成功后清除错误", async () => {
    vi.useFakeTimers();
    rules
      .mockResolvedValueOnce({ items: [rule("已有规则")], hits: [] })
      .mockRejectedValueOnce(new Error("轮询失败"))
      .mockResolvedValueOnce({ items: [rule("已有规则")], hits: [] });
    renderPage();
    await act(async () => { await Promise.resolve(); await Promise.resolve(); });
    expect(screen.getByText("已有规则")).toBeInTheDocument();

    await act(async () => { vi.advanceTimersByTime(20_000); await Promise.resolve(); await Promise.resolve(); });
    expect(screen.getByRole("alert")).toHaveTextContent("读取规则失败：轮询失败");
    expect(screen.getByText("已有规则")).toBeInTheDocument();

    await act(async () => {
      screen.getByRole("button", { name: "重试" }).click();
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.getByText("已有规则")).toBeInTheDocument();
  });

  it("较早轮询的迟到响应不覆盖较新的轮询结果", async () => {
    vi.useFakeTimers();
    let resolveOld: (value: unknown) => void = () => undefined;
    rules
      .mockResolvedValueOnce({ items: [rule("已有规则")], hits: [] })
      .mockImplementationOnce(() => new Promise((resolve) => { resolveOld = resolve; }))
      .mockResolvedValueOnce({ items: [rule("新规则")], hits: [] });
    renderPage();
    await act(async () => { await Promise.resolve(); await Promise.resolve(); });
    expect(screen.getByText("已有规则")).toBeInTheDocument();

    await act(async () => { vi.advanceTimersByTime(20_000); await Promise.resolve(); });
    await act(async () => { vi.advanceTimersByTime(20_000); await Promise.resolve(); await Promise.resolve(); });
    expect(screen.getByText("新规则")).toBeInTheDocument();

    await act(async () => {
      resolveOld({ items: [rule("旧规则")], hits: [] });
      await Promise.resolve();
    });
    expect(screen.getByText("新规则")).toBeInTheDocument();
    expect(screen.queryByText("旧规则")).toBeNull();
  });
});

import { act, cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ToastHost } from "../ui";
import { dateTime } from "../format";
import type { SourceHealthItem, SourceHealthSnapshot } from "../types";

const sourceHealth = vi.fn();
const retrySource = vi.fn();

vi.mock("../api", () => ({
  api: {
    sourceHealth: (...args: unknown[]) => sourceHealth(...args),
    retrySource: (...args: unknown[]) => retrySource(...args),
  },
}));

import { SourceHealthPanel } from "./SourceHealthPanel";

const NOW = 1_800_000_000;

function item(over: Partial<SourceHealthItem>): SourceHealthItem {
  return {
    id: 1,
    name: "Nyaa 主源",
    kind: "nyaa",
    kind_label: "Nyaa",
    enabled: true,
    status: "ok_empty",
    status_label: "正常但无新结果",
    last_attempt_at: NOW,
    last_ok_at: NOW,
    last_result: "ok",
    last_count: 40,
    last_new: 0,
    last_error: null,
    last_advice: null,
    next_run_at: NOW + 600,
    rate_limit_remaining: 0,
    backoff_remaining: 0,
    retry_allowed: true,
    retry_reason: null,
    retry_after: 0,
    ...over,
  };
}

function snapshot(items: SourceHealthItem[]): SourceHealthSnapshot {
  const counts: Record<string, number> = {};
  for (const row of items) counts[row.status] = (counts[row.status] ?? 0) + 1;
  return {
    generated_at: NOW,
    items,
    summary: {
      total: items.length,
      enabled: items.filter((row) => row.enabled).length,
      healthy: (counts.ok ?? 0) + (counts.ok_empty ?? 0),
      attention: (counts.failed ?? 0) + (counts.rate_limited ?? 0) + (counts.unknown ?? 0),
      counts,
    },
    worker: {
      alive: true,
      tick_age: 12,
      last_run: NOW - 10,
      next_run_at: NOW + 600,
      backoff_remaining: 0,
      backoff_until: null,
      running_source_id: null,
      running_source_name: null,
      running_since: null,
      retrying: false,
      error: null,
    },
  };
}

const base = snapshot([
  item({}),
  item({
    id: 2,
    name: "JavDB 有码",
    kind: "javdb",
    kind_label: "JavDB",
    status: "rate_limited",
    status_label: "被限流或退避",
    last_attempt_at: NOW - 30,
    last_ok_at: NOW - 3600,
    last_result: "failed",
    last_count: 0,
    last_new: 1,
    last_error: "429 Too Many Requests",
    last_advice: "请求过于频繁，请等待退避结束后再试。",
    rate_limit_remaining: 600,
    retry_allowed: false,
    retry_reason: "JavDB 刷新间隔未到，约 600 秒后再试",
    retry_after: 600,
  }),
  item({
    id: 3,
    name: "新订阅源",
    status: "never",
    status_label: "尚未运行",
    last_attempt_at: null,
    last_ok_at: null,
    last_result: null,
    last_count: null,
    last_new: null,
  }),
  item({
    id: 4,
    name: "已停用源",
    enabled: false,
    status: "disabled",
    status_label: "已禁用",
    last_attempt_at: NOW - 7200,
    last_ok_at: null,
    last_result: null,
    last_count: null,
    last_new: null,
    next_run_at: null,
    retry_allowed: false,
    retry_reason: "源已禁用，请先在设置页启用",
  }),
]);

function renderPanel() {
  return render(
    <ToastHost>
      <SourceHealthPanel onClose={() => undefined} />
    </ToastHost>,
  );
}

describe("SourceHealthPanel", () => {
  beforeEach(() => {
    sourceHealth.mockReset().mockResolvedValue(base);
    retrySource.mockReset();
  });

  afterEach(() => {
    cleanup();
    vi.useRealTimers();
    Object.defineProperty(document, "visibilityState", { configurable: true, get: () => "visible" });
  });

  it("展示版本证据质量汇总与最近自然轮次，缺失显示尚无记录", async () => {
    const snap = snapshot([
      item({
        last_stats: { quality_unknown: 2, quality_conflict: 1, size_conflict: 0 },
        latest_round: { at: NOW - 10, ok: true, stats: { works_scanned: 10, details_attempted: 2, details_success: 2, pending_total: 5 } } as never,
      }),
    ]);
    snap.summary.evidence = {
      quality_unknown: { sum: 2, participants: 1 },
      quality_conflict: { sum: 1, participants: 1 },
    };
    sourceHealth.mockResolvedValue(snap);
    const { container } = render(<ToastHost><SourceHealthPanel onClose={() => {}} /></ToastHost>);
    await waitFor(() => expect(screen.getByText("版本证据质量（各源最近一轮合计）")).toBeTruthy());
    expect(screen.getByText("2（1 个源记录）")).toBeTruthy();
    expect(screen.getByText("1（1 个源记录）")).toBeTruthy();
    expect(screen.getByText(/最近自然轮次/)).toBeTruthy();
    expect(container.textContent).toContain("清晰度未知 2");
    expect(container.textContent).toContain("清晰度冲突 1");
  });

  it("展示各源状态、缺失数据和失败原因与建议", async () => {
    renderPanel();
    expect(await screen.findByText("Nyaa 主源")).toBeInTheDocument();

    const ok = screen.getByRole("article", { name: "Nyaa 主源 采集状态" });
    expect(within(ok).getByText("正常但无新结果")).toBeInTheDocument();
    expect(within(ok).getByText("0 条")).toBeInTheDocument();
    expect(within(ok).getByText("40 条")).toBeInTheDocument();

    const limited = screen.getByRole("article", { name: "JavDB 有码 采集状态" });
    expect(within(limited).getByText("被限流或退避")).toBeInTheDocument();
    expect(within(limited).getByText("429 Too Many Requests")).toBeInTheDocument();
    expect(within(limited).getByText("请求过于频繁，请等待退避结束后再试。")).toBeInTheDocument();
    expect(within(limited).getByText("限流等待")).toBeInTheDocument();
    const limitedBtn = within(limited).getByRole("button", { name: "立即检查" });
    expect(limitedBtn).toBeDisabled();
    expect(limitedBtn).toHaveAttribute("title", "JavDB 刷新间隔未到，约 600 秒后再试");

    const never = screen.getByRole("article", { name: "新订阅源 采集状态" });
    expect(within(never).getAllByText("尚未运行")).toHaveLength(2);
    expect(within(never).getByText("尚无成功记录")).toBeInTheDocument();
    expect(within(never).getAllByText("尚无记录")).toHaveLength(3);

    const disabled = screen.getByRole("article", { name: "已停用源 采集状态" });
    expect(within(disabled).getByRole("button", { name: "立即检查" })).toBeDisabled();
    expect(within(disabled).getByText("源已禁用，请先在设置页启用")).toBeInTheDocument();
    expect(within(disabled).getAllByText("已禁用")).toHaveLength(2);
  });

  it("只读失败时保留上次成功数据和获取时间", async () => {
    const user = userEvent.setup();
    sourceHealth.mockReset();
    sourceHealth.mockResolvedValueOnce(base).mockRejectedValueOnce(new Error("network down"));
    renderPanel();
    expect(await screen.findByText("Nyaa 主源")).toBeInTheDocument();
    expect(document.querySelector(".src-health-meta")?.textContent).toContain(`状态获取于 ${dateTime(NOW)}`);

    await user.click(screen.getByRole("button", { name: "刷新" }));
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("network down");
    expect(alert).toHaveTextContent("下方保留上次成功获取的数据");
    expect(screen.getByText("Nyaa 主源")).toBeInTheDocument();
    expect(document.querySelector(".src-health-meta")?.textContent).toContain(`状态获取于 ${dateTime(NOW)}`);
  });

  it("自动刷新只在页面可见时发起，且一次只发一个请求", async () => {
    vi.useFakeTimers();
    let visible = "hidden";
    Object.defineProperty(document, "visibilityState", { configurable: true, get: () => visible });
    renderPanel();
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(sourceHealth).toHaveBeenCalledTimes(1);

    await act(async () => {
      vi.advanceTimersByTime(60_000);
      await Promise.resolve();
    });
    expect(sourceHealth).toHaveBeenCalledTimes(1);

    visible = "visible";
    await act(async () => {
      document.dispatchEvent(new Event("visibilitychange"));
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(sourceHealth).toHaveBeenCalledTimes(2);

    await act(async () => {
      vi.advanceTimersByTime(30_000);
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(sourceHealth).toHaveBeenCalledTimes(3);
  });

  it("立即检查提交一次，完成后提示新增数量", async () => {
    const user = userEvent.setup();
    const updated = snapshot([
      item({
        status: "ok",
        status_label: "正常",
        last_attempt_at: NOW + 5,
        last_ok_at: NOW + 5,
        last_new: 3,
        last_count: 43,
        next_run_at: NOW + 605,
      }),
      ...base.items.slice(1),
    ]);
    sourceHealth.mockReset();
    sourceHealth.mockResolvedValueOnce(base).mockResolvedValue(updated);
    retrySource.mockResolvedValue({ ok: true, started: true, source_id: 1, name: "Nyaa 主源" });
    renderPanel();

    const article = await screen.findByRole("article", { name: "Nyaa 主源 采集状态" });
    await user.click(within(article).getByRole("button", { name: "立即检查" }));
    expect(retrySource).toHaveBeenCalledTimes(1);
    expect(retrySource).toHaveBeenCalledWith(1);
    expect(await screen.findByText("「Nyaa 主源」检查完成，新增 3 条")).toBeInTheDocument();
    await waitFor(() => expect(within(article).getByText("正常")).toBeInTheDocument());
  });

  it("提交中禁用按钮，重复点击不会重复提交", async () => {
    const user = userEvent.setup();
    let resolveRetry: (value: { ok: boolean; started: boolean }) => void = () => undefined;
    retrySource.mockImplementation(
      () =>
        new Promise((resolve) => {
          resolveRetry = resolve;
        }),
    );
    renderPanel();
    const article = await screen.findByRole("article", { name: "Nyaa 主源 采集状态" });
    const btn = within(article).getByRole("button", { name: "立即检查" });
    await user.click(btn);
    const pending = await within(article).findByRole("button", { name: "提交中…" });
    expect(pending).toBeDisabled();
    await user.click(pending);
    expect(retrySource).toHaveBeenCalledTimes(1);
    await act(async () => {
      resolveRetry({ ok: true, started: true });
      await Promise.resolve();
      await Promise.resolve();
    });
  });

  it("展示最近一轮版本与详情统计，缺失指标显示破折号而非 0", async () => {
    sourceHealth.mockResolvedValue(
      snapshot([
        item({
          last_stats: {
            lists_scanned: 1,
            works_scanned: 12,
            details_planned: 8,
            details_success: 6,
            details_failed: 1,
            details_empty: 1,
            magnets_parsed: 9,
            versions_new: 3,
            out_of_range: 2,
            known_rechecks: 4,
          },
        }),
      ]),
    );
    renderPanel();
    const details = await screen.findByText("采集详情：版本证据与最近轮次");
    await userEvent.setup().click(details);
    expect(screen.getByText("计划详情")).toBeInTheDocument();
    expect(screen.getByText("8")).toBeInTheDocument();
    expect(screen.getByText("已知番号复检")).toBeInTheDocument();
    expect(screen.getByText("冷却跳过")).toBeInTheDocument();
    expect(screen.getAllByText("—").length).toBeGreaterThan(0);
  });
});

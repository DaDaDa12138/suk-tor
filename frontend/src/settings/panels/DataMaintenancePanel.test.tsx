import { act, cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { MaintenanceOverview } from "../../types";

const maintenanceOverview = vi.fn();

vi.mock("../../api", () => ({
  appPath: (search = "") => { const u = new URL(String(search || "").startsWith("?") ? String(search) : `?${search}`, document.baseURI); return `${u.pathname}${u.search}${u.hash}`; },
  api: {
    maintenanceOverview: (...args: unknown[]) => maintenanceOverview(...args),
  },
}));

import { DataMaintenancePanel } from "./DataMaintenancePanel";

const NOW = 1_800_000_000;

function overview(over: Partial<MaintenanceOverview> = {}): MaintenanceOverview {
  return {
    generated_at: NOW,
    usage: {
      available: true,
      complete: false,
      truncated: false,
      skipped_links: 1,
      skipped_mounts: 0,
      total_bytes: 3072,
      total_files: 3,
      categories: [
        { key: "database", label: "数据库", bytes: 1024, files: 1 },
        { key: "covers", label: "封面", bytes: 2048, files: 2 },
        { key: "logs", label: "日志", bytes: 0, files: 0 },
      ],
      note: "仅统计应用数据目录；不跟随符号链接、不跨挂载点。",
    },
    records: { available: true, rows: 100, with_cover: 80 },
    backups: {
      available: true,
      count: 1,
      total_bytes: 4096,
      latest: { at: NOW - 3600, bytes: 4096, media: false },
      last_recorded_at: NOW - 3600,
      keep: 7,
      hours: 24,
      note: "只列出备份时间、体积与是否含媒体，不返回文件名或路径",
    },
    restore_points: {
      available: false,
      managed: "external",
      latest: null,
      note: "宿主恢复点由部署流程在数据目录外管理，应用不读取、不枚举",
    },
    integrity: {
      status: "unknown",
      checked_at: null,
      ok: null,
      source: null,
      note: "尚无持久化的完整性校验记录（未验证，不代表数据库损坏）",
    },
    translation: {
      available: true,
      total: 100,
      complete: 88,
      ok: 80,
      not_needed: 8,
      remaining: 12,
      pending: 12,
      stale: 0,
      failed: 0,
      giveup: 0,
      coverage_pct: 88,
      source_count: 3,
      worker_alive: true,
      queued: 12,
      paused: false,
      pause_reason: null,
      paused_until: null,
      provider: "oneshot",
      provider_label: "DeepL 免密钥（直连）",
      provider_state: "可用",
      provider_cooling: [],
      last_attempt_at: NOW - 120,
    },
    deferred: {
      available: true,
      total: 167,
      review_required: 94,
      authorized_waiting: 0,
      due: 0,
      sent: 63,
      expired: 10,
      cancelled: 0,
      worker_alive: true,
    },
    limits: { max_entries: 120000, max_depth: 8, cache_ttl_sec: 30 },
    cache: {
      ttl_sec: 30,
      age_sec: 4,
      ttl_remaining_sec: 26,
      hit: true,
      refresh_requested: false,
      refresh_blocked: false,
      version: 3,
      data_as_of: NOW,
    },
    ...over,
  };
}

afterEach(() => {
  cleanup();
  maintenanceOverview.mockReset();
});

describe("DataMaintenancePanel", () => {
  it("展示只读总览并链接翻译设置与候补", async () => {
    maintenanceOverview.mockResolvedValueOnce(overview());
    const onOpenTranslation = vi.fn();
    render(<DataMaintenancePanel onOpenTranslation={onOpenTranslation} />);
    await screen.findByText("数据目录用量");
    expect(maintenanceOverview).toHaveBeenCalledWith(false);
    expect(screen.getByText("3.0 KiB")).toBeTruthy();
    expect(screen.getByText("跳过 1 个符号链接。", { exact: false })).toBeTruthy();
    expect(screen.getByText("1 份备份")).toBeTruthy();
    expect(screen.getByText("未验证")).toBeTruthy();
    expect(screen.getByText("88.0%")).toBeTruthy();
    expect(screen.getByText("88 / 100 条已翻译")).toBeTruthy();
    expect(screen.getByText("94")).toBeTruthy();
    expect(screen.getByText("运行中，排队 12")).toBeTruthy();
    expect(screen.getByText("80 / 8")).toBeTruthy();
    expect(screen.getByText("DeepL 免密钥（直连） · 可用")).toBeTruthy();
    expect(screen.getByRole("link", { name: "打开下载任务（Suk 待发送）" }).getAttribute("href")).toBe(
      "/?tab=downloads",
    );
    await userEvent.setup().click(screen.getByRole("button", { name: "打开翻译设置" }));
    expect(onOpenTranslation).toHaveBeenCalledTimes(1);
  });

  it("手动刷新命中缓存时说明未重新扫描", async () => {
    maintenanceOverview
      .mockResolvedValueOnce(overview())
      .mockResolvedValueOnce(
        overview({
          cache: {
            ttl_sec: 30,
            age_sec: 6,
            ttl_remaining_sec: 24,
            hit: true,
            refresh_requested: true,
            refresh_blocked: true,
            version: 3,
            data_as_of: NOW,
          },
        }),
      );
    render(<DataMaintenancePanel />);
    await screen.findByText("数据目录用量");
    await userEvent.setup().click(screen.getByRole("button", { name: "刷新总览" }));
    await waitFor(() => expect(maintenanceOverview).toHaveBeenLastCalledWith(true));
    expect(await screen.findByText(/缓存仍在 24 秒有效期内，未重新扫描/)).toBeTruthy();
  });

  it("读取失败时显示错误且不编造数字", async () => {
    maintenanceOverview.mockRejectedValueOnce(new Error("网络不可用"));
    render(<DataMaintenancePanel />);
    expect(await screen.findByText(/读取总览失败：网络不可用/)).toBeTruthy();
    expect(screen.queryByText("数据目录用量")).toBeNull();
  });

  it("迟到的自动轮询响应不覆盖较新的手动刷新数据", async () => {
    const user = userEvent.setup();
    let resolveFirst: (value: MaintenanceOverview) => void = () => undefined;
    let resolveSecond: (value: MaintenanceOverview) => void = () => undefined;
    maintenanceOverview
      .mockImplementationOnce(() => new Promise((resolve) => { resolveFirst = resolve; }))
      .mockImplementationOnce(() => new Promise((resolve) => { resolveSecond = resolve; }));
    render(<DataMaintenancePanel />);
    await waitFor(() => expect(maintenanceOverview).toHaveBeenCalledTimes(1));
    await user.click(screen.getByRole("button", { name: "刷新总览" }));
    await waitFor(() => expect(maintenanceOverview).toHaveBeenCalledTimes(2));
    expect(maintenanceOverview).toHaveBeenNthCalledWith(2, true);
    expect(screen.getByRole("button", { name: "读取中…" })).toBeDisabled();

    const fresh = overview({
      generated_at: NOW + 10,
      usage: {
        ...overview().usage,
        total_bytes: 2048,
        total_files: 2,
        categories: [{ key: "database", label: "数据库", bytes: 2048, files: 2 }],
      },
    });
    await act(async () => { resolveSecond(fresh); await Promise.resolve(); });
    expect((await screen.findAllByText("2.0 KiB")).length).toBeGreaterThan(0);
    expect(screen.getByRole("button", { name: "刷新总览" })).toBeEnabled();

    await act(async () => { resolveFirst(overview()); await Promise.resolve(); });
    expect((await screen.findAllByText("2.0 KiB")).length).toBeGreaterThan(0);
    expect(screen.queryAllByText("3.0 KiB")).toHaveLength(0);
  });

  it("迟到的旧轮询失败不覆盖新成功结果和错误状态", async () => {
    const user = userEvent.setup();
    let rejectFirst: (err: Error) => void = () => undefined;
    let resolveSecond: (value: MaintenanceOverview) => void = () => undefined;
    maintenanceOverview
      .mockImplementationOnce(() => new Promise((_resolve, reject) => { rejectFirst = reject; }))
      .mockImplementationOnce(() => new Promise((resolve) => { resolveSecond = resolve; }));
    render(<DataMaintenancePanel />);
    await waitFor(() => expect(maintenanceOverview).toHaveBeenCalledTimes(1));
    await user.click(screen.getByRole("button", { name: "刷新总览" }));
    await waitFor(() => expect(maintenanceOverview).toHaveBeenCalledTimes(2));

    const fresh = overview({
      usage: { ...overview().usage, total_bytes: 2048, total_files: 2, categories: [{ key: "database", label: "数据库", bytes: 2048, files: 2 }] },
    });
    await act(async () => { resolveSecond(fresh); await Promise.resolve(); });
    expect((await screen.findAllByText("2.0 KiB")).length).toBeGreaterThan(0);

    await act(async () => { rejectFirst(new Error("旧自动请求失败")); await Promise.resolve(); });
    expect((await screen.findAllByText("2.0 KiB")).length).toBeGreaterThan(0);
    expect(screen.queryByText(/读取总览失败/)).toBeNull();
    expect(screen.getByRole("button", { name: "刷新总览" })).toBeEnabled();
  });

  it("最新手动刷新失败时保留上次成功数据显示并清除忙碌态", async () => {
    const user = userEvent.setup();
    maintenanceOverview
      .mockResolvedValueOnce(overview())
      .mockRejectedValueOnce(new Error("最新刷新失败"));
    render(<DataMaintenancePanel />);
    expect((await screen.findAllByText("3.0 KiB")).length).toBeGreaterThan(0);
    await user.click(screen.getByRole("button", { name: "刷新总览" }));
    expect(await screen.findByText(/读取总览失败：最新刷新失败/)).toBeInTheDocument();
    expect((await screen.findAllByText("3.0 KiB")).length).toBeGreaterThan(0);
    expect(screen.getByText(/当前显示 .* 的上次成功数据/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "刷新总览" })).toBeEnabled();
  });
});

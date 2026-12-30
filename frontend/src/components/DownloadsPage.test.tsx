import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ToastHost } from "../ui";
import type { DeferredItem, DeferredResponse, DeferredStats, DownloadItem } from "../types";

const downloads = vi.fn();
const deferred = vi.fn();
const bulkDownload = vi.fn();
const retryDeferred = vi.fn();
const torrent = vi.fn();
const cancelDeferred = vi.fn();
const workPreview = vi.fn();
const workConfirm = vi.fn();
const archiveDeferred = vi.fn();
const restoreDeferred = vi.fn();
const stop = vi.fn();
const start = vi.fn();
const remove = vi.fn();
const setLimit = vi.fn();
const filterTask = vi.fn();
const filterAll = vi.fn();

vi.mock("../api", () => ({
  asset: (path: string) => path,
  api: {
    downloads: (...args: unknown[]) => downloads(...args),
    deferred: (...args: unknown[]) => deferred(...args),
    bulkDownload: (...args: unknown[]) => bulkDownload(...args),
    retryDeferred: (...args: unknown[]) => retryDeferred(...args),
    torrent: (...args: unknown[]) => torrent(...args),
    cancelDeferred: (...args: unknown[]) => cancelDeferred(...args),
    workPreview: (...args: unknown[]) => workPreview(...args),
    workConfirm: (...args: unknown[]) => workConfirm(...args),
    archiveDeferred: (...args: unknown[]) => archiveDeferred(...args),
    restoreDeferred: (...args: unknown[]) => restoreDeferred(...args),
    stop: (...args: unknown[]) => stop(...args),
    start: (...args: unknown[]) => start(...args),
    remove: (...args: unknown[]) => remove(...args),
    setLimit: (...args: unknown[]) => setLimit(...args),
    filterTask: (...args: unknown[]) => filterTask(...args),
    filterAll: (...args: unknown[]) => filterAll(...args),
  },
}));

import { DownloadsPage } from "./DownloadsPage";

const NOW = 1_800_000_000;
const HASH_A = "a".repeat(40);
const HASH_B = "b".repeat(40);
const HASH_C = "c".repeat(40);
const HASH_D = "d".repeat(40);

function live(over: Partial<DownloadItem>): DownloadItem {
  return {
    infohash: HASH_A,
    name: "Alpha 下载",
    code: "ABC-001",
    state: "downloading",
    progress: 0.4,
    size: 1024 ** 3,
    downloaded: 400 * 1024 ** 2,
    dlspeed: 1024 ** 2,
    upspeed: 1024,
    eta: 120,
    num_seeds: 5,
    num_leechs: 2,
    added_on: NOW,
    ...over,
  };
}

function stats(over: Partial<DeferredStats> = {}): DeferredStats {
  return {
    enabled: true,
    worker_alive: true,
    waiting: 0,
    sent: 0,
    cancelled: 0,
    expired: 0,
    due: 0,
    interval: 600,
    days: 7,
    last_run: NOW,
    last_tick_at: NOW,
    last_sent: [],
    error: null,
    ...over,
  };
}

function deferredItem(over: Partial<DeferredItem> = {}): DeferredItem {
  return {
    infohash: HASH_D,
    code: "DEF-004",
    title: "Delta 候补",
    size_bytes: 2 * 1024 ** 3,
    seeders: 2,
    seeders_known: true,
    status: "waiting",
    status_label: "等待复检",
    status_hint: "等待 tracker 复检；做种达到阈值后会补发到 qB",
    attempts: 1,
    first_at: NOW - 3600,
    last_at: NOW - 120,
    last_check_at: NOW - 120,
    next_at: NOW + 600,
    next_in: 600,
    terminal_at: null,
    error: null,
    last_advice: null,
    checking: false,
    auto_execute: true,
    retry_allowed: true,
    retry_action: "retry",
    retry_reason: null,
    ...over,
  };
}

function deferredResponse(
  items: DeferredItem[],
  over: Partial<DeferredResponse> = {},
): DeferredResponse {
  return {
    ok: true,
    stats: stats({ waiting: items.filter((item) => item.status === "waiting").length }),
    items,
    total: items.length,
    limit: 50,
    offset: 0,
    status: "waiting",
    q: "",
    sort: "next_at",
    has_more: false,
    ...over,
  };
}

const LIVE_ITEMS = [
  live({}),
  live({
    infohash: HASH_B,
    name: "Beta 下载",
    code: "BETA-002",
    state: "pausedUP",
    progress: 1,
  }),
  live({
    infohash: HASH_C,
    name: "Gamma 下载",
    code: "GAMMA-003",
    state: "error",
    progress: 0.2,
  }),
  live({
    infohash: HASH_D,
    name: "Delta 等待",
    code: "DELTA-004",
    state: "stalledDL",
    progress: 0.05,
  }),
  live({
    infohash: "e".repeat(40),
    name: "Echo 做种",
    code: "ECHO-005",
    state: "uploading",
    progress: 1,
  }),
];

function renderPage() {
  return render(
    <ToastHost>
      <DownloadsPage active blur={false} />
    </ToastHost>,
  );
}

describe("DownloadsPage workbench", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    Object.defineProperty(document, "visibilityState", { configurable: true, value: "visible" });
    window.confirm = vi.fn(() => true);
    downloads.mockResolvedValue({ ok: true, items: LIVE_ITEMS });
    deferred.mockResolvedValue(deferredResponse([]));
    bulkDownload.mockResolvedValue({ ok: true, action: "stop", total: 0, succeeded: [], failed: [] });
    retryDeferred.mockResolvedValue({ ok: true, started: true, action: "retry" });
    cancelDeferred.mockResolvedValue({ ok: true });
    workPreview.mockResolvedValue({ ok: true, items: [], counts: {}, total: 0 });
    workConfirm.mockResolvedValue({ ok: true, items: [], ok_count: 0, failed_count: 0 });
    archiveDeferred.mockResolvedValue({ ok: true, items: [], ok_count: 0, failed_count: 0 });
    restoreDeferred.mockResolvedValue({ ok: true, items: [], ok_count: 0, failed_count: 0 });
    stop.mockResolvedValue({ ok: true });
    start.mockResolvedValue({ ok: true });
    remove.mockResolvedValue({ ok: true });
    setLimit.mockResolvedValue({ ok: true });
    filterTask.mockResolvedValue({ result: "ok" });
    filterAll.mockResolvedValue({ ok: true });
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("shows live tasks, search/filter/sort and keeps completed-paused out of errors", async () => {
    const user = userEvent.setup();
    renderPage();

    expect(await screen.findByText("Alpha 下载")).toBeInTheDocument();
    expect(screen.getByText("qBittorrent：正常")).toBeInTheDocument();
    expect(screen.getByText(/任务数据更新于：\d{4}-/)).toBeInTheDocument();
    // qB 实时任务页只展示 qB 连接与任务更新时间，不混入候补后台状态。
    expect(screen.queryByText(/候补数据更新于：\d{4}-/)).toBeNull();
    expect(screen.getByRole("tab", { name: /Suk 待发送/ })).toBeInTheDocument();

    const search = screen.getByLabelText("搜索下载任务");
    await user.type(search, "BETA");
    expect(await screen.findByText("Beta 下载")).toBeInTheDocument();
    expect(screen.queryByText("Alpha 下载")).toBeNull();
    expect(screen.getByText(/当前搜索\/筛选 1 个 \/ 共 5 个任务/)).toBeInTheDocument();

    await user.clear(search);
    await user.click(screen.getByRole("button", { name: /^已完成/ }));
    expect(screen.getByText("Beta 下载")).toBeInTheDocument();
    expect(screen.queryByText("Alpha 下载")).toBeNull();
    const row = screen.getByText("Beta 下载").closest(".download");
    expect(row).not.toBeNull();
    expect(row?.className).toContain("is-paused");
    expect(row?.className).not.toContain("is-error");
    expect(within(row as HTMLElement).getByText("已暂停")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: /^错误/ }));
    expect(screen.getByText("Gamma 下载")).toBeInTheDocument();
    expect(screen.queryByText("Beta 下载")).toBeNull();

    await user.click(screen.getByRole("button", { name: /^做种/ }));
    expect(screen.getByText("Echo 做种")).toBeInTheDocument();
    expect(screen.queryByText("Beta 下载")).toBeNull();
  });

  it("smart download focus switches to the live tab and locates the exact hash", async () => {
    render(
      <ToastHost>
        <DownloadsPage active blur={false} focus={{ hash: HASH_B, n: 1 }} />
      </ToastHost>,
    );
    expect(await screen.findByText("Beta 下载")).toBeInTheDocument();
    expect(screen.queryByText("Alpha 下载")).toBeNull();
    expect((screen.getByLabelText("搜索下载任务") as HTMLInputElement).value).toBe(HASH_B);
    expect(screen.getByRole("tab", { name: /qB 实时任务（只读）/ })).toHaveAttribute("aria-selected", "true");
  });

  it("removes qB write controls and shows a readonly hint", async () => {
    renderPage();
    await screen.findByText("Alpha 下载");
    expect(screen.getByRole("tab", { name: /qB 实时任务（只读）/ })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /暂停筛选内|继续筛选内|重新套用过滤/ })).toBeNull();
    expect(screen.queryByRole("button", { name: /^(暂停|继续|移除|删除文件)$/ })).toBeNull();
    expect(screen.queryByLabelText(/限速/)).toBeNull();
    expect(screen.getAllByText(/下载、暂停、限速、删除等操作请在 qBittorrent 中完成；本页仅展示只读状态。/).length).toBeGreaterThan(0);
  });

  it("shows deferred waiting/sent/cancelled history and sends the right retry action", async () => {
    const user = userEvent.setup();
    const sent = deferredItem({
      infohash: "e".repeat(40),
      title: "Echo 已送入",
      status: "sent",
      status_label: "已确认在 qB",
      status_hint: "已确认存在于 qB，不等于下载完成",
      attempts: 2,
      retry_allowed: false,
      retry_action: null,
      retry_reason: "已送入 qB，不能重试",
      terminal_at: NOW - 60,
    });
    const cancelled = deferredItem({
      infohash: "f".repeat(40),
      title: "Foxtrot 已取消",
      status: "cancelled",
      status_label: "已取消",
      status_hint: "已取消，后续不会自动发送；可明确重新登记",
      retry_action: "requeue",
      terminal_at: NOW - 30,
    });
    deferred.mockImplementation((params: { status?: string }) => {
      if (params?.status === "sent_all") {
        return Promise.resolve(deferredResponse([sent], {
          stats: stats({ waiting: 1, sent: 1 }),
          status: "sent_all",
        }));
      }
      if (params?.status === "archived_terminal") {
        return Promise.resolve(deferredResponse([cancelled], {
          stats: stats({ waiting: 1, cancelled: 1 }),
          status: "archived_terminal",
        }));
      }
      return Promise.resolve(deferredResponse([deferredItem()], {
        stats: stats({ waiting: 1 }),
        status: "waiting",
      }));
    });

    renderPage();
    await screen.findByText("Alpha 下载");
    await user.click(screen.getByRole("tab", { name: /Suk 待发送/ }));

    expect(await screen.findByText("Delta 候补")).toBeInTheDocument();
    expect(screen.getByText(/2 做种/)).toBeInTheDocument();
    expect(screen.getByText(/10 分 0 秒/)).toBeInTheDocument();
    expect(screen.getByText(/已复检 1 次/)).toBeInTheDocument();
    expect(deferred).toHaveBeenCalledWith({
      status: "authorized_waiting",
      limit: 50,
      offset: 0,
      q: "",
      sort: "next_at",
    });

    await user.click(screen.getByRole("button", { name: "安排复检" }));
    expect(retryDeferred).toHaveBeenCalledWith(HASH_D, "retry");
    expect(await screen.findByText("已安排立即复检")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: /^已发送/ }));
    expect(await screen.findByText("Echo 已送入")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "安排复检" })).toBeNull();
    expect(screen.getByText(/已确认存在于 qB（不等于下载完成），不会重复提交/)).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: /^已归档或已终止/ }));
    expect(await screen.findByText("Foxtrot 已取消")).toBeInTheDocument();
    torrent.mockResolvedValue({
      infohash: "f".repeat(40),
      source_options: [
        {
          source_id: 1,
          name: "Source A",
          kind: "nyaa",
          enabled: true,
          via: "relation",
          evidence_source: "source",
          evidence_rev: "rev-f",
          size_bytes: 5 * 1024 ** 3,
        },
      ],
    });
    await user.click(screen.getByRole("button", { name: "重新选择来源" }));
    expect(await screen.findByRole("dialog", { name: "重新登记来源版本" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "确认重新登记" }));
    expect(retryDeferred).toHaveBeenCalledWith("f".repeat(40), "requeue", {
      source_id: 1,
      evidence_rev: "rev-f",
    });
    expect(await screen.findByText("已按来源「Source A」重新登记，将立即复检")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: /^全部/ }));
    await waitFor(() => expect(deferred).toHaveBeenLastCalledWith({
      status: "",
      limit: 50,
      offset: 0,
      q: "",
      sort: "next_at",
    }));
  });

  it("keeps last live data and disables qB actions when the live refresh fails", async () => {
    const user = userEvent.setup();
    downloads
      .mockResolvedValueOnce({ ok: true, items: [live({})] })
      .mockResolvedValue({ ok: false, error: "connection refused" });
    deferred.mockResolvedValue(deferredResponse([deferredItem()], {
      stats: stats({ waiting: 1 }),
    }));
    renderPage();

    await screen.findByText("Alpha 下载");
    await user.click(screen.getByTitle("立即刷新只读任务"));
    expect(await screen.findByText(/qBittorrent 连接异常：connection refused/)).toBeInTheDocument();
    expect(screen.getByText("Alpha 下载")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /暂停筛选内|继续筛选内/ })).toBeNull();
    const row = screen.getByText("Alpha 下载").closest(".download") as HTMLElement;
    expect(within(row).getByText(/本页仅展示只读状态/)).toBeInTheDocument();

    await user.click(screen.getByRole("tab", { name: /Suk 待发送/ }));
    expect(await screen.findByText("Delta 候补")).toBeInTheDocument();
  });

  it("preserves deferred data and timestamp when a deferred refresh fails", async () => {
    const user = userEvent.setup();
    deferred
      .mockResolvedValueOnce(deferredResponse([deferredItem()], { stats: stats({ waiting: 1 }) }))
      .mockRejectedValueOnce(new Error("网络中断"));
    renderPage();
    await screen.findByText("Alpha 下载");
    await user.click(screen.getByRole("tab", { name: /Suk 待发送/ }));
    expect(await screen.findByText("Delta 候补")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "刷新候补" }));
    expect(await screen.findByText(/网络中断（下方保留上次成功获取的候补数据）/)).toBeInTheDocument();
    expect(screen.getByText("Delta 候补")).toBeInTheDocument();
    expect(screen.getByText("当前显示上次成功数据")).toBeInTheDocument();
  });

  it("keeps the newest deferred search response when an older request finishes later", async () => {
    const resolvers = new Map<string, (value: DeferredResponse) => void>();
    deferred.mockImplementation((params: { q?: string }) => {
      if (!params.q) {
        return Promise.resolve(deferredResponse([deferredItem()], { stats: stats({ waiting: 1 }) }));
      }
      return new Promise<DeferredResponse>((resolve) => {
        resolvers.set(params.q ?? "", resolve);
      });
    });
    renderPage();
    await screen.findByText("Alpha 下载");
    fireEvent.click(screen.getByRole("tab", { name: /Suk 待发送/ }));
    expect(await screen.findByText("Delta 候补")).toBeInTheDocument();

    const search = screen.getByLabelText("搜索候补记录");
    fireEvent.change(search, { target: { value: "old" } });
    await waitFor(() => expect(resolvers.has("old")).toBe(true), { timeout: 1500 });
    fireEvent.change(search, { target: { value: "new" } });
    await waitFor(() => expect(resolvers.has("new")).toBe(true), { timeout: 1500 });

    await act(async () => {
      resolvers.get("new")?.(deferredResponse([
        deferredItem({ infohash: "1".repeat(40), title: "新搜索结果" }),
      ], { q: "new", status: "waiting", stats: stats({ waiting: 1 }) }));
    });
    expect(await screen.findByText("新搜索结果")).toBeInTheDocument();

    await act(async () => {
      resolvers.get("old")?.(deferredResponse([
        deferredItem({ infohash: "2".repeat(40), title: "旧搜索结果" }),
      ], { q: "old", status: "waiting", stats: stats({ waiting: 1 }) }));
    });
    expect(screen.getByText("新搜索结果")).toBeInTheDocument();
    expect(screen.queryByText("旧搜索结果")).toBeNull();
  });

  it("explains disabled auto-send and disabled retry reasons", async () => {
    const user = userEvent.setup();
    deferred.mockResolvedValue(deferredResponse([
      deferredItem({
        retry_allowed: false,
        retry_reason: "自动补发已关闭，当前不会自动复检",
        auto_execute: false,
      }),
    ], {
      stats: stats({ enabled: false, worker_alive: false, waiting: 1 }),
    }));
    renderPage();
    await screen.findByText("Alpha 下载");
    await user.click(screen.getByRole("tab", { name: /Suk 待发送/ }));
    expect(await screen.findByText(/自动补发已关闭：候补只记录，不会自动复检或发送/)).toBeInTheDocument();
    expect(screen.getByText("自动补发已关闭，当前不会自动复检")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "安排复检" })).toBeDisabled();
  });

  it("uncertain 候补显示只读核对原因且不提供复检/重新登记入口", async () => {
    const user = userEvent.setup();
    deferred.mockResolvedValue(deferredResponse([
      deferredItem({
        status: "review_required",
        status_label: "需确认",
        status_hint: "发送结果未确认，不能自动发送",
        policy_state: "uncertain",
        terminal_reason: "send_unconfirmed",
        retry_allowed: false,
        retry_action: null,
        retry_reason: "发送结果未确认，需先只读核对 qBittorrent 后处理，不能重新登记",
        auto_execute: false,
      }),
    ], { stats: stats({ waiting: 0, review_required: 1 }) }));
    renderPage();
    await screen.findByText("Alpha 下载");
    await user.click(screen.getByRole("tab", { name: /Suk 待发送/ }));
    expect(await screen.findByText("Delta 候补")).toBeInTheDocument();
    expect(screen.getByText(/发送结果未确认，不能自动发送或重新登记/)).toBeInTheDocument();
    expect(screen.getByText("发送结果未确认，需先只读核对 qBittorrent 后处理，不能重新登记")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "安排复检" })).toBeNull();
    expect(screen.queryByRole("button", { name: "重新选择来源" })).toBeNull();
    expect(screen.queryByRole("button", { name: "取消候补" })).toBeNull();
  });

  it("按番号等待预览显示 verification_required 且不提供确认提交", async () => {
    const user = userEvent.setup();
    deferred.mockResolvedValue(deferredResponse([
      deferredItem({
        status: "review_required",
        status_label: "需确认",
        policy_state: "uncertain",
        terminal_reason: "send_unconfirmed",
        retry_allowed: false,
        retry_action: null,
        retry_reason: "发送结果未确认，需先只读核对 qBittorrent 后处理，不能重新登记",
      }),
    ], { stats: stats({ waiting: 0, review_required: 1 }) }));
    workPreview.mockResolvedValue({
      ok: true,
      total: 1,
      counts: { verification_required: 1 },
      items: [{
        code: "DEF-004",
        code_key: "DEF004",
        conclusion: "verification_required",
        preview_token: "tok",
        candidates: [],
      }],
    });
    renderPage();
    await screen.findByText("Alpha 下载");
    await user.click(screen.getByRole("tab", { name: /Suk 待发送/ }));
    expect(await screen.findByText("Delta 候补")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "预览按番号等待" }));
    expect(await screen.findByText("需先只读核对 qBittorrent")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "确认按番号等待并发送" })).toBeDisabled();
    expect(workConfirm).not.toHaveBeenCalled();
  });

  it("批量归档遇到 state_changed 时显示具体错误并刷新，不伪造成功", async () => {
    const user = userEvent.setup();
    deferred.mockResolvedValue(deferredResponse([
      deferredItem({
        status: "review_required",
        status_label: "需确认",
        policy_state: "uncertain",
        terminal_reason: "send_unconfirmed",
        retry_allowed: false,
        retry_action: null,
        retry_reason: "发送结果未确认，需先只读核对 qBittorrent 后处理，不能重新登记",
      }),
    ], { stats: stats({ waiting: 0, review_required: 1 }) }));
    archiveDeferred.mockResolvedValue({
      ok: false,
      ok_count: 0,
      failed_count: 1,
      items: [{
        infohash: HASH_D,
        ok: false,
        code: "state_changed",
        error: "候补记录状态已变化，请刷新后重试",
      }],
    });
    renderPage();
    await screen.findByText("Alpha 下载");
    await user.click(screen.getByRole("tab", { name: /Suk 待发送/ }));
    await screen.findByText("Delta 候补");
    await user.click(screen.getByRole("button", { name: /^需确认/ }));
    const checkbox = await screen.findByLabelText("选择 DEF-004");
    await user.click(checkbox);
    await user.click(screen.getByRole("button", { name: "批量软归档" }));
    expect(await screen.findByText("候补记录状态已变化，请刷新后重试")).toBeInTheDocument();
    expect(archiveDeferred).toHaveBeenCalledWith([HASH_D]);
    expect(deferred.mock.calls.length).toBeGreaterThan(1);
  });

  it("批量恢复遇到 state_changed 时显示具体错误并刷新", async () => {
    const user = userEvent.setup();
    deferred.mockResolvedValue(deferredResponse([
      deferredItem({
        status: "archived",
        status_label: "已归档",
        retry_allowed: true,
        retry_action: "requeue",
        retry_reason: "已归档，可恢复后重新确认",
      }),
    ], { stats: stats({ waiting: 0, archived: 1 }) }));
    restoreDeferred.mockResolvedValue({
      ok: true,
      ok_count: 1,
      failed_count: 0,
      items: [{ infohash: HASH_D, ok: true }],
    });
    renderPage();
    await screen.findByText("Alpha 下载");
    await user.click(screen.getByRole("tab", { name: /Suk 待发送/ }));
    await screen.findByText("Delta 候补");
    await user.click(screen.getByRole("button", { name: /^已归档或已终止/ }));
    const checkbox = await screen.findByLabelText("选择 DEF-004");
    await user.click(checkbox);
    restoreDeferred.mockResolvedValueOnce({
      ok: false,
      ok_count: 0,
      failed_count: 1,
      items: [{
        infohash: HASH_D,
        ok: false,
        code: "state_changed",
        error: "恢复时记录状态已变化，请刷新后重试",
      }],
    });
    await user.click(screen.getByRole("button", { name: "恢复所选" }));
    expect(await screen.findByText("恢复时记录状态已变化，请刷新后重试")).toBeInTheDocument();
    expect(deferred.mock.calls.length).toBeGreaterThan(1);
  });

  it("候补复检遇到 409 state_changed 时提示错误并刷新，不显示成功", async () => {
    const user = userEvent.setup();
    deferred.mockResolvedValue(deferredResponse([
      deferredItem(),
    ], { stats: stats({ waiting: 1 }) }));
    retryDeferred.mockRejectedValueOnce(new Error("候补记录状态已变化，请刷新后重试"));
    renderPage();
    await screen.findByText("Alpha 下载");
    await user.click(screen.getByRole("tab", { name: /Suk 待发送/ }));
    expect(await screen.findByText("Delta 候补")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "安排复检" }));
    expect(await screen.findByText("候补记录状态已变化，请刷新后重试")).toBeInTheDocument();
    expect(screen.queryByText("已安排立即复检")).toBeNull();
    expect(deferred.mock.calls.length).toBeGreaterThan(1);
  });

  it("活动 uncertain/send_unconfirmed 候补不显示取消入口，但保留其他只读/防护操作", async () => {
    const user = userEvent.setup();
    deferred.mockResolvedValue(deferredResponse([
      deferredItem({
        infohash: HASH_D,
        status: "waiting",
        status_label: "已授权等待",
        policy_state: "uncertain",
        auth_state: "review",
        terminal_reason: "send_unconfirmed",
        retry_allowed: false,
        retry_action: null,
        retry_reason: "发送结果未确认，需先只读核对 qBittorrent 后处理，不能重新登记",
      }),
    ], { stats: stats({ waiting: 1 }) }));
    renderPage();
    await screen.findByText("Alpha 下载");
    await user.click(screen.getByRole("tab", { name: /Suk 待发送/ }));
    expect(await screen.findByText("Delta 候补")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "取消候补" })).toBeNull();
    expect(screen.getByRole("button", { name: "安排复检" })).toBeDisabled();
    expect(screen.getByText(/需确认：发送结果未确认/)).toBeInTheDocument();
    expect(cancelDeferred).not.toHaveBeenCalled();
  });

  it("普通活动候补仍可明确取消候补", async () => {
    const user = userEvent.setup();
    deferred.mockResolvedValue(deferredResponse([deferredItem()], { stats: stats({ waiting: 1 }) }));
    renderPage();
    await screen.findByText("Alpha 下载");
    await user.click(screen.getByRole("tab", { name: /Suk 待发送/ }));
    expect(await screen.findByText("Delta 候补")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "取消候补" }));
    await waitFor(() => expect(cancelDeferred).toHaveBeenCalledWith(HASH_D));
  });
});
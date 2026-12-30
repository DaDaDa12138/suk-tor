import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { FeedResponse, Source, Torrent } from "./types";

const feed = vi.fn();
const bootstrapMeta = vi.fn();
const javdbFacets = vi.fn();
const sourceHealth = vi.fn();
const sourceCoverage = vi.fn();
const feedScope = vi.fn();
const smartDownload = vi.fn();
const smartOperations = vi.fn();
const codeVersions = vi.fn();
const codeLive = vi.fn();
const waitDeferred = vi.fn();
const refresh = vi.fn();
const sourceWorks = vi.fn();
const sourceWork = vi.fn();
const torrentRelations = vi.fn();
const downloads = vi.fn();
const deferredList = vi.fn();
const watchCodes = vi.fn();
const watchUnread = vi.fn();
const bootstrap = vi.fn();
const health = vi.fn();
const download = vi.fn();

vi.mock("./api", () => ({
  ApiError: class ApiError extends Error {
    status: number;
    code?: string;
    body?: unknown;
    constructor(message: string, status = 0, code?: string, body?: unknown) {
      super(message);
      this.status = status;
      this.code = code;
      this.body = body;
    }
  },
  api: {
    feed: (...args: unknown[]) => feed(...args),
    bootstrapMeta: (...args: unknown[]) => bootstrapMeta(...args),
    javdbFacets: (...args: unknown[]) => javdbFacets(...args),
    sourceHealth: (...args: unknown[]) => sourceHealth(...args),
    sourceCoverage: (...args: unknown[]) => sourceCoverage(...args),
    feedScope: (...args: unknown[]) => feedScope(...args),
    smartDownload: (...args: unknown[]) => smartDownload(...args),
    smartOperations: (...args: unknown[]) => smartOperations(...args),
    codeVersions: (...args: unknown[]) => codeVersions(...args),
    codeLive: (...args: unknown[]) => codeLive(...args),
    waitDeferred: (...args: unknown[]) => waitDeferred(...args),
    refresh: (...args: unknown[]) => refresh(...args),
    sourceWorks: (...args: unknown[]) => sourceWorks(...args),
    sourceWork: (...args: unknown[]) => sourceWork(...args),
    torrentRelations: (...args: unknown[]) => torrentRelations(...args),
    downloads: (...args: unknown[]) => downloads(...args),
    deferred: (...args: unknown[]) => deferredList(...args),
    watchCodes: (...args: unknown[]) => watchCodes(...args),
    watchUnread: (...args: unknown[]) => watchUnread(...args),
    bootstrap: (...args: unknown[]) => bootstrap(...args),
    health: (...args: unknown[]) => health(...args),
    download: (...args: unknown[]) => download(...args),
    retrySource: vi.fn(),
    externalApiCandidate: vi.fn().mockResolvedValue({
      configured: false, summary_line: "外部 API：未配置", production_enabled: false, credential_set: false,
    }),
  },
}));

import App from "./App";
import { resetSmartStore } from "./smart";

const NOW = 1_800_000_000;
const JAVDB: Source = {
  id: 11, name: "JavDB 主源", kind: "javdb", enabled: true, url: "javdb://default",
  default_category: null, last_run: null, last_count: null, last_error: null,
} as Source;
const SUK: Source = {
  id: 12, name: "SUK", kind: "nyaa", enabled: true, url: "https://synthetic.invalid/suk",
  default_category: null, last_run: null, last_count: null, last_error: null,
} as Source;

function row(over: Record<string, unknown> = {}): Torrent {
  return {
    infohash: "a".repeat(40),
    title: "SSIS-001 テスト",
    code: "SSIS-001",
    code_key: "SSIS-001",
    size_bytes: 6 * 1024 ** 3,
    seeders: 12,
    leechers: 1,
    published_at: NOW,
    first_seen: NOW,
    source_kind: "nyaa",
    tags: [],
    ...over,
  } as unknown as Torrent;
}

function feedResp(items: Torrent[], sourceId: number, total = items.length): FeedResponse {
  return { items, total, page: 1, pages: 1, next_cursor: "", source_id: sourceId } as FeedResponse;
}

function meta() {
  return {
    sources: { items: [JAVDB, SUK], count: 2 },
    presets: { items: [] },
    categories: { categories: [], filters: [] },
  };
}

function healthPayload() {
  return {
    ok: true,
    db: { total: 999 },
    feed: { last_ok: null, last_error: null, interval_sec: 600, item_count: 0 },
    worker: { feed: { alive: true } },
    workers: true,
  };
}

function resetAll() {
  window.scrollTo = vi.fn();
  window.matchMedia = vi.fn().mockReturnValue({ matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() });
  class RO { observe() {} disconnect() {} }
  (globalThis as unknown as { ResizeObserver: typeof RO }).ResizeObserver = RO;
  window.localStorage.clear();
  window.history.replaceState(null, "", "/");
  resetSmartStore();
  feed.mockReset();
  bootstrapMeta.mockReset().mockResolvedValue(meta());
  javdbFacets.mockReset().mockResolvedValue({ categories: [], tags: [], makers: [] });
  sourceCoverage.mockReset().mockResolvedValue(null);
  sourceHealth.mockReset().mockResolvedValue({
    generated_at: NOW, items: [],
    summary: { total: 0, enabled: 0, healthy: 0, attention: 0, counts: {} },
    worker: {
      alive: true, tick_age: 1, last_run: 1, next_run_at: 2, backoff_remaining: 0,
      backoff_until: null, running_source_id: null, running_source_name: null,
      running_since: null, retrying: false, error: null,
    },
  });
  feedScope.mockReset();
  smartDownload.mockReset();
  smartOperations.mockReset().mockResolvedValue({ ok: true, items: [], total: 0, limit: 40, offset: 0 });
  codeVersions.mockReset().mockResolvedValue({ code: "SSIS-001", code_key: "SSIS001", items: [], threshold: 2, probed: false });
  codeLive.mockReset().mockResolvedValue({ code: "SSIS-001", code_key: "SSIS001", threshold: 2, checked_at: NOW, cached: false, items: [] });
  waitDeferred.mockReset().mockResolvedValue({ ok: true });
  refresh.mockReset().mockResolvedValue({ ok: true, new: 0 });
  sourceWorks.mockReset();
  sourceWork.mockReset();
  torrentRelations.mockReset().mockResolvedValue({ total: 0, items: [], limit: 20, offset: 0 });
  downloads.mockReset().mockResolvedValue({ ok: true, items: [], readonly: true });
  deferredList.mockReset().mockResolvedValue({ ok: true, items: [], stats: null, total: 0, has_more: false });
  watchCodes.mockReset().mockResolvedValue({ codes: [] });
  watchUnread.mockReset().mockResolvedValue({ events: 0 });
  health.mockReset().mockResolvedValue(healthPayload());
  bootstrap.mockReset().mockResolvedValue({
    auth: { required: true, authenticated: true, username: "u", user: "u", setup_required: false },
    health: healthPayload(),
    settings: {},
  });
  download.mockReset();
}

function topbarCount() {
  return document.querySelector("nav.tabs button .count")?.textContent ?? "";
}

describe("App 顶栏来源计数", () => {
  beforeEach(resetAll);
  afterEach(cleanup);

  it("来源改变清除旧计数，等待/失败不显示旧来源数量，当前源成功后恢复且导航保留", async () => {
    const user = userEvent.setup();
    let javdbPending = true;
    let rejectJavdb: (err: Error) => void = () => undefined;
    feed.mockImplementation((q: Record<string, unknown>) => {
      const sid = Number(q.source_id || 0);
      if (sid === 12) return Promise.resolve(feedResp([row()], 12, 5));
      if (sid === 11) {
        if (javdbPending) return new Promise<FeedResponse>((_resolve, reject) => { rejectJavdb = reject; });
        return Promise.resolve(feedResp([row({ source_kind: "javdb" })], 11, 7));
      }
      return Promise.resolve(feedResp([], sid, 0));
    });
    window.history.replaceState(null, "", "/?src=12");
    render(<App />);
    await waitFor(() => expect(topbarCount()).toBe("5"));
    const srcBar = await screen.findByRole("group", { name: "订阅源" });
    await user.click(within(srcBar).getByRole("button", { name: "JavDB" }));
    await waitFor(() => expect(feed.mock.calls.some((c) => Number((c[0] as Record<string, unknown>).source_id) === 11)).toBe(true));
    expect(topbarCount()).not.toBe("5");

    await act(async () => {
      rejectJavdb(new Error("JavDB 失败"));
      await Promise.resolve();
    });
    await waitFor(() => expect(screen.getAllByText(/JavDB 失败/).length).toBeGreaterThan(0));
    expect(topbarCount()).not.toBe("5");

    javdbPending = false;
    await user.click(screen.getByRole("button", { name: "重试" }));
    await waitFor(() => expect(topbarCount()).toBe("7"));
    await user.click(screen.getByRole("button", { name: /下载任务/ }));
    await waitFor(() => expect(downloads).toHaveBeenCalled());
    expect(topbarCount()).toBe("7");
  });

  it("空来源成功计数为 0，不冒用 health 全局数量", async () => {
    feed.mockResolvedValue(feedResp([], 12, 0));
    window.history.replaceState(null, "", "/?src=12");
    render(<App />);
    await waitFor(() => expect(feed).toHaveBeenCalled());
    await waitFor(() => expect(topbarCount()).toBe("0"));
  });

  it("选定来源等待/失败时回退值明确标注全库，成功后恢复来源总数", async () => {
    const user = userEvent.setup();
    let pending = true;
    let rejectJavdb: (err: Error) => void = () => undefined;
    feed.mockImplementation((q: Record<string, unknown>) => {
      const sid = Number(q.source_id || 0);
      if (sid === 11) {
        if (pending) return new Promise<FeedResponse>((_resolve, reject) => { rejectJavdb = reject; });
        return Promise.resolve(feedResp([row({ source_kind: "javdb" })], 11, 7));
      }
      return Promise.resolve(feedResp([], sid, 0));
    });
    window.history.replaceState(null, "", "/?src=11");
    render(<App />);
    await waitFor(() => expect(feed).toHaveBeenCalled());
    await waitFor(() => expect(topbarCount()).toBe("全库 999"));
    await act(async () => {
      rejectJavdb(new Error("JavDB 失败"));
      await Promise.resolve();
    });
    await waitFor(() => expect(screen.getAllByText(/JavDB 失败/).length).toBeGreaterThan(0));
    expect(topbarCount()).toBe("全库 999");
    pending = false;
    await user.click(screen.getByRole("button", { name: "重试" }));
    await waitFor(() => expect(topbarCount()).toBe("7"));
  });

  it("全库正常状态与离开种子库导航保留既有计数，不新增列表请求", async () => {
    const user = userEvent.setup();
    feed.mockResolvedValue(feedResp([row()], 0, 123));
    window.history.replaceState(null, "", "/");
    render(<App />);
    await waitFor(() => expect(topbarCount()).toBe("123"));
    const feedCalls = feed.mock.calls.length;
    await user.click(screen.getByRole("button", { name: /下载任务/ }));
    await waitFor(() => expect(downloads).toHaveBeenCalled());
    expect(topbarCount()).toBe("123");
    expect(feed.mock.calls.length).toBe(feedCalls);
  });

  it("手动下载的迟到超大确认在切源后不重开，已提交结果仍写全局下载事实", async () => {
    const user = userEvent.setup();
    feed.mockResolvedValue(feedResp([row()], 12, 1));
    codeVersions.mockResolvedValue({
      code: "SSIS-001", code_key: "SSIS001", threshold: 2, probed: false,
      items: [{
        ...row(),
        source_options: [{
          source_id: 12, name: "SUK", kind: "nyaa", enabled: true, evidence_source: "source",
          evidence_rev: "rev", size_bytes: 12 * 1024 ** 3, size_conflict: 0, time_conflict: 0,
          quality_label: "1080p", quality_tier: 3, quality_evidence: ["1080p"], quality_confidence: "high",
          eligible: true, sendable: true, availability: "available", reasons: [], reason_text: "",
          checked_at: NOW,
        }],
      }],
    });
    let resolveDownload: (value: unknown) => void = () => undefined;
    const late = new Promise<unknown>((resolve) => { resolveDownload = resolve; });
    download.mockImplementationOnce(() => late);
    const confirmSpy = vi.spyOn(window, "confirm").mockReturnValue(true);
    window.history.replaceState(null, "", "/?src=12");
    render(<App />);
    await screen.findByText("SSIS-001 テスト");
    await user.click(screen.getByRole("button", { name: "查看 SSIS-001 的版本（1 个）" }));
    await user.click(await screen.findByRole("button", { name: "选择版本 aaaaaaaa" }));
    const send = await screen.findByRole("button", { name: "发送此版本至 qB" });
    await user.click(send);
    await waitFor(() => expect(download).toHaveBeenCalledTimes(1));
    // Source change happens while the old-source manual request is still pending.
    fireEvent.click(within(screen.getByRole("group", { name: "订阅源" })).getByRole("button", { name: "JavDB" }));
    await act(async () => {
      resolveDownload({
        status: "confirmation_required",
        confirmation_token: "tok",
        selected: { infohash: "a".repeat(40), code: "SSIS-001", source_id: 12, source_name: "SUK", size_bytes: 12 * 1024 ** 3, seeders: 5, checked_at: NOW },
      });
      await Promise.resolve();
    });
    await new Promise((resolve) => setTimeout(resolve, 30));
    expect(screen.queryByText("超过默认 10 GiB，需要再次确认")).toBeNull();
    confirmSpy.mockRestore();
  });

  it("手动超大确认在切源后关闭，迟到重试确认不重开也不追加请求", async () => {
    const user = userEvent.setup();
    feed.mockResolvedValue(feedResp([row()], 12, 1));
    codeVersions.mockResolvedValue({
      code: "SSIS-001", code_key: "SSIS001", threshold: 2, probed: false,
      items: [{
        ...row(),
        source_options: [{
          source_id: 12, name: "SUK", kind: "nyaa", enabled: true, evidence_source: "source",
          evidence_rev: "rev", size_bytes: 12 * 1024 ** 3, size_conflict: 0, time_conflict: 0,
          quality_label: "1080p", quality_tier: 3, quality_evidence: ["1080p"], quality_confidence: "high",
          eligible: true, sendable: true, availability: "available", reasons: [], reason_text: "",
          checked_at: NOW,
        }],
      }],
    });
    let resolveRetry: (value: unknown) => void = () => undefined;
    const retry = new Promise<unknown>((resolve) => { resolveRetry = resolve; });
    download
      .mockResolvedValueOnce({
        status: "confirmation_required",
        confirmation_token: "tok-1",
        selected: { infohash: "a".repeat(40), code: "SSIS-001", source_id: 12, source_name: "SUK", size_bytes: 12 * 1024 ** 3, seeders: 5, checked_at: NOW },
      })
      .mockImplementationOnce(() => retry);
    const confirmSpy = vi.spyOn(window, "confirm").mockReturnValue(true);
    window.history.replaceState(null, "", "/?src=12");
    render(<App />);
    await screen.findByText("SSIS-001 テスト");
    await user.click(screen.getByRole("button", { name: "查看 SSIS-001 的版本（1 个）" }));
    await user.click(await screen.findByRole("button", { name: "选择版本 aaaaaaaa" }));
    await user.click(await screen.findByRole("button", { name: "发送此版本至 qB" }));
    expect(await screen.findByText("超过默认 10 GiB，需要再次确认")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "确认发送" }));
    await waitFor(() => expect(download).toHaveBeenCalledTimes(2));
    fireEvent.click(within(screen.getByRole("group", { name: "订阅源" })).getByRole("button", { name: "JavDB" }));
    await waitFor(() => expect(screen.queryByText("超过默认 10 GiB，需要再次确认")).toBeNull());
    await act(async () => {
      resolveRetry({
        status: "confirmation_required",
        confirmation_token: "tok-2",
        selected: { infohash: "a".repeat(40), code: "SSIS-001", source_id: 12, source_name: "SUK", size_bytes: 12 * 1024 ** 3, seeders: 5, checked_at: NOW },
      });
      await Promise.resolve();
    });
    await new Promise((resolve) => setTimeout(resolve, 30));
    expect(screen.queryByText("超过默认 10 GiB，需要再次确认")).toBeNull();
    expect(download).toHaveBeenCalledTimes(2);
    confirmSpy.mockRestore();
  });

  it("候补卡片只打开下载任务候补页并按 hash 定位，不调用普通发送", async () => {
    const user = userEvent.setup();
    const hash = "a".repeat(40);
    feed.mockResolvedValue(feedResp([row({ deferred: true })], 0, 1));
    deferredList.mockResolvedValue({ ok: true, items: [], stats: null, total: 0, has_more: false });
    window.history.replaceState(null, "", "/");
    render(<App />);
    await screen.findByText("SSIS-001 テスト");
    await user.click(screen.getByRole("button", { name: "查看候补：SSIS-001" }));
    await waitFor(() => expect(deferredList).toHaveBeenCalled());
    expect(deferredList).toHaveBeenLastCalledWith(expect.objectContaining({
      status: "",
      q: hash,
      offset: 0,
    }));
    expect(download).not.toHaveBeenCalled();
    expect(screen.getByRole("tab", { name: /Suk 待发送/ })).toHaveAttribute("aria-selected", "true");
  });
});

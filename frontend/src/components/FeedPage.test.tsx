import { useState, type ReactNode } from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { Modal, ToastHost } from "../ui";
import type { Category, FeedResponse, Source, Torrent } from "../types";
import { FEED_DEFAULTS } from "../urlState";
import { FEED_TIMEOUT_MS } from "../hooks/useFeedPagination";
import { filtersFromFeed, saveViews } from "../quickViews";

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

vi.mock("../api", () => ({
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
    retrySource: vi.fn(),
    externalApiCandidate: vi.fn().mockResolvedValue({
      configured: false, summary_line: "外部 API：未配置", production_enabled: false, credential_set: false,
    }),
    refresh: (...args: unknown[]) => refresh(...args),
    sourceWorks: (...args: unknown[]) => sourceWorks(...args),
    sourceWork: (...args: unknown[]) => sourceWork(...args),
    torrentRelations: (...args: unknown[]) => torrentRelations(...args),
  },
}));

import { ApiError } from "../api";
import { FeedPage } from "./FeedPage";
import { getSmart, rememberSmartRef, resetSmartStore, setSmart } from "../smart";

const row = {
  infohash: "a".repeat(40),
  title: "SSIS-001 テスト",
  code: "SSIS-001",
  code_key: "SSIS-001",
  size_bytes: 1024 ** 3,
  seeders: 12,
  leechers: 1,
  published_at: 1_800_000_000,
  source_kind: "nyaa",
  tags: [],
} as unknown as Torrent;

function feedTree(
  extra?: ReactNode,
  refreshToken = 0,
  onFeedApi?: (api: { list: () => Torrent[]; loadMore: () => Promise<void>; hasMore: () => boolean }) => void,
) {
  return (
    <ToastHost>
      <FeedPage
        blur={false}
        pageSize={48}
        onOpen={() => undefined}
        onFeedApi={onFeedApi}
        onDownload={async () => true}
        busy={new Set()}
        refreshToken={refreshToken}
        onStats={() => undefined}
      />
      {extra}
    </ToastHost>
  );
}

function renderFeed(extra?: ReactNode, refreshToken = 0) {
  return render(feedTree(extra, refreshToken));
}

function pressSlash(target: EventTarget, init: KeyboardEventInit = {}) {
  const event = new KeyboardEvent("keydown", {
    key: "/",
    bubbles: true,
    cancelable: true,
    ...init,
  });
  target.dispatchEvent(event);
  return event;
}

function ModalFixture() {
  const [open, setOpen] = useState(true);
  if (!open) return null;
  return (
    <Modal title="合成弹窗" onClose={() => setOpen(false)}>
      <button type="button">弹窗操作</button>
    </Modal>
  );
}

function metaResponse(sources: Source[], categories: Category[] = []) {
  return {
    sources: { items: sources, count: sources.length },
    presets: { items: [] },
    categories: { categories, filters: [] },
  };
}

function coverageResponse(selected: number, sourceId = 11) {
  return {
    source_id: sourceId,
    relations: selected,
    distinct_hashes: selected,
    groups: selected,
    missing_torrents: 0,
    identity_issue: 0,
    size: { conflict: 0, unknown: 0, out_of_range: 0, in_range: selected },
    time: { conflict: 0, trusted: selected, unknown: 0 },
    availability: { unknown: 0, known: selected },
    views: { default: selected, total: selected, preferred: selected, excluded: 0, selected },
    filters: {},
    as_of: 1_800_000_000,
  };
}

describe("FeedPage", () => {
  beforeEach(() => {
    window.scrollTo = vi.fn();
    window.matchMedia = vi.fn().mockReturnValue({
      matches: false,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    });
    class RO {
      observe() {}
      disconnect() {}
    }
    (globalThis as unknown as { ResizeObserver: typeof RO }).ResizeObserver = RO;
    window.localStorage.clear();
    window.history.replaceState(null, "", "/");
    resetSmartStore();
    feedScope.mockReset();
    sourceCoverage.mockReset().mockResolvedValue(null);
    smartDownload.mockReset();
    smartOperations.mockReset().mockResolvedValue({ ok: true, items: [], total: 0, limit: 40, offset: 0 });
    codeVersions.mockReset().mockResolvedValue({
      code: "SSIS-001", code_key: "SSIS-001", items: [], threshold: 2, probed: false,
    });
    codeLive.mockReset().mockResolvedValue({
      code: "SSIS-001", code_key: "SSIS-001", items: [], checked_at: 1_800_000_000, cached: false,
    });
    waitDeferred.mockReset().mockResolvedValue({ ok: true });
    refresh.mockReset().mockResolvedValue({ ok: true, new: 0 });
    sourceWorks.mockReset();
    sourceWork.mockReset();
    torrentRelations.mockReset().mockResolvedValue({ total: 0, items: [], limit: 20, offset: 0 });
    feed.mockReset().mockResolvedValue({
      items: [row],
      total: 1,
      page: 1,
      pages: 1,
      next_cursor: "",
    });
    bootstrapMeta.mockReset().mockResolvedValue({
      sources: { items: [] },
      presets: { items: [] },
      categories: { categories: [], filters: [] },
    });
    javdbFacets.mockReset().mockResolvedValue(null);
    sourceHealth.mockReset().mockResolvedValue({
      generated_at: 1_800_000_000,
      items: [],
      summary: { total: 0, enabled: 0, healthy: 0, attention: 0, counts: {} },
      worker: {
        alive: true,
        tick_age: 5,
        last_run: 1_799_999_990,
        next_run_at: 1_800_000_600,
        backoff_remaining: 0,
        backoff_until: null,
        running_source_id: null,
        running_source_name: null,
        running_since: null,
        retrying: false,
        error: null,
      },
    });
  });

  it("首屏渲染卡片，并把筛选参数交给接口", async () => {
    render(
      <ToastHost>
        <FeedPage
          blur={false}
          pageSize={48}
          onOpen={() => undefined}
          onDownload={async () => true}
          busy={new Set()}
          refreshToken={0}
          onStats={() => undefined}
        />
      </ToastHost>,
    );
    expect(await screen.findByText("SSIS-001 テスト")).toBeInTheDocument();
    await waitFor(() => expect(feed).toHaveBeenCalled());
    expect(feed.mock.calls[0][0]).toMatchObject({ page: 1, limit: 48, sort: "date" });
  });

  it("未显式指定排序时，单个 JavDB 来源使用 source_order；切回全部恢复 date", async () => {
    const user = userEvent.setup();
    const javdb = { id: 11, name: "JavDB 主源", kind: "javdb", enabled: true } as Source;
    const sukebei = { id: 12, name: "Sukebei", kind: "nyaa", enabled: true } as Source;
    bootstrapMeta.mockReset().mockResolvedValue({
      sources: { items: [javdb, sukebei], count: 2 },
      presets: { items: [] },
      categories: { categories: [], filters: [] },
    });
    render(
      <ToastHost>
        <FeedPage
          blur={false}
          pageSize={48}
          onOpen={() => undefined}
          onDownload={async () => true}
          busy={new Set()}
          refreshToken={0}
          onStats={() => undefined}
        />
      </ToastHost>,
    );
    await screen.findByText("SSIS-001 テスト");
    await waitFor(() => expect(feed.mock.calls.at(-1)?.[0]).toMatchObject({ sort: "date" }));
    const srcBar = await screen.findByRole("group", { name: "订阅源" });
    await user.click(within(srcBar).getByRole("button", { name: "JavDB" }));
    await waitFor(() => expect(feed.mock.calls.at(-1)?.[0]).toMatchObject({ source_id: 11, sort: "source_order" }));
    expect((screen.getByLabelText("排序") as HTMLSelectElement).value).toBe("source_order");
    await waitFor(() => {
      const stored = JSON.parse(window.localStorage.getItem("suk.feed.filters.v3") ?? "{}");
      expect(stored.src).toBe(11);
      expect(stored.sortExplicit).toBe(false);
    });
    expect(window.location.search).toContain("src=11");
    expect(window.location.search).not.toContain("sort=");

    await user.click(within(srcBar).getByRole("button", { name: /^全部/ }));
    await waitFor(() => expect(feed.mock.calls.at(-1)?.[0]).toMatchObject({ sort: "date" }));
    expect(feed.mock.calls.at(-1)?.[0].source_id).toBe(0);
    expect(window.location.search).not.toContain("sort=");
  });

  it("来源元数据异步加载时先保持隐式 date，确认 JavDB 后才切 source_order 且不写显式 sort", async () => {
    window.history.replaceState(null, "", "/?src=11");
    let resolveMeta: (value: unknown) => void = () => undefined;
    bootstrapMeta.mockReset().mockImplementationOnce(
      () => new Promise<unknown>((resolve) => { resolveMeta = resolve; }),
    );
    render(
      <ToastHost>
        <FeedPage
          blur={false}
          pageSize={48}
          onOpen={() => undefined}
          onDownload={async () => true}
          busy={new Set()}
          refreshToken={0}
          onStats={() => undefined}
        />
      </ToastHost>,
    );
    await screen.findByText("SSIS-001 テスト");
    await waitFor(() => expect(feed.mock.calls.at(-1)?.[0]).toMatchObject({ source_id: 11, sort: "date" }));
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 300)); });
    expect(window.location.search).not.toContain("sort=");
    expect(JSON.parse(window.localStorage.getItem("suk.feed.filters.v3") ?? "{}").sortExplicit).toBe(false);
    await act(async () => {
      resolveMeta({
        sources: { items: [{ id: 11, name: "JavDB 主源", kind: "javdb", enabled: true }], count: 1 },
        presets: { items: [] },
        categories: { categories: [], filters: [] },
      });
    });
    await waitFor(() => expect(feed.mock.calls.at(-1)?.[0]).toMatchObject({ source_id: 11, sort: "source_order" }));
    expect(window.location.search).not.toContain("sort=");
  });

  it.each(["date", "added"])("URL 显式 sort=%s 在 JavDB 来源下保持不变并写回链接", async (sort) => {
    window.history.replaceState(null, "", `/?src=11&sort=${sort}`);
    bootstrapMeta.mockReset().mockResolvedValue({
      sources: { items: [{ id: 11, name: "JavDB 主源", kind: "javdb", enabled: true }], count: 1 },
      presets: { items: [] },
      categories: { categories: [], filters: [] },
    });
    render(
      <ToastHost>
        <FeedPage
          blur={false}
          pageSize={48}
          onOpen={() => undefined}
          onDownload={async () => true}
          busy={new Set()}
          refreshToken={0}
          onStats={() => undefined}
        />
      </ToastHost>,
    );
    await screen.findByText("SSIS-001 テスト");
    await waitFor(() => expect(feed.mock.calls.at(-1)?.[0]).toMatchObject({ source_id: 11, sort }));
    expect((screen.getByLabelText("排序") as HTMLSelectElement).value).toBe(sort);
    await waitFor(() => {
      expect(window.location.search).toContain(`sort=${sort}`);
      const stored = JSON.parse(window.localStorage.getItem("suk.feed.filters.v3") ?? "{}");
      expect(stored.sort).toBe(sort);
      expect(stored.sortExplicit).toBe(true);
    });
  });

  it("版本弹窗与详情来源绑定已提交列表；切源时旧源卡片立即隐藏，B 成功后才用 B", async () => {
    const user = userEvent.setup();
    window.history.replaceState(null, "", "/?src=11");
    const sourceA = { id: 11, name: "源 A", kind: "nyaa", enabled: true } as Source;
    const sourceB = { id: 12, name: "源 B", kind: "nyaa", enabled: true } as Source;
    bootstrapMeta.mockReset().mockResolvedValue({
      sources: { items: [sourceA, sourceB], count: 2 },
      presets: { items: [] },
      categories: { categories: [], filters: [] },
    });
    const rowA = {
      ...row,
      infohash: "1".repeat(40),
      title: "A 源卡片",
      code: "AAA-001",
      code_key: "AAA001",
      source_kind: "nyaa",
    };
    const rowB = {
      ...row,
      infohash: "2".repeat(40),
      title: "B 源卡片",
      code: "BBB-001",
      code_key: "BBB001",
      source_kind: "nyaa",
    };
    let rejectB: (err: Error) => void = () => undefined;
    feed.mockReset()
      .mockResolvedValueOnce({ items: [rowA], total: 1, page: 1, pages: 1, next_cursor: "" })
      .mockImplementationOnce(() => new Promise<FeedResponse>((_resolve, reject) => { rejectB = reject; }))
      .mockResolvedValueOnce({ items: [rowB], total: 1, page: 1, pages: 1, next_cursor: "" });
    const onOpen = vi.fn();
    render(
      <ToastHost>
        <FeedPage
          blur={false}
          pageSize={48}
          onOpen={onOpen}
          onDownload={async () => true}
          busy={new Set()}
          refreshToken={0}
          onStats={() => undefined}
        />
      </ToastHost>,
    );
    expect(await screen.findByText("A 源卡片")).toBeInTheDocument();

    // A 为当前已提交结果时，详情和版本弹窗使用 A 的来源快照。
    await user.click(screen.getByRole("button", { name: "查看详情：A 源卡片" }));
    expect(onOpen.mock.calls.at(-1)?.[3]).toBe(11);
    await user.click(screen.getByRole("button", { name: "查看 AAA-001 的版本（1 个）" }));
    await waitFor(() => expect(codeVersions).toHaveBeenCalledTimes(1));
    expect(codeVersions.mock.calls[0][0]).toBe("AAA001");
    expect(codeVersions.mock.calls[0][1]).toBe(11);
    expect(codeVersions.mock.calls[0][3]).toMatchObject({ source_id: 11, sort: "date" });
    await user.click(within(screen.getByRole("dialog")).getByRole("button", { name: "关闭" }));

    const srcBar = await screen.findByRole("group", { name: "订阅源" });
    await user.click(within(srcBar).getByRole("button", { name: /源 B/ }));
    await waitFor(() => expect(feed.mock.calls.length).toBe(2));
    // 切源首帧/在途：旧 A 卡片不能继续作为当前列表显示。
    expect(screen.queryByText("A 源卡片")).toBeNull();
    expect(document.querySelector(".skeleton-grid")).not.toBeNull();

    // B 首屏失败后显示当前源错误，不保留 A 卡片。
    await act(async () => {
      rejectB(new Error("B 首屏失败"));
      await Promise.resolve();
    });
    expect(await screen.findByText(/加载失败：B 首屏失败/)).toBeInTheDocument();
    expect(screen.queryByText("A 源卡片")).toBeNull();
    expect(screen.getByRole("button", { name: "重试" })).toBeEnabled();

    // 重试 B 成功后才显示 B 的来源与查询快照。
    await user.click(screen.getByRole("button", { name: "重试" }));
    expect(await screen.findByText("B 源卡片")).toBeInTheDocument();
    expect(screen.queryByText("A 源卡片")).toBeNull();
    await user.click(screen.getByRole("button", { name: "查看详情：B 源卡片" }));
    expect(onOpen.mock.calls.at(-1)?.[3]).toBe(12);
    await user.click(screen.getByRole("button", { name: "查看 BBB-001 的版本（1 个）" }));
    await waitFor(() => expect(codeVersions).toHaveBeenCalledTimes(2));
    expect(codeVersions.mock.calls[1][0]).toBe("BBB001");
    expect(codeVersions.mock.calls[1][1]).toBe(12);
    expect(codeVersions.mock.calls[1][3]).toMatchObject({ source_id: 12, sort: "date" });
  });

  it("卡片站点位次使用已提交来源视图口径：切到全库时旧卡隐藏，成功后按全库口径", async () => {
    window.history.replaceState(null, "", "/?src=11");
    const user = userEvent.setup();
    const javdb = { id: 11, name: "JavDB 主源", kind: "javdb", enabled: true } as Source;
    const sukebei = { id: 12, name: "Sukebei", kind: "nyaa", enabled: true } as Source;
    bootstrapMeta.mockReset().mockResolvedValue({
      sources: { items: [javdb, sukebei], count: 2 },
      presets: { items: [] },
      categories: { categories: [], filters: [] },
    });
    const ranked = {
      ...row,
      site_rank: 0,
      site_rank_at: 1_800_000_000,
      site_rank_current: true,
      site_rank_state: "current",
      source_view: true,
    };
    feed.mockReset().mockResolvedValue({ items: [ranked], total: 1, page: 1, pages: 1, next_cursor: "" });
    const onOpen = vi.fn();
    render(
      <ToastHost>
        <FeedPage
          blur={false}
          pageSize={48}
          onOpen={onOpen}
          onDownload={async () => true}
          busy={new Set()}
          refreshToken={0}
          onStats={() => undefined}
        />
      </ToastHost>,
    );
    expect(await screen.findByText("SSIS-001 テスト")).toBeInTheDocument();
    await waitFor(() => expect(screen.getByText(/当前采样/)).toBeInTheDocument());
    await user.click(screen.getByRole("button", { name: "查看详情：SSIS-001 テスト" }));
    expect(onOpen.mock.calls.at(-1)?.[2]).toBe(true);
    let resolveMixed: (value: FeedResponse) => void = () => undefined;
    const before = feed.mock.calls.length;
    feed.mockImplementationOnce(() => new Promise<FeedResponse>((resolve) => { resolveMixed = resolve; }));
    const srcBar = screen.getByRole("group", { name: "订阅源" });
    await user.click(within(srcBar).getByRole("button", { name: /^全部/ }));
    await waitFor(() => expect(feed.mock.calls.length).toBe(before + 1));
    // 切源在途：旧 JavDB 卡片和站点位次不能当全库结果显示。
    expect(screen.queryByText("SSIS-001 テスト")).toBeNull();
    expect(screen.queryByText(/当前采样/)).toBeNull();
    await act(async () => {
      resolveMixed({ items: [ranked], total: 1, page: 1, pages: 1, next_cursor: "" });
    });
    expect(await screen.findByText("SSIS-001 テスト")).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByText(/站点位次/)).toBeNull());
    expect(screen.queryByText(/当前采样/)).toBeNull();
    await user.click(screen.getByRole("button", { name: "查看详情：SSIS-001 テスト" }));
    expect(onOpen.mock.calls.at(-1)?.[2]).toBe(false);
  });

  it("保存的显式排序视图应用及刷新后保持，不被 JavDB 隐式默认覆盖", async () => {
    const user = userEvent.setup();
    bootstrapMeta.mockReset().mockResolvedValue({
      sources: { items: [{ id: 11, name: "JavDB 主源", kind: "javdb", enabled: true }], count: 1 },
      presets: { items: [] },
      categories: { categories: [], filters: [] },
    });
    saveViews(null, [{
      id: "v1",
      name: "JavDB 最近收录",
      filters: filtersFromFeed({ ...FEED_DEFAULTS, src: 11, sort: "added", sortExplicit: true }),
      discover: null,
      pinned: true,
    }]);
    const first = render(
      <ToastHost>
        <FeedPage
          blur={false}
          pageSize={48}
          onOpen={() => undefined}
          onDownload={async () => true}
          busy={new Set()}
          refreshToken={0}
          onStats={() => undefined}
        />
      </ToastHost>,
    );
    await screen.findByText("SSIS-001 テスト");
    await user.click(await screen.findByRole("button", { name: /JavDB 最近收录/ }));
    await waitFor(() => expect(feed.mock.calls.at(-1)?.[0]).toMatchObject({ source_id: 11, sort: "added" }));
    await waitFor(() => {
      expect(window.location.search).toContain("sort=added");
      expect(window.location.search).toContain("src=11");
    });
    first.unmount();
    const before = feed.mock.calls.length;
    render(
      <ToastHost>
        <FeedPage
          blur={false}
          pageSize={48}
          onOpen={() => undefined}
          onDownload={async () => true}
          busy={new Set()}
          refreshToken={0}
          onStats={() => undefined}
        />
      </ToastHost>,
    );
    await waitFor(() => expect(feed.mock.calls.length).toBeGreaterThan(before));
    await waitFor(() => expect(feed.mock.calls.at(-1)?.[0]).toMatchObject({ source_id: 11, sort: "added" }));
  });

  it("浏览器历史返回无 src 的全库条目时按 URL 恢复全库，不继承缓存单源", async () => {
    const user = userEvent.setup();
    const javdb = { id: 11, name: "JavDB 主源", kind: "javdb", enabled: true } as Source;
    const sukebei = { id: 12, name: "Sukebei", kind: "nyaa", enabled: true } as Source;
    bootstrapMeta.mockReset().mockResolvedValue({
      sources: { items: [javdb, sukebei], count: 2 },
      presets: { items: [] },
      categories: { categories: [], filters: [] },
    });
    render(
      <ToastHost>
        <FeedPage
          blur={false}
          pageSize={48}
          onOpen={() => undefined}
          onDownload={async () => true}
          busy={new Set()}
          refreshToken={0}
          onStats={() => undefined}
        />
      </ToastHost>,
    );
    await screen.findByText("SSIS-001 テスト");
    await waitFor(() => expect(feed.mock.calls.at(-1)?.[0]).toMatchObject({ source_id: 0, sort: "date" }));
    const srcBar = await screen.findByRole("group", { name: "订阅源" });
    await user.click(within(srcBar).getByRole("button", { name: "JavDB" }));
    await waitFor(() => expect(feed.mock.calls.at(-1)?.[0]).toMatchObject({ source_id: 11, sort: "source_order" }));
    await waitFor(() => expect(window.location.search).toContain("src=11"));

    window.history.replaceState(null, "", "/");
    act(() => { window.dispatchEvent(new PopStateEvent("popstate")); });
    await waitFor(() => expect(feed.mock.calls.at(-1)?.[0]).toMatchObject({ source_id: 0, sort: "date" }));
    expect(window.location.search).toBe("");

    window.history.replaceState(null, "", "/?src=11");
    act(() => { window.dispatchEvent(new PopStateEvent("popstate")); });
    await waitFor(() => expect(feed.mock.calls.at(-1)?.[0]).toMatchObject({ source_id: 11, sort: "source_order" }));
  });

  it("无 sort 的来源深链接首次打开也使用隐式排序，不继承本地显式排序缓存", async () => {
    window.history.replaceState(null, "", "/?src=11");
    window.localStorage.setItem("suk.feed.filters.v3", JSON.stringify({
      ...FEED_DEFAULTS, src: 11, sort: "added", sortExplicit: true,
    }));
    bootstrapMeta.mockReset().mockResolvedValue({
      sources: { items: [{ id: 11, name: "JavDB 主源", kind: "javdb", enabled: true }], count: 1 },
      presets: { items: [] },
      categories: { categories: [], filters: [] },
    });
    render(
      <ToastHost>
        <FeedPage
          blur={false}
          pageSize={48}
          onOpen={() => undefined}
          onDownload={async () => true}
          busy={new Set()}
          refreshToken={0}
          onStats={() => undefined}
        />
      </ToastHost>,
    );
    await screen.findByText("SSIS-001 テスト");
    await waitFor(() => expect(feed.mock.calls.at(-1)?.[0]).toMatchObject({ source_id: 11, sort: "source_order" }));
    await waitFor(() => {
      const stored = JSON.parse(window.localStorage.getItem("suk.feed.filters.v3") ?? "{}");
      expect(stored.sort).toBe("date");
      expect(stored.sortExplicit).toBe(false);
    });
    expect(window.location.search).not.toContain("sort=");
  });

  it("筛选草稿切来源时按草稿来源显示排序选项/生效值，显式 source_order 不适用时统一显示 date 并可恢复", async () => {
    window.history.replaceState(null, "", "/?src=11&sort=source_order");
    const user = userEvent.setup();
    const javdb = { id: 11, name: "JavDB 主源", kind: "javdb", enabled: true } as Source;
    const sukebei = { id: 12, name: "Sukebei", kind: "nyaa", enabled: true } as Source;
    bootstrapMeta.mockReset().mockResolvedValue({
      sources: { items: [javdb, sukebei], count: 2 },
      presets: { items: [] },
      categories: { categories: [], filters: [] },
    });
    const { container } = render(
      <ToastHost>
        <FeedPage
          blur={false}
          pageSize={48}
          onOpen={() => undefined}
          onDownload={async () => true}
          busy={new Set()}
          refreshToken={0}
          onStats={() => undefined}
        />
      </ToastHost>,
    );
    await screen.findByText("SSIS-001 テスト");
    await waitFor(() => expect(feed.mock.calls.at(-1)?.[0]).toMatchObject({ source_id: 11, sort: "source_order" }));
    expect(container.querySelector(".filter-chip")?.textContent).toContain("站点位次");

    await user.click(container.querySelector(".filter-toggle") as HTMLElement);
    const sheet = screen.getByRole("dialog", { name: "筛选工作台" });
    const sourceSelect = within(sheet).getByLabelText("来源") as HTMLSelectElement;
    const sortSelect = within(sheet).getByLabelText("排序") as HTMLSelectElement;
    expect(sortSelect.value).toBe("source_order");
    expect([...sortSelect.options].some((opt) => opt.value === "source_order")).toBe(true);
    await user.selectOptions(sourceSelect, "0");
    expect(sortSelect.value).toBe("date");
    expect([...sortSelect.options].some((opt) => opt.value === "source_order")).toBe(false);
    await user.click(within(sheet).getByRole("button", { name: "应用筛选" }));
    await waitFor(() => expect(feed.mock.calls.at(-1)?.[0]).toMatchObject({ source_id: 0, sort: "date" }));
    expect((screen.getByLabelText("排序") as HTMLSelectElement).value).toBe("date");
    expect(container.querySelector(".filter-chip")?.textContent).toContain("最新发现");
    expect(container.querySelector(".filter-chip")?.textContent).not.toContain("站点位次");
    await waitFor(() => {
      expect(window.location.search).toContain("sort=source_order");
      expect(window.location.search).not.toContain("src=11");
    });

    const srcBar = screen.getByRole("group", { name: "订阅源" });
    await user.click(within(srcBar).getByRole("button", { name: "JavDB" }));
    await waitFor(() => expect(feed.mock.calls.at(-1)?.[0]).toMatchObject({ source_id: 11, sort: "source_order" }));
    expect((screen.getByLabelText("排序") as HTMLSelectElement).value).toBe("source_order");
    expect(container.querySelector(".filter-chip")?.textContent).toContain("站点位次");
  });

  it("筛选草稿从全库切到 JavDB 时选项与生效值按草稿来源切到 source_order", async () => {
    const user = userEvent.setup();
    const javdb = { id: 11, name: "JavDB 主源", kind: "javdb", enabled: true } as Source;
    const sukebei = { id: 12, name: "Sukebei", kind: "nyaa", enabled: true } as Source;
    bootstrapMeta.mockReset().mockResolvedValue({
      sources: { items: [javdb, sukebei], count: 2 },
      presets: { items: [] },
      categories: { categories: [], filters: [] },
    });
    const { container } = render(
      <ToastHost>
        <FeedPage
          blur={false}
          pageSize={48}
          onOpen={() => undefined}
          onDownload={async () => true}
          busy={new Set()}
          refreshToken={0}
          onStats={() => undefined}
        />
      </ToastHost>,
    );
    await screen.findByText("SSIS-001 テスト");
    await screen.findByRole("group", { name: "订阅源" });
    await user.click(container.querySelector(".filter-toggle") as HTMLElement);
    const sheet = screen.getByRole("dialog", { name: "筛选工作台" });
    const sourceSelect = within(sheet).getByLabelText("来源") as HTMLSelectElement;
    const sortSelect = within(sheet).getByLabelText("排序") as HTMLSelectElement;
    expect(sortSelect.value).toBe("date");
    expect([...sortSelect.options].some((opt) => opt.value === "source_order")).toBe(false);
    await user.selectOptions(sourceSelect, "11");
    expect(sortSelect.value).toBe("source_order");
    expect([...sortSelect.options].some((opt) => opt.value === "source_order")).toBe(true);
    await user.click(within(sheet).getByRole("button", { name: "应用筛选" }));
    await waitFor(() => expect(feed.mock.calls.at(-1)?.[0]).toMatchObject({ source_id: 11, sort: "source_order" }));
    await waitFor(() => {
      expect(window.location.search).toContain("src=11");
      expect(window.location.search).not.toContain("sort=");
    });
    expect([...container.querySelectorAll(".filter-chip")].some((el) => el.textContent?.includes("排序："))).toBe(false);
  });

  it("切换排序未返回/失败时旧卡保持已提交 first_seen 文案，成功后切到 date 回退", async () => {
    window.history.replaceState(null, "", "/?sort=first_seen");
    const user = userEvent.setup();
    const timedRow = {
      ...row,
      group_time_at: 1_799_500_000,
      group_time_kind: "first_seen",
      group_time_precision: "second",
      group_time_hash: "b".repeat(40),
      torrent_posted_at: 1_799_000_000,
      time_kind: "source_published",
      time_precision: "second",
      time_is_proxy: false,
    };
    let rejectNext: (err: Error) => void = () => undefined;
    feed.mockReset()
      .mockResolvedValueOnce({ items: [timedRow], total: 1, page: 1, pages: 1, next_cursor: "" })
      .mockImplementationOnce(() => new Promise((_resolve, reject) => { rejectNext = reject; }));
    const { container } = render(
      <ToastHost>
        <FeedPage
          blur={false}
          pageSize={48}
          onOpen={() => undefined}
          onDownload={async () => true}
          busy={new Set()}
          refreshToken={0}
          onStats={() => undefined}
        />
      </ToastHost>,
    );
    await screen.findByText("SSIS-001 テスト");
    const cardTitle = () => container.querySelector(".card-time-row")?.getAttribute("title") ?? "";
    await waitFor(() => expect(feed.mock.calls.at(-1)?.[0]).toMatchObject({ sort: "first_seen" }));
    expect(cardTitle()).toContain("主动选择 first_seen");
    expect(cardTitle()).not.toContain("date 回退");

    await user.selectOptions(screen.getByLabelText("排序"), "date");
    await waitFor(() => expect(feed.mock.calls.length).toBe(2));
    expect(cardTitle()).toContain("主动选择 first_seen");
    expect(cardTitle()).not.toContain("date 回退");

    await act(async () => { rejectNext(new Error("模拟网络失败")); });
    await screen.findByText(/新筛选未加载成功：模拟网络失败/);
    expect(cardTitle()).toContain("主动选择 first_seen");
    expect(cardTitle()).not.toContain("date 回退");

    feed.mockResolvedValueOnce({ items: [timedRow], total: 1, page: 1, pages: 1, next_cursor: "" });
    await user.click(screen.getByRole("button", { name: "重试" }));
    await waitFor(() => expect(feed.mock.calls.length).toBe(3));
    await waitFor(() => expect(cardTitle()).toContain("date 回退"));
    expect(cardTitle()).not.toContain("主动选择 first_seen");
  });

  it("切换新发现未返回时旧卡保持已提交文案，成功后按新发现口径解释", async () => {
    const user = userEvent.setup();
    const timedRow = {
      ...row,
      group_time_at: 1_799_500_000,
      group_time_kind: "first_seen",
      group_time_precision: "second",
      group_time_hash: "b".repeat(40),
      torrent_posted_at: 1_799_000_000,
      time_kind: "source_published",
      time_precision: "second",
      time_is_proxy: false,
    };
    let resolveDiscover: (value: FeedResponse) => void = () => undefined;
    feed.mockReset()
      .mockResolvedValueOnce({ items: [timedRow], total: 1, page: 1, pages: 1, next_cursor: "" })
      .mockImplementationOnce(() => new Promise<FeedResponse>((resolve) => { resolveDiscover = resolve; }));
    const { container } = render(
      <ToastHost>
        <FeedPage
          blur={false}
          pageSize={48}
          onOpen={() => undefined}
          onDownload={async () => true}
          busy={new Set()}
          refreshToken={0}
          onStats={() => undefined}
        />
      </ToastHost>,
    );
    await screen.findByText("SSIS-001 テスト");
    const cardTitle = () => container.querySelector(".card-time-row")?.getAttribute("title") ?? "";
    await waitFor(() => expect(feed.mock.calls.at(-1)?.[0]).toMatchObject({ sort: "date" }));
    expect(cardTitle()).toContain("date 回退");

    await user.click(screen.getByRole("button", { name: "新发现" }));
    await waitFor(() => expect(feed.mock.calls.length).toBe(2));
    expect(cardTitle()).toContain("date 回退");
    expect(cardTitle()).not.toContain("新发现分组时间");

    await act(async () => {
      resolveDiscover({
        items: [{ ...timedRow, group_time_kind: "discovered" }],
        total: 1, page: 1, pages: 1, next_cursor: "",
      });
    });
    await waitFor(() => expect(cardTitle()).toContain("新发现分组时间"));
    expect(screen.getByText("新发现")).toBeTruthy();

    let resolveBack: (value: FeedResponse) => void = () => undefined;
    feed.mockImplementationOnce(() => new Promise<FeedResponse>((resolve) => { resolveBack = resolve; }));
    await user.click(screen.getByRole("button", { name: "返回种子库" }));
    await waitFor(() => expect(feed.mock.calls.length).toBe(3));
    expect(cardTitle()).toContain("新发现分组时间");
    expect(cardTitle()).not.toContain("date 回退");
    await act(async () => {
      resolveBack({ items: [timedRow], total: 1, page: 1, pages: 1, next_cursor: "" });
    });
    await waitFor(() => expect(cardTitle()).toContain("date 回退"));
    expect(cardTitle()).not.toContain("新发现分组时间");
  });

  it("续页游标失效时丢弃旧游标、按当前查询重载首屏并显示可见提示", async () => {
    const user = userEvent.setup();
    const freshRow = { ...row, infohash: "f".repeat(40), title: "重载后的首屏" };
    const detail = "排序或筛选条件已变化，请从第一页重新加载";
    feed.mockReset()
      .mockResolvedValueOnce({ items: [row], total: 2, page: 1, pages: 2, next_cursor: "old-cursor" })
      .mockRejectedValueOnce(new ApiError(detail, 400, "cursor_invalid", {
        ok: false, code: "cursor_invalid", error: detail, detail,
      }))
      .mockResolvedValueOnce({ items: [freshRow], total: 1, page: 1, pages: 1, next_cursor: "" });
    render(
      <ToastHost>
        <FeedPage
          blur={false}
          pageSize={48}
          onOpen={() => undefined}
          onDownload={async () => true}
          busy={new Set()}
          refreshToken={0}
          onStats={() => undefined}
        />
      </ToastHost>,
    );
    expect(await screen.findByText("SSIS-001 テスト")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "加载更多" }));
    await waitFor(() => expect(feed.mock.calls.length).toBe(3));
    expect(feed.mock.calls[2][0]).toMatchObject({ page: 1, sort: "date" });
    expect(feed.mock.calls[2][0].cursor).toBeUndefined();
    expect(await screen.findByText("重载后的首屏")).toBeInTheDocument();
    expect(screen.queryByText("SSIS-001 テスト")).toBeNull();
    expect(screen.getByText(/游标已失效，已按当前筛选重新加载第一页/)).toBeInTheDocument();
    expect(screen.queryByText(/下一页加载失败/)).toBeNull();
  });

  it("续页游标失效且首屏重载失败时保留旧列表、阻断续页并显示明确失败提示", async () => {
    const user = userEvent.setup();
    const detail = "排序或筛选条件已变化，请从第一页重新加载";
    feed.mockReset()
      .mockResolvedValueOnce({ items: [row], total: 2, page: 1, pages: 2, next_cursor: "old-cursor" })
      .mockRejectedValueOnce(new ApiError(detail, 400, "cursor_invalid", {
        ok: false, code: "cursor_invalid", error: detail, detail,
      }))
      .mockRejectedValueOnce(new ApiError("网络不可用", 0, "network"))
      .mockRejectedValueOnce(new ApiError("仍不可用", 0, "network"));
    type FeedApi = { list: () => Torrent[]; loadMore: () => Promise<void>; hasMore: () => boolean };
    let feedApi: FeedApi = { list: () => [], loadMore: async () => undefined, hasMore: () => false };
    render(
      <ToastHost>
        <FeedPage
          blur={false}
          pageSize={48}
          onOpen={() => undefined}
          onDownload={async () => true}
          busy={new Set()}
          refreshToken={0}
          onStats={() => undefined}
          onFeedApi={(api) => { feedApi = api; }}
        />
      </ToastHost>,
    );
    expect(await screen.findByText("SSIS-001 テスト")).toBeInTheDocument();
    await waitFor(() => expect(feedApi.hasMore()).toBe(true));
    await user.click(screen.getByRole("button", { name: "加载更多" }));
    expect(await screen.findByText(/游标已失效，重新加载第一页失败：网络不可用/)).toBeInTheDocument();
    expect(screen.getByText("SSIS-001 テスト")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "重试加载第一页" })).toBeInTheDocument();
    expect(screen.queryByText(/下一页加载失败/)).toBeNull();
    expect(screen.queryByRole("button", { name: "加载更多" })).toBeNull();
    expect(feedApi.hasMore()).toBe(false);
    await act(async () => { await feedApi.loadMore(); });
    expect(feed.mock.calls.length).toBe(3);
    await user.click(screen.getByRole("button", { name: "重试加载第一页" }));
    expect(await screen.findByText(/游标已失效，重新加载第一页失败：仍不可用/)).toBeInTheDocument();
    expect(feed.mock.calls.length).toBe(4);
    expect(feedApi.hasMore()).toBe(false);
    expect(screen.queryByRole("button", { name: "加载更多" })).toBeNull();
  });

  it("A 阻断后切 B 首屏失败不显示 A 内容或重试，回 A 重新加载", async () => {
    const user = userEvent.setup();
    const javdb = { id: 11, name: "JavDB 主源", kind: "javdb", enabled: true } as Source;
    const sukebei = { id: 12, name: "Sukebei", kind: "nyaa", enabled: true } as Source;
    bootstrapMeta.mockReset().mockResolvedValue({
      sources: { items: [javdb, sukebei], count: 2 },
      presets: { items: [] },
      categories: { categories: [], filters: [] },
    });
    const detail = "排序或筛选条件已变化，请从第一页重新加载";
    feed.mockReset()
      .mockResolvedValueOnce({ items: [row], total: 2, page: 1, pages: 2, next_cursor: "old-cursor" })
      .mockRejectedValueOnce(new ApiError(detail, 400, "cursor_invalid", {
        ok: false, code: "cursor_invalid", error: detail, detail,
      }))
      .mockRejectedValueOnce(new ApiError("A 恢复失败", 0, "network"))
      .mockRejectedValueOnce(new ApiError("B 首屏失败", 0, "network"))
      .mockRejectedValueOnce(new ApiError("A 再失败", 0, "network"));
    render(
      <ToastHost>
        <FeedPage
          blur={false}
          pageSize={48}
          onOpen={() => undefined}
          onDownload={async () => true}
          busy={new Set()}
          refreshToken={0}
          onStats={() => undefined}
        />
      </ToastHost>,
    );
    expect(await screen.findByText("SSIS-001 テスト")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "加载更多" }));
    expect(await screen.findByText(/游标已失效，重新加载第一页失败：A 恢复失败/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "重试加载第一页" })).toBeInTheDocument();

    const srcBar = await screen.findByRole("group", { name: "订阅源" });
    await user.click(within(srcBar).getByRole("button", { name: /Sukebei/ }));
    expect(await screen.findByText(/加载失败：B 首屏失败/)).toBeInTheDocument();
    expect(screen.queryByText(/游标已失效/)).toBeNull();
    expect(screen.queryByRole("button", { name: "重试加载第一页" })).toBeNull();
    expect(screen.queryByText("SSIS-001 テスト")).toBeNull();
    expect(screen.getByRole("button", { name: "重试" })).toBeEnabled();

    await user.click(within(srcBar).getByRole("button", { name: /^全部/ }));
    expect(await screen.findByText(/加载失败：A 再失败/)).toBeInTheDocument();
    expect(screen.queryByText(/B 首屏失败/)).toBeNull();
    expect(screen.queryByText("SSIS-001 テスト")).toBeNull();
    expect(screen.getByRole("button", { name: "重试" })).toBeEnabled();
  });

  it("游标自动重载期间触底/按钮/详情续页均被阻断，成功后用新游标续页", async () => {
    const freshRow = { ...row, infohash: "f".repeat(40), title: "恢复首屏" };
    const nextRow = {
      ...row, infohash: "e".repeat(40), title: "下一页",
      code: "SSIS-002", code_key: "SSIS-002", group_key: "c:SSIS-002",
    };
    const detail = "排序或筛选条件已变化，请从第一页重新加载";
    let resolveReload: (value: FeedResponse) => void = () => undefined;
    let sentinelCb: ((entries: IntersectionObserverEntry[]) => void) | null = null;
    const g = globalThis as unknown as { IntersectionObserver?: unknown };
    const prevIO = g.IntersectionObserver;
    class IO {
      cb: (entries: IntersectionObserverEntry[]) => void;
      constructor(cb: (entries: IntersectionObserverEntry[]) => void) { this.cb = cb; }
      observe(el: Element) { if (el.classList.contains("feed-sentinel")) sentinelCb = this.cb; }
      disconnect() {}
    }
    g.IntersectionObserver = IO;
    try {
      feed.mockReset()
        .mockResolvedValueOnce({ items: [row], total: 2, page: 1, pages: 2, next_cursor: "old-cursor" })
        .mockRejectedValueOnce(new ApiError(detail, 400, "cursor_invalid", {
          ok: false, code: "cursor_invalid", error: detail, detail,
        }))
        .mockImplementationOnce(() => new Promise<FeedResponse>((resolve) => { resolveReload = resolve; }))
        .mockResolvedValueOnce({ items: [nextRow], total: 2, page: 2, pages: 2, next_cursor: "" });
      type FeedApi = { list: () => Torrent[]; loadMore: () => Promise<void>; hasMore: () => boolean };
      let feedApi: FeedApi = { list: () => [], loadMore: async () => undefined, hasMore: () => false };
      render(
        <ToastHost>
          <FeedPage
            blur={false}
            pageSize={48}
            onOpen={() => undefined}
            onDownload={async () => true}
            busy={new Set()}
            refreshToken={0}
            onStats={() => undefined}
            onFeedApi={(api) => { feedApi = api; }}
          />
        </ToastHost>,
      );
      expect(await screen.findByText("SSIS-001 テスト")).toBeInTheDocument();
      await waitFor(() => expect(feedApi.hasMore()).toBe(true));
      const triggerSentinel = () => act(() => {
        sentinelCb?.([{ isIntersecting: true }] as IntersectionObserverEntry[]);
      });
      triggerSentinel();
      await waitFor(() => expect(feed.mock.calls.length).toBe(3));
      expect(screen.getByText(/正在按当前筛选重新加载第一页/)).toBeInTheDocument();
      expect(screen.queryByRole("button", { name: "加载更多" })).toBeNull();
      expect(feedApi.hasMore()).toBe(false);
      triggerSentinel();
      await act(async () => { await feedApi.loadMore(); });
      expect(feed.mock.calls.length).toBe(3);

      await act(async () => {
        resolveReload({
          items: [freshRow], total: 2, page: 1, pages: 2, next_cursor: "new-cursor",
        });
      });
      expect(await screen.findByText("恢复首屏")).toBeInTheDocument();
      expect(screen.getByText(/游标已失效，已按当前筛选重新加载第一页/)).toBeInTheDocument();
      expect(feedApi.hasMore()).toBe(true);
      expect(screen.getByRole("button", { name: "加载更多" })).toBeInTheDocument();
      triggerSentinel();
      await waitFor(() => expect(feed.mock.calls.length).toBe(4));
      expect(feed.mock.calls[3][0]).toMatchObject({ page: 2, cursor: "new-cursor" });
      expect(await screen.findByText("下一页")).toBeInTheDocument();
    } finally {
      if (prevIO === undefined) delete g.IntersectionObserver;
      else g.IntersectionObserver = prevIO;
    }
  });

  it("保存的隐式默认视图在 JavDB 来源下仍按 source_order 解析", async () => {
    const user = userEvent.setup();
    bootstrapMeta.mockReset().mockResolvedValue({
      sources: { items: [{ id: 11, name: "JavDB 主源", kind: "javdb", enabled: true }], count: 1 },
      presets: { items: [] },
      categories: { categories: [], filters: [] },
    });
    saveViews(null, [{
      id: "v2",
      name: "JavDB 默认",
      filters: filtersFromFeed({ ...FEED_DEFAULTS, src: 11 }),
      discover: null,
      pinned: true,
    }]);
    render(
      <ToastHost>
        <FeedPage
          blur={false}
          pageSize={48}
          onOpen={() => undefined}
          onDownload={async () => true}
          busy={new Set()}
          refreshToken={0}
          onStats={() => undefined}
        />
      </ToastHost>,
    );
    await screen.findByText("SSIS-001 テスト");
    await user.click(await screen.findByRole("button", { name: /JavDB 默认/ }));
    await waitFor(() => expect(feed.mock.calls.at(-1)?.[0]).toMatchObject({ source_id: 11, sort: "source_order" }));
  });

  it("点筛选打开面板，勾选后重新请求", async () => {
    const user = userEvent.setup();
    const { container } = render(
      <ToastHost>
        <FeedPage
          blur={false}
          pageSize={48}
          onOpen={() => undefined}
          onDownload={async () => true}
          busy={new Set()}
          refreshToken={0}
          onStats={() => undefined}
        />
      </ToastHost>,
    );
    await screen.findByText("SSIS-001 テスト");
    await user.click(container.querySelector(".filter-toggle") as HTMLElement);
    expect(screen.getByRole("dialog", { name: "筛选工作台" })).toBeInTheDocument();
    // 浮层必须锚在 .toolbar（position:relative）里，否则桌面端会落到视口外
    expect(container.querySelector(".toolbar #filter-sheet")).not.toBeNull();
    const before = feed.mock.calls.length;
    await user.click(screen.getByLabelText("隐藏已浏览"));
    // v2026-12-23t：只改草稿，不发请求、不写 URL
    expect(feed.mock.calls.length).toBe(before);
    expect(screen.getAllByText("已修改 1 项").length).toBeGreaterThan(0);
    await user.click(screen.getByRole("button", { name: "应用筛选" }));
    await waitFor(() =>
      expect(feed.mock.calls.at(-1)?.[0]).toMatchObject({ hide_viewed: true }),
    );
  });

  it("取消筛选工作台：草稿不生效，也不产生请求", async () => {
    const user = userEvent.setup();
    const { container } = render(
      <ToastHost>
        <FeedPage
          blur={false}
          pageSize={48}
          onOpen={() => undefined}
          onDownload={async () => true}
          busy={new Set()}
          refreshToken={0}
          onStats={() => undefined}
        />
      </ToastHost>,
    );
    await screen.findByText("SSIS-001 テスト");
    await user.click(container.querySelector(".filter-toggle") as HTMLElement);
    const sheet = screen.getByRole("dialog", { name: "筛选工作台" });
    const before = feed.mock.calls.length;
    await user.selectOptions(within(sheet).getByRole("combobox", { name: "下载记录" }), "current");
    expect(feed.mock.calls.length).toBe(before);
    await user.click(within(sheet).getByRole("button", { name: "取消" }));
    expect(screen.queryByRole("dialog", { name: "筛选工作台" })).toBeNull();
    expect(feed.mock.calls.length).toBe(before);
    await user.click(container.querySelector(".filter-toggle") as HTMLElement);
    expect(
      (screen.getByRole("dialog", { name: "筛选工作台" }).querySelector("select[title]") as HTMLSelectElement),
    ).toBeTruthy();
  });

  it("点采集源状态打开健康面板", async () => {
    const user = userEvent.setup();
    const { container } = render(
      <ToastHost>
        <FeedPage
          blur={false}
          pageSize={48}
          onOpen={() => undefined}
          onDownload={async () => true}
          busy={new Set()}
          refreshToken={0}
          onStats={() => undefined}
        />
      </ToastHost>,
    );
    await screen.findByText("SSIS-001 テスト");
    await user.click(container.querySelector(".source-health-toggle") as HTMLElement);
    expect(screen.getByRole("dialog", { name: "采集源状态" })).toBeInTheDocument();
    await waitFor(() => expect(sourceHealth).toHaveBeenCalledTimes(1));
    expect(await screen.findByText("还没有配置订阅源。")).toBeInTheDocument();
  });

  it("默认请求优选视图，切换主视图会重新请求", async () => {
    const user = userEvent.setup();
    render(
      <ToastHost>
        <FeedPage
          blur={false}
          pageSize={48}
          onOpen={() => undefined}
          onDownload={async () => true}
          busy={new Set()}
          refreshToken={0}
          onStats={() => undefined}
        />
      </ToastHost>,
    );
    await screen.findByText("SSIS-001 テスト");
    await waitFor(() => expect(feed).toHaveBeenCalled());
    expect(feed.mock.calls.at(-1)?.[0]).toMatchObject({ preferred: "preferred", limit: 48 });
    const group = screen.getByRole("group", { name: "主视图" });
    await user.click(within(group).getByRole("button", { name: "全部" }));
    await waitFor(() =>
      expect(feed.mock.calls.at(-1)?.[0]).toMatchObject({ preferred: "" }),
    );
  });

  it("优选视图与 ≥10 GiB 冲突时给出提示，不悄悄改用户设置", async () => {
    const user = userEvent.setup();
    render(
      <ToastHost>
        <FeedPage
          blur={false}
          pageSize={48}
          onOpen={() => undefined}
          onDownload={async () => true}
          busy={new Set()}
          refreshToken={0}
          onStats={() => undefined}
        />
      </ToastHost>,
    );
    await screen.findByText("SSIS-001 テスト");
    await user.click(screen.getByRole("button", { name: /^筛选/ }));
    const sheet = screen.getByRole("dialog", { name: "筛选工作台" });
    const before = feed.mock.calls.length;
    await user.selectOptions(within(sheet).getByLabelText("体积"), String(10 * 1024 ** 3));
    // 草稿里就给出冲突提示；尚未应用，所以还没有新请求
    expect(screen.getByText(/草稿里「优选」只包含 1–10 GiB/)).toBeInTheDocument();
    expect(feed.mock.calls.length).toBe(before);
    await user.click(within(sheet).getByRole("button", { name: "应用筛选" }));
    await waitFor(() =>
      expect(feed.mock.calls.at(-1)?.[0]).toMatchObject({ preferred: "preferred", min_size: 10 * 1024 ** 3 }),
    );
  });

  it("智能下载一次点击：先取范围凭证，再提交精确请求，成功只补丁选中 hash", async () => {
    const user = userEvent.setup();
    const onSmartDone = vi.fn();
    const onDownload = vi.fn(async () => true);
    const onGoDownloads = vi.fn();
    feedScope.mockResolvedValue({
      ok: true, scope_token: "scope-token", expires_at: 1_800_000_600, mode: "work", target: "SSIS-001",
    });
    const selected = {
      code: "SSIS-001", code_key: "SSIS-001", infohash: "b".repeat(40), source_id: 1,
      evidence_rev: "rev-b", source_name: "JavDB 主源", quality_label: "4K",
      size_bytes: 6 * 1024 ** 3, seeders: 7, checked_at: 1_800_000_000,
    };
    smartDownload.mockResolvedValue({
      ok: true, request_id: "req-1", status: "sent", selected,
      candidate_summary: { included: 3, excluded: 0, probed: 3, available: 1, unknown: 0, truncated: false },
      qbit_result: { ok: true, accepted: true },
    });
    render(
      <ToastHost>
        <FeedPage
          blur={false}
          pageSize={48}
          onOpen={() => undefined}
          onDownload={onDownload}
          busy={new Set()}
          refreshToken={0}
          onStats={() => undefined}
          onSmartDone={onSmartDone}
          onGoDownloads={onGoDownloads}
        />
      </ToastHost>,
    );
    await screen.findByText("SSIS-001 テスト");
    await user.click(screen.getByRole("button", { name: "一键发送：SSIS-001" }));
    await waitFor(() => expect(feedScope).toHaveBeenCalledTimes(1));
    expect(feedScope.mock.calls[0][1]).toMatchObject({ mode: "work", code_key: "SSIS-001" });
    expect(feedScope.mock.calls[0][0]).toMatchObject({ preferred: "preferred", limit: 48 });
    await waitFor(() => expect(smartDownload).toHaveBeenCalledTimes(1));
    const body = smartDownload.mock.calls[0][0];
    expect(body).toMatchObject({ mode: "work", code_key: "SSIS-001", scope_token: "scope-token" });
    expect(body.request_id).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
    expect(body.infohash).toBeUndefined();
    expect(body.source_id).toBeUndefined();
    await waitFor(() => expect(onSmartDone).toHaveBeenCalledWith(selected, "sent"));
    expect(onDownload).not.toHaveBeenCalled();
    const done = screen.getByRole("button", { name: "查看任务：SSIS-001" });
    expect(done).toBeEnabled();
    expect(await screen.findAllByText(/已送入 qB · 6.0 GiB/)).toBeTruthy();
    expect(screen.getByText(/已核验 3 \/ 候选 3/)).toBeInTheDocument();
    await user.click(done);
    expect(onGoDownloads).toHaveBeenCalledWith(selected.infohash);
  });

  it("智能下载未命中时不打已发送补丁，也不调用手动发送", async () => {
    const user = userEvent.setup();
    const onSmartDone = vi.fn();
    const onDownload = vi.fn(async () => true);
    feedScope.mockResolvedValue({ ok: true, scope_token: "t", expires_at: 1, mode: "work", target: "SSIS-001" });
    smartDownload.mockResolvedValue({
      ok: false, request_id: "req-2", status: "no_live", submit_disposition: "not_attempted", error: "实测做种均低于阈值",
      candidate_summary: { included: 2, excluded: 1, probed: 2, available: 0, unknown: 0, truncated: false },
    });
    render(
      <ToastHost>
        <FeedPage
          blur={false}
          pageSize={48}
          onOpen={() => undefined}
          onDownload={onDownload}
          busy={new Set()}
          refreshToken={0}
          onStats={() => undefined}
          onSmartDone={onSmartDone}
        />
      </ToastHost>,
    );
    await screen.findByText("SSIS-001 テスト");
    await user.click(screen.getByRole("button", { name: "一键发送：SSIS-001" }));
    await waitFor(() => expect(onDownload).not.toHaveBeenCalled());
    await waitFor(() => expect(screen.getAllByText(/实测做种均低于阈值/).length).toBeGreaterThan(0));
    expect(onSmartDone).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "重试发送：SSIS-001" })).toBeEnabled();
  });

  it("服务端证明未提交的 unknown 可显式重新核验，且生成新请求编号", async () => {
    const user = userEvent.setup();
    feedScope.mockResolvedValue({ ok: true, scope_token: "t", expires_at: 1, mode: "work", target: "SSIS-001" });
    smartDownload
      .mockResolvedValueOnce({
        ok: false, request_id: "req-u1", status: "unknown", submit_disposition: "not_attempted",
        error: "实测做种结果已过期，未提交种子；请刷新后重试",
        candidate_summary: { included: 1, excluded: 0, probed: 1, verified: 0, available: 0, unknown: 1, truncated: false },
      })
      .mockResolvedValueOnce({
        ok: false, request_id: "req-u2", status: "no_live", submit_disposition: "not_attempted",
        error: "实测做种均低于阈值", candidate_summary: { included: 1, excluded: 0, probed: 1, verified: 1, available: 0, below: 1, unknown: 0, truncated: false },
      });
    render(
      <ToastHost>
        <FeedPage
          blur={false}
          pageSize={48}
          onOpen={() => undefined}
          onDownload={async () => true}
          busy={new Set()}
          refreshToken={0}
          onStats={() => undefined}
        />
      </ToastHost>,
    );
    await screen.findByText("SSIS-001 テスト");
    await user.click(screen.getByRole("button", { name: "一键发送：SSIS-001" }));
    const retry = await screen.findByRole("button", { name: "重新核验：SSIS-001" });
    expect(retry).toBeEnabled();
    expect(smartDownload).toHaveBeenCalledTimes(1);
    await user.click(retry);
    await waitFor(() => expect(smartDownload).toHaveBeenCalledTimes(2));
    expect(smartDownload.mock.calls[1][0].request_id).not.toBe(smartDownload.mock.calls[0][0].request_id);
    expect(smartDownload.mock.calls[1][0]).toMatchObject({ mode: "work", code_key: "SSIS-001", scope_token: "t" });
  });

  it("旧记录 unknown 没有提交证明时只给查看发送记录，不给重试按钮", async () => {
    rememberSmartRef({
      request_id: "legacyreq123", user: null, key: "c:SSIS-001", mode: "work",
      code_key: "SSIS-001", infohash: row.infohash, created_at: Date.now() - 6000,
    });
    smartOperations.mockResolvedValue({
      ok: true,
      items: [{
        request_id: "legacyreq123", user: null, mode: "work", code_key: "SSIS-001", infohash: row.infohash,
        status: "unknown", stage: "done", policy_version: 3, created_at: Math.floor(Date.now() / 1000) - 6,
        error: "处理异常，未确认是否已提交",
      }],
      total: 1, limit: 40, offset: 0,
    });
    render(
      <ToastHost>
        <FeedPage
          blur={false}
          pageSize={48}
          onOpen={() => undefined}
          onDownload={async () => true}
          onGoSendHistory={() => undefined}
          busy={new Set()}
          refreshToken={0}
          onStats={() => undefined}
        />
      </ToastHost>,
    );
    await screen.findByText("SSIS-001 テスト");
    expect(await screen.findByRole("button", { name: "查看发送记录：SSIS-001" })).toBeEnabled();
    expect(screen.queryByRole("button", { name: /重新核验|重试发送/ })).toBeNull();
  });

  it("取范围令牌失败可证明未提交，不调用发送接口", async () => {
    const user = userEvent.setup();
    feedScope.mockRejectedValue(new Error("范围接口失败"));
    render(
      <ToastHost>
        <FeedPage
          blur={false}
          pageSize={48}
          onOpen={() => undefined}
          onDownload={async () => true}
          busy={new Set()}
          refreshToken={0}
          onStats={() => undefined}
        />
      </ToastHost>,
    );
    await screen.findByText("SSIS-001 テスト");
    await user.click(screen.getByRole("button", { name: "一键发送：SSIS-001" }));
    await waitFor(() => expect(screen.getAllByText(/未提交：范围接口失败/).length).toBeGreaterThan(0));
    expect(smartDownload).not.toHaveBeenCalled();
    expect(screen.queryByText(/可重新发起/)).not.toBeInTheDocument();
  });

  it("POST 响应丢失按未确认处理，不宣称未提交", async () => {
    const user = userEvent.setup();
    feedScope.mockResolvedValue({ ok: true, scope_token: "t", expires_at: 1, mode: "work", target: "SSIS-001" });
    smartDownload.mockRejectedValue(new Error("Failed to fetch"));
    render(
      <ToastHost>
        <FeedPage
          blur={false}
          pageSize={48}
          onOpen={() => undefined}
          onDownload={async () => true}
          busy={new Set()}
          refreshToken={0}
          onStats={() => undefined}
        />
      </ToastHost>,
    );
    await screen.findByText("SSIS-001 テスト");
    await user.click(screen.getByRole("button", { name: "一键发送：SSIS-001" }));
    await waitFor(() => expect(screen.getAllByText(/提交结果未确认/).length).toBeGreaterThan(0));
    expect(smartDownload).toHaveBeenCalledTimes(1);
    expect(screen.queryByText(/未提交：Failed to fetch/)).not.toBeInTheDocument();
    expect(screen.queryByText(/可重新发起/)).not.toBeInTheDocument();
  });

  it("服务端查不到记录时只显示未确认，不推断未提交", async () => {
    rememberSmartRef({
      request_id: "soldreq12345",
      user: null,
      key: "c:SSIS-001",
      mode: "work",
      code_key: "SSIS-001",
      infohash: row.infohash,
      created_at: Date.now() - 6000,
    });
    render(
      <ToastHost>
        <FeedPage
          blur={false}
          pageSize={48}
          onOpen={() => undefined}
          onDownload={async () => true}
          busy={new Set()}
          refreshToken={0}
          onStats={() => undefined}
        />
      </ToastHost>,
    );
    await screen.findByText("SSIS-001 テスト");
    await waitFor(() => expect(smartOperations).toHaveBeenCalled());
    expect((await screen.findAllByText(/暂未找到操作记录/)).length).toBeGreaterThan(0);
    expect(screen.queryByText(/未提交种子/)).not.toBeInTheDocument();
    expect(screen.queryByText(/可重新发起/)).not.toBeInTheDocument();
  });

  it("应用快速视图：原子替换筛选、进入/退出新发现并回到第一页", async () => {
    const user = userEvent.setup();
    render(
      <ToastHost>
        <FeedPage
          blur={false}
          pageSize={48}
          onOpen={() => undefined}
          onDownload={async () => true}
          busy={new Set()}
          refreshToken={0}
          onStats={() => undefined}
        />
      </ToastHost>,
    );
    await screen.findByText("SSIS-001 テスト");
    const search = screen.getByPlaceholderText(/搜索标题/);
    await user.type(search, "SSIS");
    await waitFor(() => expect(feed.mock.calls.at(-1)?.[0]).toMatchObject({ q: "SSIS" }), { timeout: 2000 });
    const before = feed.mock.calls.length;
    const qv = within(screen.getByRole("region", { name: "快速视图" }));

    await user.click(qv.getByRole("button", { name: /近24h新版本/ }));
    await waitFor(() => expect(feed.mock.calls.length).toBeGreaterThan(before));
    const discoverCall = feed.mock.calls.at(-1)?.[0];
    expect(discoverCall).toMatchObject({ page: 1, q: "", discover: "new_version", days: 1, preferred: "preferred" });
    expect(discoverCall.window_anchor).toBeGreaterThan(1_700_000_000);

    await user.click(qv.getByRole("button", { name: /只看关注/ }));
    await waitFor(() => expect(feed.mock.calls.at(-1)?.[0]).toMatchObject({ page: 1, watch: true }));
    expect(feed.mock.calls.at(-1)?.[0].discover).toBeUndefined();

    await user.click(qv.getByRole("button", { name: /全部优选/ }));
    await waitFor(() => expect(feed.mock.calls.at(-1)?.[0]).toMatchObject({ page: 1, preferred: "preferred" }));
    expect(feed.mock.calls.at(-1)?.[0].watch).toBeUndefined();
  });

  it("首屏加载失败时显示错误与重试，不误报空列表", async () => {
    const user = userEvent.setup();
    feed.mockRejectedValueOnce(new Error("网络暂时不可用"));
    render(
      <ToastHost>
        <FeedPage
          blur={false}
          pageSize={48}
          onOpen={() => undefined}
          onDownload={async () => true}
          busy={new Set()}
          refreshToken={0}
          onStats={() => undefined}
        />
      </ToastHost>,
    );
    expect(await screen.findByText(/加载失败：网络暂时不可用/)).toBeInTheDocument();
    expect(screen.queryByText("没有匹配的种子")).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "重试" }));
    expect(await screen.findByText("SSIS-001 テスト")).toBeInTheDocument();
  });

  it("切到折叠但新响应未回时，旧全版本列表的块 key 保持原模式且唯一", async () => {
    window.history.replaceState(null, "", "/?allver=1");
    const user = userEvent.setup();
    const hashA = "1".repeat(40);
    const hashB = "2".repeat(40);
    const hashC = "3".repeat(40);
    const rowA = { ...row, infohash: hashA, title: "版本 A", code: "SYN-001", code_key: "SYN-001", group_key: "c:SYN-001" };
    const rowB = { ...row, infohash: hashB, title: "版本 B", code: "SYN-002", code_key: "SYN-002", group_key: "c:SYN-002" };
    const rowC = { ...row, infohash: hashC, title: "版本 C", code: "SYN-001", code_key: "SYN-001", group_key: "c:SYN-001" };
    let release: (value: FeedResponse) => void = () => undefined;
    feed.mockReset()
      .mockResolvedValueOnce({ items: [rowA, rowB, rowC], total: 3, page: 1, pages: 1, next_cursor: "" })
      .mockImplementationOnce(() => new Promise<FeedResponse>((resolve) => { release = resolve; }));
    const { container } = render(
      <ToastHost>
        <FeedPage
          blur={false}
          pageSize={2}
          onOpen={() => undefined}
          onDownload={async () => true}
          busy={new Set()}
          refreshToken={0}
          onStats={() => undefined}
        />
      </ToastHost>,
    );
    await screen.findByText("版本 A");
    const blockIds = () => [...container.querySelectorAll("[data-block-id]")]
      .map((el) => el.getAttribute("data-block-id"));
    const before = blockIds();
    expect(before).toEqual([`h:${hashA}`, `h:${hashC}`]);
    expect(new Set(before).size).toBe(before.length);
    await user.click(container.querySelector(".filter-toggle") as HTMLElement);
    const sheet = screen.getByRole("dialog", { name: "筛选工作台" });
    await user.click(within(sheet).getByLabelText("所有版本"));
    await user.click(within(sheet).getByRole("button", { name: "应用筛选" }));
    await waitFor(() => expect(feed.mock.calls.length).toBe(2));
    expect(screen.getByText("版本 A")).toBeInTheDocument();
    expect(screen.getByText("版本 C")).toBeInTheDocument();
    expect(blockIds()).toEqual(before);
    await act(async () => {
      release({ items: [rowA], total: 1, page: 1, pages: 1, next_cursor: "" });
    });
    await waitFor(() => expect(screen.queryByText("版本 C")).toBeNull());
    expect(blockIds()).toEqual(["c:SYN-001"]);
  });

  it("全版本模式跨页保留同番号不同 hash，并按版本 hash 区分块身份", async () => {
    window.history.replaceState(null, "", "/?allver=1");
    const hashA = "1".repeat(40);
    const hashB = "2".repeat(40);
    const rowA = { ...row, infohash: hashA, title: "版本 A", group_key: "c:SSIS-001" };
    const rowB = { ...row, infohash: hashB, title: "版本 B", group_key: "c:SSIS-001" };
    feed.mockReset()
      .mockResolvedValueOnce({ items: [rowA], total: 2, page: 1, pages: 2, next_cursor: "c1" })
      .mockResolvedValueOnce({ items: [rowB], total: 2, page: 2, pages: 2, next_cursor: "" });
    type FeedApi = { list: () => Torrent[]; loadMore: () => Promise<void>; hasMore: () => boolean };
    let feedApi: FeedApi | null = null;
    const onFeedApi = vi.fn((api: FeedApi) => { feedApi = api; });
    const { container } = render(
      <ToastHost>
        <FeedPage
          blur={false}
          pageSize={1}
          onOpen={() => undefined}
          onDownload={async () => true}
          busy={new Set()}
          refreshToken={0}
          onStats={() => undefined}
          onFeedApi={onFeedApi}
        />
      </ToastHost>,
    );
    expect(await screen.findByText("版本 A")).toBeInTheDocument();
    await waitFor(() => expect(feedApi?.hasMore()).toBe(true));
    await act(async () => { await feedApi?.loadMore(); });
    expect(await screen.findByText("版本 B")).toBeInTheDocument();
    const ids = [...container.querySelectorAll("[data-block-id]")]
      .map((el) => el.getAttribute("data-block-id"));
    expect(ids).toEqual([`h:${hashA}`, `h:${hashB}`]);
  });

describe("FeedPage v2026-12-23r 超大确认与卡片来源", () => {
  it("exact 智能发送遇到 confirmation_required：先显示确认框，确认后用新 request_id + token 再提交", async () => {
    window.history.replaceState(null, "", "/?allver=1");
    const user = userEvent.setup();
    const onSmartDone = vi.fn();
    feedScope.mockResolvedValue({ ok: true, scope_token: "scope-1", expires_at: 1_800_000_600, mode: "exact", target: "a".repeat(40) });
    const big = "c".repeat(40);
    const sel = {
      code: "SSIS-001", code_key: "SSIS-001", infohash: big, source_id: 14, evidence_rev: "rev-big",
      source_name: "JavBus 正式源", quality_label: "12 GiB", size_bytes: 12 * 1024 ** 3, seeders: 9,
      checked_at: 1_800_000_000,
    };
    smartDownload
      .mockResolvedValueOnce({
        ok: false, request_id: "req-1", status: "confirmation_required", reason: "oversize",
        selected: sel, confirmation_token: "tok-1", expires_at: 1_800_000_300,
        target: { savepath: "/downloads", category: "jav" },
        error: "该版本超过默认 10 GiB，需要再次确认后才会发送；本次未提交种子",
        submit_disposition: "not_attempted",
      })
      .mockResolvedValueOnce({
        ok: true, request_id: "req-2", status: "sent", selected: sel, submit_disposition: "attempted",
        candidate_summary: { included: 1, excluded: 0, probed: 1, available: 1, unknown: 0, truncated: false },
      });
    render(
      <ToastHost>
        <FeedPage
          blur={false}
          pageSize={48}
          onOpen={() => undefined}
          onDownload={async () => true}
          busy={new Set()}
          refreshToken={0}
          onStats={() => undefined}
          onSmartDone={onSmartDone}
        />
      </ToastHost>,
    );
    await screen.findByText("SSIS-001 テスト");
    // 全版本视图：卡片智能按钮走 exact 模式（发送此版本）
    await user.click(screen.getByRole("button", { name: "发送此版本：SSIS-001" }));
    await waitFor(() => expect(smartDownload).toHaveBeenCalledTimes(1));
    const dialog = await screen.findByRole("dialog", { name: /超过默认 10 GiB/ });
    expect(within(dialog).getByText(/不代表大小证据缺失/)).toBeTruthy();
    await user.click(within(dialog).getByRole("button", { name: "确认发送" }));
    await waitFor(() => expect(smartDownload).toHaveBeenCalledTimes(2));
    const second = smartDownload.mock.calls[1][0];
    expect(smartDownload.mock.calls[0][0]).toMatchObject({ mode: "exact", infohash: row.infohash });
    expect(second).toMatchObject({ mode: "exact", infohash: row.infohash });
    expect(second.confirmation_token).toBe("tok-1");
    expect(second.scope_token).toBe("scope-1");
    expect(second.request_id).not.toBe(smartDownload.mock.calls[0][0].request_id);
    await waitFor(() => expect(onSmartDone).toHaveBeenCalledWith(sel, "sent"));
  });

  it("卡片上选择的来源进入 feedScope 与 smartDownload 请求，不改全局来源筛选", async () => {
    const user = userEvent.setup();
    const rel = (sid: number, name: string, selected: boolean) => ({
      source_id: sid, display_name: name, kind: "javbus", enabled: true, via: selected ? "owner" : "relation",
      has_magnet: true, size_bytes: 5 * 1024 ** 3, evidence_status: "verified", can_send: true, selected, reason: "",
    });
    feed.mockResolvedValue({
      items: [{ ...row, source_relations: [rel(14, "JavBus 正式源", true), rel(15, "备用源", false)] }],
      total: 1, page: 1, pages: 1, next_cursor: "",
    });
    feedScope.mockResolvedValue({ ok: true, scope_token: "scope-2", expires_at: 1_800_000_600, mode: "work", target: "SSIS-001" });
    smartDownload.mockResolvedValue({
      ok: true, request_id: "req-3", status: "no_live", submit_disposition: "not_attempted",
      error: "实测做种均低于阈值",
      candidate_summary: { included: 1, excluded: 0, probed: 1, available: 0, unknown: 0, truncated: false },
    });
    render(
      <ToastHost>
        <FeedPage
          blur={false}
          pageSize={48}
          onOpen={() => undefined}
          onDownload={async () => true}
          busy={new Set()}
          refreshToken={0}
          onStats={() => undefined}
        />
      </ToastHost>,
    );
    await screen.findByText("SSIS-001 テスト");
    await user.click(screen.getByRole("button", { name: /JavBus 正式源/ }));
    await user.click(screen.getByRole("option", { name: /备用源/ }));
    await user.click(screen.getByRole("button", { name: "一键发送：SSIS-001" }));
    await waitFor(() => expect(feedScope).toHaveBeenCalledTimes(1));
    expect(feedScope.mock.calls[0][0]).toMatchObject({ source_id: 15 });
    await waitFor(() => expect(smartDownload).toHaveBeenCalledTimes(1));
    expect(smartDownload.mock.calls[0][0]).toMatchObject({ source_id: 15, code_key: "SSIS-001" });
    expect(feedScope.mock.calls[0][1]).toMatchObject({ mode: "work", infohash: row.infohash });
    expect(smartDownload.mock.calls[0][0]).toMatchObject({ mode: "work", infohash: row.infohash });
    // 全局列表请求没有被来源选择改写（仍是原来的 feed 调用）
    expect(feed.mock.calls.at(-1)?.[0]).not.toMatchObject({ source_id: 15 });
  });

  it("卡片选源后 work 超大确认：重试沿用所选来源和原条目，成功回传同源候选版本", async () => {
    const user = userEvent.setup();
    const onSmartDone = vi.fn();
    const source_relations = [14, 15].map((source_id) => ({
      source_id, display_name: `测试来源 ${source_id}`, kind: "nyaa", enabled: true,
      via: source_id === 14 ? "owner" : "relation", has_magnet: true, size_bytes: row.size_bytes,
      evidence_status: "verified", can_send: true, selected: source_id === 14, reason: "",
    }));
    const other = { ...row, infohash: "b".repeat(40), code: "TEST-002", code_key: "TEST-002", title: "另一张卡片" };
    feed.mockResolvedValue({
      items: [{ ...other, source_relations }, { ...row, source_relations }], total: 2, page: 1, pages: 1, next_cursor: "",
    });
    feedScope.mockResolvedValue({ ok: true, scope_token: "scope-work", mode: "work", target: row.code_key });
    // work 可在同源内选中不同版本；确认框展示候选，提交仍用原卡片的 hash。
    const selected = {
      code: row.code, code_key: row.code_key, infohash: "c".repeat(40), source_id: 15, source_name: "测试来源 15",
      evidence_rev: "rev-c", quality_label: "4K", size_bytes: 12 * 1024 ** 3, seeders: 7, checked_at: 1_800_000_000,
    };
    smartDownload
      .mockImplementationOnce(async ({ request_id }) => ({
        ok: false, request_id, status: "confirmation_required", reason: "oversize", selected,
        confirmation_token: "confirm-work", submit_disposition: "not_attempted",
      }))
      .mockImplementationOnce(async ({ request_id }) => ({ ok: true, request_id, status: "sent", selected }));
    render(
      <ToastHost>
        <FeedPage
          blur={false} pageSize={48} onOpen={() => undefined} onDownload={async () => true}
          busy={new Set()} refreshToken={0} onStats={() => undefined} onSmartDone={onSmartDone}
        />
      </ToastHost>,
    );

    const card = within((await screen.findByText(row.title)).closest("article")!);
    await user.click(card.getByRole("button", { name: /测试来源 14/ }));
    await user.click(screen.getByRole("option", { name: /测试来源 15/ }));
    await user.click(card.getByRole("button", { name: `一键发送：${row.code}` }));

    const dialog = await screen.findByRole("dialog", { name: /超过默认 10 GiB/ });
    expect(dialog).toHaveTextContent(selected.source_name);
    expect(dialog).toHaveTextContent(selected.infohash.slice(0, 12));
    const target = { mode: "work", code_key: row.code_key, infohash: row.infohash };
    expect(feedScope.mock.calls[0][0]).toMatchObject({ source_id: 15 });
    expect(feedScope.mock.calls[0][1]).toMatchObject(target);
    const submission = { ...target, source_id: 15, scope_token: "scope-work" };
    expect(smartDownload).toHaveBeenCalledTimes(1);
    const first = smartDownload.mock.calls[0][0];
    expect(first).toMatchObject(submission);
    expect(first.request_id).toMatch(/\S/);
    expect(first.confirmation_token).toBeUndefined();
    expect(onSmartDone).not.toHaveBeenCalled();

    await user.click(within(dialog).getByRole("button", { name: "确认发送" }));
    await card.findByRole("button", { name: `查看任务：${row.code}` });
    expect(dialog).not.toBeInTheDocument();
    expect(feedScope).toHaveBeenCalledTimes(1);
    expect(smartDownload).toHaveBeenCalledTimes(2);
    const retry = smartDownload.mock.calls[1][0];
    expect(retry).toMatchObject({ ...submission, confirmation_token: "confirm-work" });
    expect(retry.request_id).toMatch(/\S/);
    expect(retry.request_id).not.toBe(first.request_id);
    expect(onSmartDone).toHaveBeenCalledTimes(1);
    expect(onSmartDone).toHaveBeenCalledWith(expect.objectContaining({ infohash: selected.infohash, source_id: 15 }), "sent");
  });

  it("选源后原条目失效时提示刷新，点击刷新不重复提交", async () => {
    const user = userEvent.setup();
    const source_relations = [14, 15].map((source_id) => ({
      source_id, display_name: `测试来源 ${source_id}`, kind: "nyaa", enabled: true,
      via: source_id === 14 ? "owner" : "relation", has_magnet: true, size_bytes: row.size_bytes,
      evidence_status: "verified", can_send: true, selected: source_id === 14, reason: "",
    }));
    feed.mockResolvedValue({ items: [{ ...row, source_relations }], total: 1, page: 1, pages: 1, next_cursor: "" });
    feedScope.mockResolvedValue({ ok: true, scope_token: "scope-selected", mode: "work", target: row.code_key });
    const error = "所选来源没有可验证的本源番号证据，请刷新后重试";
    smartDownload.mockImplementation(async ({ request_id }) => ({
      request_id, status: "scope_changed", submit_disposition: "not_attempted", error,
    }));
    renderFeed();
    await user.click(await screen.findByRole("button", { name: /测试来源 14/ }));
    await user.click(screen.getByRole("option", { name: /测试来源 15/ }));
    await user.click(screen.getByRole("button", { name: "一键发送：SSIS-001" }));
    const refreshButton = await screen.findByRole("button", { name: "刷新后重试：SSIS-001" });
    expect(screen.getAllByText(error).length).toBeGreaterThan(0);
    expect(smartDownload.mock.calls[0][0]).toMatchObject({
      mode: "work", source_id: 15, infohash: row.infohash, code_key: row.code_key,
    });
    const before = feed.mock.calls.length;
    await user.click(refreshButton);
    await waitFor(() => expect(feed.mock.calls.length).toBeGreaterThan(before));
    expect(feedScope).toHaveBeenCalledTimes(1);
    expect(smartDownload).toHaveBeenCalledTimes(1);
  });
});


  it("切换筛选时保留旧卡片并标明上次结果，失败后可恢复上一有效筛选", async () => {
    const user = userEvent.setup();
    let rejectIt: (err: Error) => void = () => undefined;
    const { container } = render(
      <ToastHost>
        <FeedPage
          blur={false}
          pageSize={48}
          onOpen={() => undefined}
          onDownload={async () => true}
          busy={new Set()}
          refreshToken={0}
          onStats={() => undefined}
        />
      </ToastHost>,
    );
    await screen.findByText("SSIS-001 テスト");
    await user.click(container.querySelector(".filter-toggle") as HTMLElement);
    const sheet = screen.getByRole("dialog", { name: "筛选工作台" });
    feed.mockImplementationOnce(
      () => new Promise((_resolve, reject) => { rejectIt = reject; }),
    );
    await user.selectOptions(within(sheet).getByRole("combobox", { name: "下载记录" }), "other");
    await user.click(within(sheet).getByRole("button", { name: "应用筛选" }));
    // 新筛选在途：旧卡片还在，但界面明确说这是上一次筛选结果
    expect(await screen.findByText(/正在加载新筛选结果/)).toBeInTheDocument();
    expect(screen.getByText("SSIS-001 テスト")).toBeInTheDocument();
    await act(async () => { rejectIt(new Error("后端 502")); });
    expect(await screen.findByText(/新筛选未加载成功：后端 502/)).toBeInTheDocument();
    expect(screen.getByText("SSIS-001 テスト")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "恢复上一有效筛选" }));
    await waitFor(() => expect(feed.mock.calls.at(-1)?.[0]?.history).toBeUndefined());
    await waitFor(() => expect(screen.queryByText(/新筛选未加载成功/)).toBeNull());
  });

  it("首屏超时单独提示，不与普通失败混在一起", async () => {
    feed.mockRejectedValueOnce(new Error("请求超时（超过 30 秒）"));
    render(
      <ToastHost>
        <FeedPage
          blur={false}
          pageSize={48}
          onOpen={() => undefined}
          onDownload={async () => true}
          busy={new Set()}
          refreshToken={0}
          onStats={() => undefined}
        />
      </ToastHost>,
    );
    expect(await screen.findByText(/加载失败：请求超时（超过 30 秒）/)).toBeInTheDocument();
    expect(screen.getByText(/30 秒内没有返回，本次请求已中止/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "重试" })).toBeInTheDocument();
  });

  it("只看关注/抓取过滤有可见 chip，空态清空筛选后保留搜索词与显示偏好", async () => {
    const user = userEvent.setup();
    window.history.replaceState(null, "", "/?q=needle&watch=1&flt=1&pref=all&density=compact&cols=5&lang=src");
    bootstrapMeta.mockReset().mockResolvedValue({
      sources: { items: [], count: 0 },
      presets: { items: [] },
      categories: {
        categories: [],
        filters: [
          { id: "0", name: "No filter（含搬运/重制）" },
          { id: "1", name: "No remakes（排除重制）" },
        ],
      },
    });
    feed.mockReset().mockResolvedValue({ items: [], total: 0, page: 1, pages: 1, next_cursor: "" });
    render(
      <ToastHost>
        <FeedPage
          blur={false}
          pageSize={48}
          onOpen={() => undefined}
          onDownload={async () => true}
          busy={new Set()}
          refreshToken={0}
          onStats={() => undefined}
        />
      </ToastHost>,
    );
    expect(await screen.findByText("没有匹配的种子")).toBeInTheDocument();
    expect(await screen.findByRole("button", { name: "移除筛选：只看关注" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "移除筛选：抓取过滤：No remakes" })).toBeInTheDocument();
    const clearButtons = screen.getAllByRole("button", { name: "清空筛选" });
    expect(clearButtons.length).toBeGreaterThanOrEqual(1);

    await user.click(clearButtons[0]);
    await waitFor(() => {
      const call = feed.mock.calls.at(-1)?.[0];
      expect(call).toMatchObject({ q: "needle", preferred: "preferred" });
      expect(call.watch).toBeUndefined();
      expect(call.filter).not.toBe("1");
    });
    await waitFor(() => {
      const stored = JSON.parse(window.localStorage.getItem("suk.feed.filters.v3") ?? "{}");
      expect(stored).toMatchObject({
        q: "needle",
        density: "compact",
        cols: 5,
        lang: "src",
        watch: false,
        workProps: [],
        pref: "preferred",
      });
    }, { timeout: 2000 });
    expect(screen.queryByRole("button", { name: "移除筛选：只看关注" })).toBeNull();
    expect(screen.queryByRole("button", { name: "清空筛选" })).toBeNull();
  });

  it("来源条换源复用兼容语义：切到 JavBus 清 tag/cat/评分，不丢搜索词与显示偏好", async () => {
    const user = userEvent.setup();
    window.history.replaceState(null, "", "/?q=needle&src=23&cat=2_2&tag=keep&minr=4.5&density=compact&cols=5&lang=src");
    bootstrapMeta.mockReset().mockResolvedValue({
      sources: {
        items: [
          { id: 23, name: "Sukebei 合成源", kind: "nyaa", enabled: true } as Source,
          { id: 21, name: "JavBus 合成源", kind: "javbus", enabled: true } as Source,
        ],
        count: 2,
      },
      presets: { items: [] },
      categories: { categories: [], filters: [] },
    });
    render(
      <ToastHost>
        <FeedPage
          blur={false}
          pageSize={48}
          onOpen={() => undefined}
          onDownload={async () => true}
          busy={new Set()}
          refreshToken={0}
          onStats={() => undefined}
        />
      </ToastHost>,
    );
    await screen.findByText("SSIS-001 テスト");
    const srcBar = await screen.findByRole("group", { name: "订阅源" });
    await user.click(within(srcBar).getByRole("button", { name: /JavBus 合成源/ }));
    await waitFor(() => expect(feed.mock.calls.at(-1)?.[0]).toMatchObject({ source_id: 21 }));
    const call = feed.mock.calls.at(-1)?.[0];
    expect(call.q).toBe("needle");
    expect(call.min_rating).toBeUndefined();
    expect(call.tag).toBeFalsy();
    expect(call.scope).toBeFalsy();
    await waitFor(() => {
      const stored = JSON.parse(window.localStorage.getItem("suk.feed.filters.v3") ?? "{}");
      expect(stored).toMatchObject({
        q: "needle",
        density: "compact",
        cols: 5,
        lang: "src",
        tag: "",
        cat: "",
        minRating: 0,
      });
    }, { timeout: 2000 });
  });

  it("JavDB 的 ranking 切到 Nyaa 后不会作为 category 发送", async () => {
    const user = userEvent.setup();
    window.history.replaceState(null, "", "/?src=11&cat=ranking");
    bootstrapMeta.mockReset().mockResolvedValue({
      sources: {
        items: [
          { id: 11, name: "JavDB 合成源", kind: "javdb", enabled: true } as Source,
          { id: 23, name: "Sukebei 合成源", kind: "nyaa", enabled: true } as Source,
        ],
        count: 2,
      },
      presets: { items: [] },
      categories: {
        categories: [
          { id: "2_2", name: "Videos", parent: "2_0", depth: 1, label: "Real Life · Videos", count: 1 },
        ],
        filters: [],
      },
    });
    render(
      <ToastHost>
        <FeedPage
          blur={false}
          pageSize={48}
          onOpen={() => undefined}
          onDownload={async () => true}
          busy={new Set()}
          refreshToken={0}
          onStats={() => undefined}
        />
      </ToastHost>,
    );
    await screen.findByText("SSIS-001 テスト");
    const srcBar = await screen.findByRole("group", { name: "订阅源" });
    await user.click(within(srcBar).getByRole("button", { name: /Sukebei 合成源/ }));
    await waitFor(() => expect(feed.mock.calls.at(-1)?.[0]).toMatchObject({ source_id: 23 }));
    const call = feed.mock.calls.at(-1)?.[0];
    expect(call.scope).toBeFalsy();
    expect(call.category).toBeFalsy();
    expect(call.category).not.toBe("ranking");
    await waitFor(() => {
      const stored = JSON.parse(window.localStorage.getItem("suk.feed.filters.v3") ?? "{}");
      expect(stored.src).toBe(23);
      expect(stored.cat).toBe("");
    }, { timeout: 2000 });
  });

  it("Nyaa 兼容来源之间保留现有有效分类 2_2 并发送 category=2_2", async () => {
    const user = userEvent.setup();
    window.history.replaceState(null, "", "/?src=23&cat=2_2");
    bootstrapMeta.mockReset().mockResolvedValue({
      sources: {
        items: [
          { id: 23, name: "Sukebei 合成源", kind: "nyaa", enabled: true } as Source,
          { id: 24, name: "Sukebei 二号源", kind: "nyaa", enabled: true } as Source,
        ],
        count: 2,
      },
      presets: { items: [] },
      categories: {
        categories: [
          { id: "2_0", name: "Real Life", parent: null, depth: 0, label: "Real Life", count: 0 },
          { id: "2_2", name: "Videos", parent: "2_0", depth: 1, label: "Real Life · Videos", count: 1 },
        ],
        filters: [],
      },
    });
    render(
      <ToastHost>
        <FeedPage
          blur={false}
          pageSize={48}
          onOpen={() => undefined}
          onDownload={async () => true}
          busy={new Set()}
          refreshToken={0}
          onStats={() => undefined}
        />
      </ToastHost>,
    );
    await screen.findByText("SSIS-001 テスト");
    const srcBar = await screen.findByRole("group", { name: "订阅源" });
    await user.click(within(srcBar).getByRole("button", { name: /Sukebei 二号源/ }));
    await waitFor(() => expect(feed.mock.calls.at(-1)?.[0]).toMatchObject({ source_id: 24, category: "2_2" }));
    await waitFor(() => {
      const stored = JSON.parse(window.localStorage.getItem("suk.feed.filters.v3") ?? "{}");
      expect(stored.src).toBe(24);
      expect(stored.cat).toBe("2_2");
    }, { timeout: 2000 });
  });

  it("无弹窗且非编辑目标时 / 仍聚焦搜索框，Escape 行为不变", async () => {
    const user = userEvent.setup();
    renderFeed();
    await screen.findByText("SSIS-001 テスト");
    const search = screen.getByLabelText("搜索标题或 infohash") as HTMLInputElement;

    const slash = pressSlash(document.body);
    expect(slash.defaultPrevented).toBe(true);
    expect(document.activeElement).toBe(search);

    await user.type(search, "SSIS");
    expect(search.value).toBe("SSIS");
    await user.keyboard("{Escape}");
    await waitFor(() => expect(search.value).toBe(""));
    expect(document.activeElement).toBe(search);
    await user.keyboard("{Escape}");
    expect(document.activeElement).not.toBe(search);
  });

  it("筛选工作台打开时 / 不抢焦点也不 preventDefault，关闭后恢复", async () => {
    const user = userEvent.setup();
    const { container } = renderFeed();
    await screen.findByText("SSIS-001 テスト");
    await user.click(container.querySelector(".filter-toggle") as HTMLElement);
    const sheet = screen.getByRole("dialog", { name: "筛选工作台" });
    const close = within(sheet).getByRole("button", { name: "关闭" });
    const search = screen.getByLabelText("搜索标题或 infohash");
    close.focus();

    const slash = pressSlash(close);
    expect(slash.defaultPrevented).toBe(false);
    expect(document.activeElement).toBe(close);
    expect(document.activeElement).not.toBe(search);

    await user.click(close);
    expect(screen.queryByRole("dialog", { name: "筛选工作台" })).toBeNull();
    const restored = pressSlash(document.body);
    expect(restored.defaultPrevented).toBe(true);
    expect(document.activeElement).toBe(search);
  });

  it("Modal 弹窗（详情同一组件）打开时 / 不抢焦点，关闭后恢复", async () => {
    const user = userEvent.setup();
    renderFeed(<ModalFixture />);
    await screen.findByText("SSIS-001 テスト");
    const dialog = await screen.findByRole("dialog", { name: "合成弹窗" });
    await waitFor(() => expect(dialog.contains(document.activeElement)).toBe(true));
    const action = within(dialog).getByRole("button", { name: "弹窗操作" });
    const search = screen.getByLabelText("搜索标题或 infohash");
    action.focus();

    const slash = pressSlash(action);
    expect(slash.defaultPrevented).toBe(false);
    expect(document.activeElement).toBe(action);
    expect(document.activeElement).not.toBe(search);

    await user.click(within(dialog).getByRole("button", { name: "关闭" }));
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "合成弹窗" })).toBeNull());
    const restored = pressSlash(document.body);
    expect(restored.defaultPrevented).toBe(true);
    expect(document.activeElement).toBe(search);
  });

  it("快速视图管理打开时 / 不抢焦点，关闭后恢复", async () => {
    const user = userEvent.setup();
    renderFeed();
    await screen.findByText("SSIS-001 テスト");
    const manage = screen.getByRole("button", { name: /^管理/ });
    const search = screen.getByLabelText("搜索标题或 infohash");
    await user.click(manage);
    const panel = screen.getByRole("dialog", { name: "管理快速视图" });
    manage.focus();

    const slash = pressSlash(manage);
    expect(slash.defaultPrevented).toBe(false);
    expect(document.activeElement).toBe(manage);
    expect(document.activeElement).not.toBe(search);

    await user.click(within(panel).getByRole("button", { name: "关闭" }));
    expect(screen.queryByRole("dialog", { name: "管理快速视图" })).toBeNull();
    const restored = pressSlash(document.body);
    expect(restored.defaultPrevented).toBe(true);
    expect(document.activeElement).toBe(search);
  });

  it("隐藏或已关闭的 dialog 不会让 / 失效", async () => {
    renderFeed(
      <>
        <div role="dialog" aria-label="隐藏属性弹窗" hidden>隐藏</div>
        <div style={{ display: "none" }}>
          <div role="dialog" aria-label="display-none 弹窗">关闭</div>
        </div>
        <div role="dialog" aria-label="visibility-hidden 弹窗" style={{ visibility: "hidden" }}>关闭</div>
        <div aria-hidden="true">
          <div role="dialog" aria-label="aria-hidden 弹窗">关闭</div>
        </div>
      </>,
    );
    await screen.findByText("SSIS-001 テスト");
    const search = screen.getByLabelText("搜索标题或 infohash");
    (document.activeElement as HTMLElement | null)?.blur();

    const slash = pressSlash(document.body);
    expect(slash.defaultPrevented).toBe(true);
    expect(document.activeElement).toBe(search);
  });

  it("目标为表单输入、select 或可编辑区域时 / 放行", async () => {
    renderFeed(
      <div>
        <input aria-label="合成输入框" />
        <textarea aria-label="合成文本域" />
        <select aria-label="合成下拉"><option value="1">一</option></select>
        <div aria-label="合成编辑区" contentEditable suppressContentEditableWarning>可编辑</div>
      </div>,
    );
    await screen.findByText("SSIS-001 テスト");
    const search = screen.getByLabelText("搜索标题或 infohash");
    const controls = [
      screen.getByLabelText("合成输入框"),
      screen.getByLabelText("合成文本域"),
      screen.getByLabelText("合成下拉"),
      screen.getByLabelText("合成编辑区"),
    ];
    for (const control of controls) {
      control.focus();
      const slash = pressSlash(control);
      expect(slash.defaultPrevented).toBe(false);
      expect(document.activeElement).toBe(control);
    }
    (document.activeElement as HTMLElement | null)?.blur();
    const normal = pressSlash(document.body);
    expect(normal.defaultPrevented).toBe(true);
    expect(document.activeElement).toBe(search);
  });

  it("Ctrl/Meta/Alt 修饰键组合 / 不触发单键快捷键", async () => {
    renderFeed();
    await screen.findByText("SSIS-001 テスト");
    const search = screen.getByLabelText("搜索标题或 infohash");
    for (const init of [{ ctrlKey: true }, { metaKey: true }, { altKey: true }]) {
      (document.activeElement as HTMLElement | null)?.blur();
      const slash = pressSlash(document.body, init);
      expect(slash.defaultPrevented).toBe(false);
      expect(document.activeElement).not.toBe(search);
    }
    const normal = pressSlash(document.body);
    expect(normal.defaultPrevented).toBe(true);
    expect(document.activeElement).toBe(search);
  });

  it("输入法组合输入期间 / 不抢焦点，结束后恢复", async () => {
    renderFeed();
    await screen.findByText("SSIS-001 テスト");
    const search = screen.getByLabelText("搜索标题或 infohash");

    const composing = pressSlash(document.body, { isComposing: true });
    expect(composing.defaultPrevented).toBe(false);
    expect(document.activeElement).not.toBe(search);

    const legacyComposing = pressSlash(document.body, { keyCode: 229 });
    expect(legacyComposing.defaultPrevented).toBe(false);
    expect(document.activeElement).not.toBe(search);

    const normal = pressSlash(document.body);
    expect(normal.defaultPrevented).toBe(true);
    expect(document.activeElement).toBe(search);
  });

  it("JavDB 榜单深链接等待来源资料后首个列表请求直接带 scope=ranking", async () => {
    window.history.replaceState(null, "", "/?src=11&cat=ranking");
    let resolveMeta: (value: unknown) => void = () => undefined;
    bootstrapMeta.mockReset().mockImplementationOnce(
      () => new Promise<unknown>((resolve) => { resolveMeta = resolve; }),
    );
    renderFeed();
    await waitFor(() => expect(bootstrapMeta).toHaveBeenCalledTimes(1));
    expect(bootstrapMeta.mock.calls[0][0]).toEqual({ timeoutMs: FEED_TIMEOUT_MS });
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 60)); });
    expect(feed).not.toHaveBeenCalled();

    await act(async () => {
      resolveMeta(metaResponse([
        { id: 11, name: "JavDB 合成源", kind: "javdb", enabled: true } as Source,
        { id: 23, name: "Sukebei 合成源", kind: "nyaa", enabled: true } as Source,
      ]));
    });
    await waitFor(() => expect(feed).toHaveBeenCalledTimes(1));
    expect(feed.mock.calls[0][0]).toMatchObject({
      source_id: 11,
      scope: "ranking",
      sort: "source_order",
    });
    expect(feed.mock.calls[0][0].category).toBeUndefined();
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 60)); });
    expect(feed).toHaveBeenCalledTimes(1);
  });

  it("JavDB 榜单深链接来源立即返回时也只发一次 scope=ranking", async () => {
    window.history.replaceState(null, "", "/?src=11&cat=ranking");
    bootstrapMeta.mockReset().mockResolvedValue(metaResponse([
      { id: 11, name: "JavDB 合成源", kind: "javdb", enabled: true } as Source,
    ]));
    renderFeed();
    await waitFor(() => expect(feed).toHaveBeenCalledTimes(1));
    expect(feed.mock.calls[0][0]).toMatchObject({ source_id: 11, scope: "ranking" });
    expect(feed.mock.calls[0][0].category).toBeUndefined();
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 60)); });
    expect(feed).toHaveBeenCalledTimes(1);
  });

  it("来源资料失败时显示可重试提示且不发猜测分类，重试后首发 scope", async () => {
    const user = userEvent.setup();
    window.history.replaceState(null, "", "/?src=11&cat=ranking");
    bootstrapMeta.mockReset()
      .mockRejectedValueOnce(new Error("请求超时（超过 30 秒）"))
      .mockResolvedValueOnce(metaResponse([
        { id: 11, name: "JavDB 合成源", kind: "javdb", enabled: true } as Source,
      ]));
    renderFeed();
    await waitFor(() => expect(bootstrapMeta).toHaveBeenCalledTimes(1));
    expect(bootstrapMeta.mock.calls[0][0]).toEqual({ timeoutMs: FEED_TIMEOUT_MS });
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "来源资料加载失败，无法确认分类参数：请求超时（超过 30 秒）",
    );
    expect(screen.getByRole("button", { name: "重试加载来源" })).toBeInTheDocument();
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 60)); });
    expect(feed).not.toHaveBeenCalled();
    expect(sourceCoverage).not.toHaveBeenCalled();

    await user.click(screen.getByRole("button", { name: "重试加载来源" }));
    await waitFor(() => expect(bootstrapMeta).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(feed).toHaveBeenCalledTimes(1));
    expect(feed.mock.calls[0][0]).toMatchObject({ source_id: 11, scope: "ranking" });
    expect(feed.mock.calls[0][0].category).toBeUndefined();
    await waitFor(() => expect(sourceCoverage).toHaveBeenCalledTimes(1));
    const covArgs = sourceCoverage.mock.calls[0] as unknown[];
    expect(covArgs[0]).toBe(11);
    expect(covArgs[1]).toMatchObject({ source_id: 11, scope: "ranking" });
    expect((covArgs[1] as Record<string, unknown>).category).toBeUndefined();
    await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
  });

  it("无分类时不等来源资料，来源失败也继续正常加载", async () => {
    window.history.replaceState(null, "", "/?src=11");
    let resolveMeta: (value: unknown) => void = () => undefined;
    bootstrapMeta.mockReset().mockImplementationOnce(
      () => new Promise<unknown>((resolve) => { resolveMeta = resolve; }),
    );
    const first = renderFeed();
    await waitFor(() => expect(feed).toHaveBeenCalledTimes(1));
    expect(feed.mock.calls[0][0]).toMatchObject({ source_id: 11, sort: "date" });
    expect(feed.mock.calls[0][0].category).toBeFalsy();
    expect(feed.mock.calls[0][0].scope).toBeUndefined();
    first.unmount();

    feed.mockReset().mockResolvedValue({
      items: [row], total: 1, page: 1, pages: 1, next_cursor: "",
    });
    bootstrapMeta.mockReset().mockRejectedValueOnce(new Error("来源资料失败"));
    window.history.replaceState(null, "", "/?src=11");
    renderFeed();
    expect(await screen.findByText("SSIS-001 テスト")).toBeInTheDocument();
    await waitFor(() => expect(feed).toHaveBeenCalledTimes(1));
    expect(feed.mock.calls[0][0]).toMatchObject({ source_id: 11 });
    expect(feed.mock.calls[0][0].category).toBeFalsy();
    expect(feed.mock.calls[0][0].scope).toBeUndefined();
    expect(screen.getByRole("button", { name: "重试加载来源" })).toBeInTheDocument();
    expect(screen.getByText(/当前列表仍可正常加载/)).toBeInTheDocument();
    void resolveMeta;
  });

  it("Nyaa 深链接等待来源资料后保留有效分类 category=2_2", async () => {
    window.history.replaceState(null, "", "/?src=23&cat=2_2");
    let resolveMeta: (value: unknown) => void = () => undefined;
    bootstrapMeta.mockReset().mockImplementationOnce(
      () => new Promise<unknown>((resolve) => { resolveMeta = resolve; }),
    );
    renderFeed();
    await waitFor(() => expect(bootstrapMeta).toHaveBeenCalledTimes(1));
    expect(feed).not.toHaveBeenCalled();

    await act(async () => {
      resolveMeta(metaResponse([
        { id: 11, name: "JavDB 合成源", kind: "javdb", enabled: true } as Source,
        { id: 23, name: "Sukebei 合成源", kind: "nyaa", enabled: true } as Source,
        { id: 21, name: "JavBus 合成源", kind: "javbus", enabled: true } as Source,
      ], [
        { id: "2_0", name: "Real Life", parent: null, depth: 0, label: "Real Life", count: 0 },
        { id: "2_2", name: "Videos", parent: "2_0", depth: 1, label: "Real Life · Videos", count: 1 },
      ]));
    });
    await waitFor(() => expect(feed).toHaveBeenCalledTimes(1));
    expect(feed.mock.calls[0][0]).toMatchObject({ source_id: 23, category: "2_2" });
    expect(feed.mock.calls[0][0].scope).toBeUndefined();
    await waitFor(() => {
      const stored = JSON.parse(window.localStorage.getItem("suk.feed.filters.v3") ?? "{}");
      expect(stored).toMatchObject({ src: 23, cat: "2_2" });
    }, { timeout: 2000 });
  });

  it("未知来源不把无效分类当已应用，也不把所选来源换成全库", async () => {
    window.history.replaceState(null, "", "/?src=99&cat=ranking");
    bootstrapMeta.mockReset().mockResolvedValue(metaResponse([
      { id: 11, name: "JavDB 合成源", kind: "javdb", enabled: true } as Source,
      { id: 23, name: "Sukebei 合成源", kind: "nyaa", enabled: true } as Source,
    ]));
    renderFeed();
    await waitFor(() => expect(feed).toHaveBeenCalledTimes(1));
    expect(feed.mock.calls[0][0]).toMatchObject({ source_id: 99 });
    expect(feed.mock.calls[0][0].category).toBeFalsy();
    expect(feed.mock.calls[0][0].scope).toBeUndefined();
    await waitFor(() => {
      const stored = JSON.parse(window.localStorage.getItem("suk.feed.filters.v3") ?? "{}");
      expect(stored).toMatchObject({ src: 99, cat: "" });
    }, { timeout: 2000 });
    expect(window.location.search).toContain("src=99");
    expect(window.location.search).not.toContain("cat=");
    expect(screen.queryByRole("button", { name: /移除筛选：分类/ })).toBeNull();
  });

  it("不支持分类的 JavBus 与全局混合来源只清分类并保留所选来源", async () => {
    window.history.replaceState(null, "", "/?src=21&cat=ranking");
    bootstrapMeta.mockReset().mockResolvedValue(metaResponse([
      { id: 11, name: "JavDB 合成源", kind: "javdb", enabled: true } as Source,
      { id: 23, name: "Sukebei 合成源", kind: "nyaa", enabled: true } as Source,
      { id: 21, name: "JavBus 合成源", kind: "javbus", enabled: true } as Source,
    ]));
    const first = renderFeed();
    await waitFor(() => expect(feed).toHaveBeenCalledTimes(1));
    expect(feed.mock.calls[0][0]).toMatchObject({ source_id: 21 });
    expect(feed.mock.calls[0][0].category).toBeFalsy();
    expect(feed.mock.calls[0][0].scope).toBeUndefined();
    await waitFor(() => {
      const stored = JSON.parse(window.localStorage.getItem("suk.feed.filters.v3") ?? "{}");
      expect(stored).toMatchObject({ src: 21, cat: "" });
    }, { timeout: 2000 });
    expect(window.location.search).toContain("src=21");
    expect(window.location.search).not.toContain("cat=");
    first.unmount();
    window.localStorage.clear();

    feed.mockReset().mockResolvedValue({
      items: [row], total: 1, page: 1, pages: 1, next_cursor: "",
    });
    bootstrapMeta.mockReset().mockResolvedValue(metaResponse([
      { id: 11, name: "JavDB 合成源", kind: "javdb", enabled: true } as Source,
      { id: 23, name: "Sukebei 合成源", kind: "nyaa", enabled: true } as Source,
      { id: 21, name: "JavBus 合成源", kind: "javbus", enabled: true } as Source,
    ]));
    window.history.replaceState(null, "", "/?src=0&cat=ranking");
    renderFeed();
    await waitFor(() => expect(feed).toHaveBeenCalledTimes(1));
    expect(feed.mock.calls[0][0]).toMatchObject({ source_id: 0 });
    expect(feed.mock.calls[0][0].category).toBeFalsy();
    expect(feed.mock.calls[0][0].scope).toBeUndefined();
    await waitFor(() => {
      const stored = JSON.parse(window.localStorage.getItem("suk.feed.filters.v3") ?? "{}");
      expect(stored.cat).toBe("");
      expect(window.location.search).not.toContain("cat=");
    }, { timeout: 2000 });
  });

  it("等待来源资料期间用户改动搜索词不被旧来源结果覆盖", async () => {
    const user = userEvent.setup();
    window.history.replaceState(null, "", "/?src=11&cat=ranking");
    let resolveMeta: (value: unknown) => void = () => undefined;
    bootstrapMeta.mockReset().mockImplementationOnce(
      () => new Promise<unknown>((resolve) => { resolveMeta = resolve; }),
    );
    renderFeed();
    await waitFor(() => expect(bootstrapMeta).toHaveBeenCalledTimes(1));
    const search = screen.getByLabelText("搜索标题或 infohash");
    await user.type(search, "needle");
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 360)); });
    expect(feed).not.toHaveBeenCalled();

    await act(async () => {
      resolveMeta(metaResponse([
        { id: 11, name: "JavDB 合成源", kind: "javdb", enabled: true } as Source,
      ]));
    });
    await waitFor(() => expect(feed).toHaveBeenCalledTimes(1));
    expect(feed.mock.calls[0][0]).toMatchObject({
      source_id: 11,
      q: "needle",
      scope: "ranking",
    });
    expect(feed.mock.calls[0][0].category).toBeUndefined();
    await waitFor(() => {
      const stored = JSON.parse(window.localStorage.getItem("suk.feed.filters.v3") ?? "{}");
      expect(stored).toMatchObject({ src: 11, q: "needle", cat: "ranking" });
    }, { timeout: 2000 });
  });

  it("等待来源资料期间用户清除分类立即按无分类加载，且旧分类不会被回写", async () => {
    const user = userEvent.setup();
    window.history.replaceState(null, "", "/?src=11&cat=ranking");
    let resolveMeta: (value: unknown) => void = () => undefined;
    bootstrapMeta.mockReset().mockImplementationOnce(
      () => new Promise<unknown>((resolve) => { resolveMeta = resolve; }),
    );
    renderFeed();
    await waitFor(() => expect(bootstrapMeta).toHaveBeenCalledTimes(1));
    expect(feed).not.toHaveBeenCalled();

    await user.click(screen.getByRole("button", { name: "移除筛选：分类：ranking" }));
    await waitFor(() => expect(feed).toHaveBeenCalledTimes(1));
    expect(feed.mock.calls[0][0]).toMatchObject({ source_id: 11 });
    expect(feed.mock.calls[0][0].category).toBeFalsy();
    expect(feed.mock.calls[0][0].scope).toBeUndefined();

    await act(async () => {
      resolveMeta(metaResponse([
        { id: 11, name: "JavDB 合成源", kind: "javdb", enabled: true } as Source,
      ]));
    });
    await waitFor(() => {
      const stored = JSON.parse(window.localStorage.getItem("suk.feed.filters.v3") ?? "{}");
      expect(stored).toMatchObject({ src: 11, cat: "" });
    }, { timeout: 2000 });
    expect(feed.mock.calls.every((call) => {
      const query = call[0] as Record<string, unknown>;
      return query.source_id === 11 && !query.category && !query.scope;
    })).toBe(true);
  });

  it("JavDB 榜单刷新时列表和来源先后失败，列表重试不发 category=ranking，恢复后 scope 正确", async () => {
    const user = userEvent.setup();
    window.history.replaceState(null, "", "/?src=11&cat=ranking");
    bootstrapMeta.mockReset()
      .mockResolvedValueOnce(metaResponse([
        { id: 11, name: "JavDB 合成源", kind: "javdb", enabled: true } as Source,
      ]))
      .mockResolvedValueOnce(metaResponse([
        { id: 11, name: "JavDB 合成源", kind: "javdb", enabled: true } as Source,
      ]))
      .mockRejectedValueOnce(new Error("来源刷新失败"))
      .mockResolvedValueOnce(metaResponse([
        { id: 11, name: "JavDB 合成源", kind: "javdb", enabled: true } as Source,
      ]));
    feed.mockReset()
      .mockResolvedValueOnce({ items: [row], total: 1, page: 1, pages: 1, next_cursor: "" })
      .mockRejectedValueOnce(new Error("列表刷新失败"))
      .mockResolvedValue({ items: [row], total: 1, page: 1, pages: 1, next_cursor: "" });
    const view = renderFeed();
    await screen.findByText("SSIS-001 テスト");
    await waitFor(() => expect(feed).toHaveBeenCalledTimes(1));

    view.rerender(feedTree(undefined, 1));
    await waitFor(() => expect(bootstrapMeta).toHaveBeenCalledTimes(2));
    expect(await screen.findByText(/刷新未完成：列表刷新失败/)).toBeInTheDocument();
    await waitFor(() => expect(feed).toHaveBeenCalledTimes(2));

    view.rerender(feedTree(undefined, 2));
    await waitFor(() => expect(bootstrapMeta).toHaveBeenCalledTimes(3));
    expect(await screen.findByRole("button", { name: "重试加载来源" })).toBeInTheDocument();
    await waitFor(() => expect(screen.getByText(/来源刷新失败/)).toBeInTheDocument());
    const beforeRetry = feed.mock.calls.length;
    await user.click(screen.getByRole("button", { name: "重试" }));
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 60)); });
    expect(feed.mock.calls.length).toBe(beforeRetry);
    expect(feed.mock.calls.some((call) => {
      const query = call[0] as Record<string, unknown>;
      return query.category === "ranking";
    })).toBe(false);

    await user.click(screen.getByRole("button", { name: "重试加载来源" }));
    await waitFor(() => expect(bootstrapMeta).toHaveBeenCalledTimes(4));
    await waitFor(() => expect(feed.mock.calls.length).toBeGreaterThan(beforeRetry));
    const recovered = feed.mock.calls.at(-1)?.[0] as Record<string, unknown>;
    expect(recovered).toMatchObject({ source_id: 11, scope: "ranking" });
    expect(recovered.category).toBeUndefined();
    await waitFor(() => expect(screen.queryByText(/列表刷新失败/)).toBeNull());
  });

  it("显式刷新重新确认来源时等待元数据且只产生一个有效首屏请求", async () => {
    window.history.replaceState(null, "", "/?src=11&cat=ranking");
    bootstrapMeta.mockReset().mockResolvedValueOnce(metaResponse([
      { id: 11, name: "JavDB 合成源", kind: "javdb", enabled: true } as Source,
    ]));
    feed.mockReset().mockResolvedValue({
      items: [row], total: 1, page: 1, pages: 1, next_cursor: "",
    });
    const view = renderFeed();
    await screen.findByText("SSIS-001 テスト");
    await waitFor(() => expect(feed).toHaveBeenCalledTimes(1));

    let resolveMeta: (value: unknown) => void = () => undefined;
    bootstrapMeta.mockReset().mockImplementationOnce(
      () => new Promise<unknown>((resolve) => { resolveMeta = resolve; }),
    );
    feed.mockReset().mockResolvedValue({
      items: [row], total: 1, page: 1, pages: 1, next_cursor: "",
    });
    view.rerender(feedTree(undefined, 1));
    await waitFor(() => expect(bootstrapMeta).toHaveBeenCalledTimes(1));
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 60)); });
    expect(feed).not.toHaveBeenCalled();

    await act(async () => {
      resolveMeta(metaResponse([
        { id: 11, name: "JavDB 合成源", kind: "javdb", enabled: true } as Source,
      ]));
    });
    await waitFor(() => expect(feed).toHaveBeenCalledTimes(1));
    const query = feed.mock.calls[0][0] as Record<string, unknown>;
    const opts = feed.mock.calls[0][1] as { signal?: AbortSignal } | undefined;
    expect(query).toMatchObject({ source_id: 11, scope: "ranking" });
    expect(query.category).toBeUndefined();
    expect(opts?.signal?.aborted).toBe(false);
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 60)); });
    expect(feed).toHaveBeenCalledTimes(1);
  });

  it("工具栏刷新（reloadKey）也等待来源重确认且只发一个 scope 首屏请求", async () => {
    const user = userEvent.setup();
    window.history.replaceState(null, "", "/?src=11&cat=ranking");
    bootstrapMeta.mockReset().mockResolvedValueOnce(metaResponse([
      { id: 11, name: "JavDB 合成源", kind: "javdb", enabled: true } as Source,
    ]));
    feed.mockReset().mockResolvedValue({
      items: [row], total: 1, page: 1, pages: 1, next_cursor: "",
    });
    renderFeed();
    await screen.findByText("SSIS-001 テスト");
    await waitFor(() => expect(feed).toHaveBeenCalledTimes(1));

    let resolveMeta: (value: unknown) => void = () => undefined;
    bootstrapMeta.mockReset().mockImplementationOnce(
      () => new Promise<unknown>((resolve) => { resolveMeta = resolve; }),
    );
    feed.mockReset().mockResolvedValue({
      items: [row], total: 1, page: 1, pages: 1, next_cursor: "",
    });
    refresh.mockReset().mockResolvedValue({ ok: true, new: 0 });
    await user.click(screen.getByRole("button", { name: "抓取最新" }));
    await waitFor(() => expect(bootstrapMeta).toHaveBeenCalledTimes(1));
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 60)); });
    expect(feed).not.toHaveBeenCalled();

    await act(async () => {
      resolveMeta(metaResponse([
        { id: 11, name: "JavDB 合成源", kind: "javdb", enabled: true } as Source,
      ]));
    });
    await waitFor(() => expect(feed).toHaveBeenCalledTimes(1));
    expect(feed.mock.calls[0][0]).toMatchObject({ source_id: 11, scope: "ranking" });
    expect(feed.mock.calls[0][0].category).toBeUndefined();
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 60)); });
    expect(feed).toHaveBeenCalledTimes(1);
  });

  it("无分类显式刷新不等待来源资料，列表仍立即刷新", async () => {
    window.history.replaceState(null, "", "/?src=11");
    bootstrapMeta.mockReset().mockResolvedValueOnce(metaResponse([
      { id: 11, name: "JavDB 合成源", kind: "javdb", enabled: true } as Source,
    ]));
    feed.mockReset().mockResolvedValue({
      items: [row], total: 1, page: 1, pages: 1, next_cursor: "",
    });
    const view = renderFeed();
    await screen.findByText("SSIS-001 テスト");
    await waitFor(() => expect(feed.mock.calls.at(-1)?.[0]).toMatchObject({
      source_id: 11,
      sort: "source_order",
    }));

    let resolveMeta: (value: unknown) => void = () => undefined;
    bootstrapMeta.mockReset().mockImplementationOnce(
      () => new Promise<unknown>((resolve) => { resolveMeta = resolve; }),
    );
    feed.mockReset().mockResolvedValue({
      items: [row], total: 1, page: 1, pages: 1, next_cursor: "",
    });
    view.rerender(feedTree(undefined, 1));
    await waitFor(() => expect(feed).toHaveBeenCalledTimes(1));
    expect(feed.mock.calls[0][0]).toMatchObject({ source_id: 11 });
    expect(feed.mock.calls[0][0].category).toBeFalsy();
    expect(feed.mock.calls[0][0].scope).toBeFalsy();
    await act(async () => {
      resolveMeta(metaResponse([
        { id: 11, name: "JavDB 合成源", kind: "javdb", enabled: true } as Source,
      ]));
    });
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 60)); });
    expect(feed).toHaveBeenCalledTimes(1);
  });

  it("分类已解析时列表重试仍按当前 scope 重试首屏", async () => {
    const user = userEvent.setup();
    window.history.replaceState(null, "", "/?src=11&cat=ranking");
    bootstrapMeta.mockReset().mockResolvedValueOnce(metaResponse([
      { id: 11, name: "JavDB 合成源", kind: "javdb", enabled: true } as Source,
    ]));
    feed.mockReset()
      .mockResolvedValueOnce({ items: [row], total: 1, page: 1, pages: 1, next_cursor: "" })
      .mockRejectedValueOnce(new Error("列表刷新失败"))
      .mockResolvedValue({ items: [row], total: 1, page: 1, pages: 1, next_cursor: "" });
    const view = renderFeed();
    await screen.findByText("SSIS-001 テスト");
    await waitFor(() => expect(feed).toHaveBeenCalledTimes(1));

    bootstrapMeta.mockResolvedValueOnce(metaResponse([
      { id: 11, name: "JavDB 合成源", kind: "javdb", enabled: true } as Source,
    ]));
    view.rerender(feedTree(undefined, 1));
    expect(await screen.findByText(/刷新未完成：列表刷新失败/)).toBeInTheDocument();
    await waitFor(() => expect(feed).toHaveBeenCalledTimes(2));

    await user.click(screen.getByRole("button", { name: "重试" }));
    await waitFor(() => expect(feed).toHaveBeenCalledTimes(3));
    expect(feed.mock.calls[2][0]).toMatchObject({ source_id: 11, scope: "ranking" });
    expect(feed.mock.calls[2][0].category).toBeUndefined();
    await waitFor(() => expect(screen.queryByText(/列表刷新失败/)).toBeNull());
  });

  it("分类解析完成后翻页仍按当前 scope 请求下一页", async () => {
    const user = userEvent.setup();
    const secondRow = {
      ...row,
      infohash: "b".repeat(40),
      title: "SSIS-002 テスト",
      code: "SSIS-002",
      code_key: "SSIS-002",
    };
    window.history.replaceState(null, "", "/?src=11&cat=ranking");
    bootstrapMeta.mockReset().mockResolvedValueOnce(metaResponse([
      { id: 11, name: "JavDB 合成源", kind: "javdb", enabled: true } as Source,
    ]));
    feed.mockReset()
      .mockResolvedValueOnce({ items: [row], total: 2, page: 1, pages: 2, next_cursor: "c1" })
      .mockResolvedValueOnce({ items: [row, secondRow], total: 2, page: 2, pages: 2, next_cursor: "" });
    renderFeed();
    await screen.findByText("SSIS-001 テスト");
    await user.click(await screen.findByRole("button", { name: "加载更多" }));
    await waitFor(() => expect(feed).toHaveBeenCalledTimes(2));
    expect(feed.mock.calls[1][0]).toMatchObject({
      page: 2,
      cursor: "c1",
      source_id: 11,
      scope: "ranking",
    });
    expect(feed.mock.calls[1][0].category).toBeUndefined();
  });

  it("分类解析等待期间切换来源/查询隐藏旧覆盖统计，恢复后覆盖请求使用榜单 scope", async () => {
    const user = userEvent.setup();
    const javdb1 = { id: 11, name: "JavDB 榜单源", kind: "javdb", enabled: true } as Source;
    const javdb2 = { id: 12, name: "JavDB 二号源", kind: "javdb", enabled: true } as Source;
    window.history.replaceState(null, "", "/?src=11&cat=ranking");
    bootstrapMeta.mockReset().mockResolvedValueOnce(metaResponse([javdb1, javdb2]));
    feed.mockReset().mockResolvedValue({
      items: [row], total: 1, page: 1, pages: 1, next_cursor: "",
    });
    sourceCoverage.mockReset().mockResolvedValue(coverageResponse(777, 11));
    const view = renderFeed();
    await screen.findByText("SSIS-001 テスト");
    await waitFor(() => expect(sourceCoverage).toHaveBeenCalledTimes(1));
    await waitFor(() => {
      expect(view.container.querySelector(".source-coverage-strip")?.textContent).toContain("777");
    });

    let resolveMeta: (value: unknown) => void = () => undefined;
    bootstrapMeta.mockReset().mockImplementationOnce(
      () => new Promise<unknown>((resolve) => { resolveMeta = resolve; }),
    );
    view.rerender(feedTree(undefined, 1));
    await waitFor(() => expect(bootstrapMeta).toHaveBeenCalledTimes(1));
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 30)); });
    expect(view.container.querySelector(".source-coverage-strip")).toBeNull();

    const search = screen.getByLabelText("搜索标题或 infohash");
    await user.type(search, "needle");
    const srcBar = screen.getByRole("group", { name: "订阅源" });
    await user.selectOptions(within(srcBar).getByRole("combobox", { name: "站点" }), "12");
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 360)); });
    expect(sourceCoverage).toHaveBeenCalledTimes(1);
    expect(view.container.querySelector(".source-coverage-strip")).toBeNull();

    await act(async () => {
      resolveMeta(metaResponse([javdb1, javdb2]));
    });
    await waitFor(() => expect(sourceCoverage).toHaveBeenCalledTimes(2));
    const args = sourceCoverage.mock.calls.at(-1) as unknown[];
    expect(args[0]).toBe(12);
    expect(args[1]).toMatchObject({ source_id: 12, scope: "ranking", q: "needle" });
    expect((args[1] as Record<string, unknown>).category).toBeUndefined();
    await waitFor(() => {
      expect(view.container.querySelector(".source-coverage-strip")?.textContent).toContain("777");
    });
  });

  it("Nyaa 分类等待/解析后覆盖与列表均保留 category=2_2，不发送 scope", async () => {
    window.history.replaceState(null, "", "/?src=23&cat=2_2");
    let resolveMeta: (value: unknown) => void = () => undefined;
    bootstrapMeta.mockReset().mockImplementationOnce(
      () => new Promise<unknown>((resolve) => { resolveMeta = resolve; }),
    );
    feed.mockReset().mockResolvedValue({
      items: [row], total: 1, page: 1, pages: 1, next_cursor: "",
    });
    sourceCoverage.mockReset().mockResolvedValue(coverageResponse(555, 23));
    renderFeed();
    await waitFor(() => expect(bootstrapMeta).toHaveBeenCalledTimes(1));
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 40)); });
    expect(feed).not.toHaveBeenCalled();
    expect(sourceCoverage).not.toHaveBeenCalled();

    await act(async () => {
      resolveMeta(metaResponse([
        { id: 11, name: "JavDB 合成源", kind: "javdb", enabled: true } as Source,
        { id: 23, name: "Sukebei 合成源", kind: "nyaa", enabled: true } as Source,
      ], [
        { id: "2_0", name: "Real Life", parent: null, depth: 0, label: "Real Life", count: 0 },
        { id: "2_2", name: "Videos", parent: "2_0", depth: 1, label: "Real Life · Videos", count: 1 },
      ]));
    });
    await waitFor(() => expect(feed).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(sourceCoverage).toHaveBeenCalledTimes(1));
    const feedQuery = feed.mock.calls[0][0] as Record<string, unknown>;
    expect(feedQuery).toMatchObject({ source_id: 23, category: "2_2" });
    expect(feedQuery.scope).toBeUndefined();
    const covArgs = sourceCoverage.mock.calls[0] as unknown[];
    expect(covArgs[0]).toBe(23);
    expect(covArgs[1]).toMatchObject({ source_id: 23, category: "2_2" });
    expect((covArgs[1] as Record<string, unknown>).scope).toBeUndefined();
  });

  it("迟到的旧覆盖响应不会覆盖当前来源统计", async () => {
    let resolveOldCoverage: (value: unknown) => void = () => undefined;
    window.history.replaceState(null, "", "/?src=23&cat=2_2");
    bootstrapMeta.mockReset().mockResolvedValueOnce(metaResponse([
      { id: 23, name: "Sukebei 合成源", kind: "nyaa", enabled: true } as Source,
      { id: 11, name: "JavDB 合成源", kind: "javdb", enabled: true } as Source,
    ]));
    feed.mockReset().mockResolvedValue({
      items: [row], total: 1, page: 1, pages: 1, next_cursor: "",
    });
    sourceCoverage.mockReset().mockImplementationOnce(
      () => new Promise<unknown>((resolve) => { resolveOldCoverage = resolve; }),
    );
    const view = renderFeed();
    await screen.findByText("SSIS-001 テスト");
    await waitFor(() => expect(sourceCoverage).toHaveBeenCalledTimes(1));
    sourceCoverage.mockResolvedValue(coverageResponse(999, 23));

    let resolveMeta: (value: unknown) => void = () => undefined;
    bootstrapMeta.mockReset().mockImplementationOnce(
      () => new Promise<unknown>((resolve) => { resolveMeta = resolve; }),
    );
    view.rerender(feedTree(undefined, 1));
    await waitFor(() => expect(bootstrapMeta).toHaveBeenCalledTimes(1));
    await act(async () => {
      resolveOldCoverage(coverageResponse(888, 23));
      await new Promise((resolve) => setTimeout(resolve, 30));
    });
    expect(view.container.querySelector(".source-coverage-strip")).toBeNull();

    await act(async () => {
      resolveMeta(metaResponse([
        { id: 23, name: "Sukebei 合成源", kind: "nyaa", enabled: true } as Source,
        { id: 11, name: "JavDB 合成源", kind: "javdb", enabled: true } as Source,
      ]));
    });
    await waitFor(() => expect(sourceCoverage).toHaveBeenCalledTimes(2));
    await waitFor(() => {
      const text = view.container.querySelector(".source-coverage-strip")?.textContent ?? "";
      expect(text).toContain("999");
      expect(text).not.toContain("888");
    });
  });

  it("分类等待时已有游标的加载更多禁用，确认后恢复翻页且 hasMore 同步", async () => {
    const user = userEvent.setup();
    const javdb = { id: 11, name: "JavDB 合成源", kind: "javdb", enabled: true } as Source;
    const secondRow = {
      ...row,
      infohash: "b".repeat(40),
      title: "SSIS-002 テスト",
      code: "SSIS-002",
      code_key: "SSIS-002",
    };
    const page1 = { items: [row], total: 2, page: 1, pages: 2, next_cursor: "c1" };
    const page2 = { items: [row, secondRow], total: 2, page: 2, pages: 2, next_cursor: "" };
    window.history.replaceState(null, "", "/?src=11&cat=ranking");
    let resolveMeta: (value: unknown) => void = () => undefined;
    bootstrapMeta.mockReset()
      .mockResolvedValueOnce(metaResponse([javdb]))
      .mockImplementationOnce(
        () => new Promise<unknown>((resolve) => { resolveMeta = resolve; }),
      );
    feed.mockReset()
      .mockResolvedValueOnce(page1)
      .mockResolvedValueOnce(page1)
      .mockResolvedValueOnce(page2);
    type FeedApi = { list: () => Torrent[]; loadMore: () => Promise<void>; hasMore: () => boolean };
    let feedApi: FeedApi = { list: () => [], loadMore: async () => undefined, hasMore: () => false };
    const onFeedApi = (api: FeedApi) => { feedApi = api; };
    const view = render(feedTree(undefined, 0, onFeedApi));
    await screen.findByText("SSIS-001 テスト");
    await waitFor(() => expect(feed).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(feedApi.hasMore()).toBe(true));
    expect(screen.getByRole("button", { name: "加载更多" })).toBeEnabled();

    view.rerender(feedTree(undefined, 1, onFeedApi));
    await waitFor(() => expect(bootstrapMeta).toHaveBeenCalledTimes(2));
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 30)); });
    expect(screen.getByText("SSIS-001 テスト")).toBeInTheDocument();
    const blocked = screen.getByRole("button", { name: "加载更多" });
    expect(blocked).toBeDisabled();
    expect(feedApi.hasMore()).toBe(false);
    fireEvent.click(blocked);
    expect(feed).toHaveBeenCalledTimes(1);

    await act(async () => { resolveMeta(metaResponse([javdb])); });
    await waitFor(() => expect(feed).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(screen.getByRole("button", { name: "加载更多" })).toBeEnabled());
    expect(feedApi.hasMore()).toBe(true);
    await user.click(screen.getByRole("button", { name: "加载更多" }));
    await waitFor(() => expect(feed).toHaveBeenCalledTimes(3));
    expect(feed.mock.calls[2][0]).toMatchObject({
      page: 2,
      cursor: "c1",
      source_id: 11,
      scope: "ranking",
    });
  });

  it("分类等待时旧列表重试禁用，来源重试入口保持且恢复后 scope 正确", async () => {
    const user = userEvent.setup();
    const javdb = { id: 11, name: "JavDB 合成源", kind: "javdb", enabled: true } as Source;
    const page = { items: [row], total: 1, page: 1, pages: 1, next_cursor: "" };
    window.history.replaceState(null, "", "/?src=11&cat=ranking");
    bootstrapMeta.mockReset()
      .mockResolvedValueOnce(metaResponse([javdb]))
      .mockResolvedValueOnce(metaResponse([javdb]))
      .mockRejectedValueOnce(new Error("来源刷新失败"))
      .mockResolvedValueOnce(metaResponse([javdb]));
    feed.mockReset()
      .mockResolvedValueOnce(page)
      .mockRejectedValueOnce(new Error("列表刷新失败"))
      .mockResolvedValue(page);
    const view = renderFeed();
    await screen.findByText("SSIS-001 テスト");
    await waitFor(() => expect(feed).toHaveBeenCalledTimes(1));

    view.rerender(feedTree(undefined, 1));
    await waitFor(() => expect(feed).toHaveBeenCalledTimes(2));
    expect(await screen.findByText(/刷新未完成：列表刷新失败/)).toBeInTheDocument();

    view.rerender(feedTree(undefined, 2));
    await waitFor(() => expect(bootstrapMeta).toHaveBeenCalledTimes(3));
    expect(await screen.findByRole("button", { name: "重试加载来源" })).toBeEnabled();
    const listRetry = screen.getByRole("button", { name: "重试" });
    expect(listRetry).toBeDisabled();
    fireEvent.click(listRetry);
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 30)); });
    expect(feed).toHaveBeenCalledTimes(2);

    await user.click(screen.getByRole("button", { name: "重试加载来源" }));
    await waitFor(() => expect(feed).toHaveBeenCalledTimes(3));
    expect(feed.mock.calls[2][0]).toMatchObject({ source_id: 11, scope: "ranking" });
    expect(feed.mock.calls[2][0].category).toBeUndefined();
    await waitFor(() => expect(screen.queryByText(/列表刷新失败/)).toBeNull());
  });

  it("无分类时来源资料等待期间仍可正常翻页", async () => {
    const user = userEvent.setup();
    const secondRow = {
      ...row,
      infohash: "b".repeat(40),
      title: "SSIS-002 テスト",
      code: "SSIS-002",
      code_key: "SSIS-002",
    };
    const page1 = { items: [row], total: 2, page: 1, pages: 2, next_cursor: "c1" };
    const page2 = { items: [row, secondRow], total: 2, page: 2, pages: 2, next_cursor: "" };
    window.history.replaceState(null, "", "/?src=11");
    let resolveMeta: (value: unknown) => void = () => undefined;
    bootstrapMeta.mockReset().mockImplementationOnce(
      () => new Promise<unknown>((resolve) => { resolveMeta = resolve; }),
    );
    feed.mockReset()
      .mockResolvedValueOnce(page1)
      .mockResolvedValueOnce(page2);
    renderFeed();
    await screen.findByText("SSIS-001 テスト");
    await waitFor(() => expect(feed).toHaveBeenCalledTimes(1));
    const loadMore = screen.getByRole("button", { name: "加载更多" });
    expect(loadMore).toBeEnabled();
    await user.click(loadMore);
    await waitFor(() => expect(feed).toHaveBeenCalledTimes(2));
    expect(feed.mock.calls[1][0]).toMatchObject({
      page: 2,
      cursor: "c1",
      source_id: 11,
    });
    void resolveMeta;
  });

  it("从卡片来源选择器打开工作台时使用被点击来源的 kind", async () => {
    const user = userEvent.setup();
    const javbus = {
      id: 14, name: "JavBus 合成源", kind: "javbus", enabled: true,
      url: "https://synthetic.invalid/javbus", default_category: null,
      last_run: null, last_count: null, last_error: null,
    } as Source;
    const item = {
      ...row,
      source_kind: "javbus",
      source_relations: [{
        source_id: 14,
        display_name: "JavBus 合成源",
        kind: "javbus",
        enabled: true,
        via: "owner",
        has_magnet: true,
        size_bytes: 1024 ** 3,
        evidence_status: "verified",
        can_send: true,
        selected: true,
        reason: "",
      }],
    } as Torrent;
    const ts = (iso: string) => Math.floor(Date.parse(iso) / 1000);
    window.history.replaceState(null, "", "/?src=14");
    bootstrapMeta.mockReset().mockResolvedValue(metaResponse([javbus]));
    feed.mockReset().mockResolvedValue({
      items: [item], total: 1, page: 1, pages: 1, next_cursor: "",
    });
    sourceWorks.mockReset().mockResolvedValue({
      source_id: 14, total: 1, limit: 20, offset: 0, status: "",
      status_options: ["detail"], status_labels: { detail: "详情资料齐全" },
      summary: { total: 1, by_status: { detail: 1 }, with_versions: 1, metadata_only: 0, filtered_total: 1 },
      field_labels: { title: "标题" }, capabilities: [],
      items: [{
        source_id: 14, work_key: "WORK-001", work_id: "WORK-001", title: "合成作品",
        title_source: "detail", release_date: "2026-10-01", release_precision: "day",
        duration_min: 120, duration_status: "valid", cover_width: 800, cover_height: 538,
        cover_status: "reference_only", metadata_status: "detail", metadata_revision: 1,
        observed_at: 1_800_000_000, properties: [], tags: [], similar: [], version_count: 1,
        metadata_only: false, fields: {},
      }],
    });
    sourceWork.mockReset().mockResolvedValue({
      source_id: 14,
      work: {
        source_id: 14, work_key: "WORK-001", work_id: "WORK-001", title: "合成作品",
        title_source: "detail", release_date: "2026-10-01", release_precision: "day",
        duration_min: 120, duration_status: "valid", cover_width: 800, cover_height: 538,
        cover_status: "reference_only", metadata_status: "detail", metadata_revision: 1,
        observed_at: 1_800_000_000, properties: [], tags: [], similar: [], version_count: 1,
        metadata_only: false, fields: {},
      },
      fields: {},
      versions: [{
        infohash: "a".repeat(40),
        first_at: ts("2026-10-10T12:00:00+08:00"),
        last_at: ts("2026-10-10T12:01:00+08:00"),
        title: "可信时间版本",
        version_title_raw: "v-trusted",
        size_bytes: 4 * 1024 ** 3,
        size_raw: "4GB",
        magnet_id: "m1",
        is_hd: 1,
        has_subtitle: 0,
        version_tags: "HD",
        time_kind: "source_published",
        posted_at: ts("2026-10-06T10:30:00+08:00"),
        has_local_item: true,
      }],
      as_of: 1_800_000_000, data_version: 1, capabilities: [],
      field_labels: { title: "标题" }, status_labels: { detail: "详情资料齐全" },
    });
    renderFeed();
    await screen.findByText("SSIS-001 テスト");
    await user.click(document.querySelector(".src-pill") as HTMLElement);
    await user.click(screen.getByRole("button", { name: "查看该来源作品资料" }));
    await user.click(await screen.findByRole("button", { name: /合成作品/ }));
    await waitFor(() => expect(screen.getByText("可信时间版本")).toBeInTheDocument());
    const section = screen.getByText("本地版本记录").closest(".wk-section") as HTMLElement;
    const line = section.querySelector(".wk-version-meta")?.textContent ?? "";
    expect(line).toContain("JavBus 分享时间 2026-10-06 10:30:00");
    expect(line).not.toContain("来源发布时间");
  });

  it("智能下载 JavBus 兜底 rate_limited 显示明确上游限流并保留重试入口", async () => {
    const user = userEvent.setup();
    const generic = "原来源没有合格候选，JavBus 兜底暂时不可用；未发送";
    feedScope.mockResolvedValue({
      ok: true, scope_token: "scope-token", expires_at: 1_800_000_600, mode: "work", target: "SSIS-001",
    });
    smartDownload.mockResolvedValue({
      ok: false, request_id: "req-rate-1", status: "no_eligible", error: generic,
      submit_disposition: "not_attempted",
      fallback_attempted: true, fallback_result: "rate_limited", fallback_reason: "rate_limited",
    });
    renderFeed();
    await screen.findByText("SSIS-001 テスト");
    await user.click(screen.getByRole("button", { name: "一键发送：SSIS-001" }));
    await waitFor(() => expect(smartDownload).toHaveBeenCalledTimes(1));
    expect(await screen.findByRole("button", { name: "重试发送：SSIS-001" })).toBeEnabled();
    await waitFor(() => expect(screen.getAllByText(/上游.*限流/).length).toBeGreaterThan(0));
    expect(screen.queryAllByText(generic)).toHaveLength(0);
  });

  it("分类来源等待与失败时禁用刷新列表和刷新后重试，来源重试恢复后两入口正确刷新", async () => {
    const user = userEvent.setup();
    const javdb = { id: 11, name: "JavDB 合成源", kind: "javdb", enabled: true } as Source;
    const row2 = {
      ...row,
      infohash: "b".repeat(40),
      title: "SSIS-002 テスト",
      code: "SSIS-002",
      code_key: "SSIS-002",
    } as unknown as Torrent;
    window.history.replaceState(null, "", "/?src=11&cat=ranking");
    setSmart("c:SSIS-001", {
      key: "c:SSIS-001", requestId: "req-scope", status: "scope_changed", startedAt: 1_800_000_000,
      result: { ok: false, request_id: "req-scope", status: "scope_changed", error: "筛选范围已失效", submit_disposition: "not_attempted" },
    });
    setSmart("c:SSIS-002", {
      key: "c:SSIS-002", requestId: "req-target", status: "target_changed", startedAt: 1_800_000_000,
      result: { ok: false, request_id: "req-target", status: "target_changed", error: "目标已变化", submit_disposition: "not_attempted" },
    });
    let rejectMeta: (err: Error) => void = () => {};
    bootstrapMeta.mockReset()
      .mockResolvedValueOnce(metaResponse([javdb]))
      .mockImplementationOnce(() => new Promise<unknown>((_resolve, reject) => { rejectMeta = reject; }))
      .mockResolvedValueOnce(metaResponse([javdb]));
    feed.mockReset().mockResolvedValue({
      items: [row, row2], total: 2, page: 1, pages: 1, next_cursor: "",
    });
    const view = renderFeed();
    await screen.findByText("SSIS-001 テスト");
    await screen.findByText("SSIS-002 テスト");
    await waitFor(() => expect(feed).toHaveBeenCalledTimes(1));
    expect(screen.getByRole("button", { name: "刷新列表" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "刷新后重试：SSIS-001" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "刷新后重试：SSIS-002" })).toBeEnabled();

    view.rerender(feedTree(undefined, 1));
    await waitFor(() => expect(bootstrapMeta).toHaveBeenCalledTimes(2));
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 30)); });
    const waitingLink = screen.getByRole("button", { name: "刷新列表" });
    const waitingScopeCta = screen.getByRole("button", { name: "刷新后重试：SSIS-001" });
    const waitingTargetCta = screen.getByRole("button", { name: "刷新后重试：SSIS-002" });
    expect(waitingLink).toBeDisabled();
    expect(waitingScopeCta).toBeDisabled();
    expect(waitingTargetCta).toBeDisabled();
    fireEvent.click(waitingLink);
    fireEvent.click(waitingScopeCta);
    fireEvent.click(waitingTargetCta);
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 30)); });
    expect(feed).toHaveBeenCalledTimes(1);

    await act(async () => { rejectMeta(new Error("来源刷新失败")); });
    expect(await screen.findByRole("button", { name: "重试加载来源" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "刷新列表" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "刷新后重试：SSIS-001" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "刷新后重试：SSIS-002" })).toBeDisabled();
    fireEvent.click(screen.getByRole("button", { name: "刷新列表" }));
    fireEvent.click(screen.getByRole("button", { name: "刷新后重试：SSIS-001" }));
    fireEvent.click(screen.getByRole("button", { name: "刷新后重试：SSIS-002" }));
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 30)); });
    expect(feed).toHaveBeenCalledTimes(1);

    await user.click(screen.getByRole("button", { name: "重试加载来源" }));
    await waitFor(() => expect(feed).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(screen.getByRole("button", { name: "刷新列表" })).toBeEnabled());
    await waitFor(() => expect(screen.getByRole("button", { name: "刷新后重试：SSIS-001" })).toBeEnabled());
    await waitFor(() => expect(screen.getByRole("button", { name: "刷新后重试：SSIS-002" })).toBeEnabled());
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 30)); });

    const otherCalls = () => JSON.stringify([
      bootstrapMeta.mock.calls.length,
      sourceCoverage.mock.calls.length,
      feedScope.mock.calls.length,
      smartDownload.mock.calls.length,
      smartOperations.mock.calls.length,
      codeVersions.mock.calls.length,
      codeLive.mock.calls.length,
      javdbFacets.mock.calls.length,
      sourceHealth.mock.calls.length,
      waitDeferred.mock.calls.length,
      refresh.mock.calls.length,
      sourceWorks.mock.calls.length,
      sourceWork.mock.calls.length,
    ]);
    const othersBefore = otherCalls();
    const assertRefreshCall = async (name: string) => {
      const before = feed.mock.calls.length;
      await user.click(screen.getByRole("button", { name }));
      await waitFor(() => expect(feed).toHaveBeenCalledTimes(before + 1));
      await act(async () => { await new Promise((resolve) => setTimeout(resolve, 30)); });
      expect(feed).toHaveBeenCalledTimes(before + 1);
      expect(feed.mock.calls[before][0]).toMatchObject({ source_id: 11, scope: "ranking" });
      expect(feed.mock.calls[before][0].category).toBeUndefined();
      expect(otherCalls()).toBe(othersBefore);
    };

    await assertRefreshCall("刷新列表");
    await assertRefreshCall("刷新后重试：SSIS-001");
    await assertRefreshCall("刷新后重试：SSIS-002");
  });

  it("无分类时来源待确认不禁用刷新入口，点击刷新只发一次列表请求", async () => {
    const user = userEvent.setup();
    window.history.replaceState(null, "", "/?src=11");
    setSmart("c:SSIS-001", {
      key: "c:SSIS-001", requestId: "req-scope", status: "scope_changed", startedAt: 1_800_000_000,
      result: { ok: false, request_id: "req-scope", status: "scope_changed", error: "筛选范围已失效", submit_disposition: "not_attempted" },
    });
    let resolveMeta: (value: unknown) => void = () => undefined;
    bootstrapMeta.mockReset().mockImplementationOnce(
      () => new Promise<unknown>((resolve) => { resolveMeta = resolve; }),
    );
    feed.mockReset().mockResolvedValue({
      items: [row], total: 1, page: 1, pages: 1, next_cursor: "",
    });
    renderFeed();
    await screen.findByText("SSIS-001 テスト");
    await waitFor(() => expect(feed).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(bootstrapMeta).toHaveBeenCalledTimes(1));
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 30)); });

    expect(screen.getByRole("button", { name: "刷新列表" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "刷新后重试：SSIS-001" })).toBeEnabled();
    await user.click(screen.getByRole("button", { name: "刷新列表" }));
    await waitFor(() => expect(feed).toHaveBeenCalledTimes(2));
    expect(feed.mock.calls[1][0]).toMatchObject({ source_id: 11 });
    expect(feed.mock.calls[1][0].category ?? "").toBe("");
    void resolveMeta;
  });

  describe("JavDB/SUK 来源隔离", () => {
    const javdbSource = { id: 11, name: "JavDB 主源", kind: "javdb", enabled: true } as Source;
    const sukSource = { id: 12, name: "SUK", kind: "nyaa", enabled: true } as Source;
    const iso = (over: Record<string, unknown>) => ({ ...row, ...over }) as unknown as Torrent;
    const hashJ = "a".repeat(40);
    const hashS = "b".repeat(40);
    const hashSame = "c".repeat(40);
    const jItems: Torrent[] = [
      iso({ infohash: hashJ, title: "JAVDB 独有作品", code: "JAVDB-001", code_key: "JAVDB001", source_kind: "javdb" }),
      iso({ infohash: hashSame, title: "同 hash JAVDB 标题", code: "SAME-001", code_key: "SAME001", source_kind: "javdb" }),
    ];
    const sItems: Torrent[] = [
      iso({ infohash: hashS, title: "SUK 独有作品", code: "SUK-001", code_key: "SUK001", source_kind: "nyaa" }),
      iso({ infohash: hashSame, title: "同 hash SUK 标题", code: "SAME-001", code_key: "SAME001", source_kind: "nyaa" }),
    ];
    const isoResponse = (items: Torrent[], sourceId: number): FeedResponse => ({
      items, total: items.length, page: 1, pages: 1, next_cursor: "",
      source_id: sourceId,
    } as FeedResponse);
    function deferred<T>() {
      let resolve!: (value: T) => void;
      let reject!: (err: unknown) => void;
      const promise = new Promise<T>((res, rej) => { resolve = res; reject = rej; });
      return { promise, resolve, reject };
    }
    let javdbEmpty = false;

    beforeEach(() => {
      javdbEmpty = false;
      bootstrapMeta.mockReset().mockResolvedValue(metaResponse([javdbSource, sukSource]));
      javdbFacets.mockReset().mockResolvedValue({ categories: [], tags: [], makers: [] });
      feed.mockReset().mockImplementation(async (q: Record<string, unknown>) => {
        const sid = Number(q.source_id || 0);
        if (sid === 11) return isoResponse(javdbEmpty ? [] : jItems, 11);
        if (sid === 12) return isoResponse(sItems, 12);
        return isoResponse([...jItems, ...sItems], 0);
      });
      sourceCoverage.mockReset().mockImplementation(async (sid: number) =>
        coverageResponse(Number(sid) === 11 ? 2 : 3, Number(sid)));
    });

    it("SUK↔JavDB 双向切换：慢请求隐藏旧源、独有/同 hash 元数据与请求/覆盖隔离", async () => {
      const user = userEvent.setup();
      window.history.replaceState(null, "", "/?src=12");
      renderFeed();
      expect(await screen.findByText("SUK 独有作品")).toBeInTheDocument();
      expect(screen.getByText("同 hash SUK 标题")).toBeInTheDocument();
      expect(feed.mock.calls[0][0]).toMatchObject({ source_id: 12, sort: "date" });
      expect((feed.mock.calls[0][0] as Record<string, unknown>).scope).toBeUndefined();

      let resolveJ: (value: unknown) => void = () => undefined;
      feed.mockImplementationOnce(() => new Promise<unknown>((resolve) => { resolveJ = resolve; }));
      const srcBar = screen.getByRole("group", { name: "订阅源" });
      await user.click(within(srcBar).getByRole("button", { name: "JavDB" }));
      await waitFor(() => expect(feed).toHaveBeenCalledTimes(2));
      // 慢请求在途：旧 SUK 卡片、计数与分页尾部立即隐藏，显示当前来源加载态。
      expect(screen.queryByText("SUK 独有作品")).toBeNull();
      expect(screen.queryByText("同 hash SUK 标题")).toBeNull();
      expect(document.querySelector(".skeleton-grid")).not.toBeNull();
      expect(document.querySelector(".feed-foot")).toBeNull();
      expect(document.querySelector(".source-coverage-strip")?.textContent ?? "").not.toContain("3 当前作品");
      expect(feed.mock.calls[1][0]).toMatchObject({ source_id: 11, sort: "source_order" });
      expect((feed.mock.calls[1][0] as Record<string, unknown>).category).toBeFalsy();
      expect((feed.mock.calls[1][0] as Record<string, unknown>).scope).toBeFalsy();
      expect(window.location.search).toContain("src=11");

      await act(async () => { resolveJ(isoResponse(jItems, 11)); });
      expect(await screen.findByText("JAVDB 独有作品")).toBeInTheDocument();
      expect(screen.getByText("同 hash JAVDB 标题")).toBeInTheDocument();
      expect(screen.queryByText("SUK 独有作品")).toBeNull();
      expect(screen.queryByText("同 hash SUK 标题")).toBeNull();
      await waitFor(() => expect(sourceCoverage.mock.calls.some((c) => Number(c[0]) === 11)).toBe(true));
      await waitFor(() => {
        expect(JSON.parse(window.localStorage.getItem("suk.feed.filters.v3") ?? "{}").src).toBe(11);
      });

      await user.click(within(srcBar).getByRole("button", { name: /^SUK/ }));
      expect(await screen.findByText("SUK 独有作品")).toBeInTheDocument();
      expect(screen.getByText("同 hash SUK 标题")).toBeInTheDocument();
      expect(screen.queryByText("JAVDB 独有作品")).toBeNull();
      expect(screen.queryByText("同 hash JAVDB 标题")).toBeNull();
      expect(feed.mock.calls.at(-1)?.[0]).toMatchObject({ source_id: 12, sort: "date" });
      expect(feed.mock.calls.length).toBe(3);
      expect(window.location.search).toContain("src=12");
    });

    it("切源失败显示当前源错误，重试恢复；旧源卡片/计数/分页尾部不残留", async () => {
      const user = userEvent.setup();
      window.history.replaceState(null, "", "/?src=12");
      renderFeed();
      await screen.findByText("SUK 独有作品");
      expect(document.querySelector(".feed-foot")?.textContent).toContain("共 2 条");
      let rejectJ: (err: Error) => void = () => undefined;
      feed.mockImplementationOnce(() => new Promise<never>((_resolve, reject) => { rejectJ = reject; }));
      const srcBar = screen.getByRole("group", { name: "订阅源" });
      await user.click(within(srcBar).getByRole("button", { name: "JavDB" }));
      await waitFor(() => expect(feed).toHaveBeenCalledTimes(2));
      expect(screen.queryByText("SUK 独有作品")).toBeNull();
      expect(document.querySelector(".feed-foot")).toBeNull();

      await act(async () => { rejectJ(new Error("JavDB 失败")); });
      expect(await screen.findByText(/加载失败：JavDB 失败/)).toBeInTheDocument();
      expect(screen.queryByText("SUK 独有作品")).toBeNull();
      expect(screen.queryByText(/已加载/)).toBeNull();
      await waitFor(() => expect(document.querySelector(".source-coverage-strip")?.textContent).toContain("2 当前作品"));
      expect(document.querySelector(".source-coverage-strip")?.textContent ?? "").not.toContain("3 当前作品");
      expect(screen.getByRole("button", { name: "重试" })).toBeEnabled();

      await user.click(screen.getByRole("button", { name: "重试" }));
      expect(await screen.findByText("JAVDB 独有作品")).toBeInTheDocument();
      expect(screen.queryByText("SUK 独有作品")).toBeNull();
      expect(feed.mock.calls.map((c) => Number((c[0] as Record<string, unknown>).source_id))).toEqual([12, 11, 11]);
    });

    it("选 JavDB 后立即刷新/重挂恢复 JavDB，不读回旧 SUK", async () => {
      const user = userEvent.setup();
      window.history.replaceState(null, "", "/?src=12");
      const view = renderFeed();
      await screen.findByText("SUK 独有作品");
      let resolveJ: (value: unknown) => void = () => undefined;
      feed.mockImplementationOnce(() => new Promise<unknown>((resolve) => { resolveJ = resolve; }));
      const srcBar = screen.getByRole("group", { name: "订阅源" });
      await user.click(within(srcBar).getByRole("button", { name: "JavDB" }));
      await waitFor(() => expect(feed).toHaveBeenCalledTimes(2));
      // 来源选择立即同步 URL/localStorage，即使 JavDB 请求尚未返回。
      expect(window.location.search).toContain("src=11");
      expect(JSON.parse(window.localStorage.getItem("suk.feed.filters.v3") ?? "{}").src).toBe(11);

      view.unmount();
      renderFeed();
      await waitFor(() => expect(feed.mock.calls.at(-1)?.[0]).toMatchObject({ source_id: 11, sort: "source_order" }));
      expect(await screen.findByText("JAVDB 独有作品")).toBeInTheDocument();
      expect(screen.queryByText("SUK 独有作品")).toBeNull();
      expect(window.location.search).toContain("src=11");
      void resolveJ;
    });

    it("空 JavDB 源显示空态，不保留 SUK 卡片", async () => {
      const user = userEvent.setup();
      javdbEmpty = true;
      window.history.replaceState(null, "", "/?src=12");
      renderFeed();
      await screen.findByText("SUK 独有作品");
      const srcBar = screen.getByRole("group", { name: "订阅源" });
      await user.click(within(srcBar).getByRole("button", { name: "JavDB" }));
      expect(await screen.findByText("没有匹配的种子")).toBeInTheDocument();
      expect(screen.queryByText("SUK 独有作品")).toBeNull();
      expect(screen.queryByText("JAVDB 独有作品")).toBeNull();
      expect(feed.mock.calls.at(-1)?.[0]).toMatchObject({ source_id: 11, sort: "source_order" });
    });

    it("旧源迟到成功/失败不覆盖新源", async () => {
      const user = userEvent.setup();
      window.history.replaceState(null, "", "/?src=12");
      let resolveOldSuk: (value: unknown) => void = () => undefined;
      feed.mockImplementationOnce(() => new Promise<unknown>((resolve) => { resolveOldSuk = resolve; }));
      renderFeed();
      const srcBar = await screen.findByRole("group", { name: "订阅源" });
      await waitFor(() => expect(feed).toHaveBeenCalledTimes(1));
      await user.click(within(srcBar).getByRole("button", { name: "JavDB" }));
      await waitFor(() => expect(feed).toHaveBeenCalledTimes(2));
      expect(await screen.findByText("JAVDB 独有作品")).toBeInTheDocument();
      await act(async () => {
        resolveOldSuk(isoResponse(sItems, 12));
        await Promise.resolve();
      });
      expect(screen.getByText("JAVDB 独有作品")).toBeInTheDocument();
      expect(screen.queryByText("SUK 独有作品")).toBeNull();

      let rejectSuk2: (err: Error) => void = () => undefined;
      feed.mockImplementationOnce(() => new Promise<never>((_resolve, reject) => { rejectSuk2 = reject; }));
      await user.click(within(srcBar).getByRole("button", { name: /^SUK/ }));
      await waitFor(() => expect(feed).toHaveBeenCalledTimes(3));
      await user.click(within(srcBar).getByRole("button", { name: "JavDB" }));
      await waitFor(() => expect(feed).toHaveBeenCalledTimes(4));
      expect(await screen.findByText("JAVDB 独有作品")).toBeInTheDocument();
      await act(async () => {
        rejectSuk2(new Error("旧 SUK 失败"));
        await Promise.resolve();
      });
      expect(screen.queryByText(/旧 SUK 失败/)).toBeNull();
      expect(screen.getByText("JAVDB 独有作品")).toBeInTheDocument();
      expect(screen.queryByText("SUK 独有作品")).toBeNull();
    });

    it("JavDB facets 绑定来源代际：A→B→A 隐藏旧分面，迟到响应/错误不覆盖，切非 JavDB 隐藏", async () => {
      const user = userEvent.setup();
      const jdA = { id: 11, name: "JavDB A", kind: "javdb", enabled: true } as Source;
      const jdB = { id: 14, name: "JavDB B", kind: "javdb", enabled: true } as Source;
      const suk = { id: 12, name: "SUK", kind: "nyaa", enabled: true } as Source;
      bootstrapMeta.mockReset().mockResolvedValue(metaResponse([jdA, jdB, suk]));
      const fA1 = deferred<unknown>();
      const fB1 = deferred<unknown>();
      const fA2 = deferred<unknown>();
      const fB2 = deferred<unknown>();
      const fA3 = deferred<unknown>();
      javdbFacets.mockReset()
        .mockImplementationOnce(() => fA1.promise)
        .mockImplementationOnce(() => fB1.promise)
        .mockImplementationOnce(() => fA2.promise)
        .mockImplementationOnce(() => fB2.promise)
        .mockImplementationOnce(() => fA3.promise);
      feed.mockImplementation(async (q: Record<string, unknown>) =>
        isoResponse([iso({ source_kind: "javdb" })], Number(q.source_id || 0)));
      window.history.replaceState(null, "", "/?src=11");
      renderFeed();
      await screen.findByText("SSIS-001 テスト");
      const srcBar = await screen.findByRole("group", { name: "订阅源" });
      await waitFor(() => expect(javdbFacets).toHaveBeenCalledTimes(1));
      await act(async () => {
        fA1.resolve({ categories: [{ key: "censored", label: "A有码", count: 1 }], tags: [], makers: [] });
      });
      expect(await screen.findByRole("button", { name: /A有码/ })).toBeInTheDocument();

      const site = within(srcBar).getByRole("combobox", { name: "站点" });
      await user.selectOptions(site, "14");
      await waitFor(() => expect(javdbFacets).toHaveBeenCalledTimes(2));
      expect(screen.queryByText(/A有码/)).toBeNull();

      await user.selectOptions(site, "11");
      await waitFor(() => expect(javdbFacets).toHaveBeenCalledTimes(3));
      await act(async () => {
        fB1.resolve({ categories: [{ key: "uncensored", label: "B迟到", count: 1 }], tags: [], makers: [] });
        await Promise.resolve();
      });
      expect(screen.queryByText(/B迟到/)).toBeNull();
      await act(async () => {
        fA2.resolve({ categories: [{ key: "censored", label: "A新分面", count: 1 }], tags: [], makers: [] });
      });
      expect(await screen.findByRole("button", { name: /A新分面/ })).toBeInTheDocument();

      await user.selectOptions(site, "14");
      await waitFor(() => expect(javdbFacets).toHaveBeenCalledTimes(4));
      await user.selectOptions(site, "11");
      await waitFor(() => expect(javdbFacets).toHaveBeenCalledTimes(5));
      await act(async () => {
        fA3.resolve({ categories: [{ key: "censored", label: "A最终", count: 1 }], tags: [], makers: [] });
      });
      expect(await screen.findByRole("button", { name: /A最终/ })).toBeInTheDocument();
      await act(async () => {
        fB2.reject(new Error("旧 B 分面失败"));
        await Promise.resolve();
      });
      expect(screen.getByRole("button", { name: /A最终/ })).toBeInTheDocument();

      await user.click(within(srcBar).getByRole("button", { name: /^SUK/ }));
      await waitFor(() => expect(screen.queryByText(/A最终/)).toBeNull());
      expect(screen.queryByRole("group", { name: "JavDB 分类" })).toBeNull();
      expect(javdbFacets).toHaveBeenCalledTimes(5);
    });

    it("JavDB 同源刷新仍只发一次 facets 请求，并在刷新期间保留旧分面直到新结果", async () => {
      const user = userEvent.setup();
      const jd = { id: 11, name: "JavDB A", kind: "javdb", enabled: true } as Source;
      bootstrapMeta.mockReset().mockResolvedValue(metaResponse([jd]));
      const f1 = deferred<unknown>();
      const f2 = deferred<unknown>();
      javdbFacets.mockReset()
        .mockImplementationOnce(() => f1.promise)
        .mockImplementationOnce(() => f2.promise);
      feed.mockImplementation(async (q: Record<string, unknown>) =>
        isoResponse([iso({ source_kind: "javdb" })], Number(q.source_id || 0)));
      window.history.replaceState(null, "", "/?src=11");
      renderFeed();
      await screen.findByText("SSIS-001 テスト");
      await waitFor(() => expect(javdbFacets).toHaveBeenCalledTimes(1));
      await act(async () => {
        f1.resolve({ categories: [{ key: "censored", label: "刷新前", count: 1 }], tags: [], makers: [] });
      });
      expect(await screen.findByRole("button", { name: /刷新前/ })).toBeInTheDocument();
      refresh.mockResolvedValue({ ok: true, new: 0 });
      await user.click(screen.getByRole("button", { name: "抓取最新" }));
      await waitFor(() => expect(javdbFacets).toHaveBeenCalledTimes(2));
      expect(screen.getByRole("button", { name: /刷新前/ })).toBeInTheDocument();
      await act(async () => {
        f2.resolve({ categories: [{ key: "censored", label: "刷新后", count: 2 }], tags: [], makers: [] });
      });
      expect(await screen.findByRole("button", { name: /刷新后/ })).toBeInTheDocument();
      expect(screen.queryByText(/刷新前/)).toBeNull();
      expect(javdbFacets).toHaveBeenCalledTimes(2);
    });

    it("切源关闭版本/关系弹窗，迟到 smart 确认不会在新源重开，重试确认也不回灌", async () => {
      const user = userEvent.setup();
      const item = iso({
        source_relations: [{
          source_id: 12, display_name: "SUK", kind: "nyaa", enabled: true, via: "owner",
          has_magnet: true, size_bytes: 6 * 1024 ** 3, evidence_status: "verified", can_send: true,
          selected: true, reason: "",
        }],
      });
      feed.mockImplementation(async (q: Record<string, unknown>) =>
        isoResponse([item], Number(q.source_id || 0)));
      feedScope.mockResolvedValue({ ok: true, scope_token: "t", expires_at: 1_800_000_600, mode: "work", target: "SSIS-001" });
      torrentRelations.mockResolvedValue({ total: 1, items: [], limit: 20, offset: 0 });
      window.history.replaceState(null, "", "/?src=12");
      renderFeed();
      await screen.findByText("SSIS-001 テスト");
      const srcBar = await screen.findByRole("group", { name: "订阅源" });

      await user.click(screen.getByRole("button", { name: "查看 SSIS-001 的版本（1 个）" }));
      expect(await screen.findByRole("dialog")).toBeInTheDocument();
      fireEvent.click(within(srcBar).getByRole("button", { name: "JavDB" }));
      await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

      await user.click(within(srcBar).getByRole("button", { name: /^SUK/ }));
      await screen.findByText("SSIS-001 テスト");
      await user.click(document.querySelector(".src-pill") as HTMLElement);
      await user.click(screen.getByRole("button", { name: "查看来源证据详情" }));
      expect(await screen.findByRole("dialog")).toBeInTheDocument();
      fireEvent.click(within(srcBar).getByRole("button", { name: "JavDB" }));
      await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

      await user.click(within(srcBar).getByRole("button", { name: /^SUK/ }));
      await screen.findByText("SSIS-001 テスト");
      const late = deferred<unknown>();
      smartDownload.mockImplementationOnce(() => late.promise);
      await user.click(screen.getByRole("button", { name: "一键发送：SSIS-001" }));
      await waitFor(() => expect(smartDownload).toHaveBeenCalledTimes(1));
      fireEvent.click(within(srcBar).getByRole("button", { name: "JavDB" }));
      await act(async () => {
        late.resolve({
          ok: false, request_id: "req-late", status: "confirmation_required", confirmation_token: "tok-late",
          submit_disposition: "not_attempted",
          selected: { code: "SSIS-001", code_key: "SSIS001", infohash: "a".repeat(40), source_id: 12, source_name: "SUK", size_bytes: 12 * 1024 ** 3, seeders: 5, checked_at: 1_800_000_000 },
        });
        await Promise.resolve();
      });
      await new Promise((resolve) => setTimeout(resolve, 20));
      expect(screen.queryByText("超过默认 10 GiB，需要再次确认")).toBeNull();

      await user.click(within(srcBar).getByRole("button", { name: /^SUK/ }));
      await screen.findByText("SSIS-001 テスト");
      const retry = deferred<unknown>();
      smartDownload
        .mockResolvedValueOnce({
          ok: false, request_id: "req-open", status: "confirmation_required", confirmation_token: "tok-open",
          submit_disposition: "not_attempted",
          selected: { code: "SSIS-001", code_key: "SSIS001", infohash: "a".repeat(40), source_id: 12, source_name: "SUK", size_bytes: 12 * 1024 ** 3, seeders: 5, checked_at: 1_800_000_000 },
        })
        .mockImplementationOnce(() => retry.promise);
      await user.click(screen.getByRole("button", { name: "一键发送：SSIS-001" }));
      expect(await screen.findByText("超过默认 10 GiB，需要再次确认")).toBeInTheDocument();
      await user.click(screen.getByRole("button", { name: "确认发送" }));
      await waitFor(() => expect(smartDownload).toHaveBeenCalledTimes(3));
      fireEvent.click(within(srcBar).getByRole("button", { name: "JavDB" }));
      await act(async () => {
        retry.resolve({
          ok: false, request_id: "req-retry", status: "confirmation_required", confirmation_token: "tok-retry",
          submit_disposition: "not_attempted",
          selected: { code: "SSIS-001", code_key: "SSIS001", infohash: "a".repeat(40), source_id: 12, source_name: "SUK", size_bytes: 12 * 1024 ** 3, seeders: 5, checked_at: 1_800_000_000 },
        });
        await Promise.resolve();
      });
      await new Promise((resolve) => setTimeout(resolve, 20));
      expect(screen.queryByText("超过默认 10 GiB，需要再次确认")).toBeNull();
      expect(smartDownload).toHaveBeenCalledTimes(3);
    });

    it("A→B→A：旧来源列表/续页迟到不覆盖当前源", async () => {
      const user = userEvent.setup();
      const jdA = { id: 11, name: "JavDB A", kind: "javdb", enabled: true } as Source;
      const jdB = { id: 14, name: "JavDB B", kind: "javdb", enabled: true } as Source;
      bootstrapMeta.mockReset().mockResolvedValue(metaResponse([jdA, jdB]));
      const aPage1 = { items: [iso({ infohash: "1".repeat(40), title: "A 第一页" })], total: 2, page: 1, pages: 2, next_cursor: "c1" };
      const aPage2 = { items: [iso({ infohash: "1".repeat(40), title: "A 第一页" }), iso({ infohash: "2".repeat(40), title: "A 旧续页" })], total: 2, page: 2, pages: 2, next_cursor: "" };
      const bPage = isoResponse([iso({ infohash: "3".repeat(40), title: "B 卡片" })], 14);
      const aFresh = isoResponse([iso({ infohash: "4".repeat(40), title: "A 新首屏" })], 11);
      const loadMore = deferred<FeedResponse>();
      const lateB = deferred<FeedResponse>();
      const freshA = deferred<FeedResponse>();
      let bPending = false;
      let aFreshPending = false;
      feed.mockReset().mockImplementation((q: Record<string, unknown>) => {
        const sid = Number(q.source_id || 0);
        if (sid === 11) {
          if (q.cursor === "c1") return loadMore.promise;
          if (aFreshPending) return freshA.promise;
          return Promise.resolve(aPage1 as FeedResponse);
        }
        if (sid === 14) return bPending ? lateB.promise : Promise.resolve(bPage);
        return Promise.resolve(isoResponse([], sid));
      });
      window.history.replaceState(null, "", "/?src=11");
      renderFeed();
      expect(await screen.findByText("A 第一页")).toBeInTheDocument();
      await waitFor(() => expect(screen.getByRole("button", { name: "加载更多" })).toBeEnabled());
      await user.click(screen.getByRole("button", { name: "加载更多" }));
      await waitFor(() => expect(feed.mock.calls.some((c) => (c[0] as Record<string, unknown>).cursor === "c1")).toBe(true));
      const srcBar = screen.getByRole("group", { name: "订阅源" });
      const site = within(srcBar).getByRole("combobox", { name: "站点" });
      bPending = true;
      await user.selectOptions(site, "14");
      await waitFor(() => expect(feed.mock.calls.some((c) => Number((c[0] as Record<string, unknown>).source_id) === 14)).toBe(true));
      bPending = false;
      aFreshPending = true;
      await user.selectOptions(site, "11");
      await waitFor(() => expect(feed.mock.calls.filter((c) => Number((c[0] as Record<string, unknown>).source_id) === 11).length).toBeGreaterThanOrEqual(3));
      await act(async () => {
        freshA.resolve(aFresh);
        await Promise.resolve();
      });
      expect(await screen.findByText("A 新首屏")).toBeInTheDocument();
      await act(async () => {
        loadMore.resolve(aPage2 as FeedResponse);
        lateB.resolve(bPage);
        await Promise.resolve();
      });
      expect(screen.getByText("A 新首屏")).toBeInTheDocument();
      expect(screen.queryByText("A 旧续页")).toBeNull();
      expect(screen.queryByText("B 卡片")).toBeNull();
      expect(feed.mock.calls.at(-1)?.[0]).toMatchObject({ source_id: 11 });
    });

    it("A→B→A：覆盖统计乱序响应只保留当前 A 的最新结果", async () => {
      const user = userEvent.setup();
      const jdA = { id: 11, name: "JavDB A", kind: "javdb", enabled: true } as Source;
      const jdB = { id: 14, name: "JavDB B", kind: "javdb", enabled: true } as Source;
      bootstrapMeta.mockReset().mockResolvedValue(metaResponse([jdA, jdB]));
      feed.mockImplementation(async (q: Record<string, unknown>) =>
        isoResponse([iso({ source_kind: "javdb" })], Number(q.source_id || 0)));
      sourceCoverage.mockReset().mockResolvedValue(coverageResponse(100, 11));
      window.history.replaceState(null, "", "/?src=11");
      renderFeed();
      await screen.findByText("SSIS-001 テスト");
      await waitFor(() => expect(document.querySelector(".source-coverage-strip")?.textContent).toContain("100"));
      const srcBar = await screen.findByRole("group", { name: "订阅源" });
      const site = within(srcBar).getByRole("combobox", { name: "站点" });
      const covB = deferred<unknown>();
      const covA2 = deferred<unknown>();
      sourceCoverage.mockReset()
        .mockImplementationOnce(() => covB.promise)
        .mockImplementationOnce(() => covA2.promise);
      await user.selectOptions(site, "14");
      await waitFor(() => expect(sourceCoverage).toHaveBeenCalledTimes(1));
      await user.selectOptions(site, "11");
      await waitFor(() => expect(sourceCoverage).toHaveBeenCalledTimes(2));
      await act(async () => {
        covA2.resolve(coverageResponse(222, 11));
      });
      await waitFor(() => expect(document.querySelector(".source-coverage-strip")?.textContent).toContain("222"));
      await act(async () => {
        covB.resolve(coverageResponse(333, 14));
        await Promise.resolve();
      });
      await new Promise((resolve) => setTimeout(resolve, 20));
      const text = document.querySelector(".source-coverage-strip")?.textContent ?? "";
      expect(text).toContain("222");
      expect(text).not.toContain("333");
    });
  });

  describe("F10 智能操作引用与只读恢复", () => {
    const selectedExact = {
      code: "SSIS-001", code_key: "SSIS-001", infohash: row.infohash, source_id: 12,
      evidence_rev: "rev-exact", source_name: "SUK", quality_label: "4K",
      size_bytes: 12 * 1024 ** 3, seeders: 9, checked_at: 1_800_000_000,
    };
    const selectedBig = { ...selectedExact, infohash: "c".repeat(40), evidence_rev: "rev-big" };

    function pending<T>() {
      let resolve!: (value: T) => void;
      let reject!: (err: unknown) => void;
      const promise = new Promise<T>((ok, fail) => { resolve = ok; reject = fail; });
      return { promise, resolve, reject };
    }

    function flush(n = 4) {
      return act(async () => {
        for (let i = 0; i < n; i += 1) await Promise.resolve();
      });
    }

    function storedRefs(): { request_id: string; user: string; key: string }[] {
      return JSON.parse(window.localStorage.getItem("suk.smart.refs.v1") || "[]");
    }

    function op(request_id: string, status: string, selected: typeof selectedExact, mode: "work" | "exact" = "work") {
      return {
        request_id,
        user: "alice",
        mode,
        code_key: "SSIS-001",
        infohash: selected.infohash,
        status,
        stage: "done",
        created_at: Math.floor(Date.now() / 1000),
        updated_at: Math.floor(Date.now() / 1000),
        selected,
        submit_disposition: status === "sent" ? "confirmed_present" : status === "confirmation_required" ? "not_attempted" : "",
        result: {
          ok: status === "sent",
          request_id,
          status,
          selected,
          submit_disposition: status === "sent" ? "confirmed_present" : status === "confirmation_required" ? "not_attempted" : "",
        },
      };
    }

    function tree(user?: string | null, onSmartDone?: (selected: typeof selectedExact, status: string) => void) {
      return (
        <ToastHost>
          <FeedPage
            blur={false}
            pageSize={48}
            onOpen={() => undefined}
            onDownload={async () => true}
            busy={new Set()}
            refreshToken={0}
            onStats={() => undefined}
            onSmartDone={onSmartDone as never}
            onGoDownloads={() => undefined}
            onGoSendHistory={() => undefined}
            user={user}
          />
        </ToastHost>
      );
    }

    function renderF10(user?: string | null, onSmartDone?: (selected: typeof selectedExact, status: string) => void) {
      return render(tree(user, onSmartDone));
    }

    beforeEach(() => {
      window.localStorage.clear();
      resetSmartStore();
      window.history.replaceState(null, "", "/");
      smartOperations.mockReset().mockResolvedValue({ ok: true, items: [], total: 0, limit: 40, offset: 0 });
      smartDownload.mockReset();
      feedScope.mockReset();
      bootstrapMeta.mockReset().mockResolvedValue(metaResponse([]));
      feed.mockReset().mockResolvedValue({ items: [row], total: 1, page: 1, pages: 1, next_cursor: "" });
    });

    it("无未决引用时，30 秒恢复节奏不发起任何只读请求", async () => {
      vi.useFakeTimers();
      try {
        renderF10();
        await flush(4);
        expect(screen.getByText("SSIS-001 テスト")).toBeInTheDocument();
        expect(smartOperations).not.toHaveBeenCalled();
        await act(async () => { vi.advanceTimersByTime(90_000); await Promise.resolve(); await Promise.resolve(); });
        expect(smartOperations).not.toHaveBeenCalled();
        expect(smartDownload).not.toHaveBeenCalled();
      } finally {
        vi.useRealTimers();
      }
    });

    it("初始无引用时，提交响应丢失后按现有 30 秒节奏只读核对新 request_id，不自动重发", async () => {
      vi.useFakeTimers();
      try {
        feedScope.mockResolvedValue({ ok: true, scope_token: "t", expires_at: 1_800_000_600, mode: "work", target: "SSIS-001" });
        smartDownload.mockRejectedValueOnce(new Error("Failed to fetch"));
        const ops = pending<unknown>();
        smartOperations.mockReset().mockImplementationOnce(() => ops.promise);
        renderF10();
        await flush(4);
        expect(screen.getByText("SSIS-001 テスト")).toBeInTheDocument();
        expect(smartOperations).not.toHaveBeenCalled();

        fireEvent.click(screen.getByRole("button", { name: "一键发送：SSIS-001" }));
        await flush(8);
        expect(smartDownload).toHaveBeenCalledTimes(1);
        const refs = storedRefs();
        expect(refs).toHaveLength(1);
        const requestId = refs[0].request_id;
        expect(requestId).toMatch(/^s/);
        expect(screen.getAllByText(/提交结果未确认/).length).toBeGreaterThan(0);
        expect(smartOperations).not.toHaveBeenCalled();

        await act(async () => { vi.advanceTimersByTime(29_999); await Promise.resolve(); });
        expect(smartOperations).not.toHaveBeenCalled();
        await act(async () => { vi.advanceTimersByTime(1); await Promise.resolve(); });
        expect(smartOperations).toHaveBeenCalledTimes(1);
        expect(smartOperations.mock.calls[0][0]).toMatchObject({ request_ids: requestId, limit: 40 });
        expect(smartDownload).toHaveBeenCalledTimes(1);

        await act(async () => {
          ops.resolve({ ok: true, items: [op(requestId, "sent", selectedBig)], total: 1, limit: 40, offset: 0 });
          await Promise.resolve();
          await Promise.resolve();
        });
        expect(screen.getByRole("button", { name: "查看任务：SSIS-001" })).toBeEnabled();
        expect(smartDownload).toHaveBeenCalledTimes(1);
        await act(async () => { vi.advanceTimersByTime(30_000); await Promise.resolve(); await Promise.resolve(); });
        // 已有终态结果，不再对无未决记录反复发只读恢复请求。
        expect(smartOperations).toHaveBeenCalledTimes(1);
      } finally {
        vi.useRealTimers();
      }
    });

    it("超大确认重试在写请求前把新 retryId 写入同账号引用，重载只查询最新实际提交编号", async () => {
      vi.useFakeTimers();
      try {
        window.history.replaceState(null, "", "/?allver=1");
        feedScope.mockResolvedValue({ ok: true, scope_token: "t", expires_at: 1_800_000_600, mode: "exact", target: row.infohash });
        smartDownload.mockResolvedValueOnce({
          ok: false, request_id: "ignored", status: "confirmation_required", reason: "oversize",
          selected: selectedExact, confirmation_token: "tok-1", expires_at: 1_800_000_300,
          target: { savepath: "/downloads", category: "jav" }, submit_disposition: "not_attempted",
          error: "需要再次确认",
        });
        const retry = pending<unknown>();
        smartDownload.mockImplementationOnce(() => retry.promise);
        const view = renderF10();
        await flush(4);
        fireEvent.click(screen.getByRole("button", { name: "发送此版本：SSIS-001" }));
        await flush(8);
        expect(smartDownload).toHaveBeenCalledTimes(1);
        const oldId = smartDownload.mock.calls[0][0].request_id;
        expect(storedRefs()[0].request_id).toBe(oldId);
        expect(screen.getByRole("dialog", { name: /超过默认 10 GiB/ })).toBeInTheDocument();

        fireEvent.click(screen.getByRole("button", { name: "确认发送" }));
        await flush(2);
        expect(smartDownload).toHaveBeenCalledTimes(2);
        const retryId = smartDownload.mock.calls[1][0].request_id;
        expect(retryId).not.toBe(oldId);
        const refs = storedRefs();
        expect(refs).toHaveLength(1);
        expect(refs[0].request_id).toBe(retryId);

        await act(async () => {
          retry.resolve({ ok: true, request_id: retryId, status: "sent", selected: selectedExact, submit_disposition: "attempted" });
          await Promise.resolve();
          await Promise.resolve();
        });
        expect(screen.getByRole("button", { name: "查看任务：SSIS-001" })).toBeEnabled();
        expect(smartDownload).toHaveBeenCalledTimes(2);

        view.unmount();
        resetSmartStore();
        smartOperations.mockReset().mockResolvedValue({ ok: true, items: [op(retryId, "sent", selectedExact, "exact")], total: 1, limit: 40, offset: 0 });
        renderF10();
        await flush(8);
        expect(smartOperations).toHaveBeenCalledTimes(1);
        expect(smartOperations.mock.calls[0][0]).toMatchObject({ request_ids: retryId, limit: 40 });
        expect(screen.getByRole("button", { name: "查看任务：SSIS-001" })).toBeEnabled();
        expect(smartDownload).toHaveBeenCalledTimes(2);
      } finally {
        vi.useRealTimers();
      }
    });

    it("迟到的原确认只读回复不覆盖新操作结果，也不提示可重新发送", async () => {
      vi.useFakeTimers();
      try {
        rememberSmartRef({
          request_id: "sreqoldconfirm", user: "alice", key: "c:SSIS-001", mode: "work",
          code_key: "SSIS-001", infohash: row.infohash, created_at: Date.now(),
        });
        const oldOps = pending<unknown>();
        smartOperations.mockReset().mockImplementationOnce(() => oldOps.promise);
        feedScope.mockResolvedValue({ ok: true, scope_token: "t", expires_at: 1_800_000_600, mode: "work", target: "SSIS-001" });
        smartDownload.mockResolvedValueOnce({ ok: true, request_id: "ignored", status: "sent", selected: selectedBig, submit_disposition: "attempted" });
        renderF10("alice");
        await flush(6);
        expect(smartOperations).toHaveBeenCalledTimes(1);
        expect(smartOperations.mock.calls[0][0].request_ids).toBe("sreqoldconfirm");

        fireEvent.click(screen.getByRole("button", { name: "一键发送：SSIS-001" }));
        await flush(8);
        expect(smartDownload).toHaveBeenCalledTimes(1);
        const newId = smartDownload.mock.calls[0][0].request_id;
        expect(screen.getByRole("button", { name: "查看任务：SSIS-001" })).toBeEnabled();
        expect(storedRefs().some((ref) => ref.request_id === newId)).toBe(true);

        await act(async () => {
          oldOps.resolve({ ok: true, items: [op("sreqoldconfirm", "confirmation_required", selectedBig)], total: 1, limit: 40, offset: 0 });
          await Promise.resolve();
          await Promise.resolve();
        });
        expect(screen.getByRole("button", { name: "查看任务：SSIS-001" })).toBeEnabled();
        expect(screen.queryByRole("dialog", { name: /超过默认 10 GiB/ })).toBeNull();
        expect(screen.queryByRole("button", { name: /重试发送|重新核验|一键发送/ })).toBeNull();
        expect(smartDownload).toHaveBeenCalledTimes(1);
      } finally {
        vi.useRealTimers();
      }
    });

    it("切源后迟到的确认重试结果不触发旧源成功回传或重开确认框，也不留在忙碌态", async () => {
      vi.useFakeTimers();
      try {
        const javdbSource = { id: 11, name: "JavDB 主源", kind: "javdb", enabled: true } as Source;
        const sukSource = { id: 12, name: "SUK", kind: "nyaa", enabled: true } as Source;
        bootstrapMeta.mockReset().mockResolvedValue(metaResponse([javdbSource, sukSource]));
        window.history.replaceState(null, "", "/?src=12&allver=1");
        feedScope.mockResolvedValue({ ok: true, scope_token: "t", expires_at: 1_800_000_600, mode: "exact", target: row.infohash });
        smartDownload.mockResolvedValueOnce({
          ok: false, request_id: "ignored", status: "confirmation_required", reason: "oversize",
          selected: selectedExact, confirmation_token: "tok-1", expires_at: 1_800_000_300,
          target: { savepath: "/downloads", category: "jav" }, submit_disposition: "not_attempted", error: "需要确认",
        });
        const retry = pending<unknown>();
        smartDownload.mockImplementationOnce(() => retry.promise);
        const onSmartDone = vi.fn();
        renderF10(undefined, onSmartDone);
        await flush(8);
        const srcBar = screen.getByRole("group", { name: "订阅源" });
        fireEvent.click(screen.getByRole("button", { name: "发送此版本：SSIS-001" }));
        await flush(8);
        expect(screen.getByRole("dialog", { name: /超过默认 10 GiB/ })).toBeInTheDocument();
        fireEvent.click(screen.getByRole("button", { name: "确认发送" }));
        await flush(2);
        expect(smartDownload).toHaveBeenCalledTimes(2);
        const retryId = smartDownload.mock.calls[1][0].request_id;
        expect(storedRefs()[0].request_id).toBe(retryId);

        fireEvent.click(within(srcBar).getByRole("button", { name: /JavDB/ }));
        await flush(8);
        await act(async () => {
          retry.resolve({ ok: true, request_id: retryId, status: "sent", selected: selectedExact, submit_disposition: "attempted" });
          await Promise.resolve();
          await Promise.resolve();
        });
        expect(screen.queryByRole("dialog", { name: /超过默认 10 GiB/ })).toBeNull();
        expect(onSmartDone).not.toHaveBeenCalled();
        expect(smartDownload).toHaveBeenCalledTimes(2);
        expect(getSmart(`h:${row.infohash}`)?.status).toBe("sent");
        fireEvent.click(within(srcBar).getByRole("button", { name: /^SUK/ }));
        await flush(8);
        expect(screen.queryByText(/核验候选…|检测活跃度…/)).toBeNull();
      } finally {
        vi.useRealTimers();
      }
    });

    it("恢复只查询当前账号引用，切换账号后旧账号迟到回复不写入新账号", async () => {
      vi.useFakeTimers();
      try {
        rememberSmartRef({
          request_id: "sreqalice", user: "alice", key: "c:SSIS-001", mode: "work",
          code_key: "SSIS-001", infohash: row.infohash, created_at: Date.now(),
        });
        rememberSmartRef({
          request_id: "sreqbob", user: "bob", key: "c:SSIS-001", mode: "work",
          code_key: "SSIS-001", infohash: row.infohash, created_at: Date.now(),
        });
        const aliceOps = pending<unknown>();
        const bobOps = pending<unknown>();
        smartOperations.mockReset()
          .mockImplementationOnce(() => aliceOps.promise)
          .mockImplementationOnce(() => bobOps.promise);
        const view = renderF10("alice");
        await flush(4);
        expect(smartOperations).toHaveBeenCalledTimes(1);
        expect(smartOperations.mock.calls[0][0].request_ids).toBe("sreqalice");

        view.rerender(tree("bob"));
        await flush(4);
        expect(smartOperations).toHaveBeenCalledTimes(2);
        expect(smartOperations.mock.calls[1][0].request_ids).toBe("sreqbob");
        await act(async () => {
          aliceOps.resolve({ ok: true, items: [op("sreqalice", "sent", selectedBig)], total: 1, limit: 40, offset: 0 });
          await Promise.resolve();
          await Promise.resolve();
        });
        expect(getSmart("c:SSIS-001")?.requestId).not.toBe("sreqalice");
        await act(async () => {
          bobOps.resolve({ ok: true, items: [op("sreqbob", "sent", selectedBig)], total: 1, limit: 40, offset: 0 });
          await Promise.resolve();
          await Promise.resolve();
        });
        expect(getSmart("c:SSIS-001")?.requestId).toBe("sreqbob");
        expect(screen.getByText("SSIS-001 テスト")).toBeInTheDocument();
        expect(smartDownload).not.toHaveBeenCalled();
      } finally {
        vi.useRealTimers();
      }
    });
  });

});

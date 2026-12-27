import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ToastHost } from "../ui";
import type { FeedResponse, Source, Torrent } from "../types";
import { FEED_DEFAULTS } from "../urlState";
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
    refresh: vi.fn(),
  },
}));

import { ApiError } from "../api";
import { FeedPage } from "./FeedPage";
import { rememberSmartRef, resetSmartStore } from "../smart";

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

  it("版本弹窗与详情来源绑定已提交列表：A→B 延迟/失败仍用 A，B 成功后才用 B", async () => {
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
    const srcBar = await screen.findByRole("group", { name: "订阅源" });
    await user.click(within(srcBar).getByRole("button", { name: /源 B/ }));
    await waitFor(() => expect(feed.mock.calls.length).toBe(2));
    expect(screen.getByText("A 源卡片")).toBeInTheDocument();

    // B 延迟期间，旧 A 卡的详情和版本弹窗仍请求已提交的 A。
    await user.click(screen.getByRole("button", { name: "查看详情：A 源卡片" }));
    expect(onOpen.mock.calls.at(-1)?.[3]).toBe(11);
    await user.click(screen.getByRole("button", { name: "查看 AAA-001 的版本（1 个）" }));
    await waitFor(() => expect(codeVersions).toHaveBeenCalledTimes(1));
    expect(codeVersions.mock.calls[0][0]).toBe("AAA001");
    expect(codeVersions.mock.calls[0][1]).toBe(11);
    expect(codeVersions.mock.calls[0][3]).toMatchObject({ source_id: 11, sort: "date" });
    await user.click(within(screen.getByRole("dialog")).getByRole("button", { name: "关闭" }));

    // B 首屏失败后旧 A 仍是已提交结果，版本仍用 A 快照。
    await act(async () => {
      rejectB(new Error("B 首屏失败"));
      await Promise.resolve();
    });
    expect(await screen.findByText(/B 首屏失败/)).toBeInTheDocument();
    expect(screen.getByText("A 源卡片")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "查看 AAA-001 的版本（1 个）" }));
    await waitFor(() => expect(codeVersions).toHaveBeenCalledTimes(2));
    expect(codeVersions.mock.calls[1][1]).toBe(11);
    expect(codeVersions.mock.calls[1][3]).toMatchObject({ source_id: 11 });
    await user.click(within(screen.getByRole("dialog")).getByRole("button", { name: "关闭" }));

    // B 成功提交后才切到 B 的来源与查询快照。
    await user.click(screen.getByRole("button", { name: "重试" }));
    expect(await screen.findByText("B 源卡片")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "查看详情：B 源卡片" }));
    expect(onOpen.mock.calls.at(-1)?.[3]).toBe(12);
    await user.click(screen.getByRole("button", { name: "查看 BBB-001 的版本（1 个）" }));
    await waitFor(() => expect(codeVersions).toHaveBeenCalledTimes(3));
    expect(codeVersions.mock.calls[2][0]).toBe("BBB001");
    expect(codeVersions.mock.calls[2][1]).toBe(12);
    expect(codeVersions.mock.calls[2][3]).toMatchObject({ source_id: 12, sort: "date" });
  });

  it("卡片站点位次使用已提交来源视图口径：切到全库未返回前旧卡仍保留，成功后隐藏", async () => {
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
    feed.mockImplementationOnce(() => new Promise<FeedResponse>((resolve) => { resolveMixed = resolve; }));
    const srcBar = screen.getByRole("group", { name: "订阅源" });
    await user.click(within(srcBar).getByRole("button", { name: /^全部/ }));
    await waitFor(() => expect(feed.mock.calls.length).toBeGreaterThanOrEqual(3));
    expect(screen.getByText(/当前采样/)).toBeInTheDocument();
    await act(async () => {
      resolveMixed({ items: [ranked], total: 1, page: 1, pages: 1, next_cursor: "" });
    });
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

  it("A 阻断后切 B 首屏失败不显示 A 重试，回 A 才恢复同查询阻断提示与重试", async () => {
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
    await waitFor(() => expect(screen.getByText(/B 首屏失败/)).toBeInTheDocument());
    expect(screen.queryByText(/游标已失效/)).toBeNull();
    expect(screen.queryByRole("button", { name: "重试加载第一页" })).toBeNull();
    expect(screen.getByText("SSIS-001 テスト")).toBeInTheDocument();

    await user.click(within(srcBar).getByRole("button", { name: /^全部/ }));
    expect(await screen.findByText(/游标已失效，重新加载第一页失败：A 再失败/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "重试加载第一页" })).toBeInTheDocument();
    expect(screen.queryByText(/B 首屏失败/)).toBeNull();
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
    // 全局列表请求没有被来源选择改写（仍是原来的 feed 调用）
    expect(feed.mock.calls.at(-1)?.[0]).not.toMatchObject({ source_id: 15 });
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
});

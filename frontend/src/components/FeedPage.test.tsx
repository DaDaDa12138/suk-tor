import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ToastHost } from "../ui";
import type { Torrent } from "../types";

const feed = vi.fn();
const bootstrapMeta = vi.fn();
const javdbFacets = vi.fn();
const sourceHealth = vi.fn();

vi.mock("../api", () => ({
  api: {
    feed: (...args: unknown[]) => feed(...args),
    bootstrapMeta: (...args: unknown[]) => bootstrapMeta(...args),
    javdbFacets: (...args: unknown[]) => javdbFacets(...args),
    sourceHealth: (...args: unknown[]) => sourceHealth(...args),
    retrySource: vi.fn(),
    refresh: vi.fn(),
  },
}));

import { FeedPage } from "./FeedPage";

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
    expect(screen.getByRole("dialog", { name: "更多筛选" })).toBeInTheDocument();
    await user.click(screen.getByLabelText("隐藏已浏览"));
    await waitFor(() =>
      expect(feed.mock.calls.at(-1)?.[0]).toMatchObject({ hide_viewed: true }),
    );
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
    const sheet = screen.getByRole("dialog", { name: "更多筛选" });
    await user.selectOptions(within(sheet).getByLabelText("体积"), String(10 * 1024 ** 3));
    expect(screen.getByText(/当前「优选」只包含 1–10 GiB/)).toBeInTheDocument();
    await waitFor(() =>
      expect(feed.mock.calls.at(-1)?.[0]).toMatchObject({ preferred: "preferred", min_size: 10 * 1024 ** 3 }),
    );
  });
});
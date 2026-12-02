import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ToastHost } from "../ui";
import type { Torrent } from "../types";

const feed = vi.fn();
const bootstrapMeta = vi.fn();
const javdbFacets = vi.fn();

vi.mock("../api", () => ({
  api: {
    feed: (...args: unknown[]) => feed(...args),
    bootstrapMeta: (...args: unknown[]) => bootstrapMeta(...args),
    javdbFacets: (...args: unknown[]) => javdbFacets(...args),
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
  });

  it("首屏渲染卡片，并把筛选参数交给接口", async () => {
    render(
      <ToastHost>
        <FeedPage
          blur={false}
          pageSize={48}
          onOpen={() => undefined}
          onDownload={() => undefined}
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
          onDownload={() => undefined}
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
});

import { act, renderHook, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { FeedResponse, Torrent } from "../types";
import { useFeedPagination } from "./useFeedPagination";

function item(hash: string, title = hash): Torrent {
  return { infohash: hash, title } as Torrent;
}

function page(items: Torrent[], next = "", total = items.length): FeedResponse {
  return { items, total, page: 1, pages: next ? 2 : 1, next_cursor: next };
}

describe("useFeedPagination", () => {
  beforeEach(() => {
    window.scrollTo = vi.fn();
  });

  it("首屏加载后保留游标，续页去重追加", async () => {
    const fetchPage = vi
      .fn<(page: number, cursor?: string) => Promise<FeedResponse>>()
      .mockResolvedValueOnce(page([item("a")], "c1"))
      .mockResolvedValueOnce(page([item("a"), item("b")], ""));
    const { result } = renderHook(() =>
      useFeedPagination({
        fetchPage,
        onStats: () => undefined,
        filterSig: "x",
        activated: true,
        reloadKey: 0,
        refreshToken: 0,
      }),
    );
    await waitFor(() => expect(result.current.loaded).toBe(1));
    await act(async () => {
      await result.current.loadMore();
    });
    expect(result.current.items.map((row) => row.infohash)).toEqual(["a", "b"]);
    expect(result.current.loaded).toBe(2);
    expect(fetchPage).toHaveBeenLastCalledWith(2, "c1");
  });

  it("静默刷新只插新条目，不重排旧条目", async () => {
    const fetchPage = vi
      .fn<(page: number, cursor?: string) => Promise<FeedResponse>>()
      .mockResolvedValueOnce(page([item("a"), item("b")]))
      .mockResolvedValueOnce(page([item("new"), item("a"), item("b")]));
    const { result } = renderHook(() =>
      useFeedPagination({
        fetchPage,
        onStats: () => undefined,
        filterSig: "x",
        activated: true,
        reloadKey: 0,
        refreshToken: 0,
      }),
    );
    await waitFor(() => expect(result.current.items).toHaveLength(2));
    await act(async () => {
      await result.current.mergeTop();
    });
    expect(result.current.items.map((row) => row.infohash)).toEqual(["new", "a", "b"]);
  });

  it("滚离顶部时新条目只挂横幅，不直接插队", async () => {
    const fetchPage = vi
      .fn<(page: number, cursor?: string) => Promise<FeedResponse>>()
      .mockResolvedValueOnce(page([item("a")]))
      .mockResolvedValueOnce(page([item("new"), item("a")]));
    const { result } = renderHook(() =>
      useFeedPagination({
        fetchPage,
        onStats: () => undefined,
        filterSig: "x",
        activated: true,
        reloadKey: 0,
        refreshToken: 0,
      }),
    );
    await waitFor(() => expect(result.current.items).toHaveLength(1));
    Object.defineProperty(window, "scrollY", { value: 800, configurable: true });
    await act(async () => {
      await result.current.mergeTop();
    });
    expect(result.current.items.map((row) => row.infohash)).toEqual(["a"]);
    expect(result.current.pendingNew).toBe(1);
  });

  it("筛选签名变化会清空列表并从第一页重来", async () => {
    const fetchPage = vi
      .fn<(page: number, cursor?: string) => Promise<FeedResponse>>()
      .mockResolvedValueOnce(page([item("a")]))
      .mockResolvedValueOnce(page([item("b")]));
    const { result, rerender } = renderHook(
      ({ sig }) =>
        useFeedPagination({
          fetchPage,
          onStats: () => undefined,
          filterSig: sig,
          activated: true,
          reloadKey: 0,
          refreshToken: 0,
        }),
      { initialProps: { sig: "x" } },
    );
    await waitFor(() => expect(result.current.items[0]?.infohash).toBe("a"));
    rerender({ sig: "y" });
    await waitFor(() => expect(result.current.items[0]?.infohash).toBe("b"));
    expect(fetchPage).toHaveBeenCalledTimes(2);
  });
});

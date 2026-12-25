import { act, renderHook, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { FeedResponse, Torrent } from "../types";
import { ApiError } from "../api";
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
    expect(fetchPage).toHaveBeenLastCalledWith(2, "c1", expect.anything());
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

  it("重复轮询同一变更分组时待合并计数不累加", async () => {
    const fetchPage = vi
      .fn<(page: number, cursor?: string) => Promise<FeedResponse>>()
      .mockResolvedValueOnce(page([item("a"), item("b")]))
      .mockResolvedValueOnce(page([item("new"), item("a"), item("b")]))
      .mockResolvedValueOnce(page([item("new"), item("a"), item("b")]))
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
    Object.defineProperty(window, "scrollY", { value: 800, configurable: true });
    await act(async () => {
      await result.current.mergeTop();
    });
    await act(async () => {
      await result.current.mergeTop();
    });
    expect(result.current.pendingNew).toBe(1);
  });

  it("游标签名失效时丢弃旧游标并从第一页重载", async () => {
    const fetchPage = vi
      .fn<(page: number, cursor?: string) => Promise<FeedResponse>>()
      .mockResolvedValueOnce(page([item("a")], "old-cursor"))
      .mockRejectedValueOnce(new ApiError("排序或筛选条件已变化，请从第一页重新加载", 400, "cursor_invalid"))
      .mockResolvedValueOnce(page([item("fresh")]));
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
    await waitFor(() => expect(result.current.items[0]?.infohash).toBe("fresh"));
    expect(fetchPage).toHaveBeenCalledTimes(3);
    expect(fetchPage).toHaveBeenLastCalledWith(1, undefined, expect.anything());
    expect(result.current.cursorRef.current).toBe("");
    expect(result.current.moreError).toBe("");
  });

  it("筛选签名变化时保留旧内容并标成 stale，新结果回来再整体替换", async () => {
    let release: (value: FeedResponse) => void = () => undefined;
    const fetchPage = vi
      .fn<(page: number, cursor?: string, signal?: AbortSignal) => Promise<FeedResponse>>()
      .mockImplementationOnce(() => Promise.resolve(page([item("a")])))
      .mockImplementationOnce(() => new Promise<FeedResponse>((resolve) => { release = resolve; }));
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
    expect(result.current.stale).toBe(false);
    rerender({ sig: "y" });
    await waitFor(() => expect(result.current.stale).toBe(true));
    expect(result.current.items[0]?.infohash).toBe("a");
    expect(result.current.loadKind).toBe("scope");
    await act(async () => { release(page([item("b")])); });
    await waitFor(() => expect(result.current.items[0]?.infohash).toBe("b"));
    expect(result.current.stale).toBe(false);
    expect(fetchPage).toHaveBeenCalledTimes(2);
  });

  it("首屏超时按 timeout 分类，可与取消、网络错误区分", async () => {
    const fetchPage = vi
      .fn<(page: number, cursor?: string, signal?: AbortSignal) => Promise<FeedResponse>>()
      .mockRejectedValueOnce(new ApiError("请求超时（超过 30 秒）", 0, "timeout"));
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
    await waitFor(() => expect(result.current.errorKind).toBe("timeout"));
    expect(result.current.error).toMatch("请求超时");
    expect(result.current.loading).toBe(false);
    // 下一次成功要能把错误清干净
    fetchPage.mockResolvedValueOnce(page([item("a")]));
    await act(async () => {
      await result.current.loadFirst();
    });
    expect(result.current.error).toBe("");
    expect(result.current.errorKind).toBe("");
    expect(result.current.items[0]?.infohash).toBe("a");
  });

  it("用户取消：中止在途请求并给出 cancelled 状态", async () => {
    const seen: { signal: AbortSignal | null } = { signal: null };
    const fetchPage = vi.fn<
      (page: number, cursor?: string, signal?: AbortSignal) => Promise<FeedResponse>
    >((_page, _cursor, signal) => {
      seen.signal = signal ?? null;
      return new Promise<FeedResponse>(() => undefined);
    });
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
    await waitFor(() => expect(seen.signal).not.toBeNull());
    act(() => result.current.cancel());
    expect(seen.signal?.aborted).toBe(true);
    expect(result.current.loading).toBe(false);
    expect(result.current.errorKind).toBe("cancelled");
    expect(result.current.error).toBe("已取消本次加载");
  });

  it("下一页失败只影响下一页，已加载列表保持不动", async () => {
    const fetchPage = vi
      .fn<(page: number, cursor?: string, signal?: AbortSignal) => Promise<FeedResponse>>()
      .mockResolvedValueOnce(page([item("a")], "c1"))
      .mockRejectedValueOnce(new ApiError("网关 502", 502, "bad_gateway"));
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
    expect(result.current.items.map((row) => row.infohash)).toEqual(["a"]);
    expect(result.current.loaded).toBe(1);
    expect(result.current.total).toBe(1);
    expect(result.current.error).toBe("");
    expect(result.current.moreError).toBe("网关 502");
    expect(result.current.moreErrorKind).toBe("server");
  });

  it("同 scope 刷新保留已加载内容并标记为 refresh", async () => {
    let release: (value: FeedResponse) => void = () => undefined;
    const mock = vi
      .fn<(page: number, cursor?: string, signal?: AbortSignal) => Promise<FeedResponse>>()
      .mockImplementationOnce(() => Promise.resolve(page([item("a"), item("b")])))
      .mockImplementationOnce(() => new Promise<FeedResponse>((resolve) => { release = resolve; }));
    const { result, rerender } = renderHook(
      ({ key }: { key: number }) =>
        useFeedPagination({
          fetchPage: mock,
          onStats: () => undefined,
          filterSig: "x",
          activated: true,
          reloadKey: key,
          refreshToken: 0,
        }),
      { initialProps: { key: 0 } },
    );
    await waitFor(() => expect(result.current.items).toHaveLength(2));
    rerender({ key: 1 });
    await waitFor(() => expect(result.current.loadKind).toBe("refresh"));
    expect(result.current.items.map((row) => row.infohash)).toEqual(["a", "b"]);
    expect(result.current.stale).toBe(false);
    await act(async () => { release(page([item("a")])); });
    await waitFor(() => expect(result.current.items).toHaveLength(1));
    expect(result.current.loading).toBe(false);
  });
});

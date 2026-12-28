import { act, renderHook, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { FeedResponse, Torrent } from "../types";
import { ApiError } from "../api";
import { useFeedPagination } from "./useFeedPagination";

function item(hash: string, title = hash, over: Partial<Torrent> = {}): Torrent {
  return { infohash: hash, title, ...over } as Torrent;
}

function page(items: Torrent[], next = "", total = items.length): FeedResponse {
  return { items, total, page: 1, pages: next ? 2 : 1, next_cursor: next };
}

function cursorInvalidError(message = "排序或筛选条件已变化，请从第一页重新加载"): ApiError {
  return new ApiError(message, 400, "cursor_invalid", {
    ok: false, code: "cursor_invalid", error: message, detail: message,
  });
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (err: unknown) => void;
  const promise = new Promise<T>((res, rej) => { resolve = res; reject = rej; });
  return { promise, resolve, reject };
}

describe("useFeedPagination", () => {
  beforeEach(() => {
    window.scrollTo = vi.fn();
    Object.defineProperty(window, "scrollY", { value: 0, configurable: true });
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

  it("游标签名失效时丢弃旧游标并从第一页重载，成功后提示并保留新游标", async () => {
    const fetchPage = vi
      .fn<(page: number, cursor?: string, signal?: AbortSignal) => Promise<FeedResponse>>()
      .mockResolvedValueOnce(page([item("a")], "old-cursor"))
      .mockRejectedValueOnce(cursorInvalidError())
      .mockResolvedValueOnce(page([item("fresh")], "fresh-cursor"))
      .mockResolvedValueOnce(page([item("fresh"), item("next")], ""));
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
    expect(result.current.cursorRef.current).toBe("fresh-cursor");
    expect(result.current.moreError).toBe("");
    expect(result.current.cursorNotice).toMatchObject({ tone: "info" });
    expect(result.current.cursorNotice?.text).toContain("游标已失效");
    expect(result.current.cursorNotice?.text).toContain("重新加载第一页");
    await act(async () => {
      await result.current.loadMore();
    });
    expect(fetchPage).toHaveBeenLastCalledWith(2, "fresh-cursor", expect.anything());
    expect(result.current.items.map((row) => row.infohash)).toEqual(["fresh", "next"]);
  });

  it("游标失效后重载首屏失败：保留旧列表、显示失败提示并停止自动续页", async () => {
    const fetchPage = vi
      .fn<(page: number, cursor?: string, signal?: AbortSignal) => Promise<FeedResponse>>()
      .mockResolvedValueOnce(page([item("a")], "old-cursor"))
      .mockRejectedValueOnce(cursorInvalidError())
      .mockRejectedValueOnce(new ApiError("网络不可用", 0, "network"));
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
    await waitFor(() => expect(result.current.cursorNotice?.tone).toBe("error"));
    expect(result.current.items.map((row) => row.infohash)).toEqual(["a"]);
    expect(result.current.cursorRef.current).toBe("");
    expect(result.current.done).toBe(true);
    expect(result.current.moreError).toBe("");
    expect(result.current.cursorNotice?.text).toContain("重新加载第一页失败");
    expect(fetchPage).toHaveBeenCalledTimes(3);
    await act(async () => {
      await result.current.loadMore();
    });
    expect(fetchPage).toHaveBeenCalledTimes(3);
  });

  it("游标失效重载后再次失效不无限自动重试", async () => {
    const fetchPage = vi
      .fn<(page: number, cursor?: string, signal?: AbortSignal) => Promise<FeedResponse>>()
      .mockResolvedValueOnce(page([item("a")], "old-cursor"))
      .mockRejectedValueOnce(cursorInvalidError())
      .mockResolvedValueOnce(page([item("fresh")], "new-cursor"))
      .mockRejectedValueOnce(cursorInvalidError());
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
    expect(result.current.cursorNotice?.tone).toBe("info");
    expect(fetchPage).toHaveBeenCalledTimes(3);
    await act(async () => {
      await result.current.loadMore();
    });
    await waitFor(() => expect(result.current.cursorNotice?.tone).toBe("error"));
    expect(result.current.cursorNotice?.text).toContain("停止自动重试");
    expect(result.current.done).toBe(true);
    expect(fetchPage).toHaveBeenCalledTimes(4);
  });

  it("游标失效自动重载在途时阻断旧续页与静默合并，成功后用新游标续页", async () => {
    let resolveReload: (value: FeedResponse) => void = () => undefined;
    const fetchPage = vi
      .fn<(page: number, cursor?: string, signal?: AbortSignal) => Promise<FeedResponse>>()
      .mockResolvedValueOnce(page([item("a")], "old-cursor"))
      .mockRejectedValueOnce(cursorInvalidError())
      .mockImplementationOnce(() => new Promise<FeedResponse>((resolve) => { resolveReload = resolve; }))
      .mockResolvedValueOnce(page([item("fresh"), item("next")], ""));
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
    expect(result.current.canLoadMore).toBe(true);
    let morePromise: Promise<void> = Promise.resolve();
    act(() => { morePromise = result.current.loadMore(); });
    await waitFor(() => expect(fetchPage).toHaveBeenCalledTimes(3));
    expect(result.current.cursorBlocked).toBe(true);
    expect(result.current.canLoadMore).toBe(false);
    expect(result.current.cursorNotice?.text).toContain("正在按当前筛选重新加载第一页");
    await act(async () => {
      await result.current.loadMore();
      await result.current.mergeTop();
    });
    expect(fetchPage).toHaveBeenCalledTimes(3);
    await act(async () => {
      resolveReload(page([item("fresh")], "new-cursor"));
      await morePromise;
    });
    await waitFor(() => expect(result.current.items[0]?.infohash).toBe("fresh"));
    expect(result.current.cursorBlocked).toBe(false);
    expect(result.current.canLoadMore).toBe(true);
    expect(result.current.cursorRef.current).toBe("new-cursor");
    expect(result.current.cursorNotice?.text).toContain("已按当前筛选重新加载第一页");
    await act(async () => {
      await result.current.loadMore();
    });
    expect(fetchPage).toHaveBeenLastCalledWith(2, "new-cursor", expect.anything());
    expect(result.current.items.map((row) => row.infohash)).toEqual(["fresh", "next"]);
  });

  it("自动重载失败后持续阻断旧续页，手动重试在途/再失败仍阻断，成功后恢复", async () => {
    let rejectManual: (err: unknown) => void = () => undefined;
    let resolveSuccess: (value: FeedResponse) => void = () => undefined;
    const fetchPage = vi
      .fn<(page: number, cursor?: string, signal?: AbortSignal) => Promise<FeedResponse>>()
      .mockResolvedValueOnce(page([item("a")], "old-cursor"))
      .mockRejectedValueOnce(cursorInvalidError())
      .mockRejectedValueOnce(new ApiError("网络不可用", 0, "network"))
      .mockImplementationOnce(() => new Promise<FeedResponse>((_resolve, reject) => { rejectManual = reject; }))
      .mockImplementationOnce(() => new Promise<FeedResponse>((resolve) => { resolveSuccess = resolve; }))
      .mockResolvedValueOnce(page([item("fresh"), item("next")], ""));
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
    await waitFor(() => expect(result.current.cursorNotice?.tone).toBe("error"));
    expect(result.current.cursorBlocked).toBe(true);
    expect(result.current.canLoadMore).toBe(false);
    expect(result.current.done).toBe(true);
    await act(async () => {
      await result.current.loadMore();
      await result.current.mergeTop();
    });
    expect(fetchPage).toHaveBeenCalledTimes(3);

    let retryOne: Promise<void> = Promise.resolve();
    act(() => { retryOne = result.current.loadFirst(true, { cursorRecovery: true }); });
    await waitFor(() => expect(fetchPage).toHaveBeenCalledTimes(4));
    expect(result.current.cursorBlocked).toBe(true);
    expect(result.current.canLoadMore).toBe(false);
    expect(result.current.cursorNotice?.text).toContain("正在按当前筛选重新加载第一页");
    await act(async () => {
      await result.current.loadMore();
      await result.current.mergeTop();
    });
    expect(fetchPage).toHaveBeenCalledTimes(4);
    await act(async () => {
      rejectManual(new ApiError("仍不可用", 0, "network"));
      await retryOne;
    });
    await waitFor(() => expect(result.current.cursorNotice?.text).toContain("重新加载第一页失败：仍不可用"));
    expect(result.current.cursorBlocked).toBe(true);
    expect(result.current.canLoadMore).toBe(false);
    await act(async () => {
      await result.current.loadMore();
    });
    expect(fetchPage).toHaveBeenCalledTimes(4);

    let retryTwo: Promise<void> = Promise.resolve();
    act(() => { retryTwo = result.current.loadFirst(true, { cursorRecovery: true }); });
    await waitFor(() => expect(fetchPage).toHaveBeenCalledTimes(5));
    expect(result.current.canLoadMore).toBe(false);
    await act(async () => {
      resolveSuccess(page([item("fresh")], "new-cursor"));
      await retryTwo;
    });
    await waitFor(() => expect(result.current.items[0]?.infohash).toBe("fresh"));
    expect(result.current.cursorBlocked).toBe(false);
    expect(result.current.canLoadMore).toBe(true);
    expect(result.current.cursorRef.current).toBe("new-cursor");
    expect(result.current.cursorNotice?.text).toContain("已按当前筛选重新加载第一页");
    await act(async () => {
      await result.current.loadMore();
    });
    expect(fetchPage).toHaveBeenLastCalledWith(2, "new-cursor", expect.anything());
  });

  it("普通同查询刷新失败保留旧列表有效游标与续页状态，canLoadMore 和 loadMore 一致", async () => {
    const refresh = deferred<FeedResponse>();
    const fetchPage = vi
      .fn<(page: number, cursor?: string, signal?: AbortSignal) => Promise<FeedResponse>>()
      .mockResolvedValueOnce(page([item("a")], "c1"))
      .mockImplementationOnce(() => refresh.promise)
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
    expect(result.current.canLoadMore).toBe(true);
    expect(result.current.cursorRef.current).toBe("c1");
    let refreshing: Promise<void> = Promise.resolve();
    act(() => { refreshing = result.current.loadFirst(); });
    await waitFor(() => expect(fetchPage).toHaveBeenCalledTimes(2));
    expect(result.current.canLoadMore).toBe(false);
    await act(async () => {
      refresh.reject(new Error("刷新失败"));
      await refreshing;
    });
    await waitFor(() => expect(result.current.error).toBe("刷新失败"));
    expect(result.current.items.map((row) => row.infohash)).toEqual(["a"]);
    expect(result.current.cursorRef.current).toBe("c1");
    expect(result.current.done).toBe(false);
    expect(result.current.canLoadMore).toBe(true);
    await act(async () => {
      await result.current.loadMore();
    });
    expect(fetchPage).toHaveBeenLastCalledWith(2, "c1", expect.anything());
    expect(result.current.items.map((row) => row.infohash)).toEqual(["a", "b"]);
  });

  it("没有游标时同查询刷新失败仍不可续页，按钮/详情状态与 loadMore 一致", async () => {
    const refresh = deferred<FeedResponse>();
    const fetchPage = vi
      .fn<(page: number, cursor?: string, signal?: AbortSignal) => Promise<FeedResponse>>()
      .mockResolvedValueOnce(page([item("a")], ""))
      .mockImplementationOnce(() => refresh.promise);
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
    expect(result.current.canLoadMore).toBe(false);
    let refreshing: Promise<void> = Promise.resolve();
    act(() => { refreshing = result.current.loadFirst(); });
    await waitFor(() => expect(fetchPage).toHaveBeenCalledTimes(2));
    await act(async () => {
      refresh.reject(new Error("刷新失败"));
      await refreshing;
    });
    await waitFor(() => expect(result.current.error).toBe("刷新失败"));
    expect(result.current.cursorRef.current).toBe("");
    expect(result.current.done).toBe(true);
    expect(result.current.canLoadMore).toBe(false);
    await act(async () => {
      await result.current.loadMore();
    });
    expect(fetchPage).toHaveBeenCalledTimes(2);
  });

  it("A 游标失效阻断在切 B 失败、回 A 失败后仍保留，A 首屏成功后才清并恢复新游标", async () => {
    const bRequest = deferred<FeedResponse>();
    const aRetry = deferred<FeedResponse>();
    const aSuccess = deferred<FeedResponse>();
    const fetchPage = vi
      .fn<(page: number, cursor?: string, signal?: AbortSignal) => Promise<FeedResponse>>()
      .mockResolvedValueOnce(page([item("a")], "old-cursor"))
      .mockRejectedValueOnce(cursorInvalidError())
      .mockRejectedValueOnce(new ApiError("A 自动重载失败", 0, "network"))
      .mockImplementationOnce(() => bRequest.promise)
      .mockImplementationOnce(() => aRetry.promise)
      .mockImplementationOnce(() => aSuccess.promise)
      .mockResolvedValueOnce(page([item("fresh"), item("next")], ""));
    const { result, rerender } = renderHook(
      ({ sig }: { sig: string }) =>
        useFeedPagination({
          fetchPage,
          onStats: () => undefined,
          filterSig: sig,
          activated: true,
          reloadKey: 0,
          refreshToken: 0,
        }),
      { initialProps: { sig: "A" } },
    );
    await waitFor(() => expect(result.current.items[0]?.infohash).toBe("a"));
    await act(async () => {
      await result.current.loadMore();
    });
    await waitFor(() => expect(result.current.cursorNotice?.tone).toBe("error"));
    expect(result.current.cursorBlocked).toBe(true);
    expect(result.current.canLoadMore).toBe(false);
    expect(fetchPage).toHaveBeenCalledTimes(3);

    rerender({ sig: "B" });
    await waitFor(() => expect(fetchPage).toHaveBeenCalledTimes(4));
    expect(result.current.items.map((row) => row.infohash)).toEqual(["a"]);
    expect(result.current.cursorBlocked).toBe(true);
    expect(result.current.canLoadMore).toBe(false);
    await act(async () => {
      await result.current.loadMore();
      await result.current.mergeTop();
    });
    expect(fetchPage).toHaveBeenCalledTimes(4);
    await act(async () => {
      bRequest.reject(new Error("B 首屏失败"));
      await Promise.resolve();
    });
    await waitFor(() => expect(result.current.error).toContain("B 首屏失败"));
    expect(result.current.items.map((row) => row.infohash)).toEqual(["a"]);
    expect(result.current.cursorBlocked).toBe(true);
    expect(result.current.canLoadMore).toBe(false);

    rerender({ sig: "A" });
    await waitFor(() => expect(fetchPage).toHaveBeenCalledTimes(5));
    expect(result.current.cursorBlocked).toBe(true);
    expect(result.current.canLoadMore).toBe(false);
    await act(async () => {
      await result.current.loadMore();
      await result.current.mergeTop();
    });
    expect(fetchPage).toHaveBeenCalledTimes(5);
    await act(async () => {
      aRetry.reject(new Error("A 首屏再次失败"));
      await Promise.resolve();
    });
    await waitFor(() => expect(result.current.cursorNotice?.text).toContain("A 首屏再次失败"));
    expect(result.current.cursorBlocked).toBe(true);
    expect(result.current.canLoadMore).toBe(false);
    expect(result.current.done).toBe(true);
    await act(async () => {
      await result.current.loadMore();
      await result.current.mergeTop();
    });
    expect(fetchPage).toHaveBeenCalledTimes(5);

    let retryPromise: Promise<void> = Promise.resolve();
    act(() => { retryPromise = result.current.loadFirst(true, { cursorRecovery: true }); });
    await waitFor(() => expect(fetchPage).toHaveBeenCalledTimes(6));
    expect(result.current.cursorBlocked).toBe(true);
    expect(result.current.canLoadMore).toBe(false);
    await act(async () => {
      aSuccess.resolve(page([item("fresh")], "new-cursor"));
      await retryPromise;
    });
    await waitFor(() => expect(result.current.items[0]?.infohash).toBe("fresh"));
    expect(result.current.cursorBlocked).toBe(false);
    expect(result.current.canLoadMore).toBe(true);
    expect(result.current.cursorRef.current).toBe("new-cursor");
    await act(async () => {
      await result.current.loadMore();
    });
    expect(fetchPage).toHaveBeenLastCalledWith(2, "new-cursor", expect.anything());
    expect(result.current.items.map((row) => row.infohash)).toEqual(["fresh", "next"]);
  });

  it("普通首屏刷新待定与取消期间原子保留已提交游标，不把清空值当旧状态", async () => {
    const refresh = deferred<FeedResponse>();
    const fetchPage = vi
      .fn<(page: number, cursor?: string, signal?: AbortSignal) => Promise<FeedResponse>>()
      .mockResolvedValueOnce(page([item("a")], "c1"))
      .mockImplementationOnce(() => refresh.promise)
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
    expect(result.current.cursorRef.current).toBe("c1");
    let refreshing: Promise<void> = Promise.resolve();
    act(() => { refreshing = result.current.loadFirst(); });
    await waitFor(() => expect(fetchPage).toHaveBeenCalledTimes(2));
    expect(result.current.cursorRef.current).toBe("c1");
    expect(result.current.canLoadMore).toBe(false);
    act(() => { result.current.cancel(); });
    await act(async () => {
      refresh.resolve(page([item("cancelled")], "bad-cursor"));
      await refreshing;
    });
    expect(result.current.cursorRef.current).toBe("c1");
    expect(result.current.done).toBe(false);
    expect(result.current.canLoadMore).toBe(true);
    expect(result.current.errorKind).toBe("cancelled");
    await act(async () => { await result.current.loadMore(); });
    expect(fetchPage).toHaveBeenLastCalledWith(2, "c1", expect.anything());
    expect(result.current.items.map((row) => row.infohash)).toEqual(["a", "b"]);
  });

  it("两请求交错：失败/取消/最新成功与旧响应晚到都不破坏已提交游标", async () => {
    const first = deferred<FeedResponse>();
    const second = deferred<FeedResponse>();
    const latest = deferred<FeedResponse>();
    const fetchPage = vi
      .fn<(page: number, cursor?: string, signal?: AbortSignal) => Promise<FeedResponse>>()
      .mockResolvedValueOnce(page([item("a")], "c0"))
      .mockImplementationOnce(() => first.promise)
      .mockImplementationOnce(() => second.promise)
      .mockImplementationOnce(() => latest.promise)
      .mockResolvedValueOnce(page([item("fresh"), item("next")], ""));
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
    let p1: Promise<void> = Promise.resolve();
    let p2: Promise<void> = Promise.resolve();
    act(() => { p1 = result.current.loadFirst(); });
    await waitFor(() => expect(fetchPage).toHaveBeenCalledTimes(2));
    expect(result.current.cursorRef.current).toBe("c0");
    act(() => { p2 = result.current.loadFirst(); });
    await waitFor(() => expect(fetchPage).toHaveBeenCalledTimes(3));
    expect(result.current.cursorRef.current).toBe("c0");
    await act(async () => {
      first.reject(new Error("旧请求失败"));
      await p1;
    });
    expect(result.current.cursorRef.current).toBe("c0");
    expect(result.current.items.map((row) => row.infohash)).toEqual(["a"]);
    act(() => { result.current.cancel(); });
    await waitFor(() => expect(result.current.errorKind).toBe("cancelled"));
    expect(result.current.cursorRef.current).toBe("c0");
    expect(result.current.canLoadMore).toBe(true);
    let p3: Promise<void> = Promise.resolve();
    act(() => { p3 = result.current.loadFirst(); });
    await waitFor(() => expect(fetchPage).toHaveBeenCalledTimes(4));
    expect(result.current.cursorRef.current).toBe("c0");
    await act(async () => {
      second.resolve(page([item("late")], "late-cursor"));
      await Promise.all([p2, Promise.resolve()]);
    });
    expect(result.current.cursorRef.current).toBe("c0");
    expect(result.current.items.map((row) => row.infohash)).toEqual(["a"]);
    await act(async () => {
      latest.resolve(page([item("fresh")], "fresh-cursor"));
      await p3;
    });
    await waitFor(() => expect(result.current.items[0]?.infohash).toBe("fresh"));
    expect(result.current.cursorRef.current).toBe("fresh-cursor");
    expect(result.current.canLoadMore).toBe(true);
    await act(async () => { await result.current.loadMore(); });
    expect(fetchPage).toHaveBeenLastCalledWith(2, "fresh-cursor", expect.anything());
  });

  it("A→B→A：提示绑定当前查询/结果，B 失败不显示 A 重试，旧回调不恢复 B 或解除 A 阻断", async () => {
    const bRequest = deferred<FeedResponse>();
    const aRequest = deferred<FeedResponse>();
    const aSuccess = deferred<FeedResponse>();
    const fetchPage = vi
      .fn<(page: number, cursor?: string, signal?: AbortSignal) => Promise<FeedResponse>>()
      .mockResolvedValueOnce(page([item("a")], "old-cursor"))
      .mockRejectedValueOnce(cursorInvalidError())
      .mockRejectedValueOnce(new ApiError("A 自动重载失败", 0, "network"))
      .mockImplementationOnce(() => bRequest.promise)
      .mockImplementationOnce(() => aRequest.promise)
      .mockImplementationOnce(() => aSuccess.promise)
      .mockResolvedValueOnce(page([item("fresh"), item("next")], ""));
    const { result, rerender } = renderHook(
      ({ sig }: { sig: string }) =>
        useFeedPagination({
          fetchPage,
          onStats: () => undefined,
          filterSig: sig,
          activated: true,
          reloadKey: 0,
          refreshToken: 0,
        }),
      { initialProps: { sig: "A" } },
    );
    await waitFor(() => expect(result.current.items[0]?.infohash).toBe("a"));
    await act(async () => { await result.current.loadMore(); });
    await waitFor(() => expect(result.current.cursorNotice?.tone).toBe("error"));
    expect(result.current.cursorNotice?.sig).toBe("A");
    expect(result.current.cursorBlocked).toBe(true);

    rerender({ sig: "B" });
    await waitFor(() => expect(fetchPage).toHaveBeenCalledTimes(4));
    expect(result.current.cursorNotice).toBeNull();
    expect(result.current.cursorBlocked).toBe(true);
    // 旧 A 重试回调在 B 下不得发起请求、不得清 A 阻断，也不得改写 B 的错误/提示。
    await act(async () => {
      await result.current.loadFirst(true, { cursorRecovery: true, expectedSig: "A" });
    });
    expect(fetchPage).toHaveBeenCalledTimes(4);
    expect(result.current.cursorBlocked).toBe(true);
    await act(async () => {
      bRequest.reject(new Error("B 首屏失败"));
      await Promise.resolve();
    });
    await waitFor(() => expect(result.current.error).toContain("B 首屏失败"));
    expect(result.current.cursorNotice).toBeNull();
    expect(result.current.cursorBlocked).toBe(true);
    expect(result.current.canLoadMore).toBe(false);

    rerender({ sig: "A" });
    await waitFor(() => expect(fetchPage).toHaveBeenCalledTimes(5));
    expect(result.current.cursorNotice?.sig).toBe("A");
    await act(async () => {
      aRequest.reject(new Error("A 首屏再次失败"));
      await Promise.resolve();
    });
    await waitFor(() => expect(result.current.cursorNotice?.text).toContain("A 首屏再次失败"));
    expect(result.current.cursorBlocked).toBe(true);
    expect(result.current.canLoadMore).toBe(false);

    let retry: Promise<void> = Promise.resolve();
    act(() => {
      retry = result.current.loadFirst(true, { cursorRecovery: true, expectedSig: "A" });
    });
    await waitFor(() => expect(fetchPage).toHaveBeenCalledTimes(6));
    await act(async () => {
      aSuccess.resolve(page([item("fresh")], "new-cursor"));
      await retry;
    });
    await waitFor(() => expect(result.current.items[0]?.infohash).toBe("fresh"));
    expect(result.current.cursorBlocked).toBe(false);
    expect(result.current.canLoadMore).toBe(true);
    expect(result.current.cursorRef.current).toBe("new-cursor");
    await act(async () => { await result.current.loadMore(); });
    expect(fetchPage).toHaveBeenLastCalledWith(2, "new-cursor", expect.anything());
  });

  it("旧查询的 cursor_invalid 晚到时不重置已切换的筛选", async () => {
    let rejectOld: (err: unknown) => void = () => undefined;
    const fetchPage = vi
      .fn<(page: number, cursor?: string, signal?: AbortSignal) => Promise<FeedResponse>>()
      .mockResolvedValueOnce(page([item("a")], "old-cursor"))
      .mockImplementationOnce(() => new Promise<FeedResponse>((_resolve, reject) => { rejectOld = reject; }))
      .mockResolvedValueOnce(page([item("b")], "new-cursor"));
    const { result, rerender } = renderHook(
      ({ sig }: { sig: string }) =>
        useFeedPagination({
          fetchPage,
          onStats: () => undefined,
          filterSig: sig,
          activated: true,
          reloadKey: 0,
          refreshToken: 0,
          sort: "first_seen",
          discover: "",
        }),
      { initialProps: { sig: "x" } },
    );
    await waitFor(() => expect(result.current.items[0]?.infohash).toBe("a"));
    let morePromise: Promise<void> = Promise.resolve();
    act(() => { morePromise = result.current.loadMore(); });
    await waitFor(() => expect(fetchPage).toHaveBeenCalledTimes(2));
    rerender({ sig: "y" });
    await waitFor(() => expect(result.current.items[0]?.infohash).toBe("b"));
    expect(result.current.cursorRef.current).toBe("new-cursor");
    expect(result.current.cursorBlocked).toBe(false);
    expect(result.current.canLoadMore).toBe(true);
    await act(async () => {
      rejectOld(cursorInvalidError());
      await morePromise;
    });
    expect(result.current.items.map((row) => row.infohash)).toEqual(["b"]);
    expect(result.current.cursorRef.current).toBe("new-cursor");
    expect(result.current.cursorNotice).toBeNull();
    expect(fetchPage).toHaveBeenCalledTimes(3);
  });

  it("全版本模式续页保留同番号不同 hash，重复 hash 只追加一次", async () => {
    const a = "a".repeat(40);
    const b = "b".repeat(40);
    const c = "c".repeat(40);
    const fetchPage = vi
      .fn<(page: number, cursor?: string, signal?: AbortSignal) => Promise<FeedResponse>>()
      .mockResolvedValueOnce(page([
        item(a, "A", { code_key: "X", group_key: "c:X" }),
      ], "c1"))
      .mockResolvedValueOnce(page([
        item(b, "B", { code_key: "X", group_key: "c:X" }),
        item(b.toUpperCase(), "B dup", { code_key: "X", group_key: "c:X" }),
        item(c, "C", { code_key: "X", group_key: "c:X" }),
      ], ""));
    const { result } = renderHook(() =>
      useFeedPagination({
        fetchPage,
        onStats: () => undefined,
        filterSig: "all",
        activated: true,
        reloadKey: 0,
        refreshToken: 0,
        allVersions: true,
      }),
    );
    await waitFor(() => expect(result.current.loaded).toBe(1));
    await act(async () => {
      await result.current.loadMore();
    });
    expect(result.current.items.map((row) => row.infohash)).toEqual([a, b, c]);
    expect(result.current.loaded).toBe(2);
    expect(fetchPage).toHaveBeenLastCalledWith(2, "c1", expect.anything());
  });

  it("折叠模式续页仍按 group_key 去重，同番号不同 hash 不重复追加", async () => {
    const a = "a".repeat(40);
    const b = "b".repeat(40);
    const fetchPage = vi
      .fn<(page: number, cursor?: string, signal?: AbortSignal) => Promise<FeedResponse>>()
      .mockResolvedValueOnce(page([
        item(a, "A", { code_key: "X", group_key: "c:X" }),
      ], "c1"))
      .mockResolvedValueOnce(page([
        item(b, "B", { code_key: "X", group_key: "c:X" }),
      ], ""));
    const { result } = renderHook(() =>
      useFeedPagination({
        fetchPage,
        onStats: () => undefined,
        filterSig: "folded",
        activated: true,
        reloadKey: 0,
        refreshToken: 0,
      }),
    );
    await waitFor(() => expect(result.current.loaded).toBe(1));
    await act(async () => {
      await result.current.loadMore();
    });
    expect(result.current.items.map((row) => row.infohash)).toEqual([a]);
    expect(result.current.loaded).toBe(2);
  });

  it("全版本静默刷新补入同番号新版本到头部，已有版本保持相对顺序", async () => {
    const a = "a".repeat(40);
    const b = "b".repeat(40);
    const c = "c".repeat(40);
    const fetchPage = vi
      .fn<(page: number, cursor?: string, signal?: AbortSignal) => Promise<FeedResponse>>()
      .mockResolvedValueOnce(page([
        item(a, "A", { code_key: "X", group_key: "c:X", seeders: 1 }),
        item(b, "B", { code_key: "X", group_key: "c:X", seeders: 2 }),
      ]))
      .mockResolvedValueOnce(page([
        item(c, "C", { code_key: "X", group_key: "c:X", seeders: 3 }),
        item(a, "A", { code_key: "X", group_key: "c:X", seeders: 9 }),
        item(b, "B", { code_key: "X", group_key: "c:X", seeders: 2 }),
      ]));
    const { result } = renderHook(() =>
      useFeedPagination({
        fetchPage,
        onStats: () => undefined,
        filterSig: "all",
        activated: true,
        reloadKey: 0,
        refreshToken: 0,
        allVersions: true,
      }),
    );
    await waitFor(() => expect(result.current.items).toHaveLength(2));
    await act(async () => {
      await result.current.mergeTop();
    });
    expect(result.current.items.map((row) => row.infohash)).toEqual([c, a, b]);
    expect(result.current.items.find((row) => row.infohash === a)?.seeders).toBe(9);
    expect(result.current.items.find((row) => row.infohash === b)?.seeders).toBe(2);
    expect(result.current.pendingNew).toBe(0);
  });

  it("静默请求先发、同筛选续页先回且同批提交时，保留续页顺序与游标", async () => {
    const a = "a".repeat(40);
    const b = "b".repeat(40);
    const fresh = "f".repeat(40);
    let releaseTop: (value: FeedResponse) => void = () => undefined;
    let releaseMore: (value: FeedResponse) => void = () => undefined;
    const fetchPage = vi
      .fn<(page: number, cursor?: string, signal?: AbortSignal) => Promise<FeedResponse>>()
      .mockResolvedValueOnce({
        items: [item(a, "A", { code_key: "X", group_key: "c:X" })],
        total: 3, page: 1, pages: 3, next_cursor: "c1",
      })
      .mockImplementationOnce(() => new Promise<FeedResponse>((resolve) => { releaseTop = resolve; }))
      .mockImplementationOnce(() => new Promise<FeedResponse>((resolve) => { releaseMore = resolve; }))
      .mockResolvedValueOnce({
        items: [item("d".repeat(40), "D", { code_key: "X", group_key: "c:X" })],
        total: 4, page: 3, pages: 3, next_cursor: "",
      });
    const { result } = renderHook(() =>
      useFeedPagination({
        fetchPage,
        onStats: () => undefined,
        filterSig: "all",
        activated: true,
        reloadKey: 0,
        refreshToken: 0,
        allVersions: true,
      }),
    );
    await waitFor(() => expect(result.current.loaded).toBe(1));
    let topPromise: Promise<void> = Promise.resolve();
    act(() => { topPromise = result.current.mergeTop(); });
    let morePromise: Promise<void> = Promise.resolve();
    act(() => { morePromise = result.current.loadMore(); });
    expect(fetchPage).toHaveBeenNthCalledWith(2, 1);
    expect(fetchPage).toHaveBeenNthCalledWith(3, 2, "c1", expect.anything());
    await act(async () => {
      // 续页先回、静默刷新后回，两者在同一个 React 批次里提交
      releaseMore({
        items: [item(b, "B", { code_key: "X", group_key: "c:X" })],
        total: 3, page: 2, pages: 3, next_cursor: "c2",
      });
      releaseTop({
        items: [
          item(fresh, "F", { code_key: "X", group_key: "c:X" }),
          item(a, "A", { code_key: "X", group_key: "c:X" }),
        ],
        total: 4, page: 1, pages: 3, next_cursor: "c1",
      });
      await Promise.all([morePromise, topPromise]);
    });
    expect(result.current.items.map((row) => row.infohash)).toEqual([fresh, a, b]);
    expect(result.current.loaded).toBe(2);
    expect(result.current.cursorRef.current).toBe("c2");
    expect(result.current.done).toBe(false);
    await act(async () => { await result.current.loadMore(); });
    expect(fetchPage).toHaveBeenNthCalledWith(4, 3, "c2", expect.anything());
  });

  it("旧筛选结果未替换前不续页也不静默合并", async () => {
    let releaseNew: (value: FeedResponse) => void = () => undefined;
    const fetchPage = vi
      .fn<(page: number, cursor?: string, signal?: AbortSignal) => Promise<FeedResponse>>()
      .mockResolvedValueOnce(page([item("a")], "c1"))
      .mockImplementationOnce(() => new Promise<FeedResponse>((resolve) => { releaseNew = resolve; }));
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
    await waitFor(() => expect(result.current.stale).toBe(true));
    expect(fetchPage).toHaveBeenCalledTimes(2);
    await act(async () => {
      await result.current.loadMore();
      await result.current.mergeTop();
    });
    expect(fetchPage).toHaveBeenCalledTimes(2);
    await act(async () => { releaseNew(page([item("b")])); });
    await waitFor(() => expect(result.current.items[0]?.infohash).toBe("b"));
    expect(result.current.stale).toBe(false);
  });

  it("切换全版本模式后，旧模式在途的静默刷新结果被丢弃", async () => {
    let releaseOld: (value: FeedResponse) => void = () => undefined;
    const a = "a".repeat(40);
    const b = "b".repeat(40);
    const c = "c".repeat(40);
    const fetchPage = vi
      .fn<(page: number, cursor?: string, signal?: AbortSignal) => Promise<FeedResponse>>()
      .mockResolvedValueOnce(page([
        item(a, "A", { code_key: "X", group_key: "c:X" }),
      ]))
      .mockImplementationOnce(() => new Promise<FeedResponse>((resolve) => { releaseOld = resolve; }))
      .mockResolvedValueOnce(page([
        item(b, "B", { code_key: "X", group_key: "c:X" }),
      ]));
    const { result, rerender } = renderHook(
      ({ sig, all }) =>
        useFeedPagination({
          fetchPage,
          onStats: () => undefined,
          filterSig: sig,
          activated: true,
          reloadKey: 0,
          refreshToken: 0,
          allVersions: all,
        }),
      { initialProps: { sig: "folded", all: false } },
    );
    await waitFor(() => expect(result.current.items).toHaveLength(1));
    let merging: Promise<void> = Promise.resolve();
    act(() => { merging = result.current.mergeTop(); });
    rerender({ sig: "all", all: true });
    await waitFor(() => expect(result.current.items.map((row) => row.infohash)).toEqual([b]));
    await act(async () => {
      releaseOld(page([
        item(c, "C", { code_key: "X", group_key: "c:X" }),
        item(a, "A", { code_key: "X", group_key: "c:X" }),
      ]));
      await merging;
    });
    expect(result.current.items.map((row) => row.infohash)).toEqual([b]);
    expect(result.current.pendingNew).toBe(0);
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

  it("ready=false 时阻止首屏/重试/续页/静默刷新，ready=true 后只发一次首屏且翻页正常", async () => {
    const fetchPage = vi
      .fn<(page: number, cursor?: string, signal?: AbortSignal) => Promise<FeedResponse>>()
      .mockResolvedValueOnce(page([item("a")], "c1"))
      .mockResolvedValueOnce(page([item("a"), item("b")], ""));
    const { result, rerender } = renderHook(
      ({ ready }: { ready: boolean }) =>
        useFeedPagination({
          fetchPage,
          onStats: () => undefined,
          filterSig: "x",
          activated: true,
          ready,
          reloadKey: 0,
          refreshToken: 0,
        }),
      { initialProps: { ready: false } },
    );
    await act(async () => { await Promise.resolve(); });
    expect(fetchPage).not.toHaveBeenCalled();
    await act(async () => {
      await result.current.loadFirst();
      await result.current.loadMore();
      await result.current.mergeTop();
    });
    expect(fetchPage).not.toHaveBeenCalled();

    rerender({ ready: true });
    await waitFor(() => expect(fetchPage).toHaveBeenCalledTimes(1));
    expect(fetchPage).toHaveBeenLastCalledWith(1, undefined, expect.anything());
    await waitFor(() => expect(result.current.loaded).toBe(1));
    await act(async () => { await result.current.loadMore(); });
    expect(fetchPage).toHaveBeenLastCalledWith(2, "c1", expect.anything());
  });

  it("ready=false 时已有游标的 canLoadMore 关闭，但保留结构性 loadMoreAvailable 供禁用态渲染", async () => {
    const fetchPage = vi
      .fn<(page: number, cursor?: string, signal?: AbortSignal) => Promise<FeedResponse>>()
      .mockResolvedValueOnce(page([item("a")], "c1"));
    const { result, rerender } = renderHook(
      ({ ready }: { ready: boolean }) =>
        useFeedPagination({
          fetchPage,
          onStats: () => undefined,
          filterSig: "x",
          activated: true,
          ready,
          reloadKey: 0,
          refreshToken: 0,
        }),
      { initialProps: { ready: true } },
    );
    await waitFor(() => expect(result.current.loaded).toBe(1));
    expect(result.current.canLoadMore).toBe(true);
    expect(result.current.loadMoreAvailable).toBe(true);

    rerender({ ready: false });
    await waitFor(() => expect(result.current.canLoadMore).toBe(false));
    expect(result.current.loadMoreAvailable).toBe(true);
    await act(async () => { await result.current.loadMore(); });
    expect(fetchPage).toHaveBeenCalledTimes(1);
  });

  it("切源立即隐藏旧源状态并显示当前源错误/重试恢复；同源筛选保留 stale", async () => {
    const fetchPage = vi.fn<(page: number, cursor?: string, signal?: AbortSignal) => Promise<FeedResponse>>();
    const first = deferred<FeedResponse>();
    const second = deferred<FeedResponse>();
    const retry = deferred<FeedResponse>();
    fetchPage
      .mockImplementationOnce(() => first.promise)
      .mockImplementationOnce(() => second.promise)
      .mockImplementationOnce(() => retry.promise);
    const { result, rerender } = renderHook(
      ({ sourceId, filterSig }: { sourceId: number; filterSig: string }) =>
        useFeedPagination({
          fetchPage,
          onStats: () => undefined,
          filterSig,
          activated: true,
          sourceId,
          reloadKey: 0,
          refreshToken: 0,
        }),
      { initialProps: { sourceId: 12, filterSig: "s12" } },
    );
    await act(async () => {
      first.resolve(page([item("suk")], "c1", 2));
      await Promise.resolve();
    });
    await waitFor(() => expect(result.current.items).toHaveLength(1));
    expect(result.current.resultSourceId).toBe(12);
    expect(result.current.canLoadMore).toBe(true);

    rerender({ sourceId: 11, filterSig: "s11" });
    expect(result.current.items).toEqual([]);
    expect(result.current.total).toBe(0);
    expect(result.current.loaded).toBe(0);
    expect(result.current.canLoadMore).toBe(false);
    expect(result.current.loading).toBe(true);
    await waitFor(() => expect(fetchPage).toHaveBeenCalledTimes(2));

    await act(async () => {
      second.reject(new ApiError("源 11 失败", 0, "network"));
      await Promise.resolve();
    });
    await waitFor(() => expect(result.current.error).toBe("源 11 失败"));
    expect(result.current.items).toEqual([]);
    expect(result.current.loading).toBe(false);

    act(() => { void result.current.loadFirst(); });
    await waitFor(() => expect(fetchPage).toHaveBeenCalledTimes(3));
    await act(async () => {
      retry.resolve(page([item("jd")], "c1", 2));
      await Promise.resolve();
    });
    await waitFor(() => expect(result.current.items.map((row) => row.infohash)).toEqual(["jd"]));
    expect(result.current.resultSourceId).toBe(11);

    const filterPending = deferred<FeedResponse>();
    fetchPage.mockImplementationOnce(() => filterPending.promise);
    rerender({ sourceId: 11, filterSig: "s11f" });
    await waitFor(() => expect(fetchPage).toHaveBeenCalledTimes(4));
    expect(result.current.items.map((row) => row.infohash)).toEqual(["jd"]);
    expect(result.current.stale).toBe(true);
    expect(result.current.total).toBe(2);
    void filterPending;
  });
});

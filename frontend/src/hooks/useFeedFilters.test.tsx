import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FEED_DEFAULTS } from "../urlState";
import { useFeedFilters } from "./useFeedFilters";

describe("useFeedFilters", () => {
  beforeEach(() => {
    window.localStorage.clear();
    window.history.replaceState(null, "", "/");
    vi.useFakeTimers();
  });
  afterEach(() => {
    vi.useRealTimers();
  });

  it("防抖后才把搜索词写进查询对象", () => {
    const { result } = renderHook(() => useFeedFilters(FEED_DEFAULTS));
    act(() => result.current.setQuery("ssis"));
    expect(result.current.debounced).toBe("");
    act(() => vi.advanceTimersByTime(320));
    expect(result.current.debounced).toBe("ssis");
    expect(result.current.feedFilters.q).toBe("ssis");
  });

  it("筛选变化会写回 URL 与 localStorage", () => {
    const { result } = renderHook(() => useFeedFilters(FEED_DEFAULTS));
    act(() => result.current.setSort("seeders"));
    act(() => vi.advanceTimersByTime(250));
    expect(window.location.search).toContain("sort=seeders");
    expect(window.localStorage.getItem("suk.feed.filters.v3")).toContain("seeders");
  });

  it("applyFilterPatch 只改传入的字段", () => {
    const { result } = renderHook(() => useFeedFilters(FEED_DEFAULTS));
    act(() => result.current.applyFilterPatch({ seeders: 10, cover: true }));
    expect(result.current.minSeeders).toBe(10);
    expect(result.current.coverOnly).toBe(true);
    expect(result.current.sort).toBe(FEED_DEFAULTS.sort);
  });

  it("tagJump 只在 n 变化时应用一次", () => {
    const { result, rerender } = renderHook(
      ({ jump }) => useFeedFilters(FEED_DEFAULTS, jump),
      { initialProps: { jump: { tag: "中字", n: 1 } } },
    );
    expect(result.current.tag).toBe("中字");
    act(() => result.current.setTag(""));
    rerender({ jump: { tag: "中字", n: 1 } });
    expect(result.current.tag).toBe("");
    rerender({ jump: { tag: "无码", n: 2 } });
    expect(result.current.tag).toBe("无码");
  });
});

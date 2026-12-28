import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FEED_DEFAULTS, readFeedState } from "../urlState";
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
    expect(result.current.sortExplicit).toBe(false);
  });

  it("显式选择 date 写进 URL，重置为隐式后移除 sort 参数", () => {
    const { result } = renderHook(() => useFeedFilters(FEED_DEFAULTS));
    act(() => result.current.setSort("date"));
    act(() => vi.advanceTimersByTime(250));
    expect(result.current.sortExplicit).toBe(true);
    expect(window.location.search).toContain("sort=date");
    act(() => result.current.applyFilterPatch({ sort: "date", sortExplicit: false }));
    act(() => vi.advanceTimersByTime(250));
    expect(result.current.sortExplicit).toBe(false);
    expect(window.location.search).not.toContain("sort=");
  });

  it("初始隐式默认不会在防抖写回时被写成显式 sort", () => {
    renderHook(() => useFeedFilters({ ...FEED_DEFAULTS, src: 1 }));
    act(() => vi.advanceTimersByTime(250));
    expect(window.location.search).not.toContain("sort=");
    const stored = JSON.parse(window.localStorage.getItem("suk.feed.filters.v3") ?? "{}");
    expect(stored.sortExplicit).toBe(false);
  });

  it("浏览器返回/前进按 URL 恢复：无 sort 回隐式，无 src 回全库", () => {
    window.localStorage.setItem("suk.feed.filters.v3", JSON.stringify({
      src: 11, sort: "added", sortExplicit: true,
    }));
    window.history.replaceState(null, "", "/?src=11&sort=added");
    const { result } = renderHook(() => useFeedFilters(readFeedState()));
    expect(result.current.sort).toBe("added");
    expect(result.current.sortExplicit).toBe(true);
    expect(result.current.sourceId).toBe(11);
    window.history.replaceState(null, "", "/?src=11");
    act(() => {
      window.dispatchEvent(new PopStateEvent("popstate"));
    });
    expect(result.current.sort).toBe("date");
    expect(result.current.sortExplicit).toBe(false);
    expect(result.current.sourceId).toBe(11);
    window.history.replaceState(null, "", "/");
    act(() => {
      window.dispatchEvent(new PopStateEvent("popstate"));
    });
    expect(result.current.sourceId).toBe(0);
    expect(result.current.sort).toBe("date");
    expect(result.current.sortExplicit).toBe(false);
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

  it("来源切换立即写 URL/localStorage 并清掉旧防抖，搜索输入仍防抖", () => {
    const { result } = renderHook(() => useFeedFilters({ ...FEED_DEFAULTS, src: 12 }));
    act(() => result.current.setSort("seeders"));
    act(() => vi.advanceTimersByTime(100));
    act(() => result.current.applyFilterPatch({ src: 11, cat: "" }));
    expect(window.location.search).toContain("src=11");
    expect(JSON.parse(window.localStorage.getItem("suk.feed.filters.v3") ?? "{}").src).toBe(11);

    // 旧来源的 250ms 防抖计时器不能把 src 写回 12。
    act(() => vi.advanceTimersByTime(150));
    expect(window.location.search).toContain("src=11");
    expect(JSON.parse(window.localStorage.getItem("suk.feed.filters.v3") ?? "{}").src).toBe(11);

    // 搜索输入仍按 320ms 防抖更新 debounced，不因来源同步持久化而提前。
    act(() => result.current.setQuery("ssis"));
    expect(result.current.debounced).toBe("");
    act(() => vi.advanceTimersByTime(319));
    expect(result.current.debounced).toBe("");
    act(() => vi.advanceTimersByTime(1));
    expect(result.current.debounced).toBe("ssis");
  });
});

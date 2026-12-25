import { beforeEach, describe, expect, it } from "vitest";
import { FEED_DEFAULTS, readFeedState, takeFeedNotice } from "./urlState";

describe("优选视图默认值", () => {
  beforeEach(() => {
    window.localStorage.clear();
    window.history.replaceState({}, "", "/");
  });

  it("新用户默认优选视图", () => {
    expect(readFeedState().pref).toBe("preferred");
    expect(FEED_DEFAULTS.pref).toBe("preferred");
  });

  it("用户明确保存全部或未入选时保留", () => {
    window.localStorage.setItem("suk.feed.filters.v3", JSON.stringify({ pref: "all" }));
    expect(readFeedState().pref).toBe("all");
    window.localStorage.setItem("suk.feed.filters.v3", JSON.stringify({ pref: "excluded" }));
    expect(readFeedState().pref).toBe("excluded");
  });

  it("URL 中的 pref 覆盖本地保存", () => {
    window.localStorage.setItem("suk.feed.filters.v3", JSON.stringify({ pref: "excluded" }));
    window.history.replaceState({}, "", "/?pref=all");
    expect(readFeedState().pref).toBe("all");
  });

  it("旧版隐藏已下载迁移为未有该番号历史，不再伪装成显示开关", () => {
    window.localStorage.setItem("suk.feed.filters.v3", JSON.stringify({ showDl: false }));
    const state = readFeedState();
    expect(state.history).toBe("no_history");
    expect(state.showDl).toBe(true);
  });

  it("历史筛选与密度写入 URL 并可还原", () => {
    window.history.replaceState({}, "", "/?history=other&density=compact");
    const state = readFeedState();
    expect(state.history).toBe("other");
    expect(state.density).toBe("compact");
  });
});

describe("作品属性筛选", () => {
  it("wp/wpm 可从 URL 还原并写回分享链接", async () => {
    const { readFeedState, writeFeedState, feedShareUrl } = await import("./urlState");
    window.history.replaceState({}, "", "/?wp=genre:g1,star:s1&wpm=any");
    const state = readFeedState();
    expect(state.workProps).toEqual(["genre:g1", "star:s1"]);
    expect(state.workPropMode).toBe("any");
    expect(feedShareUrl(state)).toContain("wp=genre%3Ag1%2Cstar%3As1");
    expect(feedShareUrl(state)).toContain("wpm=any");
    window.history.replaceState({}, "", "/");
    writeFeedState(state);
    expect(window.location.search).toContain("wp=genre%3Ag1%2Cstar%3As1");
  });
});

describe("下载记录筛选统一与旧 URL 迁移 (v2026-12-23t)", () => {
  beforeEach(() => {
    window.localStorage.clear();
    window.history.replaceState({}, "", "/");
  });

  it("history 新值可还原，非法值回落为空", () => {
    for (const value of ["in_qb", "current", "other", "no_history", "unknown", "not_current"]) {
      window.history.replaceState({}, "", `/?history=${value}`);
      expect(readFeedState().history).toBe(value);
    }
    window.history.replaceState({}, "", "/?history=bogus");
    expect(readFeedState().history).toBe("");
  });

  it("旧 dls=exact|history 显式迁移，不再写回 dls", () => {
    window.history.replaceState({}, "", "/?dls=exact");
    expect(readFeedState().history).toBe("not_current");
    window.history.replaceState({}, "", "/?dls=history");
    expect(readFeedState().history).toBe("no_history");
    window.history.replaceState({}, "", "/?dls=bogus");
    expect(readFeedState().history).toBe("");
  });

  it("旧 history=same_code_new 迁移为 other；与旧 dls 冲突时保留 history 并给提示", () => {
    window.history.replaceState({}, "", "/?history=same_code_new");
    expect(readFeedState().history).toBe("other");
    window.history.replaceState({}, "", "/?history=current&dls=history");
    expect(readFeedState().history).toBe("current");
    expect(takeFeedNotice()).toContain("不能同时满足");
    expect(takeFeedNotice()).toBe("");
  });

  it("showdl=0 迁移为 no_history", () => {
    window.history.replaceState({}, "", "/?showdl=0");
    expect(readFeedState().history).toBe("no_history");
  });
});

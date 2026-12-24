import { beforeEach, describe, expect, it } from "vitest";
import { FEED_DEFAULTS, readFeedState } from "./urlState";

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
    window.history.replaceState({}, "", "/?history=same_code_new&density=compact");
    const state = readFeedState();
    expect(state.history).toBe("same_code_new");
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

describe("下载历史筛选 dl (v2026-12-23r)", () => {
  beforeEach(() => {
    window.localStorage.clear();
    window.history.replaceState({}, "", "/");
  });

  it("URL 的 dls=exact|history 可还原，非法值回落为空", () => {
    window.history.replaceState({}, "", "/?dls=exact");
    expect(readFeedState().dl).toBe("exact");
    window.history.replaceState({}, "", "/?dls=history");
    expect(readFeedState().dl).toBe("history");
    window.history.replaceState({}, "", "/?dls=bogus");
    expect(readFeedState().dl).toBe("");
  });
});

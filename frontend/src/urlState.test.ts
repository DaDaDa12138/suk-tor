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

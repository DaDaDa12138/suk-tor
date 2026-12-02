import { describe, expect, it } from "vitest";
import { markViewed, mergeTopItems, shouldDeferMerge } from "./feedList";
import type { Torrent } from "./types";

function item(infohash: string, viewed = false): Torrent {
  return { infohash, title: infohash, viewed } as Torrent;
}

describe("mergeTopItems", () => {
  it("只插入新条目，已有条目的相对顺序不变", () => {
    const prev = [item("a"), item("b"), item("c")];
    const incoming = [item("x"), item("c"), item("b")];
    const { items, added } = mergeTopItems(prev, incoming);
    expect(added).toBe(1);
    expect(items.map((row) => row.infohash)).toEqual(["x", "a", "b", "c"]);
  });

  it("没有新条目时返回原数组引用，避免无意义重渲染", () => {
    const prev = [item("a"), item("b")];
    const { items, added } = mergeTopItems(prev, [item("b"), item("a")]);
    expect(added).toBe(0);
    expect(items).toBe(prev);
  });
});

describe("markViewed", () => {
  it("只置 viewed，不删条目", () => {
    const prev = [item("a"), item("b")];
    const next = markViewed(prev, ["a"]);
    expect(next).toHaveLength(2);
    expect(next[0].viewed).toBe(true);
    expect(next[1].viewed).toBe(false);
  });

  it("没有命中时返回原引用", () => {
    const prev = [item("a", true)];
    expect(markViewed(prev, ["a"])).toBe(prev);
  });
});

describe("shouldDeferMerge", () => {
  it("滚离顶部才挂横幅", () => {
    expect(shouldDeferMerge(120, 3)).toBe(false);
    expect(shouldDeferMerge(900, 3)).toBe(true);
    expect(shouldDeferMerge(900, 0)).toBe(false);
  });
});

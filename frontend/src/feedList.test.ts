import { describe, expect, it } from "vitest";
import { markViewed, mergeTopItems, shouldDeferMerge, torrentGroupKey } from "./feedList";
import type { Torrent } from "./types";

function item(infohash: string, over: Partial<Torrent> = {}): Torrent {
  return { infohash, title: infohash, viewed: false, ...over } as Torrent;
}

describe("mergeTopItems", () => {
  it("只在首个已有分组之前插入真正的新头部内容", () => {
    const prev = [item("a", { code_key: "A" }), item("b", { code_key: "B" }), item("c", { code_key: "C" })];
    const incoming = [
      item("x", { code_key: "X" }),
      item("c", { code_key: "C" }),
      item("b", { code_key: "B" }),
      item("y", { code_key: "Y" }),
    ];
    const { items, added, changed } = mergeTopItems(prev, incoming);
    expect(added).toBe(1);
    expect(changed).toBe(1);
    expect(items.map((row) => row.infohash)).toEqual(["x", "a", "b", "c"]);
  });

  it("已有分组原地更新字段，不换代表种子、不新增卡片", () => {
    const prev = [item("a", { code_key: "A", group_key: "c:A", recommended_version: null, seeders: 1 })];
    const nextA = item("other-hash", {
      code_key: "A",
      group_key: "c:A",
      seeders: 9,
      recommended_version: { infohash: "other-hash", size_bytes: 6 * 1024 ** 3, quality_label: "1080p", quality_tier: 3, quality_confidence: "high", quality_evidence: ["1080p"], eligible: true },
    });
    const { items, added, updated, changed } = mergeTopItems(prev, [nextA]);
    expect(added).toBe(0);
    expect(updated).toBe(1);
    expect(changed).toBe(1);
    expect(items).toHaveLength(1);
    expect(items[0].seeders).toBe(9);
    expect(torrentGroupKey(items[0])).toBe("c:A");
  });

  it("首个已有分组之后出现的未见分组视为翻页回填，不插到顶部", () => {
    const prev = [item("a", { code_key: "A" }), item("b", { code_key: "B" })];
    const incoming = [item("b", { code_key: "B" }), item("old-backfill", { code_key: "Z" })];
    const { items, added } = mergeTopItems(prev, incoming);
    expect(added).toBe(0);
    expect(items).toBe(prev);
  });

  it("没有新增或更新时返回原数组引用，避免无意义重渲染", () => {
    const prev = [item("a", { code_key: "A" }), item("b", { code_key: "B" })];
    const { items, added, updated } = mergeTopItems(prev, [item("b", { code_key: "B" }), item("a", { code_key: "A" })]);
    expect(added).toBe(0);
    expect(updated).toBe(0);
    expect(items).toBe(prev);
  });

  it("无番号条目按 infohash 分组", () => {
    const prev = [item("h1")];
    const { items, updated } = mergeTopItems(prev, [item("h1", { seeders: 5 })]);
    expect(updated).toBe(1);
    expect(items[0].seeders).toBe(5);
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
    const prev = [item("a", { viewed: true })];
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

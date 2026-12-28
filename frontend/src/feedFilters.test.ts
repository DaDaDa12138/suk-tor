import { describe, expect, it } from "vitest";

import { activeFilterCount, activeFilters, categoryValidForSource, clearFiltersPatch, sourceCompatibilityPatch } from "./feedFilters";
import { FEED_DEFAULTS } from "./urlState";

const base = { ...FEED_DEFAULTS };

describe("activeFilters", () => {
  it("默认状态没有任何筛选 chip", () => {
    expect(activeFilters(base)).toEqual([]);
    expect(activeFilterCount(base)).toBe(0);
  });

  it("默认展示已下载不算筛选，关掉才出现「隐藏已下载」", () => {
    expect(activeFilterCount({ ...base, showDl: true })).toBe(0);
    const chips = activeFilters({ ...base, showDl: false });
    expect(chips.map((chip) => chip.label)).toEqual(["隐藏已下载"]);
    expect(chips[0].patch).toEqual({ showDl: true });
  });

  it("隐藏已浏览默认关闭，开启后出现并可一键还原", () => {
    const chips = activeFilters({ ...base, viewed: true });
    expect(chips).toHaveLength(1);
    expect(chips[0].label).toBe("隐藏已浏览");
    expect(chips[0].patch).toEqual({ viewed: false });
  });

  it("源和分类使用传入的名字，缺省时退回 id", () => {
    const named = activeFilters(
      { ...base, src: 7, cat: "1_1" },
      { source: "Sukebei", category: "有码" },
    );
    expect(named.map((chip) => chip.label)).toEqual(["源：Sukebei", "分类：有码"]);
    const fallback = activeFilters({ ...base, src: 7, cat: "1_1" });
    expect(fallback.map((chip) => chip.label)).toEqual(["源：7", "分类：1_1"]);
  });

  it("排序、做种、体积、时间、年份、评分都能单独清掉", () => {
    const chips = activeFilters({
      ...base,
      sort: "seeders",
      seeders: 10,
      size: 3 * 1024 ** 3,
      days: 7,
      minYear: 2024,
      minRating: 4.5,
    });
    expect(chips.map((chip) => chip.label)).toEqual([
      "排序：做种最多",
      "≥ 10 做种",
      "≥ 3 GiB",
      "最近 7 天",
      "2024 年后",
      "评分 ≥ 4.5",
    ]);
    expect(chips.find((chip) => chip.key === "minRating")?.patch).toEqual({ minRating: 0 });
  });

  it("只看未评分用 -1 表达，不显示成「评分 ≥ -1」", () => {
    expect(activeFilters({ ...base, minRating: -1 })[0].label).toBe("只看未评分");
  });

  it("显式 date 也生成可清除的排序 chip，清除后回到隐式默认", () => {
    const chips = activeFilters({ ...base, sort: "date", sortExplicit: true });
    expect(chips).toHaveLength(1);
    expect(chips[0].label).toContain("有效来源时间");
    expect(chips[0].label).toContain("JavBus 分享");
    expect(chips[0].label).toContain("首次发现");
    expect(chips[0].patch).toEqual({ sort: "date", sortExplicit: false });
  });

  it("站点位次与首次发现排序使用可读文案；source_order 不适用时标签显示实际 date", () => {
    expect(activeFilters({ ...base, sort: "source_order", sortExplicit: true })[0].label).toContain("站点位次");
    expect(activeFilters({ ...base, sort: "first_seen", sortExplicit: true })[0].label).toContain("首次发现");
    const dateChip = activeFilters({ ...base, sort: "source_order", sortExplicit: true }, {}, "date")[0];
    expect(dateChip.label).toContain("最新发现");
    expect(dateChip.label).not.toContain("站点位次");
    expect(dateChip.patch).toEqual({ sort: "date", sortExplicit: false });
  });
});
describe("下载记录 chip (v2026-12-23t)", () => {
  it("统一的历史语义各生成一个可一键还原的 chip", () => {
    const cur = activeFilters({ ...base, history: "current" as const });
    expect(cur.map((c) => c.label)).toContain("下载记录：当前版本曾添加");
    expect(cur.find((c) => c.label.startsWith("下载记录："))?.patch).toEqual({ history: "" });
    const other = activeFilters({ ...base, history: "other" as const });
    expect(other.map((c) => c.label)).toContain("下载记录：其他版本历史");
    const unknown = activeFilters({ ...base, history: "unknown" as const });
    expect(unknown.map((c) => c.label)).toContain("下载记录：未知 / 待核实");
    expect(activeFilters(base).some((c) => c.label.startsWith("下载记录："))).toBe(false);
  });
});

describe("watch / flt chips 与完整清空 (v2026-12-27b follow-up)", () => {
  it("只看关注与抓取过滤有可见 chip 且可单独移除", () => {
    const chips = activeFilters(
      { ...base, watch: true, flt: "1" },
      { filter: "No remakes" },
    );
    expect(chips.map((c) => c.key)).toEqual(["flt", "watch"]);
    expect(chips.find((c) => c.key === "flt")).toMatchObject({
      label: "抓取过滤：No remakes",
      patch: { flt: "" },
    });
    expect(chips.find((c) => c.key === "watch")).toMatchObject({
      label: "只看关注",
      patch: { watch: false },
    });
    expect(activeFilters({ ...base, flt: "0", watch: false })).toEqual([]);
  });

  it("完整清空包含 watch/flt/workProps/workPropMode，不触碰搜索词与显示偏好", () => {
    const patch = clearFiltersPatch();
    expect(patch).toMatchObject({
      sort: "date",
      sortExplicit: false,
      seeders: 0,
      size: 0,
      days: 0,
      minYear: 0,
      minRating: 0,
      cover: false,
      src: 0,
      cat: "",
      flt: "",
      tag: "",
      allVer: false,
      showDl: true,
      history: "",
      viewed: false,
      pref: "preferred",
      watch: false,
      workProps: [],
      workPropMode: "all",
    });
    expect(patch).not.toHaveProperty("q");
    expect(patch).not.toHaveProperty("density");
    expect(patch).not.toHaveProperty("cols");
    expect(patch).not.toHaveProperty("lang");
  });

  it("换源兼容 patch 复用 pickSource 语义：tag 总清，非 JavDB 清评分", () => {
    const sources = [
      { id: 11, kind: "javdb", enabled: true },
      { id: 21, kind: "javbus", enabled: true },
      { id: 23, kind: "nyaa", enabled: true },
    ];
    expect(sourceCompatibilityPatch(21, sources)).toEqual({ src: 21, tag: "", cat: "", minRating: 0 });
    expect(sourceCompatibilityPatch(11, sources)).toEqual({ src: 11, tag: "", cat: "" });
    expect(sourceCompatibilityPatch(23, sources)).toEqual({ src: 23, tag: "", cat: "", minRating: 0 });
    expect(sourceCompatibilityPatch(0, sources)).toEqual({ src: 0, tag: "", cat: "", minRating: 0 });
  });

  it("分类按原来源/目标来源分类域判定：JavDB ranking 切 Nyaa 清掉，Nyaa 有效分类兼容保留", () => {
    const mixed = [
      { id: 11, kind: "javdb", enabled: true },
      { id: 12, kind: "javdb", enabled: true },
      { id: 21, kind: "javbus", enabled: true },
      { id: 23, kind: "nyaa", enabled: true },
      { id: 24, kind: "nyaa", enabled: true },
    ];
    const ids = ["0_0", "1_1", "2_2"];
    expect(sourceCompatibilityPatch(23, mixed, {
      currentSourceId: 11, currentCat: "ranking", categoryIds: ids,
    })).toMatchObject({ src: 23, cat: "", tag: "", minRating: 0 });

    const nyaaKeep = sourceCompatibilityPatch(24, mixed, {
      currentSourceId: 23, currentCat: "2_2", categoryIds: ids,
    });
    expect(nyaaKeep).not.toHaveProperty("cat");
    expect(nyaaKeep).toMatchObject({ src: 24, tag: "", minRating: 0 });

    expect(sourceCompatibilityPatch(24, mixed, {
      currentSourceId: 23, currentCat: "ranking", categoryIds: ids,
    }).cat).toBe("");

    const nyaaOnly = [
      { id: 23, kind: "nyaa", enabled: true },
      { id: 24, kind: "nyaa", enabled: true },
    ];
    const globalToNyaa = sourceCompatibilityPatch(23, nyaaOnly, {
      currentSourceId: 0, currentCat: "2_2", categoryIds: ids,
    });
    expect(globalToNyaa).not.toHaveProperty("cat");
    expect(sourceCompatibilityPatch(23, mixed, {
      currentSourceId: 0, currentCat: "2_2", categoryIds: ids,
    }).cat).toBe("");
    expect(sourceCompatibilityPatch(23, mixed, {
      currentSourceId: 21, currentCat: "2_2", categoryIds: ids,
    }).cat).toBe("");

    const jdKeep = sourceCompatibilityPatch(12, mixed, {
      currentSourceId: 11, currentCat: "ranking",
    });
    expect(jdKeep).not.toHaveProperty("cat");
    expect(sourceCompatibilityPatch(12, mixed, {
      currentSourceId: 11, currentCat: "2_2",
    }).cat).toBe("");
  });
});

describe("categoryValidForSource 当前分类域规则", () => {
  const mixed = [
    { id: 11, kind: "javdb", enabled: true },
    { id: 21, kind: "javbus", enabled: true },
    { id: 23, kind: "nyaa", enabled: true },
  ];

  it("JavDB 只接受 scope；Nyaa 只接受分类 id；未知/其它/全局混合清掉", () => {
    expect(categoryValidForSource(11, mixed, "ranking")).toBe(true);
    expect(categoryValidForSource(11, mixed, "2_2")).toBe(false);
    expect(categoryValidForSource(23, mixed, "2_2", ["2_2"])).toBe(true);
    expect(categoryValidForSource(23, mixed, "ranking")).toBe(false);
    expect(categoryValidForSource(99, mixed, "ranking")).toBe(false);
    expect(categoryValidForSource(21, mixed, "ranking")).toBe(false);
    expect(categoryValidForSource(0, mixed, "2_2")).toBe(false);
  });

  it("全局全 Nyaa 可保留有效 Nyaa 分类，但无效词仍清掉", () => {
    const nyaaOnly = [
      { id: 23, kind: "nyaa", enabled: true },
      { id: 24, kind: "nyaa", enabled: true },
    ];
    expect(categoryValidForSource(0, nyaaOnly, "2_2")).toBe(true);
    expect(categoryValidForSource(0, nyaaOnly, "ranking")).toBe(false);
  });
});

import { describe, expect, it } from "vitest";

import { activeFilterCount, activeFilters } from "./feedFilters";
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
});
describe("下载历史 chip (v2026-12-23r)", () => {
  it("dl=exact / history 各生成一个可一键还原的 chip", () => {
    const exact = activeFilters({ ...base, dl: "exact" as const });
    expect(exact.map((c) => c.label)).toContain("隐藏精确已发送");
    expect(exact.find((c) => c.label === "隐藏精确已发送")?.patch).toEqual({ dl: "" });
    const hist = activeFilters({ ...base, dl: "history" as const });
    expect(hist.map((c) => c.label)).toContain("隐藏有同番号历史");
    expect(activeFilters(base).some((c) => c.label.includes("同番号历史"))).toBe(false);
  });
});

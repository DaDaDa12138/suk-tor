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

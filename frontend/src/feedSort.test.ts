import { describe, expect, it } from "vitest";
import { SORT_OPTIONS, effectiveFeedSort, sortLabel } from "./feedSort";

describe("effectiveFeedSort", () => {
  it("隐式默认：单个 JavDB 来源用 source_order，全库/混合/其它来源用 date", () => {
    expect(effectiveFeedSort("date", false, true)).toBe("source_order");
    expect(effectiveFeedSort("date", false, false)).toBe("date");
    expect(effectiveFeedSort("added", false, true)).toBe("source_order");
  });

  it("显式排序不被隐式默认覆盖；source_order 离开 JavDB 才回退 date", () => {
    expect(effectiveFeedSort("date", true, true)).toBe("date");
    expect(effectiveFeedSort("added", true, true)).toBe("added");
    expect(effectiveFeedSort("source_order", true, true)).toBe("source_order");
    expect(effectiveFeedSort("source_order", true, false)).toBe("date");
  });

  it("排序文案区分 date 回退、有效来源时间（种子发布或 JavBus 分享）和站点位次", () => {
    expect(sortLabel("date")).toContain("有效来源时间");
    expect(sortLabel("date")).toContain("种子发布");
    expect(sortLabel("date")).toContain("JavBus 分享");
    expect(sortLabel("date")).toContain("回退首次发现");
    expect(sortLabel("published")).toContain("有效来源时间");
    expect(sortLabel("published")).toContain("JavBus 分享");
    expect(sortLabel("source_order")).toContain("站点位次");
    expect(sortLabel("source_order")).toContain("JavDB");
    expect(SORT_OPTIONS.some((item) => item.value === "source_order")).toBe(true);
  });
});

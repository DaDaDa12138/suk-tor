import { beforeEach, describe, expect, it } from "vitest";
import {
  BUILTIN_VIEWS, QUICK_VIEW_LIMIT, QUICK_VIEW_PIN_LIMIT, describeQuickView,
  filtersFromFeed, loadViews, sanitizeDiscover, sanitizeQuickFilters, saveViews,
  storageKey, viewMatches, type QuickView,
} from "./quickViews";
import { FEED_DEFAULTS } from "./urlState";

const base = { ...FEED_DEFAULTS };

beforeEach(() => {
  window.localStorage.clear();
});

describe("quickViews model", () => {
  it("内置视图覆盖全部优选、近24h新版本与只看关注", () => {
    const ids = BUILTIN_VIEWS.map((v) => v.id);
    expect(ids).toEqual(["builtin-preferred", "builtin-new-24h", "builtin-watch"]);
    expect(BUILTIN_VIEWS[0].filters.pref).toBe("preferred");
    expect(BUILTIN_VIEWS[1].discover).toEqual({ category: "new_version", days: 1 });
    expect(BUILTIN_VIEWS[2].filters.watch).toBe(true);
  });

  it("只保存白名单筛选语义，丢弃令牌/游标/显示偏好/锚点等字段", () => {
    const dirty = {
      ...base,
      density: "compact",
      cols: 6,
      lang: "src",
      scope_token: "secret",
      cursor: "abc",
      window_anchor: 123456,
      q: "SSIS",
      pref: "all",
      watch: true,
      src: 3,
    };
    const clean = sanitizeQuickFilters(dirty) as unknown as Record<string, unknown>;
    expect(clean.q).toBe("SSIS");
    expect(clean.pref).toBe("all");
    expect(clean.watch).toBe(true);
    expect(clean.src).toBe(3);
    for (const key of ["density", "cols", "lang", "scope_token", "cursor", "window_anchor", "windowAnchor", "page", "magnet"]) {
      expect(key in clean).toBe(false);
    }
  });

  it("非法筛选值回到默认值，不会把未知排序/来源/历史写进去", () => {
    const clean = sanitizeQuickFilters({
      sort: "evil",
      size: 12345,
      src: -5,
      history: "drop table",
      pref: "bogus",
      minRating: 999,
      days: 99999,
      discover: { category: "x", days: 7 },
    });
    expect(clean.sort).toBe(FEED_DEFAULTS.sort);
    expect(clean.size).toBe(0);
    expect(clean.src).toBe(0);
    expect(clean.history).toBe("");
    expect(clean.pref).toBe("preferred");
    expect(clean.minRating).toBe(5);
    expect(clean.days).toBe(365);
  });

  it("发现窗口只接受已知分类与 1/7 天", () => {
    expect(sanitizeDiscover({ category: "new_version", days: 7 })).toEqual({ category: "new_version", days: 7 });
    expect(sanitizeDiscover({ category: "new_version", days: 5 })).toEqual({ category: "new_version", days: 1 });
    expect(sanitizeDiscover({ category: "bogus", days: 1 })).toBeNull();
    expect(sanitizeDiscover(null)).toBeNull();
  });

  it("按登录账户隔离存储；损坏或旧版本数据安全忽略", () => {
    const view: QuickView = {
      id: "v1", name: "我的视图", filters: { ...filtersFromFeed(base), seeders: 5 }, discover: null, pinned: true,
    };
    expect(saveViews("nick", [view])).toBe(true);
    expect(loadViews("nick").map((v) => v.name)).toEqual(["我的视图"]);
    expect(loadViews("other")).toEqual([]);
    window.localStorage.setItem(storageKey("nick"), "{bad json");
    expect(loadViews("nick")).toEqual([]);
    window.localStorage.setItem(storageKey("nick"), JSON.stringify({ version: 0, views: [view] }));
    expect(loadViews("nick")).toEqual([]);
  });

  it("加载时去重同名、限制 20 个并最多置顶 3 个", () => {
    const views = Array.from({ length: QUICK_VIEW_LIMIT + 5 }, (_, i) => ({
      id: "v" + i,
      name: "视图 " + i,
      filters: filtersFromFeed(base),
      discover: null,
      pinned: true,
    }));
    expect(saveViews("u", views)).toBe(true);
    const loaded = loadViews("u");
    expect(loaded.length).toBe(QUICK_VIEW_LIMIT);
    expect(new Set(loaded.map((v) => v.name)).size).toBe(QUICK_VIEW_LIMIT);
    expect(loaded.filter((v) => v.pinned).length).toBe(QUICK_VIEW_PIN_LIMIT);
    saveViews("dup", [
      { id: "a", name: "同名", filters: filtersFromFeed(base), discover: null },
      { id: "b", name: "同名", filters: filtersFromFeed(base), discover: null },
    ]);
    expect(loadViews("dup").map((v) => v.id)).toEqual(["a"]);
  });

  it("viewMatches 比较完整筛选语义与发现窗口，时间锚点不参与", () => {
    const view = BUILTIN_VIEWS[1];
    expect(viewMatches(view, base, { category: "new_version", days: 1 })).toBe(true);
    expect(viewMatches(view, base, { category: "new_version", days: 7 })).toBe(false);
    expect(viewMatches(view, base, null)).toBe(false);
    expect(viewMatches(view, { ...base, seeders: 1 }, { category: "new_version", days: 1 })).toBe(false);
  });

  it("条件预览说明来源、关注、发现与筛选", () => {
    const view: QuickView = {
      id: "v", name: "x",
      filters: { ...filtersFromFeed(base), pref: "all", watch: true, src: 4, seeders: 3, history: "in_qb" },
      discover: { category: "new_relation", days: 7 },
    };
    const lines = describeQuickView(view, { source: "JavDB 主源" });
    expect(lines).toContain("发现：新来源 · 近 7 天");
    expect(lines).toContain("全部种子（含未入选）");
    expect(lines).toContain("只看关注");
    expect(lines).toContain("来源：JavDB 主源");
    expect(lines).toContain("≥ 3 做种");
    expect(lines).toContain("下载记录：在 qB 中（只读）");
  });

  it("保存/读取保留显式与隐式排序，旧视图的排序按显式预设保留", () => {
    const implicit = filtersFromFeed({ ...base, src: 1 });
    expect(implicit).toMatchObject({ sort: "date", sortExplicit: false });
    expect(describeQuickView({ id: "i", name: "隐式", filters: implicit, discover: null })).not.toContain(
      "排序：最新发现（有效来源时间优先：种子发布或 JavBus 分享；缺失回退首次发现）",
    );

    const explicit = filtersFromFeed({ ...base, src: 1, sort: "date", sortExplicit: true });
    expect(explicit).toMatchObject({ sort: "date", sortExplicit: true });
    expect(describeQuickView({ id: "e", name: "显式", filters: explicit, discover: null })).toContain(
      "排序：最新发现（有效来源时间优先：种子发布或 JavBus 分享；缺失回退首次发现）",
    );

    const legacyRaw = { ...filtersFromFeed(base), sort: "added" } as Record<string, unknown>;
    delete legacyRaw.sortExplicit;
    const legacy = sanitizeQuickFilters(legacyRaw);
    expect(legacy).toMatchObject({ sort: "added", sortExplicit: true });

    expect(viewMatches(
      { id: "e", name: "显式", filters: explicit, discover: null },
      { ...base, src: 1, sort: "date", sortExplicit: false },
      null,
    )).toBe(false);
  });
});

import { FEED_DEFAULTS, type FeedState } from "./urlState";
import { SORT_VALUES, sortLabel } from "./feedSort";

/**
 * Saved quick browsing views. Only query semantics that the server can
 * reproduce are stored: never scope tokens, cursors, hashes, magnets, session
 * state, display preferences (density/columns/language) or absolute anchors.
 */
export type QuickFilters = Pick<
  FeedState,
  | "q" | "sort" | "sortExplicit" | "seeders" | "size" | "cover" | "src" | "cat" | "flt"
  | "days" | "tag" | "showDl" | "history" | "viewed" | "allVer" | "minYear"
  | "minRating" | "pref" | "watch"
>;

export type QuickDiscover = { category: string; days: number };

export type QuickView = {
  id: string;
  name: string;
  builtin?: boolean;
  filters: QuickFilters;
  discover?: QuickDiscover | null;
  pinned?: boolean;
  updated_at?: number;
};

export const QUICK_VIEW_STORAGE_VERSION = 1;
export const QUICK_VIEW_LIMIT = 20;
export const QUICK_VIEW_PIN_LIMIT = 3;
export const QUICK_VIEW_NAME_LIMIT = 24;

const HISTORIES = new Set(["", "in_qb", "current", "other", "no_history", "unknown", "not_current"]);
const LEGACY_HISTORY: Record<string, string> = { same_code_new: "other" };
const PREFS = new Set(["preferred", "all", "excluded"]);
const SIZES = new Set([0, 1024 ** 3, 3 * 1024 ** 3, 5 * 1024 ** 3, 10 * 1024 ** 3]);
const DISCOVER_CATS = new Set(["all", "new_work", "new_version", "new_relation", "downloaded_new"]);

function clampInt(value: unknown, min: number, max: number, fallback: number): number {
  const n = Number(value);
  if (!Number.isFinite(n)) return fallback;
  return Math.min(max, Math.max(min, Math.floor(n)));
}

function str(value: unknown, max: number): string {
  return typeof value === "string" ? value.slice(0, max) : "";
}

/** Whitelist + coerce a persisted/current snapshot; unknown fields are dropped. */
export function sanitizeQuickFilters(input: unknown): QuickFilters {
  const raw = (input && typeof input === "object" ? input : {}) as Record<string, unknown>;
  const q = str(raw.q, 120);
  const rawSort = typeof raw.sort === "string" ? raw.sort : "";
  const validSort = SORT_VALUES.has(rawSort);
  const sort = validSort ? rawSort : FEED_DEFAULTS.sort;
  // 新保存的视图明确带 sortExplicit；旧视图只有 sort 字段时按显式预设保留，
  // 不让新的 JavDB 隐式默认覆盖已有预设。只有缺 sort / 非法 sort 才是隐式。
  const sortExplicit = typeof raw.sortExplicit === "boolean" ? raw.sortExplicit : validSort;
  const size = Number(raw.size);
  const histRaw = LEGACY_HISTORY[String(raw.history)] ?? String(raw.history);
  const history = HISTORIES.has(histRaw) ? histRaw : "";
  const pref = PREFS.has(String(raw.pref)) ? String(raw.pref) : FEED_DEFAULTS.pref;
  const out: QuickFilters = {
    q,
    sort,
    sortExplicit,
    seeders: clampInt(raw.seeders, 0, 100000, 0),
    size: SIZES.has(size) ? size : 0,
    cover: raw.cover === true,
    src: clampInt(raw.src, 0, 10 ** 9, 0),
    cat: str(raw.cat, 40),
    flt: str(raw.flt, 20) || "0",
    days: clampInt(raw.days, 0, 365, 0),
    tag: str(raw.tag, 60),
    showDl: raw.showDl !== false,
    history: history as FeedState["history"],
    viewed: raw.viewed === true,
    allVer: raw.allVer === true,
    minYear: clampInt(raw.minYear, 0, 3000, 0),
    minRating: clampInt(raw.minRating, -1, 5, 0),
    pref: pref as FeedState["pref"],
    watch: raw.watch === true,
  };
  return out;
}

export function filtersFromFeed(state: FeedState): QuickFilters {
  return sanitizeQuickFilters(state);
}

export function sanitizeDiscover(input: unknown): QuickDiscover | null {
  if (!input || typeof input !== "object") return null;
  const raw = input as Record<string, unknown>;
  const cat = String(raw.category || "");
  if (!DISCOVER_CATS.has(cat)) return null;
  const days = clampInt(raw.days, 1, 30, 1) === 7 ? 7 : 1;
  return { category: cat, days };
}

export function sanitizeQuickView(input: unknown): QuickView | null {
  if (!input || typeof input !== "object") return null;
  const raw = input as Record<string, unknown>;
  const id = str(raw.id, 64);
  const name = str(raw.name, QUICK_VIEW_NAME_LIMIT).trim();
  if (!id || !name) return null;
  return {
    id,
    name,
    builtin: false,
    filters: sanitizeQuickFilters(raw.filters),
    discover: sanitizeDiscover(raw.discover),
    pinned: raw.pinned === true,
    updated_at: Number(raw.updated_at) || 0,
  };
}

/** Built-ins are read-only templates; user edits always create/save a copy. */
export const BUILTIN_VIEWS: QuickView[] = [
  { id: "builtin-preferred", name: "全部优选", builtin: true, filters: { ...filtersFromFeed(FEED_DEFAULTS), pref: "preferred" }, discover: null },
  { id: "builtin-new-24h", name: "近24h新版本", builtin: true, filters: { ...filtersFromFeed(FEED_DEFAULTS) }, discover: { category: "new_version", days: 1 } },
  { id: "builtin-watch", name: "只看关注", builtin: true, filters: { ...filtersFromFeed(FEED_DEFAULTS), watch: true }, discover: null },
];

export function storageKey(user: string | null | undefined): string {
  return "suk.feed.quickviews.v1." + (user || "anonymous");
}

type StoredShape = { version: number; views: unknown[] };

export function loadViews(user: string | null | undefined): QuickView[] {
  try {
    const raw = window.localStorage.getItem(storageKey(user));
    if (!raw) return [];
    const parsed = JSON.parse(raw) as StoredShape;
    if (!parsed || parsed.version !== QUICK_VIEW_STORAGE_VERSION || !Array.isArray(parsed.views)) return [];
    const out: QuickView[] = [];
    const names = new Set<string>();
    for (const item of parsed.views) {
      const view = sanitizeQuickView(item);
      if (!view) continue;
      const key = view.name.toLowerCase();
      if (names.has(key)) continue;
      names.add(key);
      out.push(view);
      if (out.length >= QUICK_VIEW_LIMIT) break;
    }
    let pins = 0;
    for (const view of out) {
      if (view.pinned && pins < QUICK_VIEW_PIN_LIMIT) pins += 1;
      else view.pinned = false;
    }
    return out;
  } catch {
    return [];
  }
}

export function saveViews(user: string | null | undefined, views: QuickView[]): boolean {
  try {
    window.localStorage.setItem(storageKey(user), JSON.stringify({
      version: QUICK_VIEW_STORAGE_VERSION,
      views: views.slice(0, QUICK_VIEW_LIMIT),
    }));
    return true;
  } catch {
    return false;
  }
}

export function viewMatches(
  view: QuickView,
  filters: FeedState,
  discover: QuickDiscover | null,
): boolean {
  const current = filtersFromFeed(filters);
  const want = sanitizeQuickFilters(view.filters);
  for (const key of Object.keys(want) as (keyof QuickFilters)[]) {
    if (current[key] !== want[key]) return false;
  }
  const d = view.discover ?? null;
  if (!d && !discover) return true;
  if (!d || !discover) return false;
  return d.category === discover.category && d.days === discover.days;
}

export function describeQuickView(view: QuickView, names: { source?: string; category?: string } = {}): string[] {
  const f = view.filters;
  const out: string[] = [];
  if (view.discover) {
    const cat = ({ all: "全部", new_work: "新作品", new_version: "新版本", new_relation: "新来源", downloaded_new: "已下载新版本" } as Record<string, string>)[view.discover.category] || view.discover.category;
    out.push("发现：" + cat + " · 近 " + (view.discover.days === 1 ? "24 小时" : view.discover.days + " 天"));
  }
  if (f.pref !== "preferred") out.push(f.pref === "all" ? "全部种子（含未入选）" : "只看未入选");
  if (f.watch) out.push("只看关注");
  if (f.src > 0) out.push("来源：" + (names.source ?? ("#" + f.src)));
  if (f.cat) out.push("分类：" + (names.category ?? f.cat));
  if (f.q) out.push("搜索：" + f.q);
  if (f.sortExplicit || f.sort !== "date") out.push("排序：" + sortLabel(f.sort));
  if (f.days > 0) out.push("最近 " + f.days + " 天");
  if (f.seeders > 0) out.push("≥ " + f.seeders + " 做种");
  if (f.size > 0) out.push("≥ " + Math.round(f.size / 1024 ** 3) + " GiB");
  if (f.cover) out.push("只看有封面");
  if (f.tag) out.push("标签：" + f.tag);
  if (!f.showDl) out.push("隐藏已下载");
  if (f.history) out.push(`下载记录：${({ in_qb: "在 qB 中（只读）", current: "当前版本曾添加", other: "其他版本历史", no_history: "无已知历史", unknown: "未知/待核实", not_current: "当前版本未确认发送" } as Record<string, string>)[f.history] || f.history}`);
  if (f.viewed) out.push("隐藏已浏览");
  if (f.allVer) out.push("所有版本");
  if (f.minYear > 0) out.push(f.minYear + " 年后");
  if (f.minRating !== 0) out.push(f.minRating < 0 ? "只看未评分" : "评分 ≥ " + f.minRating);
  return out.length ? out : ["默认种子库筛选"];
}

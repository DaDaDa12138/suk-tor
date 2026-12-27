import { SORT_VALUES } from "./feedSort";

/**
 * 首页筛选条件 ⇄ URL / localStorage 双向同步。
 *
 * 目标：
 * - 刷新页面、切走再回来，筛选还在（localStorage）；
 * - 复制地址栏发给别人，对方打开看到同一视图（URL query）；
 * - 首页已改为无限滚动，页码不再进 URL（旧链接里的 p 参数会被忽略）。
 * - URL 优先于 localStorage，默认值不写进 URL，保持链接干净。
 */

export type FeedState = {
  q: string;
  sort: string;
  /** 排序是否由用户/URL/快速视图显式指定；false 时按来源解析隐式默认。 */
  sortExplicit: boolean;
  seeders: number;
  size: number;
  cover: boolean;
  src: number;
  cat: string;
  flt: string;
  days: number;
  tag: string;
  /** 隐藏已下载（含同番号下过）的种子；v19b 起历史筛选优先，默认保留 true */
  showDl: boolean;
  /**
   * v2026-12-23t 统一下载记录筛选（原 history/dls 两组控件合并）：
   * "" 全部 · in_qb 在 qB 中 · current 当前版本曾添加 · other 其他版本历史
   * · no_history 无已知历史 · unknown 未知/待核实 · not_current 当前版本未确认发送
   */
  history: HistoryFilter;
  /** 卡片密度 */
  density: "comfortable" | "compact";
  /** 隐藏点开过详情页的种子 */
  viewed: boolean;
  /** 桌面列数：0 = 自适应，4/5/6 = 固定列 */
  cols: number;
  /** zh = 标题显示中文（有译文时）；src = 只看原文 */
  lang: string;
  /** 显示所有版本：同一个番号的 4K/中字/720p 各占一张卡（默认合并成一张） */
  allVer: boolean;
  /** 只看这年（含）以后发售的片；0 = 不限 */
  minYear: number;
  /** 只看 JavDB 评分不低于这个值的番号；0 = 不限。-1 = 只看还没评分的 */
  minRating: number;
  /** 优选视图：preferred = 1–10 GiB 硬规则内；all = 全部；excluded = 未入选 */
  pref: "preferred" | "all" | "excluded";
  /** 只看关注的作品（服务端按当前登录用户过滤） */
  watch: boolean;
  /** 来源作品属性筛选，token = role:property_id；仅稳定 Property ID 可用 */
  workProps: string[];
  workPropMode: "all" | "any";
};

export type HistoryFilter =
  | ""
  | "in_qb"
  | "current"
  | "other"
  | "no_history"
  | "unknown"
  | "not_current";

/** v2026-12-23t：旧 URL 参数（history=same_code_new / dls=exact|history）的显式迁移 */
const LEGACY_HISTORY: Record<string, HistoryFilter> = {
  no_history: "no_history",
  same_code_new: "other",
  in_qb: "in_qb",
  current: "current",
  other: "other",
  unknown: "unknown",
  not_current: "not_current",
};
export const HISTORY_LABELS: Record<HistoryFilter, string> = {
  "": "全部下载记录",
  in_qb: "在 qB 中（只读）",
  current: "当前版本曾添加",
  other: "其他版本历史",
  no_history: "无已知历史",
  unknown: "未知 / 待核实",
  not_current: "当前版本未确认发送",
};
const LEGACY_DLS: Record<string, HistoryFilter> = {
  exact: "not_current",
  history: "no_history",
};

let feedNotice = "";

/** 取出一次性迁移/冲突提示（读取后清空）。 */
export function takeFeedNotice(): string {
  const text = feedNotice;
  feedNotice = "";
  return text;
}

export const FEED_DEFAULTS: FeedState = {
  q: "",
  sort: "date",
  sortExplicit: false,
  seeders: 0,
  size: 0,
  cover: false,
  src: 0,
  cat: "",
  flt: "",
  days: 0,
  tag: "",
  // 默认展示已下载的：否则后端按 hide_downloaded 整条过滤，封面上的
  // 「已下载」徽标根本没机会出现，用户会以为下载没被记住。
  // v3：v2 时期布尔默认值写错（Boolean(undefined)=false），已把 showDl=false
  // 持久化进老用户的 localStorage；换 key 让这批人回到「显示已下载」的默认。
  showDl: true,
  history: "",
  density: "comfortable",
  viewed: false,
  cols: 0,
  lang: "zh",
  allVer: false,
  minYear: 0,
  minRating: 0,
  pref: "preferred",
  watch: false,
  workProps: [],
  workPropMode: "all",
};

const STORAGE_KEY = ["suk", "feed", "filters", "v3"].join(".");
const SIZES = new Set([0, 1024 ** 3, 3 * 1024 ** 3, 5 * 1024 ** 3, 10 * 1024 ** 3]);
// 出现在 URL 里就说明这是一个编码了具体视图的深链接/分享链接。
const FEED_URL_KEYS = [
  "q", "sort", "seeders", "size", "cover", "src", "cat", "flt", "days", "tag",
  "history", "dls", "showdl", "hide", "density", "hideviewed", "cols", "lang",
  "allver", "year", "minr", "pref", "watch", "wp", "wpm",
];

function num(value: string | null, fallback: number): number {
  if (value === null || value === "") return fallback;
  const parsed = Number(value);
  return Number.isFinite(parsed) && parsed >= 0 ? parsed : fallback;
}

export function readFeedState(opts: { history?: boolean } = {}): FeedState {
  let stored: Partial<FeedState> = {};
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY);
    if (raw) stored = JSON.parse(raw) as Partial<FeedState>;
  } catch {
    /* 隐私模式 / 坏数据都用默认值 */
  }

  const params = new URLSearchParams(window.location.search);
  const urlOnly = opts.history === true;
  // 深链接按 URL 决定完整视图，历史还原也以整条 URL 为准；
  // 普通入口（没有 feed 视图参数，如直接打开 / 或 ?tab=settings）才允许延续本地偏好。
  const hasFeedUrl = FEED_URL_KEYS.some((key) => params.has(key));
  const urlAuthoritative = urlOnly || hasFeedUrl;
  const base: Partial<FeedState> = urlAuthoritative ? {} : stored;

  const urlSort = params.get("sort");
  const storedSort = typeof base.sort === "string" ? base.sort : "";
  let sort = FEED_DEFAULTS.sort;
  let sortExplicit = false;
  if (urlSort !== null) {
    // URL 里出现 sort（包括 sort=date）都算显式指定；非法值回落为隐式默认。
    if (SORT_VALUES.has(urlSort)) {
      sort = urlSort;
      sortExplicit = true;
    }
  } else if (!urlAuthoritative && SORT_VALUES.has(storedSort)) {
    sort = storedSort;
    if (typeof base.sortExplicit === "boolean") {
      sortExplicit = base.sortExplicit;
    } else {
      // 旧版 localStorage 总会写入默认 date；只有非默认值可确认是用户显式选的。
      sortExplicit = storedSort !== FEED_DEFAULTS.sort;
    }
  }
  const histRaw = String(params.get("history") ?? base.history ?? "");
  const dlsRaw = String(params.get("dls") ?? (base as { dl?: string }).dl ?? "");
  // v3 老用户存过 showdl=0：等价语义迁移为「未有该番号历史」，不再靠后端隐藏。
  const legacyHidden = (params.has("showdl") ? params.get("showdl") === "0" : base.showDl === false);
  let migratedHistory: HistoryFilter = LEGACY_HISTORY[histRaw] ?? "";
  const legacyDls: HistoryFilter = LEGACY_DLS[dlsRaw] ?? "";
  if (legacyDls) {
    if (!migratedHistory) {
      migratedHistory = legacyDls;
    } else if (migratedHistory !== legacyDls) {
      // 两个旧参数互相排斥（例如「同番号新版本」+「隐藏有同番号历史」会永远为空）：
      // 明确告诉用户保留的是哪一条，而不是静默给出误导性空列表。
      feedNotice = `旧链接的下载记录筛选「${legacyDls}」与「${migratedHistory}」不能同时满足，已保留「${migratedHistory}」。`;
    }
  }
  if (!migratedHistory && legacyHidden) migratedHistory = "no_history";
  const seeders = num(params.get("seeders"), base.seeders ?? 0);
  const size = num(params.get("size"), base.size ?? 0);
  const srcBase = base.src ?? 0;
  const src = urlAuthoritative
    ? Math.floor(num(params.get("src"), 0))
    : Math.floor(num(params.get("src"), srcBase));

  return {
    q: params.get("q") ?? base.q ?? FEED_DEFAULTS.q,
    sort,
    sortExplicit,
    seeders: Math.max(0, Math.floor(seeders)),
    size: SIZES.has(size) ? size : FEED_DEFAULTS.size,
    cover: params.has("cover") ? params.get("cover") === "1" : base.cover ?? FEED_DEFAULTS.cover,
    src,
    cat: params.get("cat") ?? base.cat ?? FEED_DEFAULTS.cat,
    tag: params.get("tag") ?? base.tag ?? FEED_DEFAULTS.tag,
    flt: params.get("flt") ?? base.flt ?? FEED_DEFAULTS.flt,
    days: Math.floor(num(params.get("days"), base.days ?? 0)),
    showDl: true,
    history: migratedHistory,
    density: params.get("density") === "compact" || (!params.has("density") && base.density === "compact") ? "compact" : "comfortable",
    allVer: params.has("allver") ? params.get("allver") === "1" : base.allVer ?? FEED_DEFAULTS.allVer,
    minYear: params.has("year") ? Number(params.get("year")) || 0 : Number(base.minYear) || 0,
    minRating: params.has("minr") ? Number(params.get("minr")) || 0 : Number(base.minRating) || 0,
    viewed: params.has("hideviewed") ? params.get("hideviewed") === "1" : base.viewed ?? FEED_DEFAULTS.viewed,
    cols: [1, 2, 3, 4, 5, 6].includes(Number(params.get("cols") ?? base.cols))
      ? Number(params.get("cols") ?? base.cols)
      : 0,
    lang: params.get("lang") === "src" || base.lang === "src" ? "src" : "zh",
    pref: params.has("pref")
      ? (params.get("pref") === "all" ? "all" : params.get("pref") === "excluded" ? "excluded" : "preferred")
      : (base.pref === "all" ? "all" : base.pref === "excluded" ? "excluded" : "preferred"),
    watch: params.has("watch") ? params.get("watch") === "1" : base.watch ?? FEED_DEFAULTS.watch,
    workProps: (params.get("wp") ?? (Array.isArray(base.workProps) ? base.workProps.join(",") : ""))
      .split(",").map((v) => v.trim()).filter((v) => /^(director|producer|publisher|series|genre|star):[^,]+$/.test(v)),
    workPropMode: (params.get("wpm") ?? base.workPropMode) === "any" ? "any" : "all",
  };
}

export function writeFeedState(state: FeedState, mode: "replace" | "push" = "replace"): void {
  try {
    window.localStorage.setItem(STORAGE_KEY, JSON.stringify(state));
  } catch {
    /* 忽略写入失败 */
  }

  const params = new URLSearchParams(window.location.search);
  // 清掉旧参数再按需写回，避免 URL 里残留默认值
  for (const key of ["q", "sort", "seeders", "size", "cover", "p", "src", "cat", "flt", "days", "tag", "hide", "showdl", "history", "dls", "density", "hideviewed", "cols", "lang", "allver", "year", "minr", "pref", "watch", "wp", "wpm"]) params.delete(key);
  if (state.q.trim()) params.set("q", state.q.trim());
  // 隐式默认不写 sort；显式选择的 date 也要写，刷新/返回后才不会被隐式默认覆盖。
  if (state.sortExplicit) params.set("sort", state.sort);
  if (state.seeders > 0) params.set("seeders", String(state.seeders));
  if (state.size > 0) params.set("size", String(state.size));
  if (state.cover) params.set("cover", "1");
  if (state.src > 0) params.set("src", String(state.src));
  if (state.cat) params.set("cat", state.cat);
  if (state.flt && state.flt !== "0") params.set("flt", state.flt);
  if (state.days > 0) params.set("days", String(state.days));
  if (state.tag) params.set("tag", state.tag);
  if (state.history) params.set("history", state.history);
  if (state.density === "compact") params.set("density", "compact");
  if (state.allVer) params.set("allver", "1");
  if (state.minYear) params.set("year", String(state.minYear));
  if (state.minRating) params.set("minr", String(state.minRating));
  if (state.viewed) params.set("hideviewed", "1");
  if (state.cols) params.set("cols", String(state.cols));
  if (state.lang === "src") params.set("lang", "src");
  if (state.pref === "all") params.set("pref", "all");
  else if (state.pref === "excluded") params.set("pref", "excluded");
  if (state.watch) params.set("watch", "1");
  if (state.workProps.length) params.set("wp", state.workProps.join(","));
  if (state.workPropMode === "any") params.set("wpm", "any");
  // 保持 tab 等其他参数不动
  const query = params.toString();
  const url = `${window.location.pathname}${query ? `?${query}` : ""}${window.location.hash}`;
  if (window.location.href.endsWith(url)) return;
  if (mode === "push") window.history.pushState(null, "", url);
  else window.history.replaceState(null, "", url);
}

/** 把当前筛选拼成可分享的绝对链接（用于「复制链接」按钮）。 */
export function feedShareUrl(state: FeedState): string {
  const params = new URLSearchParams();
  if (state.q.trim()) params.set("q", state.q.trim());
  if (state.sortExplicit) params.set("sort", state.sort);
  if (state.seeders > 0) params.set("seeders", String(state.seeders));
  if (state.size > 0) params.set("size", String(state.size));
  if (state.cover) params.set("cover", "1");
  if (state.src > 0) params.set("src", String(state.src));
  if (state.cat) params.set("cat", state.cat);
  if (state.flt && state.flt !== "0") params.set("flt", state.flt);
  if (state.days > 0) params.set("days", String(state.days));
  if (state.tag) params.set("tag", state.tag);
  if (state.history) params.set("history", state.history);
  if (state.density === "compact") params.set("density", "compact");
  if (state.allVer) params.set("allver", "1");
  if (state.minYear) params.set("year", String(state.minYear));
  if (state.minRating) params.set("minr", String(state.minRating));
  if (state.viewed) params.set("hideviewed", "1");
  if (state.cols) params.set("cols", String(state.cols));
  if (state.lang === "src") params.set("lang", "src");
  if (state.pref === "all") params.set("pref", "all");
  else if (state.pref === "excluded") params.set("pref", "excluded");
  if (state.watch) params.set("watch", "1");
  if (state.workProps.length) params.set("wp", state.workProps.join(","));
  if (state.workPropMode === "any") params.set("wpm", "any");
  const query = params.toString();
  return `${window.location.origin}${window.location.pathname}${query ? `?${query}` : ""}`;
}

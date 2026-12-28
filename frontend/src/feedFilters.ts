import { HISTORY_LABELS, type FeedState } from "./urlState";
import { sortLabel } from "./feedSort";

/**
 * 当前生效的筛选条件 → 可读的 chip 列表。
 *
 * 只列「和默认值不同」的项：默认展示已下载、默认不隐藏已浏览，这些都不该
 * 出现在摘要里——否则用户一进页面就看到一串「已开启」的标签，反而不知道
 * 自己改过什么。
 */
export type ActiveFilter = {
  key: string;
  label: string;
  /** 点 × 时写回的值（只包含需要改的字段） */
  patch: Partial<FeedState>;
};

function gb(value: number): string {
  return `${Math.round(value / 1024 ** 3)} GiB`;
}

export function activeFilters(
  state: FeedState,
  names: { source?: string; category?: string; filter?: string } = {},
  effectiveSort: string = state.sort,
): ActiveFilter[] {
  const out: ActiveFilter[] = [];

  if (state.sortExplicit || state.sort !== "date") {
    out.push({
      key: "sort",
      // 显式 source_order 离开 JavDB 时实际生效是 date；标签与下拉/API 保持一致，
      // 底层的显式偏好仍保留，回到 JavDB 来源会自动恢复。
      label: `排序：${sortLabel(effectiveSort)}`,
      patch: { sort: "date", sortExplicit: false },
    });
  }
  if (state.seeders > 0) {
    out.push({
      key: "seeders",
      label: `≥ ${state.seeders} 做种`,
      patch: { seeders: 0 },
    });
  }
  if (state.size > 0) {
    out.push({ key: "size", label: `≥ ${gb(state.size)}`, patch: { size: 0 } });
  }
  if (state.days > 0) {
    out.push({ key: "days", label: `最近 ${state.days} 天`, patch: { days: 0 } });
  }
  if (state.minYear > 0) {
    out.push({ key: "minYear", label: `${state.minYear} 年后`, patch: { minYear: 0 } });
  }
  if (state.minRating !== 0) {
    out.push({
      key: "minRating",
      label: state.minRating < 0 ? "只看未评分" : `评分 ≥ ${state.minRating}`,
      patch: { minRating: 0 },
    });
  }
  if (state.cover) {
    out.push({ key: "cover", label: "只看有封面", patch: { cover: false } });
  }
  if (state.src > 0) {
    out.push({
      key: "src",
      label: `源：${names.source ?? state.src}`,
      patch: { src: 0 },
    });
  }
  if (state.cat) {
    out.push({
      key: "cat",
      label: `分类：${names.category ?? state.cat}`,
      patch: { cat: "" },
    });
  }
  if (state.tag) {
    out.push({ key: "tag", label: `标签：${state.tag}`, patch: { tag: "" } });
  }
  if (state.flt && state.flt !== "0") {
    out.push({
      key: "flt",
      label: `抓取过滤：${names.filter ?? state.flt}`,
      patch: { flt: "" },
    });
  }
  if (state.allVer) {
    out.push({ key: "allVer", label: "所有版本", patch: { allVer: false } });
  }
  if (state.pref !== "preferred") {
    out.push({
      key: "pref",
      label: state.pref === "all" ? "全部种子（含未入选）" : "只看未入选",
      patch: { pref: "preferred" },
    });
  }
  if (state.watch) {
    out.push({ key: "watch", label: "只看关注", patch: { watch: false } });
  }
  // showDl / viewed 是「反向开关」：默认展示、默认不隐藏，关闭/开启才算筛选
  if (state.history) {
    out.push({
      key: "history",
      label: `下载记录：${HISTORY_LABELS[state.history] ?? state.history}`,
      patch: { history: "" },
    });
  }
  if (!state.showDl) {
    out.push({ key: "showDl", label: "隐藏已下载", patch: { showDl: true } });
  }
  if (state.viewed) {
    out.push({ key: "viewed", label: "隐藏已浏览", patch: { viewed: false } });
  }
  if (state.workProps.length) {
    const roleLabels: Record<string, string> = {
      director: "导演", producer: "制作", publisher: "发行", series: "系列", genre: "类型", star: "演员",
    };
    const labels = state.workProps.map((token) => {
      const [role, ...rest] = token.split(":");
      return `${roleLabels[role] ?? role} ${rest.join(":")}`;
    });
    out.push({
      key: "workProps",
      label: `属性：${labels.join(state.workPropMode === "any" ? " 或 " : " 且 ")}`,
      patch: { workProps: [], workPropMode: "all" },
    });
  }

  return out;
}

export function activeFilterCount(
  state: FeedState,
  names: { source?: string; category?: string; filter?: string } = {},
): number {
  return activeFilters(state, names).length;
}

const JAVDB_SCOPES = new Set(["censored", "uncensored", "western", "fc2", "anime", "ranking"]);

export type CategorySource = { id: number; kind?: string | null; enabled?: boolean };

/** 分类域：nyaa 分类 id（1_1/2_2…）、JavDB scope（ranking…）或其它来源无分类。 */
function sourceCategoryDomain(sourceId: number, sources: CategorySource[]): "nyaa" | "javdb" | "other" | "unknown" {
  if (!sourceId) {
    const enabled = sources.filter((item) => item.enabled !== false);
    // 与 FeedPage.showCats 一致：全库/无源或所有启用来源都是 nyaa 时，分类属于 Nyaa 域。
    return !sources.length || enabled.every((item) => (item.kind ?? "nyaa") === "nyaa")
      ? "nyaa"
      : "other";
  }
  const target = sources.find((item) => item.id === sourceId);
  if (!target) return "unknown";
  const kind = target.kind ?? "nyaa";
  if (kind === "nyaa") return "nyaa";
  if (kind === "javdb") return "javdb";
  return "other";
}

function categoryValidForDomain(
  domain: "nyaa" | "javdb" | "other" | "unknown",
  category: string,
  knownIds: Set<string> | null,
): boolean {
  if (!category) return true;
  if (domain === "nyaa") {
    if (category === "0_0") return true;
    if (knownIds && knownIds.size) return knownIds.has(category);
    // 旧/未加载分类表时按 Nyaa 分类 id 形态判定，避免把 JavDB 的 ranking 等词当分类。
    return /^\d+_\d+$/.test(category);
  }
  if (domain === "javdb") return JAVDB_SCOPES.has(category);
  return false;
}

/** 按当前来源/分类域规则判断分类值是否有效；全局全 Nyaa 与无源沿用同一口径。 */
export function categoryValidForSource(
  sourceId: number,
  sources: CategorySource[],
  category: string,
  categoryIds?: Iterable<string>,
): boolean {
  const knownIds = categoryIds ? new Set(categoryIds) : null;
  return categoryValidForDomain(sourceCategoryDomain(sourceId, sources), category, knownIds);
}

/**
 * 换源时与 FeedPage.pickSource 共用的字段兼容语义：
 * - 标签总是清空；
 * - 分类按原来源/目标来源的分类域判定：只有两侧同域且分类值对目标域有效才保留，
 *   例如 Nyaa→Nyaa 的 2_2 保留，JavDB→Nyaa 的 ranking 必须清掉，全局混合/其它来源过渡清掉；
 * - 目标不是 JavDB 时清空评分（其它来源没有评分证据）。
 * 不触碰搜索词 q 与显示偏好 density/cols/lang。
 */
export function sourceCompatibilityPatch(
  next: number,
  sources: CategorySource[],
  opts: { currentSourceId?: number; currentCat?: string; categoryIds?: Iterable<string> } = {},
): Partial<FeedState> {
  const currentSourceId = opts.currentSourceId ?? 0;
  const currentCat = opts.currentCat ?? "";
  const target = next ? sources.find((item) => item.id === next) : undefined;
  const patch: Partial<FeedState> = { src: next, tag: "" };
  const knownIds = opts.categoryIds ? new Set(opts.categoryIds) : null;
  const currentDomain = sourceCategoryDomain(currentSourceId, sources);
  const targetDomain = sourceCategoryDomain(next, sources);
  const keepCategory = Boolean(currentCat)
    && currentDomain === targetDomain
    && categoryValidForDomain(targetDomain, currentCat, knownIds);
  if (!keepCategory) patch.cat = "";
  if (!target || target.kind !== "javdb") patch.minRating = 0;
  return patch;
}

/** 完整清空筛选：保留搜索词 q 与显示偏好 density/cols/lang。 */
export function clearFiltersPatch(): Partial<FeedState> {
  return {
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
  };
}

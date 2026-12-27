/**
 * 种子库排序预设与生效口径。
 *
 * 隐式默认：用户没有明确选过排序时，单个已确认的 JavDB 来源用该来源的站点位次
 * （source_order）；全库 / 混合 / Sukebei / JavBus 继续使用 date。
 * 显式排序（URL 参数、快速视图、用户选择）一律保留，不被隐式默认覆盖。
 */
export const SORT_OPTIONS = [
  { value: "date", label: "最新发现（有效来源时间优先：种子发布或 JavBus 分享；缺失回退首次发现）" },
  { value: "published", label: "有效来源时间（种子发布或 JavBus 分享，仅已确认）" },
  { value: "first_seen", label: "首次发现（本库第一次见到）" },
  { value: "source_order", label: "站点位次（仅当前 JavDB 来源）" },
  { value: "added", label: "最近收录" },
  { value: "rating", label: "评分最高" },
  { value: "seeders", label: "做种最多" },
  { value: "leechers", label: "下载最多" },
  { value: "size", label: "体积最大" },
] as const;

export const SORT_VALUES = new Set<string>(SORT_OPTIONS.map((item) => item.value));

const SORT_LABEL_MAP: Record<string, string> = Object.fromEntries(
  SORT_OPTIONS.map((item) => [item.value, item.label]),
);

export function sortLabel(value: string): string {
  return SORT_LABEL_MAP[value] ?? value;
}

/** 隐式默认 vs 显式选择；source_order 离开 JavDB 来源视图时按后端契约回退 date。 */
export function effectiveFeedSort(sort: string, sortExplicit: boolean, isJavdb: boolean): string {
  if (!sortExplicit) return isJavdb ? "source_order" : "date";
  if (sort === "source_order" && !isJavdb) return "date";
  return SORT_VALUES.has(sort) ? sort : "date";
}

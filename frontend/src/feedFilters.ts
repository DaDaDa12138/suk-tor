import type { FeedState } from "./urlState";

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

const SORT_LABELS: Record<string, string> = {
  date: "最新发现",
  published: "可信发布时间",
  added: "最近收录",
  rating: "评分最高",
  seeders: "做种最多",
  leechers: "下载最多",
  size: "体积最大",
};

function gb(value: number): string {
  return `${Math.round(value / 1024 ** 3)} GiB`;
}

export function activeFilters(
  state: FeedState,
  names: { source?: string; category?: string } = {},
): ActiveFilter[] {
  const out: ActiveFilter[] = [];

  if (state.sort !== "date") {
    out.push({
      key: "sort",
      label: `排序：${SORT_LABELS[state.sort] ?? state.sort}`,
      patch: { sort: "date" },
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
  // showDl / viewed 是「反向开关」：默认展示、默认不隐藏，关闭/开启才算筛选
  if (state.history) {
    const labels: Record<string, string> = {
      no_history: "未有该番号历史",
      same_code_new: "同番号新版本",
      in_qb: "当前 qB 中",
    };
    out.push({ key: "history", label: labels[state.history] ?? state.history, patch: { history: "" } });
  }
  if (!state.showDl) {
    out.push({ key: "showDl", label: "隐藏已下载", patch: { showDl: true } });
  }
  if (state.dl) {
    out.push({
      key: "dl",
      label: state.dl === "exact" ? "隐藏精确已发送" : "隐藏有同番号历史",
      patch: { dl: "" },
    });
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
  names: { source?: string; category?: string } = {},
): number {
  return activeFilters(state, names).length;
}

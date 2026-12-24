/**
 * 界面筛选状态 ⇄ 接口参数，只在这一处翻译。
 *
 * 之前「加一个筛选」要改三个地方：`FeedState` 类型与默认值、`FeedPage` 里手写的
 * `api.feed({...})` 参数、URL 读写的字段列表——漏一处就是「勾了没生效」或者
 * 「刷新后筛选丢了」。现在 `FeedPage` 只维护一个 `FeedState` 对象，接口参数由
 * `feedQueryFrom()` 生成，URL 由 `writeFeedState()` 生成。
 */

import type { FeedQuery } from "./api";
import type { FeedState } from "./urlState";

export function feedQueryFrom(
  state: FeedState,
  opts: {
    page: number;
    limit: number;
    cursor?: string;
    hideBefore?: number;
    windowAnchor?: number;
    /** JavDB 视图里 `cat` 存的是站点口径（有碼/無碼…），要发 `scope` 而不是 `category` */
    scopeIsCat?: boolean;
  },
): FeedQuery {
  return {
    page: opts.page,
    limit: opts.limit,
    cursor: opts.cursor || undefined,
    hide_before: opts.hideBefore,
    window_anchor: opts.windowAnchor,
    q: state.q,
    sort: state.sort,
    min_seeders: state.seeders,
    min_size: state.size,
    days: state.days,
    cover: state.cover ? "yes" : "any",
    include_downloaded: true,
    history: state.history || undefined,
    hide_exact_downloaded: state.dl === "exact" ? true : undefined,
    hide_code_history: state.dl === "history" ? true : undefined,
    all_versions: state.allVer,
    min_year: state.minYear,
    // -1 是一个约定值：只看还没评分的（列表里「评分」一栏是空的那些）
    min_rating: state.minRating > 0 ? state.minRating : undefined,
    unrated: state.minRating < 0 ? true : undefined,
    hide_viewed: state.viewed,
    source_id: state.src,
    category: opts.scopeIsCat ? undefined : state.cat,
    scope: opts.scopeIsCat ? state.cat : undefined,
    filter: state.flt,
    tag: state.tag,
    preferred: state.pref === "all" ? "" : state.pref,
    watch: state.watch ? true : undefined,
    work_prop: state.workProps.length ? state.workProps.join(",") : undefined,
    work_prop_mode: state.workProps.length ? state.workPropMode : undefined,
  };
}

/** 反向：把 `readFeedState()` 的结果摊回各个受控组件。 */
export function feedStateToInputs(state: FeedState) {
  return {
    query: state.q,
    sort: state.sort,
    minSeeders: state.seeders,
    minSize: state.size,
    coverOnly: state.cover,
    showDownloaded: state.showDl,
    dl: state.dl,
    history: state.history,
    density: state.density,
    allVersions: state.allVer,
    minYear: state.minYear,
    minRating: state.minRating,
    hideViewed: state.viewed,
    cols: state.cols,
    sourceId: state.src,
    cat: state.cat,
    tag: state.tag,
    lang: (state.lang === "src" ? "src" : "zh") as "src" | "zh",
    catFilter: state.flt || "0",
    days: state.days,
    pref: state.pref,
    watch: state.watch,
    workProps: state.workProps,
    workPropMode: state.workPropMode,
  };
}


/** 影响服务端结果的全部参数签名：派生自同一份查询，避免手写遗漏。
 * 不包含 page/cursor/hide_before（翻页）和纯展示项（语言、列数）。 */
export function feedQuerySignature(
  state: FeedState,
  opts: { limit: number; scopeIsCat?: boolean },
): string {
  const query = feedQueryFrom(state, { page: 1, limit: opts.limit, scopeIsCat: opts.scopeIsCat });
  const { page: _page, cursor: _cursor, hide_before: _hideBefore, window_anchor: _anchor, ...rest } = query;
  return JSON.stringify(rest);
}

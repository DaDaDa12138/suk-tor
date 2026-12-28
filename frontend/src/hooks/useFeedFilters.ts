import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { feedStateToInputs } from "../feedQuery";
import { readFeedState, writeFeedState, type FeedState } from "../urlState";

/**
 * 首页筛选状态：查询词、排序、体积/做种/时间、来源/分类/标签、显示开关。
 *
 * 从 FeedPage 里搬出来的原因不是「行数」，而是这些字段有同一套生命周期：
 * 初始值来自 URL/localStorage、变化后写回、前进后退要整体还原。混在列表
 * 分页逻辑里时，任何一次新增筛选都要同时改四处，很容易漏。
 */
type FeedInputs = ReturnType<typeof feedStateToInputs>;

export type FeedFiltersApi = {
  query: string;
  setQuery: (value: string) => void;
  debounced: string;
  sort: string;
  sortExplicit: boolean;
  setSort: (value: string) => void;
  minSeeders: number;
  setMinSeeders: (value: number) => void;
  coverOnly: boolean;
  setCoverOnly: (value: boolean) => void;
  showDownloaded: boolean;
  setShowDownloaded: (value: boolean) => void;
  history: FeedState["history"];
  setHistory: (value: FeedState["history"]) => void;
  density: FeedState["density"];
  setDensity: (value: FeedState["density"]) => void;
  allVersions: boolean;
  setAllVersions: (value: boolean) => void;
  minYear: number;
  setMinYear: (value: number) => void;
  hideViewed: boolean;
  setHideViewed: (value: boolean) => void;
  cols: number;
  setCols: (value: number) => void;
  minSize: number;
  setMinSize: (value: number) => void;
  days: number;
  setDays: (value: number) => void;
  sourceId: number;
  setSourceId: (value: number) => void;
  catFilter: string;
  setCatFilter: (value: string) => void;
  cat: string;
  setCat: (value: string) => void;
  tag: string;
  setTag: (value: string) => void;
  minRating: number;
  setMinRating: (value: number) => void;
  lang: "zh" | "src";
  setLang: (value: "zh" | "src") => void;
  pref: "preferred" | "all" | "excluded";
  setPref: (value: "preferred" | "all" | "excluded") => void;
  watch: boolean;
  setWatch: (value: boolean) => void;
  workProps: string[];
  setWorkProps: (value: string[]) => void;
  workPropMode: "all" | "any";
  setWorkPropMode: (value: "all" | "any") => void;
  feedFilters: FeedState;
  applyFilterPatch: (patch: Partial<FeedState>) => void;
};

export function useFeedFilters(
  initial: FeedState = readFeedState(),
  tagJump?: { tag: string; n: number } | null,
): FeedFiltersApi {
  const [query, setQuery] = useState(initial.q);
  const [debounced, setDebounced] = useState(initial.q.trim());
  const [sort, setSortValue] = useState(initial.sort);
  const [sortExplicit, setSortExplicit] = useState(Boolean(initial.sortExplicit));
  const setSort = useCallback((value: string) => {
    setSortValue(value);
    setSortExplicit(true);
  }, []);
  const [minSeeders, setMinSeeders] = useState(initial.seeders);
  const [coverOnly, setCoverOnly] = useState(initial.cover);
  const [showDownloaded, setShowDownloaded] = useState(initial.showDl);
  const [history, setHistory] = useState<FeedState["history"]>(initial.history);
  const [density, setDensity] = useState<FeedState["density"]>(initial.density);
  const [allVersions, setAllVersions] = useState(initial.allVer);
  const [minYear, setMinYear] = useState(initial.minYear);
  const [hideViewed, setHideViewed] = useState(initial.viewed);
  const [cols, setCols] = useState(initial.cols);
  const [minSize, setMinSize] = useState(initial.size);
  const [days, setDays] = useState(initial.days);
  const [sourceId, setSourceId] = useState(initial.src);
  const [catFilter, setCatFilter] = useState(initial.flt || "0");
  const [cat, setCat] = useState(initial.cat);
  const [tag, setTag] = useState(initial.tag);
  const [minRating, setMinRating] = useState(initial.minRating);
  const [lang, setLang] = useState<"zh" | "src">(initial.lang === "src" ? "src" : "zh");
  const [pref, setPref] = useState<"preferred" | "all" | "excluded">(initial.pref);
  const [watch, setWatch] = useState(initial.watch);
  const [workProps, setWorkProps] = useState(initial.workProps);
  const [workPropMode, setWorkPropMode] = useState(initial.workPropMode);

  // 详情弹窗里点标签 → 上层把 tag 送回来。只在 n 变化时应用一次，
  // 否则用户点了「全部」清掉标签，下一次重渲染又会被这条 effect 塞回去。
  useEffect(() => {
    if (!tagJump) return;
    setTag(tagJump.tag);
    setCat("");
    window.scrollTo({ top: 0 });
  }, [tagJump?.n, tagJump?.tag]);

  const firstQuery = useRef(true);
  useEffect(() => {
    // 首次挂载不要覆盖从 URL 还原的搜索词
    if (firstQuery.current) {
      firstQuery.current = false;
      return;
    }
    const timer = window.setTimeout(() => setDebounced(query.trim()), 320);
    return () => window.clearTimeout(timer);
  }, [query]);

  const feedFilters = useMemo<FeedState>(
    () => ({
      q: query,
      sort,
      sortExplicit,
      seeders: minSeeders,
      size: minSize,
      cover: coverOnly,
      src: sourceId,
      cat,
      flt: catFilter,
      days,
      tag,
      showDl: showDownloaded,
      history,
      density,
      viewed: hideViewed,
      cols,
      lang,
      allVer: allVersions,
      minYear,
      minRating,
      pref,
      watch,
      workProps,
      workPropMode,
    }),
    [
      query, sort, sortExplicit, minSeeders, minSize, coverOnly, sourceId, cat, catFilter,
      days, tag, showDownloaded, history, density, hideViewed, cols, lang, allVersions, minYear,
      minRating, pref, watch, workProps, workPropMode,
    ],
  );

  const writeTimerRef = useRef<number | null>(null);
  const clearWriteTimer = useCallback(() => {
    if (writeTimerRef.current !== null) {
      window.clearTimeout(writeTimerRef.current);
      writeTimerRef.current = null;
    }
  }, []);

  // 来源选择是离散动作：立即同步 URL + localStorage，避免 250ms 防抖窗口内刷新/重挂
  // 仍按旧来源加载；同时清掉旧的防抖回写。搜索输入本身仍走 320ms 防抖。
  const lastPersistedSource = useRef(initial.src);
  useLayoutEffect(() => {
    if (lastPersistedSource.current === sourceId) return;
    lastPersistedSource.current = sourceId;
    clearWriteTimer();
    writeFeedState(feedFilters);
  }, [sourceId, feedFilters, clearWriteTimer]);

  // 筛选 → URL + localStorage（输入时防抖，避免每个字符都改历史记录）
  useEffect(() => {
    clearWriteTimer();
    writeTimerRef.current = window.setTimeout(() => {
      writeTimerRef.current = null;
      writeFeedState(feedFilters);
    }, 250);
    return clearWriteTimer;
  }, [feedFilters, clearWriteTimer]);

  // 浏览器前进/后退时把筛选同步回来
  useEffect(() => {
    const onPop = () => {
      // 前进/后退回到某个历史条目的 URL：按该 URL 恢复来源、排序等完整视图，
      // 缺 src 就是全库，缺 sort 就是隐式默认，不继承当前 localStorage 的缓存单源/显式排序。
      const next: FeedInputs = feedStateToInputs(readFeedState({ history: true }));
      setQuery(next.query);
      setDebounced(next.query.trim());
      setSortValue(next.sort);
      setSortExplicit(Boolean(next.sortExplicit));
      setMinSeeders(next.minSeeders);
      setMinSize(next.minSize);
      setCoverOnly(next.coverOnly);
      setShowDownloaded(next.showDownloaded);
      setHistory(next.history);
      setDensity(next.density);
      setAllVersions(next.allVersions);
      setMinYear(next.minYear);
      setMinRating(next.minRating);
      setHideViewed(next.hideViewed);
      setCols(next.cols);
      setSourceId(next.sourceId);
      setCat(next.cat);
      setTag(next.tag);
      setLang(next.lang);
      setCatFilter(next.catFilter);
      setDays(next.days);
      setPref(next.pref);
      setWatch(next.watch);
      setWorkProps(next.workProps);
      setWorkPropMode(next.workPropMode);
    };
    window.addEventListener("popstate", onPop);
    return () => window.removeEventListener("popstate", onPop);
  }, []);

  const applyFilterPatch = useCallback((patch: Partial<FeedState>) => {
    if (patch.q !== undefined) {
      setQuery(patch.q);
      setDebounced(patch.q.trim());
    }
    if (patch.flt !== undefined) setCatFilter(patch.flt || "0");
    if (patch.sort !== undefined) setSortValue(patch.sort);
    if (patch.sortExplicit !== undefined) setSortExplicit(patch.sortExplicit);
    else if (patch.sort !== undefined) setSortExplicit(true);
    if (patch.seeders !== undefined) setMinSeeders(patch.seeders);
    if (patch.size !== undefined) setMinSize(patch.size);
    if (patch.days !== undefined) setDays(patch.days);
    if (patch.minYear !== undefined) setMinYear(patch.minYear);
    if (patch.minRating !== undefined) setMinRating(patch.minRating);
    if (patch.cover !== undefined) setCoverOnly(patch.cover);
    if (patch.src !== undefined) setSourceId(patch.src);
    if (patch.cat !== undefined) setCat(patch.cat);
    if (patch.tag !== undefined) setTag(patch.tag);
    if (patch.allVer !== undefined) setAllVersions(patch.allVer);
    if (patch.showDl !== undefined) setShowDownloaded(patch.showDl);
    if (patch.history !== undefined) setHistory(patch.history);
    if (patch.density !== undefined) setDensity(patch.density);
    if (patch.viewed !== undefined) setHideViewed(patch.viewed);
    if (patch.cols !== undefined) setCols(patch.cols);
    if (patch.lang !== undefined) setLang(patch.lang === "src" ? "src" : "zh");
    if (patch.pref !== undefined) setPref(patch.pref);
    if (patch.watch !== undefined) setWatch(patch.watch);
    if (patch.workProps !== undefined) setWorkProps(patch.workProps);
    if (patch.workPropMode !== undefined) setWorkPropMode(patch.workPropMode);
  }, []);

  return {
    query, setQuery, debounced,
    sort, sortExplicit, setSort,
    minSeeders, setMinSeeders,
    coverOnly, setCoverOnly,
    showDownloaded, setShowDownloaded,
    history, setHistory,
    density, setDensity,
    allVersions, setAllVersions,
    minYear, setMinYear,
    hideViewed, setHideViewed,
    cols, setCols,
    minSize, setMinSize,
    days, setDays,
    sourceId, setSourceId,
    catFilter, setCatFilter,
    cat, setCat,
    tag, setTag,
    minRating, setMinRating,
    lang, setLang,
    pref, setPref,
    watch, setWatch,
    workProps, setWorkProps,
    workPropMode, setWorkPropMode,
    feedFilters,
    applyFilterPatch,
  };
}

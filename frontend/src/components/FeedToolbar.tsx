import { useEffect, useMemo, useRef, useState, type RefObject } from "react";
import { bytes } from "../format";
import { HISTORY_LABELS, feedShareUrl, type FeedState, type HistoryFilter } from "../urlState";
import { SORT_OPTIONS, effectiveFeedSort } from "../feedSort";
import { useToast } from "../ui";
import { clearFiltersPatch, sourceCompatibilityPatch, type ActiveFilter } from "../feedFilters";
import type { FeedFiltersApi } from "../hooks/useFeedFilters";
import type { Category, FilterOption, JavdbFacets, Source, SourcePreset } from "../types";

const DAYS = [
  { value: 0, label: "全部时间" },
  { value: 1, label: "最近 24 小时" },
  { value: 3, label: "最近 3 天" },
  { value: 7, label: "最近 7 天" },
  { value: 30, label: "最近 30 天" },
];

// JavDB 的分面分类只有这几种；老数据里偶尔混进来的 Sukebei 分类（2_2 等）不显示
const JD_SCOPES = new Set(["censored", "uncensored", "western", "fc2", "anime", "ranking"]);

const SIZES = [
  { value: 0, label: "全部体积" },
  { value: 1024 ** 3, label: "≥ 1 GiB" },
  { value: 3 * 1024 ** 3, label: "≥ 3 GiB" },
  { value: 5 * 1024 ** 3, label: "≥ 5 GiB" },
  { value: 10 * 1024 ** 3, label: "≥ 10 GiB" },
];

const SORTS = SORT_OPTIONS;
const SORT_HELP = "date：有效来源时间优先（种子发布或 JavBus 分享），缺失或冲突回退首次发现；published 只按已确认的有效来源时间（种子发布或 JavBus 分享）；source_order：仅当前 JavDB 来源的站点位次快照（位次采样时间不是发布/分享/收录时间）";

/** v2026-12-23t：筛选工作台的草稿。只改草稿不发请求，应用时一次原子 patch。 */
type Draft = {
  pref: "preferred" | "all" | "excluded";
  sort: string;
  sortExplicit: boolean;
  minSeeders: number;
  minSize: number;
  days: number;
  minYear: number;
  minRating: number;
  history: HistoryFilter;
  coverOnly: boolean;
  allVersions: boolean;
  hideViewed: boolean;
  density: FeedState["density"];
  cols: number;
  lang: "zh" | "src";
  sourceId: number;
};

const DRAFT_DEFAULTS: Draft = {
  pref: "preferred",
  sort: "date",
  sortExplicit: false,
  minSeeders: 0,
  minSize: 0,
  days: 0,
  minYear: 0,
  minRating: 0,
  history: "",
  coverOnly: false,
  allVersions: false,
  hideViewed: false,
  density: "comfortable",
  cols: 0,
  lang: "zh",
  sourceId: 0,
};

function snapshot(f: FeedFiltersApi): Draft {
  return {
    pref: f.pref,
    sort: f.sort,
    sortExplicit: f.sortExplicit,
    minSeeders: f.minSeeders,
    minSize: f.minSize,
    days: f.days,
    minYear: f.minYear,
    minRating: f.minRating,
    history: f.history,
    coverOnly: f.coverOnly,
    allVersions: f.allVersions,
    hideViewed: f.hideViewed,
    density: f.density,
    cols: f.cols,
    lang: f.lang,
    sourceId: f.sourceId,
  };
}

const DRAFT_KEYS = Object.keys(DRAFT_DEFAULTS) as (keyof Draft)[];

function draftPatch(draft: Draft): Partial<FeedState> {
  return {
    pref: draft.pref,
    sort: draft.sort,
    sortExplicit: draft.sortExplicit,
    seeders: draft.minSeeders,
    size: draft.minSize,
    days: draft.days,
    minYear: draft.minYear,
    minRating: draft.minRating,
    history: draft.history,
    cover: draft.coverOnly,
    allVer: draft.allVersions,
    viewed: draft.hideViewed,
    density: draft.density,
    cols: draft.cols,
    lang: draft.lang,
    src: draft.sourceId,
  };
}

const HISTORY_OPTIONS: { value: HistoryFilter; label: string }[] = [
  { value: "", label: HISTORY_LABELS[""] },
  { value: "in_qb", label: HISTORY_LABELS.in_qb },
  { value: "current", label: HISTORY_LABELS.current },
  { value: "other", label: HISTORY_LABELS.other },
  { value: "no_history", label: HISTORY_LABELS.no_history },
  { value: "unknown", label: HISTORY_LABELS.unknown },
  { value: "not_current", label: HISTORY_LABELS.not_current },
];

export type FeedToolbarProps = {
  filters: FeedFiltersApi;
  searchRef: RefObject<HTMLInputElement | null>;
  chips: ActiveFilter[];
  total: number;
  itemsCount: number;
  totalSize: number;
  isJavdb: boolean;
  sources: Source[];
  jdSources: Source[];
  jdMissing: SourcePreset[];
  facets: JavdbFacets | null;
  tagsOpen: boolean;
  setTagsOpen: (value: boolean | ((prev: boolean) => boolean)) => void;
  filtersOpen: boolean;
  setFiltersOpen: (value: boolean | ((prev: boolean) => boolean)) => void;
  narrow: boolean;
  showCats: boolean;
  leaves: Category[];
  allCount: number;
  filterOptions: FilterOption[];
  fetching: boolean;
  onPickSource: (next: number) => void;
  onAddJdPreset: (preset: SourcePreset) => void;
  onChooseCat: (id: string) => void;
  onPickFilter: (value: string) => void;
  onFetchCategory: () => void;
  onRefreshFeed: () => void;
  onOpenSourceHealth: () => void;
};

export function FeedToolbar(props: FeedToolbarProps) {
  const toast = useToast();
  const {
    filters: f, searchRef, chips, total, itemsCount, totalSize, isJavdb,
    sources, jdSources, jdMissing, facets, tagsOpen, setTagsOpen,
    filtersOpen, setFiltersOpen, narrow, showCats, leaves, allCount,
    filterOptions, fetching, onPickSource, onAddJdPreset, onChooseCat,
    onPickFilter, onFetchCategory, onRefreshFeed, onOpenSourceHealth,
  } = props;
  const sheetRef = useRef<HTMLDivElement>(null);
  const wasOpen = useRef(false);

  const committed = snapshot(f);
  const committedKey = JSON.stringify(committed);
  const [base, setBase] = useState<Draft>(() => snapshot(f));
  const [draft, setDraft] = useState<Draft>(() => snapshot(f));

  // 打开时从已应用状态初始化；打开期间已应用状态被外部改变（前进/后退、快速视图、
  // chip 移除）时：草稿未动就静默重新同步，草稿已动则给出明确冲突提示，不静默丢弃。
  useEffect(() => {
    if (!filtersOpen) {
      wasOpen.current = false;
      return;
    }
    const cur = snapshot(f);
    if (!wasOpen.current) {
      wasOpen.current = true;
      setBase(cur);
      setDraft(cur);
      return;
    }
    const baseKey = JSON.stringify(base);
    const draftKey = JSON.stringify(draft);
    if (committedKey !== baseKey && draftKey === baseKey) {
      setBase(cur);
      setDraft(cur);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [filtersOpen, committedKey]);

  const dirty = useMemo(
    () => DRAFT_KEYS.filter((key) => draft[key] !== base[key]),
    [draft, base],
  );
  const staleBase = filtersOpen && committedKey !== JSON.stringify(base);
  const dirtyCount = dirty.length;

  const patchDraft = (patch: Partial<Draft>) => setDraft((prev) => ({ ...prev, ...patch }));

  const cancel = () => setFiltersOpen(false);
  const apply = () => {
    const patch = draftPatch(draft);
    const sourceChanged = draft.sourceId !== f.sourceId;
    // 来源真的变化时复用 pickSource 的字段兼容/分类域语义；草稿切走再切回原来源
    // 不产生 source 差异，也不清任何字段；取消/关闭不会调用这里。
    if (sourceChanged) {
      Object.assign(patch, sourceCompatibilityPatch(draft.sourceId, sources, {
        currentSourceId: f.sourceId,
        currentCat: f.cat,
        categoryIds: leaves.length ? ["0_0", ...leaves.map((item) => item.id)] : undefined,
      }));
    } else if (!draftIsJavdb && draft.minRating === base.minRating) {
      // 同源非 JavDB 应用其它草稿时，不改写旧链接里遗留的无效 minRating；
      // 只有草稿显式改动评分（例如重置/清空）才随 patch 写回。
      delete patch.minRating;
    }
    applyFilterPatchAtomic(patch);
    setFiltersOpen(false);
    window.scrollTo({ top: 0 });
  };
  const resetDraft = () => {
    // 重置只恢复默认筛选值；排序回到隐式默认（按应用后的来源解析）。
    setDraft({ ...DRAFT_DEFAULTS, sourceId: draft.sourceId });
    toast("info", "已重置草稿，点「应用筛选」后生效");
  };
  const resync = () => {
    setBase(snapshot(f));
    setDraft(snapshot(f));
  };
  // 兼容旧写法：applyFilterPatch 来自 useFeedFilters，逐字段 setState 在同一事件里批处理。
  function applyFilterPatchAtomic(patch: Partial<FeedState>) {
    f.applyFilterPatch(patch);
  }

  useEffect(() => {
    if (!filtersOpen) return;
    const previous = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const focusables = () =>
      Array.from(
        sheetRef.current?.querySelectorAll<HTMLElement>(
          'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])',
        ) ?? [],
      ).filter((el) => el.offsetParent !== null);
    const first = focusables()[0];
    if (first) first.focus();
    else sheetRef.current?.focus();
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.stopPropagation();
        setFiltersOpen(false);
        return;
      }
      if (event.key !== "Tab") return;
      const list = focusables();
      if (!list.length) {
        event.preventDefault();
        return;
      }
      const head = list[0];
      const tail = list[list.length - 1];
      if (event.shiftKey && document.activeElement === head) {
        event.preventDefault();
        tail.focus();
      } else if (!event.shiftKey && document.activeElement === tail) {
        event.preventDefault();
        head.focus();
      }
    };
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("keydown", onKey);
      previous?.focus();
    };
  }, [filtersOpen, setFiltersOpen]);

  const {
    query, setQuery, setSort, minSize, setMinSize,
    sourceId, catFilter, cat, setCat, tag, setTag, minRating, setMinRating,
    feedFilters, applyFilterPatch, pref, setPref,
  } = f;

  // 主工具栏按已应用来源；筛选草稿按草稿来源解析，两者互不覆盖。
  const effectiveSort = effectiveFeedSort(f.sort, f.sortExplicit, isJavdb);
  const visibleSorts = SORTS.filter((item) => item.value !== "source_order" || isJavdb);
  const draftSource = draft.sourceId ? sources.find((item) => item.id === draft.sourceId) : undefined;
  const draftIsJavdb = draftSource?.kind === "javdb";
  const draftEffectiveSort = effectiveFeedSort(draft.sort, draft.sortExplicit, draftIsJavdb);
  const draftVisibleSorts = SORTS.filter((item) => item.value !== "source_order" || draftIsJavdb);

  const sourceOptions = useMemo(() => {
    const plain = sources.filter((s) => s.kind !== "javdb");
    const jd = jdSources;
    return { plain, jd };
  }, [sources, jdSources]);
  return (
    <>
      <div className="toolbar">
        <div className="search">
          <span className="search-icon">⌕</span>
          <input
            ref={searchRef}
            type="search"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="搜索标题 / infohash（按 / 聚焦）"
            aria-label="搜索标题或 infohash"
            enterKeyHint="search"
            spellCheck={false}
          />
          {query ? (
            <button className="icon-btn small" onClick={() => setQuery("")} aria-label="清空">
              ✕
            </button>
          ) : null}
        </div>

        <div className="view-seg" role="group" aria-label="主视图">
          {([
            ["preferred", "优选"],
            ["all", "全部"],
            ["excluded", "未入选"],
          ] as const).map(([value, label]) => (
            <button
              key={value}
              type="button"
              className={`view-seg-btn${pref === value ? " active" : ""}`}
              aria-pressed={pref === value}
              onClick={() => setPref(value)}
              title={
                value === "preferred"
                  ? "库内优选：1–10 GiB、有番号且来源证据无冲突；静态条件，不代表实时做种可发送"
                  : value === "all"
                    ? "全部种子（包含未入选）"
                    : "只看未入选库内优选的种子"
              }
            >
              {label}
            </button>
          ))}
        </div>

        <div className="toolbar-primary">
          <select
            value={effectiveSort}
            onChange={(event) => setSort(event.target.value)}
            aria-label="排序"
            title={SORT_HELP}
          >
            {visibleSorts.map((item) => (
              <option key={item.value} value={item.value}>
                {item.label}
              </option>
            ))}
          </select>
        </div>

        <button
          className={`ghost-btn filter-toggle${filtersOpen ? " active" : ""}`}
          onClick={() => setFiltersOpen((value) => !value)}
          aria-expanded={filtersOpen}
          aria-controls="filter-sheet"
        >
          筛选{chips.length ? ` · ${chips.length}` : ""}
        </button>

        <button
          className="ghost-btn source-health-toggle"
          onClick={onOpenSourceHealth}
          aria-haspopup="dialog"
          title="查看每个订阅源的抓取状态、失败原因与安全重试"
        >
          采集源状态
        </button>

        <button
          className="icon-btn tool-icon"
          onClick={onRefreshFeed}
          title="抓取最新"
          aria-label="抓取最新"
        >
          ⟳
        </button>
        <button
          className="icon-btn tool-icon"
          title="复制当前筛选的分享链接"
          aria-label="复制当前筛选链接"
          onClick={async () => {
            try {
              await navigator.clipboard.writeText(feedShareUrl(feedFilters));
              toast("ok", "链接已复制，打开就是当前筛选");
            } catch {
              toast("err", "复制失败，可以直接复制地址栏");
            }
          }}
        >
          ⧉
        </button>

        {total > 0 ? (
          <span className="toolbar-summary muted small" title="列表按原始番号组折叠；已加载条目合计">
            当前原始分组 {total} · 已加载 {itemsCount} 条（{bytes(totalSize)}）
          </span>
        ) : null}

        {filtersOpen ? (
          <>
            <button
              type="button"
              className="filter-backdrop"
              aria-label="关闭筛选"
              onClick={cancel}
            />
            <div
              className="filter-sheet"
              id="filter-sheet"
              role="dialog"
              aria-modal="true"
              aria-label="筛选工作台"
              ref={sheetRef}
              tabIndex={-1}
            >
              <header className="filter-sheet-head">
                <strong>筛选工作台</strong>
                <span className="filter-dirty" role="status">
                  {dirtyCount ? `已修改 ${dirtyCount} 项` : "尚未修改"}
                </span>
                <button className="icon-btn" aria-label="关闭" onClick={cancel}>
                  ✕
                </button>
              </header>

              <div className="filter-body">
                {staleBase && dirtyCount ? (
                  <div className="filter-stale" role="status">
                    已应用的筛选在别处发生了变化，当前草稿基于旧状态。
                    <button type="button" className="ghost-btn small" onClick={resync}>
                      重新同步
                    </button>
                  </div>
                ) : null}

                <section className="filter-group" aria-label="浏览">
                  <h4 className="filter-group-title">浏览</h4>
                  <div className="filter-grid">
                    <label>
                      <span>视图</span>
                      <select
                        value={draft.pref}
                        onChange={(event) => patchDraft({ pref: event.target.value as Draft["pref"] })}
                        title="优选只依据静态体积/番号/来源证据；不代表实时做种可发送"
                      >
                        <option value="preferred">优选 1–10 GiB</option>
                        <option value="all">全部种子</option>
                        <option value="excluded">未入选</option>
                      </select>
                    </label>

                    <label>
                      <span>排序</span>
                      <select
                        value={draftEffectiveSort}
                        onChange={(event) => patchDraft({ sort: event.target.value, sortExplicit: true })}
                        title={SORT_HELP}
                      >
                        {draftVisibleSorts.map((item) => (
                          <option key={item.value} value={item.value}>
                            {item.label}
                          </option>
                        ))}
                      </select>
                    </label>

                    <label>
                      <span>做种数</span>
                      <select
                        value={draft.minSeeders}
                        onChange={(event) => patchDraft({ minSeeders: Number(event.target.value) })}
                      >
                        <option value={0}>全部做种</option>
                        <option value={1}>≥ 1 做种</option>
                        <option value={5}>≥ 5 做种</option>
                        <option value={10}>≥ 10 做种</option>
                        <option value={20}>≥ 20 做种</option>
                      </select>
                    </label>

                    <label>
                      <span>体积</span>
                      <select
                        value={draft.minSize}
                        onChange={(event) => patchDraft({ minSize: Number(event.target.value) })}
                      >
                        {SIZES.map((item) => (
                          <option key={item.value} value={item.value}>
                            {item.label}
                          </option>
                        ))}
                      </select>
                    </label>

                    <label>
                      <span>时间范围</span>
                      <select
                        value={draft.days}
                        onChange={(event) => patchDraft({ days: Number(event.target.value) })}
                        title="按有效时间筛选：date 口径为有效来源时间优先（种子发布或 JavBus 分享），缺失或冲突回退首次发现；published 只按已确认的有效来源时间（种子发布或 JavBus 分享）；first_seen 只按首次发现"
                      >
                        {DAYS.map((item) => (
                          <option key={item.value} value={item.value}>
                            {item.label}
                          </option>
                        ))}
                      </select>
                    </label>

                    <label>
                      <span>年份</span>
                      <select
                        value={draft.minYear}
                        onChange={(event) => patchDraft({ minYear: Number(event.target.value) })}
                        title="按发售年份过滤：JavDB 的『站点最新』里会混进被补种的老片"
                      >
                        <option value={0}>全部年份</option>
                        <option value={2026}>2026 年后</option>
                        <option value={2025}>2025 年后</option>
                        <option value={2024}>2024 年后</option>
                        <option value={2022}>2022 年后</option>
                      </select>
                    </label>
                  </div>
                </section>

                {draft.pref === "preferred" && draft.minSize >= 10 * 1024 ** 3 ? (
                  <div className="filter-conflict" role="status">
                    草稿里「优选」只包含 1–10 GiB（10 GiB 不含），与「≥ 10 GiB」体积筛选冲突，应用后结果为空。
                    <button type="button" className="ghost-btn small" onClick={() => patchDraft({ minSize: 0 })}>
                      清除体积筛选
                    </button>
                  </div>
                ) : null}

                <section className="filter-group" aria-label="下载记录">
                  <h4 className="filter-group-title">下载记录</h4>
                  <div className="filter-grid filter-grid-history">
                    <label>
                      <span>下载记录</span>
                      <select
                        value={draft.history}
                        onChange={(event) => patchDraft({ history: event.target.value as HistoryFilter })}
                        title="历史只认已验证的番号组与精确 hash；身份歧义与仅台账会单独标出"
                      >
                        {HISTORY_OPTIONS.map((item) => (
                          <option key={item.value} value={item.value}>
                            {item.label}
                          </option>
                        ))}
                      </select>
                    </label>
                  </div>
                  <p className="filter-hint">
                    「当前版本曾添加」只看这个精确 hash 的发送记录；「其他版本历史」看同一已验证番号组里的其它 hash；
                    「未知 / 待核实」是仅有台账或身份歧义、无法归到具体 hash 的记录。qB 读取失败不会当作没有记录。
                  </p>
                </section>

                <section className="filter-group" aria-label="来源与作品属性">
                  <h4 className="filter-group-title">来源 / 作品属性</h4>
                  <div className="filter-grid">
                    <label>
                      <span>来源</span>
                      <select
                        value={draft.sourceId}
                        onChange={(event) => patchDraft({ sourceId: Number(event.target.value) })}
                        title="在应用筛选时一起提交，不会立即改变列表"
                      >
                        <option value={0}>全部来源</option>
                        {sourceOptions.plain.map((item) => (
                          <option key={item.id} value={item.id}>
                            {item.name}
                          </option>
                        ))}
                        {sourceOptions.jd.length ? (
                          <optgroup label="JavDB">
                            {sourceOptions.jd.map((item) => (
                              <option key={item.id} value={item.id}>
                                {item.name}
                              </option>
                            ))}
                          </optgroup>
                        ) : null}
                      </select>
                    </label>

                    <label title={draftIsJavdb ? "按 JavDB 观众评分筛选" : "评分只来自 JavDB 来源；当前草稿来源没有评分证据"}>
                      <span>评分{draftIsJavdb ? "" : "（不可用）"}</span>
                      <select
                        value={draftIsJavdb ? draft.minRating : 0}
                        disabled={!draftIsJavdb}
                        onChange={(event) => patchDraft({ minRating: Number(event.target.value) })}
                      >
                        <option value="0">全部</option>
                        <option value="4.5">★4.5 以上</option>
                        <option value="4">★4 以上</option>
                        <option value="3.5">★3.5 以上</option>
                        <option value="-1">未评分</option>
                      </select>
                    </label>
                  </div>
                  {!draftIsJavdb ? (
                    <p className="filter-hint">评分筛选只对 JavDB 来源可用：其它来源没有评分证据，不显示不代表被隐藏。</p>
                  ) : null}
                  {f.workProps.length ? (
                    <p className="filter-hint">
                      作品属性：{f.workProps.join(f.workPropMode === "any" ? " 或 " : " 且 ")}（从作品页点选，移除请用上方筛选 chip）
                    </p>
                  ) : null}
                </section>

                <section className="filter-group" aria-label="显示偏好">
                  <h4 className="filter-group-title">显示偏好</h4>
                  <div className="filter-grid">
                    <label>
                      <span>密度</span>
                      <select
                        value={draft.density}
                        onChange={(event) => patchDraft({ density: event.target.value as Draft["density"] })}
                      >
                        <option value="comfortable">舒适</option>
                        <option value="compact">紧凑</option>
                      </select>
                    </label>

                    <label>
                      <span>列数</span>
                      <select
                        value={narrow ? Math.min(draft.cols, 2) : draft.cols}
                        onChange={(event) => patchDraft({ cols: Number(event.target.value) })}
                        title={narrow ? "窄屏每行最多 2 张（1 列 = 封面最大）；桌面端保存的列数不会被覆盖" : "每行显示几张卡片（自动 = 按窗口宽度）"}
                      >
                        <option value={0}>自动</option>
                        {narrow ? (
                          <>
                            <option value={1}>1 列</option>
                            <option value={2}>2 列</option>
                          </>
                        ) : (
                          <>
                            <option value={4}>4 列</option>
                            <option value={5}>5 列</option>
                            <option value={6}>6 列</option>
                          </>
                        )}
                      </select>
                    </label>

                    <label>
                      <span>标题</span>
                      <select
                        value={draft.lang}
                        onChange={(event) => patchDraft({ lang: event.target.value as "zh" | "src" })}
                        title="中文标题来自源内译文；没有译文时显示原文"
                      >
                        <option value="zh">中文（无译文回退原文）</option>
                        <option value="src">只显示原文</option>
                      </select>
                    </label>
                  </div>
                  <div className="filter-checks">
                    <label className="check">
                      <input
                        type="checkbox"
                        checked={draft.coverOnly}
                        onChange={(event) => patchDraft({ coverOnly: event.target.checked })}
                      />
                      只看有封面
                    </label>
                    <label
                      className="check"
                      title="同一个番号的 4K / 中字 / 720p 各显示一张卡；默认按清晰度与当前可用性合并展示推荐版本，其余在详情里看「版本」"
                    >
                      <input
                        type="checkbox"
                        checked={draft.allVersions}
                        onChange={(event) => patchDraft({ allVersions: event.target.checked })}
                      />
                      所有版本
                    </label>
                    <label className="check" title="点开过详情页的种子，下次不再显示">
                      <input
                        type="checkbox"
                        checked={draft.hideViewed}
                        onChange={(event) => patchDraft({ hideViewed: event.target.checked })}
                      />
                      隐藏已浏览
                    </label>
                  </div>
                </section>

                <div className="filter-reset-row">
                  <button type="button" className="ghost-btn small" onClick={resetDraft}>
                    重置草稿
                  </button>
                  <span className="muted small">只重置本工作台的字段；应用后才生效</span>
                </div>
              </div>

              <footer className="filter-actions">
                <span className="filter-dirty-foot" role="status">
                  {dirtyCount ? `已修改 ${dirtyCount} 项` : "未修改"}
                </span>
                <button className="ghost-btn" onClick={cancel}>
                  取消
                </button>
                <button className="primary-btn" onClick={apply} disabled={!dirtyCount}>
                  应用筛选
                </button>
              </footer>
            </div>
          </>
        ) : null}
      </div>

      {pref === "preferred" && minSize >= 10 * 1024 ** 3 ? (
        <div className="filter-conflict" role="status">
          当前「优选」只包含 1–10 GiB（10 GiB 不含），与「≥ 10 GiB」体积筛选冲突，结果为空。
          <button className="ghost-btn small" onClick={() => setMinSize(0)}>
            清除体积筛选
          </button>
        </div>
      ) : null}

      {chips.length ? (
        <div className="filter-chips" aria-label="当前筛选">
          {f.workProps.length > 1 ? (
            <button
              type="button"
              className="filter-chip filter-chip-mode"
              onClick={() => applyFilterPatch({ workPropMode: f.workPropMode === "all" ? "any" : "all" })}
              title="作品属性筛选：同时满足全部属性，或满足任一属性；只查询本地已授权资料"
            >
              属性条件：{f.workPropMode === "all" ? "同时满足" : "任一满足"} ⇄
            </button>
          ) : null}
          {chips.map((chip) => (
            <button
              key={chip.key}
              type="button"
              className="filter-chip"
              onClick={() => applyFilterPatch(chip.patch)}
              aria-label={`移除筛选：${chip.label}`}
              title={`移除：${chip.label}`}
            >
              <span>{chip.label}</span>
              <span className="filter-chip-x" aria-hidden>
                ×
              </span>
            </button>
          ))}
          <button
            type="button"
            className="filter-clear"
            onClick={() => applyFilterPatch(clearFiltersPatch())}
          >
            清空筛选
          </button>
        </div>
      ) : null}

      {sources.length > 1 ? (
        <div className="src-bar" role="group" aria-label="订阅源">
          <span className="src-label">源</span>
          <button
            className={`src-chip${sourceId === 0 ? " active" : ""}`}
            onClick={() => onPickSource(0)}
            aria-pressed={sourceId === 0}
          >
            全部
            {total ? <span className="cat-count">{total}</span> : null}
          </button>
          {sources
            .filter((source) => source.kind !== "javdb")
            .map((source) => (
              <button
                key={source.id}
                className={`src-chip${sourceId === source.id ? " active" : ""}${source.enabled ? "" : " off"}`}
                onClick={() => onPickSource(source.id)}
                aria-pressed={sourceId === source.id}
                title={source.url}
              >
                {source.name}
                {source.count ? <span className="cat-count">{source.count}</span> : null}
              </button>
            ))}
          {jdSources.length ? (
            <button
              className={`src-chip${isJavdb ? " active" : ""}`}
              onClick={() => onPickSource(isJavdb ? sourceId : jdSources[0].id)}
              aria-pressed={isJavdb}
              title="JavDB：最新 / 榜单 / 标签页"
            >
              JavDB
            </button>
          ) : null}
          {isJavdb && (jdSources.length > 1 || jdMissing.length) ? (
            <label className="site-select" title="JavDB 站点">
              <span className="src-label">站点</span>
              <select
                value={String(sourceId)}
                onChange={(event) => {
                  const value = event.target.value;
                  if (value.startsWith("new:")) {
                    const preset = jdMissing.find((item) => item.key === value.slice(4));
                    if (preset) onAddJdPreset(preset);
                    return;
                  }
                  onPickSource(Number(value));
                }}
              >
                {jdSources.map((item) => (
                  <option key={item.id} value={item.id}>
                    {item.name.replace(/^JavDB\s*·\s*/, "")}
                    {item.count ? ` · ${item.count}` : ""}
                  </option>
                ))}
                {jdMissing.length ? (
                  <optgroup label="还没订阅">
                    {jdMissing.map((preset) => (
                      <option key={preset.key} value={`new:${preset.key}`}>
                        ＋ {preset.name.replace(/^JavDB\s*·\s*/, "")}
                      </option>
                    ))}
                  </optgroup>
                ) : null}
              </select>
            </label>
          ) : null}
          <label className="site-select rate-select" title="按 JavDB 观众评分筛选">
            <span className="src-label">评分</span>
            <select
              value={String(minRating)}
              onChange={(event) => {
                setMinRating(Number(event.target.value));
                window.scrollTo({ top: 0 });
              }}
            >
              <option value="0">全部</option>
              <option value="4.5">★4.5 以上</option>
              <option value="4">★4 以上</option>
              <option value="3.5">★3.5 以上</option>
              <option value="-1">未评分</option>
            </select>
          </label>
        </div>
      ) : null}

      {isJavdb ? (
        <div className="cat-wrap">
          <div className="cat-bar" role="group" aria-label="JavDB 分类">
            <button
              className={`cat-chip${!cat && !tag ? " active" : ""}`}
              onClick={() => {
                setCat("");
                setTag("");
                window.scrollTo({ top: 0 });
              }}
              aria-pressed={!cat && !tag}
            >
              全部
            </button>
            {(facets?.categories ?? []).filter((item) => JD_SCOPES.has(item.key ?? "")).map((item) => (
              <button
                key={item.key}
                className={`cat-chip${cat === item.key && !tag ? " active" : ""}`}
                onClick={() => {
                  setCat(cat === item.key ? "" : item.key ?? "");
                  setTag("");
                  window.scrollTo({ top: 0 });
                }}
                aria-pressed={cat === item.key && !tag}
                title={`JavDB ${item.label}`}
              >
                {item.label}
                <span className="cat-count">{item.count}</span>
              </button>
            ))}
            {(facets?.tags ?? []).slice(0, tagsOpen ? 200 : 30).map((item) => (
              <button
                key={item.tag}
                className={`cat-chip tag-chip${tag === item.tag ? " active" : ""}`}
                onClick={() => {
                  setTag(tag === item.tag ? "" : item.tag ?? "");
                  window.scrollTo({ top: 0 });
                }}
                aria-pressed={tag === item.tag}
                title={`标签：${item.tag}`}
              >
                #{item.tag}
                <span className="cat-count">{item.count}</span>
              </button>
            ))}
            {(facets?.tags?.length ?? 0) > 30 ? (
              <button
                className={`cat-chip add${tagsOpen ? " active" : ""}`}
                onClick={() => setTagsOpen((v) => !v)}
                title={`共 ${facets?.tags?.length ?? 0} 个标签`}
              >
                {tagsOpen ? "收起" : `更多标签 +${(facets?.tags?.length ?? 0) - 30}`}
              </button>
            ) : null}
          </div>
        </div>
      ) : showCats ? (
        <div className="cat-wrap">
          <div className="cat-bar" role="group" aria-label="分类">
            <button
              className={`cat-chip${cat === "" ? " active" : ""}`}
              onClick={() => onChooseCat("")}
              aria-pressed={cat === ""}
            >
              全部{allCount ? <span className="cat-count">{allCount}</span> : null}
            </button>
            {leaves.map((item) => (
              <button
                key={item.id}
                className={`cat-chip${cat === item.id ? " active" : ""}${item.count ? "" : " blank"}`}
                onClick={() => onChooseCat(item.id)}
                aria-pressed={cat === item.id}
                title={item.id}
              >
                {item.name}
                {item.count ? <span className="cat-count">{item.count}</span> : null}
              </button>
            ))}
          </div>
          <label className="cat-filter" title="点空分类去抓时用哪档过滤">
            <span>抓取过滤</span>
            <select value={catFilter} onChange={(event) => onPickFilter(event.target.value)}>
              {(filterOptions.length ? filterOptions : [{ id: "0", name: "No filter" }]).map((item) => (
                <option key={item.id} value={item.id} title={item.name}>
                  {item.name.split("（")[0]}
                </option>
              ))}
            </select>
            <button
              className="ghost-btn small"
              onClick={onFetchCategory}
              disabled={!cat || fetching}
              title="按上面这档过滤，把当前分类重新抓一轮（已有的不会重复入库）"
            >
              {fetching ? "抓取中…" : "抓一轮"}
            </button>
          </label>
        </div>
      ) : null}
    </>
  );
}

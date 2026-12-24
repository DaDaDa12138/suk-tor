import { useEffect, useRef, type RefObject } from "react";
import { bytes } from "../format";
import { feedShareUrl } from "../urlState";
import { useToast } from "../ui";
import type { ActiveFilter } from "../feedFilters";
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

const SORTS = [
  { value: "date", label: "最新发现（发现时间或可信发布时间）" },
  { value: "published", label: "可信发布时间（仅已确认）" },
  { value: "first_seen", label: "首次发现" },
  { value: "source_order", label: "源站顺序（仅当前来源已确认位次）" },
  { value: "added", label: "最近收录" },
  { value: "rating", label: "评分最高" },
  { value: "seeders", label: "做种最多" },
  { value: "leechers", label: "下载最多" },
  { value: "size", label: "体积最大" },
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
    query, setQuery, sort, setSort, minSeeders, setMinSeeders, coverOnly, setCoverOnly,
    history, setHistory, dl, setDl, density, setDensity, allVersions, setAllVersions, minYear, setMinYear,
    hideViewed, setHideViewed, cols, setCols, minSize, setMinSize, days, setDays,
    sourceId, catFilter, cat, setCat, tag, setTag, minRating, setMinRating,
    lang, setLang, feedFilters, applyFilterPatch, pref, setPref,
  } = f;

  // source_order 只表示「当前来源列表的位次」；混合视图里没有这个语义，
  // 不能借用全局 rank，所以这里直接隐藏并回到默认时间排序。
  const visibleSorts = SORTS.filter((item) => item.value !== "source_order" || isJavdb);
  useEffect(() => {
    if (!isJavdb && sort === "source_order") setSort("date");
  }, [isJavdb, sort, setSort]);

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
          <select value={sort} onChange={(event) => setSort(event.target.value)} aria-label="排序">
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
            onClick={() => setFiltersOpen(false)}
          />
          <div className="filter-sheet" id="filter-sheet" role="dialog" aria-modal="true" aria-label="更多筛选" ref={sheetRef} tabIndex={-1}>
            <header className="filter-sheet-head">
              <strong>更多筛选</strong>
              <button className="icon-btn" aria-label="关闭" onClick={() => setFiltersOpen(false)}>
                ✕
              </button>
            </header>

            <div className="filter-body">
            <div className="filter-grid">
              <label>
                <span>视图</span>
                <select
                  value={pref}
                  onChange={(event) => setPref(event.target.value as "preferred" | "all" | "excluded")}
                  title="优选只依据静态体积/番号/来源证据；不代表实时做种可发送"
                >
                  <option value="preferred">优选 1–10 GiB</option>
                  <option value="all">全部种子</option>
                  <option value="excluded">未入选</option>
                </select>
              </label>

              <label>
                <span>排序</span>
                <select value={sort} onChange={(event) => setSort(event.target.value)}>
                  {visibleSorts.map((item) => (
                    <option key={item.value} value={item.value}>
                      {item.label}
                    </option>
                  ))}
                </select>
              </label>

              <label>
                <span>做种数</span>
                <select value={minSeeders} onChange={(event) => setMinSeeders(Number(event.target.value))}>
                  <option value={0}>全部做种</option>
                  <option value={1}>≥ 1 做种</option>
                  <option value={5}>≥ 5 做种</option>
                  <option value={10}>≥ 10 做种</option>
                  <option value={20}>≥ 20 做种</option>
                </select>
              </label>

              <label>
                <span>体积</span>
                <select value={minSize} onChange={(event) => setMinSize(Number(event.target.value))}>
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
                  value={days}
                  onChange={(event) => setDays(Number(event.target.value))}
                  title="按有效时间筛选：可信发布时间优先，未确认时回退首次发现；时间证据冲突的条目不按发布时间匹配"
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
                  value={minYear}
                  onChange={(event) => setMinYear(Number(event.target.value))}
                  title="按发售年份过滤：JavDB 的『站点最新』里会混进被补种的老片"
                >
                  <option value={0}>全部年份</option>
                  <option value={2026}>2026 年后</option>
                  <option value={2025}>2025 年后</option>
                  <option value={2024}>2024 年后</option>
                  <option value={2022}>2022 年后</option>
                </select>
              </label>

              <label>
                <span>密度</span>
                <select value={density} onChange={(event) => setDensity(event.target.value as typeof density)}>
                  <option value="comfortable">舒适</option>
                  <option value="compact">紧凑</option>
                </select>
              </label>

              <label>
                <span>列数</span>
                <select
                  value={narrow ? Math.min(cols, 2) : cols}
                  onChange={(event) => setCols(Number(event.target.value))}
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
            </div>

            <div className="filter-checks">
              <label className="check">
                <input type="checkbox" checked={coverOnly} onChange={(event) => setCoverOnly(event.target.checked)} />
                只看有封面
              </label>

              <label>
                <span>历史</span>
                <select
                  value={history}
                  onChange={(event) => setHistory(event.target.value as typeof history)}
                  title="历史基于已下载番号台账和精确 hash；qB 当前任务只读，读取失败时不会当作没有任务"
                >
                  <option value="">全部</option>
                  <option value="no_history">未有该番号历史</option>
                  <option value="same_code_new">同番号新版本</option>
                  <option value="in_qb">当前 qB 中（只读）</option>
                </select>
              </label>

              <label>
                <span>下载历史</span>
                <select
                  value={dl}
                  onChange={(event) => setDl(event.target.value as typeof dl)}
                  title="隐藏精确已发送只按同一 hash 的下载记录；隐藏有同番号历史按已验证的番号组，歧义组不会被误合并"
                >
                  <option value="">显示全部</option>
                  <option value="exact">隐藏精确已发送</option>
                  <option value="history">隐藏有同番号历史</option>
                </select>
              </label>

              <label
                className="check"
                title="同一个番号的 4K / 中字 / 720p 各显示一张卡；默认按清晰度与当前可用性合并展示推荐版本，其余在详情里看「版本」"
              >
                <input
                  type="checkbox"
                  checked={allVersions}
                  onChange={(event) => setAllVersions(event.target.checked)}
                />
                所有版本
              </label>

              <label className="check" title="点开过详情页的种子，下次不再显示">
                <input
                  type="checkbox"
                  checked={hideViewed}
                  onChange={(event) => setHideViewed(event.target.checked)}
                />
                隐藏已浏览
              </label>
            </div>
            </div>

            <div className="filter-actions">
              <button
                className="ghost-btn"
                title={lang === "zh" ? "当前显示中文标题（鼠标悬停可看原文）" : "当前只显示原文标题"}
                onClick={() => setLang(lang === "zh" ? "src" : "zh")}
              >
                {lang === "zh" ? "标题：中文" : "标题：原文"}
              </button>
              <button className="ghost-btn" onClick={onRefreshFeed}>
                抓取最新
              </button>
              <button
                className="ghost-btn"
                title="复制当前筛选的分享链接"
                onClick={async () => {
                  try {
                    await navigator.clipboard.writeText(feedShareUrl(feedFilters));
                    toast("ok", "链接已复制，打开就是当前筛选");
                  } catch {
                    toast("err", "复制失败，可以直接复制地址栏");
                  }
                }}
              >
                复制链接
              </button>
              <button
                className="ghost-btn"
                onClick={() => {
                  applyFilterPatch({
                    q: "", sort: "date", seeders: 0, size: 0, days: 0, minYear: 0, minRating: 0,
                    cover: false, src: 0, cat: "", flt: "0", tag: "", allVer: false, showDl: true,
                    history: "", dl: "", viewed: false, pref: "preferred", workProps: [], workPropMode: "all",
                  });
                  toast("ok", "已清除筛选");
                }}
              >
                清除
              </button>
              <button className="primary-btn" onClick={() => setFiltersOpen(false)}>
                应用筛选
              </button>
            </div>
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
            onClick={() =>
              applyFilterPatch({
                sort: "date",
                seeders: 0,
                size: 0,
                days: 0,
                minYear: 0,
                minRating: 0,
                cover: false,
                src: 0,
                cat: "",
                tag: "",
                allVer: false,
                showDl: true,
                history: "",
                viewed: false,
                pref: "preferred",
              })
            }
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

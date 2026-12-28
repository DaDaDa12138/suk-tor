import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { ToastHost } from "../ui";
import { FeedToolbar } from "./FeedToolbar";
import { activeFilters } from "../feedFilters";
import { FEED_DEFAULTS, type FeedState } from "../urlState";
import type { FeedFiltersApi } from "../hooks/useFeedFilters";
import type { Category, FilterOption, Source } from "../types";

const SOURCES: Source[] = [
  { id: 11, name: "JavDB 合成源", kind: "javdb", enabled: true, url: "https://synthetic.invalid/javdb", default_category: null, last_run: null, last_count: null, last_error: null },
  { id: 21, name: "JavBus 合成源", kind: "javbus", enabled: true, url: "https://synthetic.invalid/javbus", default_category: null, last_run: null, last_count: null, last_error: null },
  { id: 23, name: "Sukebei 合成源", kind: "nyaa", enabled: true, url: "https://synthetic.invalid/sukebei", default_category: null, last_run: null, last_count: null, last_error: null },
  { id: 24, name: "Sukebei 二号源", kind: "nyaa", enabled: true, url: "https://synthetic.invalid/sukebei2", default_category: null, last_run: null, last_count: null, last_error: null },
];

const NYAA_CATEGORIES: Category[] = [
  { id: "1_0", name: "Art", parent: null, depth: 0, label: "Art", count: 0 },
  { id: "1_1", name: "Anime", parent: "1_0", depth: 1, label: "Art · Anime", count: 0 },
  { id: "2_0", name: "Real Life", parent: null, depth: 0, label: "Real Life", count: 0 },
  { id: "2_2", name: "Videos", parent: "2_0", depth: 1, label: "Real Life · Videos", count: 1 },
];

const FILTER_OPTIONS: FilterOption[] = [
  { id: "0", name: "No filter（含搬运/重制）" },
  { id: "1", name: "No remakes（排除重制）" },
  { id: "2", name: "Trusted only（只信得过的发布者）" },
];

function fakeFilters(state: FeedState, applyFilterPatch = vi.fn()): FeedFiltersApi {
  return {
    query: state.q,
    setQuery: vi.fn(),
    debounced: state.q.trim(),
    sort: state.sort,
    sortExplicit: state.sortExplicit,
    setSort: vi.fn(),
    minSeeders: state.seeders,
    setMinSeeders: vi.fn(),
    coverOnly: state.cover,
    setCoverOnly: vi.fn(),
    showDownloaded: state.showDl,
    setShowDownloaded: vi.fn(),
    history: state.history,
    setHistory: vi.fn(),
    density: state.density,
    setDensity: vi.fn(),
    allVersions: state.allVer,
    setAllVersions: vi.fn(),
    minYear: state.minYear,
    setMinYear: vi.fn(),
    hideViewed: state.viewed,
    setHideViewed: vi.fn(),
    cols: state.cols,
    setCols: vi.fn(),
    minSize: state.size,
    setMinSize: vi.fn(),
    days: state.days,
    setDays: vi.fn(),
    sourceId: state.src,
    setSourceId: vi.fn(),
    catFilter: state.flt || "0",
    setCatFilter: vi.fn(),
    cat: state.cat,
    setCat: vi.fn(),
    tag: state.tag,
    setTag: vi.fn(),
    minRating: state.minRating,
    setMinRating: vi.fn(),
    lang: state.lang as "zh" | "src",
    setLang: vi.fn(),
    pref: state.pref,
    setPref: vi.fn(),
    watch: state.watch,
    setWatch: vi.fn(),
    workProps: state.workProps,
    setWorkProps: vi.fn(),
    workPropMode: state.workPropMode,
    setWorkPropMode: vi.fn(),
    feedFilters: state,
    applyFilterPatch,
  };
}

function renderToolbar(state: FeedState, opts: { filtersOpen?: boolean; leaves?: Category[] } = {}) {
  const applyFilterPatch = vi.fn((_patch: Partial<FeedState>) => undefined);
  const setFiltersOpen = vi.fn();
  const filters = fakeFilters(state, applyFilterPatch);
  const leaves = opts.leaves ?? [];
  const jdSources = SOURCES.filter((item) => item.kind === "javdb");
  const chips = activeFilters(
    state,
    {
      source: SOURCES.find((item) => item.id === state.src)?.name,
      filter: FILTER_OPTIONS.find((item) => item.id === (state.flt || "0"))?.name?.split("（")[0],
    },
    state.sort,
  );
  render(
    <ToastHost>
      <FeedToolbar
        filters={filters}
        searchRef={{ current: null }}
        chips={chips}
        total={0}
        itemsCount={0}
        totalSize={0}
        isJavdb={state.src === 11}
        sources={SOURCES}
        jdSources={jdSources}
        jdMissing={[]}
        facets={null}
        tagsOpen={false}
        setTagsOpen={vi.fn()}
        filtersOpen={opts.filtersOpen ?? false}
        setFiltersOpen={setFiltersOpen}
        narrow={false}
        showCats={false}
        leaves={leaves}
        allCount={leaves.reduce((sum, item) => sum + (item.depth === 1 ? item.count : 0), 0)}
        filterOptions={FILTER_OPTIONS}
        fetching={false}
        onPickSource={vi.fn()}
        onAddJdPreset={vi.fn()}
        onChooseCat={vi.fn()}
        onPickFilter={vi.fn()}
        onFetchCategory={vi.fn()}
        onRefreshFeed={vi.fn()}
        onOpenSourceHealth={vi.fn()}
      />
    </ToastHost>,
  );
  return { applyFilterPatch, setFiltersOpen };
}

function openSheet() {
  return screen.getByRole("dialog", { name: "筛选工作台" });
}

describe("FeedToolbar 筛选工作台来源联动", () => {
  it("草稿来源切到 JavDB 立即启用评分，切回非 JavDB 立即禁用并清空显示值", () => {
    renderToolbar({ ...FEED_DEFAULTS, src: 21, minRating: 0 }, { filtersOpen: true });
    const sheet = openSheet();
    const sourceSelect = within(sheet).getByLabelText("来源");
    const rating = () => within(sheet).getByLabelText(/评分/) as HTMLSelectElement;
    expect(rating().disabled).toBe(true);
    expect(rating().value).toBe("0");

    fireEvent.change(sourceSelect, { target: { value: "11" } });
    expect(rating().disabled).toBe(false);
    expect(within(sheet).getByText("评分")).toBeTruthy();

    fireEvent.change(rating(), { target: { value: "4.5" } });
    expect(rating().value).toBe("4.5");

    fireEvent.change(sourceSelect, { target: { value: "23" } });
    expect(rating().disabled).toBe(true);
    expect(rating().value).toBe("0");
    expect(within(sheet).getByText("评分（不可用）")).toBeTruthy();
  });

  it("草稿切走再切回原来源不产生差异，取消不落地", () => {
    const state = { ...FEED_DEFAULTS, src: 11, minRating: 4.5 };
    const { applyFilterPatch, setFiltersOpen } = renderToolbar(state, { filtersOpen: true });
    const sheet = openSheet();
    const sourceSelect = within(sheet).getByLabelText("来源");
    const rating = () => within(sheet).getByLabelText(/评分/) as HTMLSelectElement;
    expect(rating().value).toBe("4.5");

    fireEvent.change(sourceSelect, { target: { value: 23 } });
    expect(rating().disabled).toBe(true);
    expect(rating().value).toBe("0");

    fireEvent.change(sourceSelect, { target: { value: "11" } });
    expect(rating().disabled).toBe(false);
    expect(rating().value).toBe("4.5");
    expect(within(sheet).getByRole("button", { name: "应用筛选" })).toBeDisabled();

    fireEvent.change(sourceSelect, { target: { value: "23" } });
    fireEvent.click(within(sheet).getByRole("button", { name: "取消" }));
    expect(applyFilterPatch).not.toHaveBeenCalled();
    expect(setFiltersOpen).toHaveBeenCalledWith(false);
  });

  it("应用换源清理旧来源 cat/tag/minRating，同时保留搜索词与显示偏好", () => {
    const state = {
      ...FEED_DEFAULTS,
      q: "needle",
      src: 23,
      cat: "2_2",
      tag: "keep",
      minRating: 4.5,
      density: "compact" as const,
      cols: 5,
      lang: "src",
    };
    const { applyFilterPatch } = renderToolbar(state, { filtersOpen: true });
    const sheet = openSheet();
    fireEvent.change(within(sheet).getByLabelText("来源"), { target: { value: "21" } });
    fireEvent.click(within(sheet).getByRole("button", { name: "应用筛选" }));
    expect(applyFilterPatch).toHaveBeenCalledTimes(1);
    const patch = applyFilterPatch.mock.calls[0][0];
    expect(patch).toMatchObject({
      src: 21,
      cat: "",
      tag: "",
      minRating: 0,
      density: "compact",
      cols: 5,
      lang: "src",
    });
    expect(patch).not.toHaveProperty("q");
  });

  it("切到 JavDB 并选评分后应用：清 cat/tag，保留新评分", () => {
    const state = { ...FEED_DEFAULTS, src: 23, cat: "2_2", tag: "keep", minRating: 0 };
    const { applyFilterPatch } = renderToolbar(state, { filtersOpen: true, leaves: NYAA_CATEGORIES });
    const sheet = openSheet();
    fireEvent.change(within(sheet).getByLabelText("来源"), { target: { value: "11" } });
    fireEvent.change(within(sheet).getByLabelText(/评分/), { target: { value: "4.5" } });
    fireEvent.click(within(sheet).getByRole("button", { name: "应用筛选" }));
    expect(applyFilterPatch.mock.calls[0][0]).toMatchObject({
      src: 11,
      cat: "",
      tag: "",
      minRating: 4.5,
    });
  });

  it("JavDB→Nyaa 清掉 ranking；Nyaa 兼容来源保留有效 2_2 分类", () => {
    const jd = renderToolbar(
      { ...FEED_DEFAULTS, src: 11, cat: "ranking" },
      { filtersOpen: true, leaves: NYAA_CATEGORIES },
    );
    let sheet = openSheet();
    fireEvent.change(within(sheet).getByLabelText("来源"), { target: { value: "23" } });
    fireEvent.click(within(sheet).getByRole("button", { name: "应用筛选" }));
    expect(jd.applyFilterPatch.mock.calls[0][0]).toMatchObject({ src: 23, cat: "", tag: "" });

    cleanup();
    const nyaa = renderToolbar(
      { ...FEED_DEFAULTS, src: 23, cat: "2_2" },
      { filtersOpen: true, leaves: NYAA_CATEGORIES },
    );
    sheet = openSheet();
    fireEvent.change(within(sheet).getByLabelText("来源"), { target: { value: "24" } });
    fireEvent.click(within(sheet).getByRole("button", { name: "应用筛选" }));
    expect(nyaa.applyFilterPatch.mock.calls[0][0]).toMatchObject({ src: 24, tag: "" });
    expect(nyaa.applyFilterPatch.mock.calls[0][0]).not.toHaveProperty("cat");
  });

  it("非 JavDB 同源应用其它草稿不改写旧链接 minRating；切回/取消不落地", () => {
    const state = { ...FEED_DEFAULTS, src: 21, minRating: 4.5 };
    const { applyFilterPatch, setFiltersOpen } = renderToolbar(state, { filtersOpen: true });
    let sheet = openSheet();
    const sourceSelect = within(sheet).getByLabelText("来源");
    fireEvent.change(sourceSelect, { target: { value: "23" } });
    fireEvent.change(sourceSelect, { target: { value: "21" } });
    expect(within(sheet).getByRole("button", { name: "应用筛选" })).toBeDisabled();
    expect(within(sheet).getByLabelText(/评分/)).toBeDisabled();
    expect((within(sheet).getByLabelText(/评分/) as HTMLSelectElement).value).toBe("0");

    fireEvent.change(within(sheet).getByLabelText("做种数"), { target: { value: "10" } });
    fireEvent.click(within(sheet).getByRole("button", { name: "取消" }));
    expect(applyFilterPatch).not.toHaveBeenCalled();
    expect(setFiltersOpen).toHaveBeenCalledWith(false);

    cleanup();
    const applied = renderToolbar(state, { filtersOpen: true });
    sheet = openSheet();
    fireEvent.change(within(sheet).getByLabelText("做种数"), { target: { value: "10" } });
    fireEvent.click(within(sheet).getByRole("button", { name: "应用筛选" }));
    expect(applied.applyFilterPatch.mock.calls[0][0]).toMatchObject({ src: 21, seeders: 10 });
    expect(applied.applyFilterPatch.mock.calls[0][0]).not.toHaveProperty("minRating");
  });

  it("同源非 JavDB 明确重置草稿才把旧 minRating 清为 0", () => {
    const { applyFilterPatch } = renderToolbar(
      { ...FEED_DEFAULTS, src: 21, minRating: 4.5 },
      { filtersOpen: true },
    );
    const sheet = openSheet();
    fireEvent.click(within(sheet).getByRole("button", { name: "重置草稿" }));
    fireEvent.click(within(sheet).getByRole("button", { name: "应用筛选" }));
    expect(applyFilterPatch.mock.calls[0][0]).toMatchObject({ src: 21, minRating: 0 });
  });
});

describe("FeedToolbar 完整清空筛选", () => {
  it("清空筛选包含 watch/flt/workProps/workPropMode，保留搜索词与显示偏好", () => {
    const state = {
      ...FEED_DEFAULTS,
      q: "needle",
      density: "compact" as const,
      cols: 5,
      lang: "src",
      pref: "all" as const,
      watch: true,
      flt: "1",
      workProps: ["genre:g1"],
      workPropMode: "any" as const,
    };
    const { applyFilterPatch } = renderToolbar(state);
    expect(screen.getByRole("button", { name: "移除筛选：只看关注" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "移除筛选：抓取过滤：No remakes" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "清空筛选" }));
    expect(applyFilterPatch).toHaveBeenCalledTimes(1);
    const patch = applyFilterPatch.mock.calls[0][0];
    expect(patch).toMatchObject({
      watch: false,
      flt: "",
      workProps: [],
      workPropMode: "all",
      pref: "preferred",
      sort: "date",
      sortExplicit: false,
      src: 0,
      cat: "",
      tag: "",
    });
    expect(patch).not.toHaveProperty("q");
    expect(patch).not.toHaveProperty("density");
    expect(patch).not.toHaveProperty("cols");
    expect(patch).not.toHaveProperty("lang");
  });
});

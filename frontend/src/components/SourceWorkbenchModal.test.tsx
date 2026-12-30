import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const sourceWorks = vi.fn();
const sourceWork = vi.fn();

vi.mock("../api", () => ({
  api: {
    sourceWorks: (...args: unknown[]) => sourceWorks(...args),
    sourceWork: (...args: unknown[]) => sourceWork(...args),
  },
}));

import { SourceWorkbenchModal } from "./SourceWorkbenchModal";

const FIELD_LABELS = {
  title: "标题", date: "发售日期", video_length: "时长", genres: "类型",
  similar_movies: "关联作品", gid_uc: "内部磁力索引", samples: "预览素材",
};

function listResponse(over: Record<string, unknown> = {}) {
  return {
    source_id: 14,
    total: 1,
    limit: 20,
    offset: 0,
    status: "",
    status_options: ["detail", "partial", "list_only", "backfill_partial"],
    status_labels: {
      detail: "详情资料齐全", partial: "仅部分详情", list_only: "仅列表资料",
      backfill_partial: "回填（仅旧资料）",
    },
    summary: {
      total: 3,
      by_status: { detail: 1, partial: 1, list_only: 1, backfill_partial: 0 },
      with_versions: 1,
      metadata_only: 2,
      filtered_total: 1,
    },
    field_labels: FIELD_LABELS,
    capabilities: [],
    items: [
      {
        source_id: 14, work_key: "SSIS-001", work_id: "SSIS-001", title: "示例作品",
        title_source: "detail", release_date: "2026-01-02", release_precision: "day",
        duration_min: 123, duration_status: "valid", cover_width: 800, cover_height: 538,
        cover_status: "reference_only", metadata_status: "detail", metadata_revision: 2,
        observed_at: 1800000000, properties: [], tags: [], similar: [], version_count: 1,
        metadata_only: false,
        fields: {
          title: { status: "valid", source: "javbus_api", reason: "", observed_at: 1800000000 },
        },
      },
    ],
    ...over,
  };
}

function listPage(prefix: string, offset = 0, total = 45) {
  const base = listResponse();
  return listResponse({
    offset, total,
    summary: { ...base.summary, total: 45, by_status: { detail: 30, list_only: 15 }, filtered_total: total },
    items: Array.from({ length: Math.min(20, total - offset) }, (_, i) => {
      const title = `${prefix}作品 ${offset + i + 1}`;
      return { ...base.items[0], title, work_key: title };
    }),
  });
}

function pendingList() {
  let resolve!: (value: ReturnType<typeof listResponse>) => void;
  let reject!: (error: Error) => void;
  const promise = new Promise<ReturnType<typeof listResponse>>((ok, fail) => {
    resolve = ok;
    reject = fail;
  });
  return { promise, resolve, reject };
}

function expectResultsHidden() {
  expect.soft(screen.queryAllByRole("listitem")).toHaveLength(0);
  expect.soft(screen.queryByText(/当前筛选/)?.textContent).toBeUndefined();
  expect.soft(screen.queryByText(/–.*共 .* 条/)?.textContent).toBeUndefined();
}

function detailResponse() {
  return {
    source_id: 14,
    work: {
      source_id: 14, work_key: "SSIS-001", work_id: "SSIS-001", title: "示例作品",
      title_source: "detail", release_date: "2026-01-02", release_precision: "day",
      duration_min: 123, duration_status: "valid", cover_width: 800, cover_height: 538,
      cover_status: "reference_only", metadata_status: "detail", metadata_revision: 2,
      observed_at: 1800000000, properties: [], tags: ["标签A"], similar: ["OTHER-002"],
      version_count: 1, metadata_only: false, fields: {},
    },
    fields: {
      title: { status: "valid", source: "javbus_api", reason: "", raw_value: "示例作品", observed_at: 1800000000, revision: 2, attempt_status: "valid", attempt_at: 1800000000, truncated: false },
      date: { status: "valid", source: "javbus_api", reason: "", raw_value: "2026-01-02", observed_at: 1800000000, revision: 2, attempt_status: "missing", attempt_at: 1800000500, truncated: false },
      genres: { status: "valid", source: "javbus_api", reason: "", raw_value: "2", observed_at: 1800000000, revision: 1, attempt_status: "valid", attempt_at: 1800000000, truncated: true },
      gid_uc: { status: "excluded", source: "javbus_api", reason: "仅用于本轮磁力请求，不持久化", raw_value: null, observed_at: 1800000000, revision: 1, attempt_status: "excluded", attempt_at: 1800000000, truncated: false },
    },
    versions: [
      { infohash: "b".repeat(40), first_at: 1800000000, last_at: 1800000100, title: "示例版本", version_title_raw: "SSIS-001-V1", size_bytes: 8 * 1024 ** 3, size_raw: "8GB", magnet_id: "m-1", is_hd: 1, has_subtitle: 0, version_tags: "HD", time_kind: "source_published", posted_at: 1800000000, has_local_item: true },
    ],
    as_of: 1800000100, data_version: 5, capabilities: [], field_labels: FIELD_LABELS,
    status_labels: { detail: "详情资料齐全" },
  };
}

function timedDetailResponse() {
  const ts = (iso: string) => Math.floor(Date.parse(iso) / 1000);
  const base = detailResponse();
  return {
    ...base,
    versions: [
      {
        infohash: "a".repeat(40),
        first_at: ts("2026-10-10T12:00:00+08:00"),
        last_at: ts("2026-10-10T12:01:00+08:00"),
        title: "可信时间版本",
        version_title_raw: "v-trusted",
        size_bytes: 4 * 1024 ** 3,
        size_raw: "4GB",
        magnet_id: "m1",
        is_hd: 1,
        has_subtitle: 0,
        version_tags: "HD",
        time_kind: "source_published",
        posted_at: ts("2026-10-06T10:30:00+08:00"),
        has_local_item: true,
      },
      {
        infohash: "b".repeat(40),
        first_at: ts("2026-10-15T08:00:00+08:00"),
        last_at: ts("2026-10-15T08:01:00+08:00"),
        title: "回退时间版本",
        version_title_raw: "v-fallback",
        size_bytes: 5 * 1024 ** 3,
        size_raw: "5GB",
        magnet_id: "m2",
        is_hd: 1,
        has_subtitle: 0,
        version_tags: "HD",
        time_kind: "first_seen",
        posted_at: ts("2026-10-16T00:00:00+08:00"),
        has_local_item: true,
      },
      {
        infohash: "c".repeat(40),
        first_at: Number.NaN,
        last_at: ts("2026-10-15T08:01:00+08:00"),
        title: "非法时间版本",
        version_title_raw: "v-invalid",
        size_bytes: 6 * 1024 ** 3,
        size_raw: "6GB",
        magnet_id: "m3",
        is_hd: 1,
        has_subtitle: 0,
        version_tags: "HD",
        time_kind: "source_published",
        posted_at: Number.POSITIVE_INFINITY,
        has_local_item: true,
      },
    ],
  };
}

function outOfDateRangeDetailResponse(kind: "first_at" | "posted_at") {
  const ts = (iso: string) => Math.floor(Date.parse(iso) / 1000);
  const base = timedDetailResponse();
  const validFirst = ts("2026-10-10T12:00:00+08:00");
  const validPosted = ts("2026-10-06T10:30:00+08:00");
  const outOfRange = 8_640_000_000_001;
  const firstInvalid = kind === "first_at";
  return {
    ...base,
    versions: [
      {
        ...base.versions[0],
        infohash: "d".repeat(40),
        title: firstInvalid ? "first_at 超界版本" : "posted_at 超界版本",
        version_title_raw: firstInvalid ? "v-first-over" : "v-posted-over",
        first_at: firstInvalid ? outOfRange : validFirst,
        posted_at: firstInvalid ? validPosted : outOfRange,
        magnet_id: firstInvalid ? "m-first" : "m-posted",
        size_bytes: 4 * 1024 ** 3,
        size_raw: "4GB",
        has_subtitle: firstInvalid ? 0 : 1,
      },
      {
        ...base.versions[0],
        infohash: "f".repeat(40),
        title: "有效时间版本",
        version_title_raw: "v-valid",
        first_at: validFirst,
        posted_at: validPosted,
        magnet_id: "m-valid",
        size_bytes: 6 * 1024 ** 3,
        size_raw: "6GB",
      },
    ],
  };
}

describe("SourceWorkbenchModal", () => {
  beforeEach(() => {
    sourceWorks.mockReset();
    sourceWork.mockReset();
  });
  afterEach(() => {
    cleanup();
    vi.useRealTimers();
  });

  it("列出作品与状态统计，打开详情并展开字段证据", async () => {
    sourceWorks.mockResolvedValue(listResponse());
    sourceWork.mockResolvedValue(detailResponse());
    render(<SourceWorkbenchModal sourceId={14} sourceName="JavBus 正式源" onClose={() => {}} />);
    await waitFor(() => expect(screen.getByText("示例作品")).toBeTruthy());
    expect(screen.getByText(/本来源作品 3 条/)).toBeTruthy();
    expect(screen.getByText(/有版本 1/)).toBeTruthy();
    expect(screen.getByRole("button", { name: /详情资料齐全 1/ })).toBeTruthy();
    // list call is source scoped and local-only
    expect(sourceWorks.mock.calls[0][0]).toBe(14);
    expect(sourceWorks.mock.calls[0][1]).toMatchObject({ limit: 20, offset: 0 });

    await userEvent.click(screen.getByRole("button", { name: /示例作品/ }));
    await waitFor(() => expect(screen.getByText("查看资料为何不完整")).toBeTruthy());
    expect(screen.getByText("本地版本 1")).toBeTruthy();
    await userEvent.click(screen.getByText("查看资料为何不完整"));
    expect(screen.getByText("仅用于本轮磁力请求，不持久化")).toBeTruthy();
    expect(screen.getAllByText("缺失").length).toBeGreaterThan(0); // attempt_status missing on date
    expect(screen.getAllByText("策略排除").length).toBeGreaterThan(0);
    expect(screen.getByText(/列表被截断/)).toBeTruthy();
    expect(screen.getAllByText("发售日期").length).toBeGreaterThan(0);
    expect(screen.getByText("示例版本")).toBeTruthy();
  });

  it("按状态筛选会带 status 参数并展示空态与清空筛选", async () => {
    sourceWorks.mockResolvedValue(listResponse());
    sourceWorks.mockResolvedValueOnce(listResponse());
    sourceWorks.mockResolvedValueOnce(listResponse({ items: [], total: 0, status: "list_only" }));
    render(<SourceWorkbenchModal sourceId={14} onClose={() => {}} />);
    await waitFor(() => expect(screen.getByText("示例作品")).toBeTruthy());
    await userEvent.click(screen.getByRole("button", { name: /仅列表资料 1/ }));
    await waitFor(() => expect(sourceWorks).toHaveBeenCalledTimes(2));
    expect(sourceWorks.mock.calls[1][1]).toMatchObject({ status: "list_only", offset: 0 });
    await waitFor(() => expect(screen.getByText("没有符合条件的作品资料。")).toBeTruthy());
    await userEvent.click(screen.getByRole("button", { name: "清空筛选" }));
    await waitFor(() => expect(sourceWorks).toHaveBeenCalledTimes(3));
    expect(sourceWorks.mock.calls[2][1]).toMatchObject({ status: undefined, q: "" });
  });

  it("读取失败可重试；取消时给出已取消与清空筛选", async () => {
    const abortError = Object.assign(new Error("已取消本次请求"), { code: "cancelled" });
    sourceWorks.mockRejectedValueOnce(new Error("后端 502"));
    sourceWorks.mockResolvedValueOnce(listResponse());
    render(<SourceWorkbenchModal sourceId={14} onClose={() => {}} />);
    await waitFor(() => expect(screen.getByText("后端 502")).toBeTruthy());
    await userEvent.click(screen.getByRole("button", { name: "重试" }));
    await waitFor(() => expect(screen.getByText("示例作品")).toBeTruthy());

    cleanup();
    sourceWorks.mockReset();
    sourceWorks.mockRejectedValueOnce(abortError);
    render(<SourceWorkbenchModal sourceId={14} onClose={() => {}} />);
    await waitFor(() => expect(screen.getByText("已取消本次读取")).toBeTruthy());
  });

  it("翻页等待和失败时隐藏旧列表、统计与页码，按失败页重试后可返回上一页", async () => {
    const page = pendingList();
    sourceWorks.mockResolvedValueOnce(listPage("原"))
      .mockReturnValueOnce(page.promise)
      .mockResolvedValueOnce(listPage("原", 20))
      .mockResolvedValueOnce(listPage("原"));
    render(<SourceWorkbenchModal sourceId={14} onClose={() => {}} />);
    expect(await screen.findByText("1–20 / 共 45 条")).toBeInTheDocument();
    await userEvent.click(screen.getByText("下一页"));
    expectResultsHidden();
    await act(async () => page.reject(new Error("第 2 页失败")));
    expect(screen.getByRole("alert")).toHaveTextContent("第 2 页失败");
    expectResultsHidden();
    await userEvent.click(screen.getByText("重试"));
    expect(sourceWorks.mock.calls[1][1]).toEqual({ q: "", status: undefined, limit: 20, offset: 20 });
    expect(sourceWorks.mock.calls[2].slice(0, 2)).toEqual(sourceWorks.mock.calls[1].slice(0, 2));
    expect(await screen.findByText("原作品 21")).toBeInTheDocument();
    expect(screen.getByText("21–40 / 共 45 条")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).toBeNull();
    await userEvent.click(screen.getByText("上一页"));
    expect(await screen.findByText("原作品 1")).toBeInTheDocument();
    expect(screen.getByText("1–20 / 共 45 条")).toBeInTheDocument();
  });

  it("第二页切换状态只请求新筛选第一页，失败后隐藏旧结果，重试恢复新筛选统计", async () => {
    const filter = pendingList();
    sourceWorks.mockResolvedValueOnce(listPage("原"))
      .mockResolvedValueOnce(listPage("原", 20))
      .mockReturnValue(filter.promise);
    render(<SourceWorkbenchModal sourceId={14} onClose={() => {}} />);
    await userEvent.click(await screen.findByText("下一页"));
    expect(await screen.findByText("原作品 21")).toBeInTheDocument();
    await userEvent.click(screen.getByText("仅列表资料 15"));
    const params = { status: "list_only", offset: 0, limit: 20, q: "" };
    expect.soft(sourceWorks.mock.calls.slice(2).map(([, query]) => query)).toEqual([params]);
    expectResultsHidden();
    await act(async () => filter.reject(new Error("筛选请求失败")));
    expect(screen.getByRole("alert")).toHaveTextContent("筛选请求失败");
    expect(screen.getByText("仅列表资料 15")).toHaveAttribute("aria-pressed", "true");
    expectResultsHidden();
    sourceWorks.mockResolvedValueOnce(listPage("筛选", 0, 15));
    await userEvent.click(screen.getByText("重试"));
    expect(sourceWorks).toHaveBeenLastCalledWith(14, params, expect.anything());
    expect(await screen.findByText("筛选作品 1")).toBeInTheDocument();
    expect(screen.getByText(/当前筛选 15 条/)).toBeInTheDocument();
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.queryByText("下一页")).toBeNull();
  });

  it("第二页搜索保留 250ms 防抖，只从第一页查询；取消后原样重试搜索和状态", async () => {
    sourceWorks.mockResolvedValueOnce(listPage("原"))
      .mockResolvedValueOnce(listPage("原", 20))
      .mockResolvedValue(listPage("搜索", 0, 2));
    render(<SourceWorkbenchModal sourceId={14} onClose={() => {}} />);
    await userEvent.click(await screen.findByText("下一页"));
    expect(await screen.findByText("原作品 21")).toBeInTheDocument();
    vi.useFakeTimers();
    const input = screen.getByRole("searchbox");
    fireEvent.change(input, { target: { value: "ab" } });
    await act(() => vi.advanceTimersByTimeAsync(100));
    fireEvent.change(input, { target: { value: " abc " } });
    await act(() => vi.advanceTimersByTimeAsync(249));
    expect(sourceWorks).toHaveBeenCalledTimes(2);
    await act(() => vi.advanceTimersByTimeAsync(1));
    expect.soft(sourceWorks.mock.calls.slice(2).map(([, query]) => query)).toEqual([
      { q: "abc", status: undefined, limit: 20, offset: 0 },
    ]);
    expect(screen.getByText("搜索作品 1")).toBeInTheDocument();
    vi.useRealTimers();
    sourceWorks.mockImplementationOnce((_, __, { signal }) => new Promise((_, reject) => {
      signal.addEventListener("abort", () => reject({ code: "cancelled" }));
    }));
    await userEvent.click(screen.getByText("仅列表资料 15"));
    await userEvent.click(screen.getByText("取消"));
    expect(screen.getByRole("alert")).toHaveTextContent("已取消本次读取");
    expectResultsHidden();
    await userEvent.click(screen.getByText("重试"));
    expect(sourceWorks.mock.calls.slice(-2).map(([, query]) => query)).toEqual(
      Array(2).fill({ q: "abc", status: "list_only", limit: 20, offset: 0 }),
    );
    expect(await screen.findByText("搜索作品 1")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it.each(["空结果", "已取消"])("%s 时清空筛选立即只请求一次，首个请求不带旧搜索词", async (state) => {
    sourceWorks.mockResolvedValue(listPage("全部"));
    render(<SourceWorkbenchModal sourceId={14} onClose={() => {}} />);
    await userEvent.click(await screen.findByText("仅列表资料 15"));
    vi.useFakeTimers();
    if (state === "已取消") sourceWorks.mockRejectedValueOnce({ code: "cancelled" });
    else sourceWorks.mockResolvedValueOnce(listPage("搜索", 0, 0));
    const input = screen.getByRole("searchbox");
    fireEvent.change(input, { target: { value: "abc" } });
    await act(() => vi.advanceTimersByTimeAsync(250));
    expect(sourceWorks.mock.calls[2][1]).toMatchObject({ q: "abc", status: "list_only" });
    fireEvent.click(screen.getByText("清空筛选"));
    expect(input).toHaveValue("");
    expect(screen.getByText("全部 45")).toHaveAttribute("aria-pressed", "true");
    expect.soft(sourceWorks.mock.calls[3][1]).toEqual({ q: "", status: undefined, offset: 0, limit: 20 });
    await act(() => vi.advanceTimersByTimeAsync(300));
    expect(sourceWorks).toHaveBeenCalledTimes(4);
    expect(screen.getByText("全部作品 1")).toBeInTheDocument();
  });

  it("连续切换状态，旧响应乱序成功和迟到失败均不覆盖最新结果", async () => {
    const slow = pendingList();
    const failed = pendingList();
    sourceWorks.mockResolvedValueOnce(listPage("原"))
      .mockReturnValueOnce(slow.promise)
      .mockReturnValueOnce(failed.promise)
      .mockResolvedValueOnce(listPage("最新", 0, 15));
    render(<SourceWorkbenchModal sourceId={14} onClose={() => {}} />);
    await userEvent.click(await screen.findByText("详情资料齐全 30"));
    await userEvent.click(screen.getByText("全部 45"));
    await userEvent.click(screen.getByText("仅列表资料 15"));
    expect(await screen.findByText("最新作品 1")).toBeInTheDocument();
    await act(async () => slow.resolve(listPage("过期")));
    await act(async () => failed.reject(new Error("迟到错误")));
    expect(screen.getByText("最新作品 1")).toBeInTheDocument();
    expect(screen.getByText(/当前筛选 15 条/)).toBeInTheDocument();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("换来源等待和失败时不展示上一来源的列表或统计，重试只读新来源", async () => {
    const next = pendingList();
    sourceWorks.mockResolvedValueOnce(listPage("旧"))
      .mockReturnValueOnce(next.promise)
      .mockResolvedValueOnce(listResponse({ source_id: 23 }));
    const view = render(<SourceWorkbenchModal sourceId={14} onClose={() => {}} />);
    expect(await screen.findByText("旧作品 1")).toBeInTheDocument();
    view.rerender(<SourceWorkbenchModal sourceId={23} onClose={() => {}} />);
    expectResultsHidden();
    expect.soft(screen.queryByText("全部 45")?.textContent).toBeUndefined();
    await act(async () => next.reject(new Error("新来源读取失败")));
    expect(screen.getByRole("alert")).toHaveTextContent("新来源读取失败");
    expectResultsHidden();
    await userEvent.click(screen.getByText("重试"));
    expect(sourceWorks).toHaveBeenLastCalledWith(23, expect.objectContaining({ offset: 0 }), expect.anything());
    expect(await screen.findByText("示例作品")).toBeInTheDocument();
  });

  it("带初始作品打开时进入钻取视图，返回可回到列表", async () => {
    sourceWorks.mockResolvedValue(listResponse());
    sourceWork.mockResolvedValue(detailResponse());
    render(
      <SourceWorkbenchModal sourceId={14} initialWorkKey="SSIS-001" onClose={() => {}} />,
    );
    await waitFor(() => expect(screen.getByText("查看资料为何不完整")).toBeTruthy());
    expect(sourceWork).toHaveBeenCalledWith(14, "SSIS-001", expect.anything());
    expect(screen.getByRole("button", { name: "← 返回作品列表" })).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "← 返回作品列表" }));
    await waitFor(() => expect(document.querySelector(".wk-grid.is-detail")).toBeNull());
    const list = document.querySelector(".wk-list") as HTMLElement;
    expect(within(list).getByText("示例作品")).toBeTruthy();
  });

  it("JavBus 版本时间标为分享，首次收录不冒充发布时间；回退和非法时间显示未确认", async () => {
    sourceWorks.mockResolvedValue(listResponse());
    sourceWork.mockResolvedValue(timedDetailResponse());
    render(
      <SourceWorkbenchModal
        sourceId={14}
        sourceName="JavBus 合成源"
        sourceKind="javbus"
        initialWorkKey="SSIS-001"
        onClose={() => {}}
      />,
    );
    await waitFor(() => expect(screen.getByText("可信时间版本")).toBeTruthy());
    const section = screen.getByText("本地版本记录").closest(".wk-section") as HTMLElement;
    const lines = [...section.querySelectorAll(".wk-version-meta")].map((el) => el.textContent ?? "");
    expect(lines[0]).toContain("本来源首次收录 2026-10-10 12:00:00");
    expect(lines[0]).toContain("JavBus 分享时间 2026-10-06 10:30:00");
    expect(lines[0]).not.toContain("来源发布时间");
    expect(lines[1]).toContain("来源时间未确认");
    expect(lines[1]).not.toContain("2026-10-16 00:00:00");
    expect(lines[2]).toContain("本来源首次收录未记录");
    expect(lines[2]).toContain("来源时间未确认");
    expect(lines[2]).not.toContain("Invalid Date");
  });

  it("已知其它来源显示来源发布时间，未知来源类型保持中性来源时间", async () => {
    sourceWorks.mockResolvedValue(listResponse());
    sourceWork.mockResolvedValue(timedDetailResponse());
    const view = render(
      <SourceWorkbenchModal
        sourceId={23}
        sourceName="Nyaa 合成源"
        sourceKind="nyaa"
        initialWorkKey="SSIS-001"
        onClose={() => {}}
      />,
    );
    await waitFor(() => expect(screen.getByText("可信时间版本")).toBeTruthy());
    let section = screen.getByText("本地版本记录").closest(".wk-section") as HTMLElement;
    let lines = [...section.querySelectorAll(".wk-version-meta")].map((el) => el.textContent ?? "");
    expect(lines[0]).toContain("来源发布时间 2026-10-06 10:30:00");
    expect(lines[0]).not.toContain("JavBus 分享");

    view.rerender(
      <SourceWorkbenchModal
        sourceId={99}
        sourceName="未知类型源"
        sourceKind="custom"
        initialWorkKey="SSIS-001"
        onClose={() => {}}
      />,
    );
    await waitFor(() => expect(screen.getByText("可信时间版本")).toBeTruthy());
    section = screen.getByText("本地版本记录").closest(".wk-section") as HTMLElement;
    lines = [...section.querySelectorAll(".wk-version-meta")].map((el) => el.textContent ?? "");
    expect(lines[0]).toMatch(/来源时间 2026-10-06 10:30:00/);
    expect(lines[0]).not.toMatch(/来源发布时间|JavBus 分享/);
    expect(lines[1]).toContain("来源时间未确认");
  });

  it("切源后迟到的旧来源详情响应不会套到新来源", async () => {
    let resolveOld: (value: unknown) => void = () => undefined;
    let resolveNew: (value: unknown) => void = () => undefined;
    sourceWorks.mockResolvedValue(listResponse());
    sourceWork.mockReset()
      .mockImplementationOnce(() => new Promise((resolve) => { resolveOld = resolve; }))
      .mockImplementationOnce(() => new Promise((resolve) => { resolveNew = resolve; }));
    const view = render(
      <SourceWorkbenchModal
        sourceId={14}
        sourceKind="javbus"
        initialWorkKey="OLD-001"
        onClose={() => {}}
      />,
    );
    await waitFor(() => expect(sourceWork).toHaveBeenCalledTimes(1));
    view.rerender(
      <SourceWorkbenchModal
        key={23}
        sourceId={23}
        sourceKind="nyaa"
        initialWorkKey="NEW-001"
        onClose={() => {}}
      />,
    );
    await waitFor(() => expect(sourceWork).toHaveBeenCalledTimes(2));
    await act(async () => {
      resolveNew({
        ...timedDetailResponse(),
        versions: [{ ...timedDetailResponse().versions[0], title: "新来源版本" }],
      });
    });
    expect(await screen.findByText("新来源版本")).toBeTruthy();
    expect(screen.getByText("本地版本记录").closest(".wk-section")?.textContent).toContain("来源发布时间");
    expect(screen.getByText("本地版本记录").closest(".wk-section")?.textContent).not.toContain("JavBus 分享时间");

    await act(async () => {
      resolveOld({
        ...timedDetailResponse(),
        versions: [{ ...timedDetailResponse().versions[0], title: "旧来源迟到版本" }],
      });
      await Promise.resolve();
    });
    expect(screen.queryByText("旧来源迟到版本")).toBeNull();
    expect(screen.getByText("本地版本记录").closest(".wk-section")?.textContent).not.toContain("JavBus 分享时间");
  });

  it("first_at 为 8640000000001 秒超 Date 范围时显示首次收录未记录，同行有效分享时间与其它版本保留", async () => {
    sourceWorks.mockResolvedValue(listResponse());
    sourceWork.mockResolvedValue(outOfDateRangeDetailResponse("first_at"));
    render(
      <SourceWorkbenchModal
        sourceId={14}
        sourceName="JavBus 合成源"
        sourceKind="javbus"
        initialWorkKey="SSIS-001"
        onClose={() => {}}
      />,
    );
    await waitFor(() => expect(screen.getByText("first_at 超界版本")).toBeTruthy());
    const section = screen.getByText("本地版本记录").closest(".wk-section") as HTMLElement;
    const lines = [...section.querySelectorAll(".wk-version-meta")].map((el) => el.textContent ?? "");
    expect(lines[0]).toContain("本来源首次收录未记录");
    expect(lines[0]).toContain("JavBus 分享时间 2026-10-06 10:30:00");
    expect(lines[0]).toContain("4.0 GiB");
    expect(lines[0]).toContain("m-first");
    expect(lines[0]).toContain("HD");
    expect(lines[0]).toContain("无字幕");
    expect(lines[0]).not.toContain("Invalid Date");
    expect(lines[1]).toContain("本来源首次收录 2026-10-10 12:00:00");
    expect(lines[1]).toContain("JavBus 分享时间 2026-10-06 10:30:00");
    expect(lines[1]).toContain("6.0 GiB");
  });

  it("source_published posted_at 为 8640000000001 秒超 Date 范围时显示来源时间未确认，同行有效首次收录与其它版本保留", async () => {
    sourceWorks.mockResolvedValue(listResponse());
    sourceWork.mockResolvedValue(outOfDateRangeDetailResponse("posted_at"));
    render(
      <SourceWorkbenchModal
        sourceId={14}
        sourceName="JavBus 合成源"
        sourceKind="javbus"
        initialWorkKey="SSIS-001"
        onClose={() => {}}
      />,
    );
    await waitFor(() => expect(screen.getByText("posted_at 超界版本")).toBeTruthy());
    const section = screen.getByText("本地版本记录").closest(".wk-section") as HTMLElement;
    const lines = [...section.querySelectorAll(".wk-version-meta")].map((el) => el.textContent ?? "");
    expect(lines[0]).toContain("本来源首次收录 2026-10-10 12:00:00");
    expect(lines[0]).toContain("来源时间未确认");
    expect(lines[0]).toContain("4.0 GiB");
    expect(lines[0]).toContain("m-posted");
    expect(lines[0]).toContain("HD");
    expect(lines[0]).toContain("有字幕");
    expect(lines[0]).not.toContain("Invalid Date");
    expect(lines[1]).toContain("本来源首次收录 2026-10-10 12:00:00");
    expect(lines[1]).toContain("JavBus 分享时间 2026-10-06 10:30:00");
    expect(lines[1]).toContain("6.0 GiB");
  });

  it("切换作品等待期间隐藏旧作品详情，返回后只显示新作品", async () => {
    const user = userEvent.setup();
    const workOf = (key: string, title: string) => ({
      ...listResponse().items[0],
      work_key: key,
      work_id: key,
      title,
    });
    const detailOf = (key: string, title: string) => ({
      ...detailResponse(),
      work_key: key,
      work: { ...detailResponse().work, work_key: key, work_id: key, title },
    });
    sourceWorks.mockResolvedValue(listResponse({
      items: [workOf("WORK-A", "作品 A"), workOf("WORK-B", "作品 B")],
    }));
    let resolveB: (value: unknown) => void = () => undefined;
    sourceWork
      .mockResolvedValueOnce(detailOf("WORK-A", "作品 A"))
      .mockImplementationOnce(() => new Promise((resolve) => { resolveB = resolve; }));
    render(
      <SourceWorkbenchModal sourceId={14} initialWorkKey="WORK-A" onClose={() => {}} />,
    );
    await screen.findByText("作品 A", { selector: ".wk-detail-head h3" });
    const section = () => screen.getByRole("region", { name: "作品资料详情" });

    await user.click(screen.getByRole("button", { name: /作品 B/ }));
    await waitFor(() => expect(sourceWork).toHaveBeenCalledTimes(2));
    expect(section().textContent).not.toContain("作品 A");
    expect(within(section()).getByText("读取作品详情…")).toBeInTheDocument();

    await act(async () => {
      resolveB(detailOf("WORK-B", "作品 B"));
      await Promise.resolve();
    });
    expect(await screen.findByText("作品 B", { selector: ".wk-detail-head h3" })).toBeInTheDocument();
  });

  it("旧作品迟到成功与快速切换失败都不显示旧作品资料", async () => {
    const user = userEvent.setup();
    const workOf = (key: string, title: string) => ({
      ...listResponse().items[0],
      work_key: key,
      work_id: key,
      title,
    });
    const detailOf = (key: string, title: string) => ({
      ...detailResponse(),
      work_key: key,
      work: { ...detailResponse().work, work_key: key, work_id: key, title },
    });
    sourceWorks.mockResolvedValue(listResponse({
      items: [workOf("WORK-A", "作品 A"), workOf("WORK-B", "作品 B"), workOf("WORK-C", "作品 C")],
    }));
    let resolveA: (value: unknown) => void = () => undefined;
    let rejectC: (err: Error) => void = () => undefined;
    sourceWork
      .mockImplementationOnce(() => new Promise((resolve) => { resolveA = resolve; }))
      .mockResolvedValueOnce(detailOf("WORK-B", "作品 B"))
      .mockImplementationOnce(() => new Promise((_resolve, reject) => { rejectC = reject; }));
    render(
      <SourceWorkbenchModal sourceId={14} initialWorkKey="WORK-A" onClose={() => {}} />,
    );
    await waitFor(() => expect(sourceWork).toHaveBeenCalledTimes(1));
    await user.click(screen.getByRole("button", { name: /作品 B/ }));
    expect(await screen.findByText("作品 B", { selector: ".wk-detail-head h3" })).toBeInTheDocument();

    await act(async () => {
      resolveA(detailOf("WORK-A", "作品 A"));
      await Promise.resolve();
    });
    expect(screen.getByText("作品 B", { selector: ".wk-detail-head h3" })).toBeInTheDocument();
    expect(screen.queryByText("作品 A", { selector: ".wk-detail-head h3" })).toBeNull();

    await user.click(screen.getByRole("button", { name: /作品 C/ }));
    await waitFor(() => expect(sourceWork).toHaveBeenCalledTimes(3));
    await act(async () => {
      rejectC(new Error("C 加载失败"));
      await Promise.resolve();
    });
    expect(await screen.findByText("C 加载失败")).toBeInTheDocument();
    expect(screen.queryByText("作品 B", { selector: ".wk-detail-head h3" })).toBeNull();
    expect(screen.queryByText("作品 A", { selector: ".wk-detail-head h3" })).toBeNull();
  });
});

import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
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

describe("SourceWorkbenchModal", () => {
  beforeEach(() => {
    sourceWorks.mockReset();
    sourceWork.mockReset();
  });
  afterEach(() => cleanup());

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
});

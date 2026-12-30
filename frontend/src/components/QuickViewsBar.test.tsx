import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { Source } from "../types";
import { FEED_DEFAULTS } from "../urlState";
import { loadViews, saveViews } from "../quickViews";
import { QuickViewsBar } from "./QuickViewsBar";

const sources: Source[] = [
  { id: 1, name: "主源", kind: "javdb", enabled: true } as Source,
  { id: 2, name: "备用源", kind: "javdb", enabled: false } as Source,
];

beforeEach(() => {
  window.localStorage.clear();
});

describe("QuickViewsBar", () => {
  it("点击内置视图会应用它；手动改条件后显示「已调整」", async () => {
    const onApply = vi.fn();
    const { rerender } = render(
      <QuickViewsBar user="nick" filters={{ ...FEED_DEFAULTS }} discover={null} sources={sources} onApply={onApply} onNotify={() => {}} />,
    );
    await userEvent.click(screen.getByRole("button", { name: /只看关注/ }));
    expect(onApply).toHaveBeenCalledTimes(1);
    expect(onApply.mock.calls[0][0].filters.watch).toBe(true);
    rerender(
      <QuickViewsBar user="nick" filters={{ ...FEED_DEFAULTS, seeders: 3 }} discover={null} sources={sources} onApply={onApply} onNotify={() => {}} />,
    );
    expect(screen.getByText("已调整")).toBeTruthy();
  });

  it("保存当前筛选：名称校验、唯一、写入当前账户并在应用时返回完整条件", async () => {
    const onApply = vi.fn();
    const onNotify = vi.fn();
    const filters = { ...FEED_DEFAULTS, q: "SSIS", pref: "all" as const, seeders: 2, days: 7 };
    render(
      <QuickViewsBar user="nick" filters={filters} discover={null} sources={sources} onApply={onApply} onNotify={onNotify} />,
    );
    await userEvent.click(screen.getByRole("button", { name: "保存当前筛选" }));
    const dialog = screen.getByRole("dialog", { name: "保存快速视图" });
    await userEvent.click(within(dialog).getByRole("button", { name: "保存视图" }));
    expect(within(dialog).getByRole("alert").textContent).toMatch(/请填写视图名称/);

    await userEvent.type(within(dialog).getByRole("textbox"), "内置视图名");
    await userEvent.click(within(dialog).getByRole("button", { name: "保存视图" }));
    expect(loadViews("nick").map((v) => v.name)).toEqual(["内置视图名"]);
    expect(loadViews("other")).toEqual([]);

    await userEvent.click(screen.getByRole("button", { name: "保存当前筛选" }));
    const dialog2 = screen.getByRole("dialog", { name: "保存快速视图" });
    await userEvent.type(within(dialog2).getByRole("textbox"), "内置视图名");
    await userEvent.click(within(dialog2).getByRole("button", { name: "保存视图" }));
    expect(within(dialog2).getByRole("alert").textContent).toMatch(/同名/);
    await userEvent.click(within(dialog2).getByRole("button", { name: "取消" }));

    const chip = screen.getByRole("button", { name: /内置视图名/ });
    await userEvent.click(chip);
    expect(onApply.mock.calls[0][0].filters).toMatchObject({ q: "SSIS", pref: "all", seeders: 2, days: 7 });
  });

  it("来源已禁用时阻止应用并打开编辑让用户重选", async () => {
    const onApply = vi.fn();
    const onNotify = vi.fn();
    saveViews("nick", [{
      id: "v1", name: "禁用源视图", filters: { ...FEED_DEFAULTS, src: 2 }, discover: null, pinned: true,
    }]);
    render(
      <QuickViewsBar user="nick" filters={{ ...FEED_DEFAULTS }} discover={null} sources={sources} onApply={onApply} onNotify={onNotify} />,
    );
    await userEvent.click(screen.getByRole("button", { name: /禁用源视图/ }));
    expect(onApply).not.toHaveBeenCalled();
    expect(onNotify.mock.calls[0][0]).toMatch(/已禁用/);
    const dialog = screen.getByRole("dialog", { name: "编辑快速视图" });
    expect(within(dialog).getByRole("option", { name: /备用源（已禁用）/ })).toBeTruthy();
    await userEvent.selectOptions(within(dialog).getByRole("combobox"), "1");
    await userEvent.click(within(dialog).getByRole("button", { name: "保存修改" }));
    expect(loadViews("nick")[0].filters.src).toBe(1);
    // 当前激活的视图被修正后立即重新应用一次
    expect(onApply).toHaveBeenCalledTimes(1);
    expect(onApply.mock.calls[0][0].filters.src).toBe(1);
    await userEvent.click(screen.getByRole("button", { name: /禁用源视图/ }));
    expect(onApply).toHaveBeenCalledTimes(2);
    expect(onApply.mock.calls[1][0].filters.src).toBe(1);
  });

  it("管理面板支持重命名、置顶上限与删除", async () => {
    saveViews("nick", [1, 2, 3, 4].map((n) => ({
      id: "v" + n, name: "视图" + n, filters: { ...FEED_DEFAULTS }, discover: null, pinned: n <= 3,
    })));
    const onNotify = vi.fn();
    render(
      <QuickViewsBar user="nick" filters={{ ...FEED_DEFAULTS }} discover={null} sources={sources} onApply={() => {}} onNotify={onNotify} />,
    );
    await userEvent.click(screen.getByRole("button", { name: /管理（4）/ }));
    const dialog = screen.getByRole("dialog", { name: "管理快速视图" });
    const rows = within(dialog).getAllByRole("listitem");
    expect(rows.length).toBe(4);
    // 第 4 个未置顶：置顶超过 3 个被拒绝
    await userEvent.click(within(rows[3]).getByRole("button", { name: "置顶" }));
    expect(onNotify.mock.calls.at(-1)?.[0]).toMatch(/最多置顶 3 个/);
    expect(loadViews("nick")[3].pinned).toBe(false);

    const confirmSpy = vi.spyOn(window, "confirm").mockReturnValue(true);
    await userEvent.click(within(rows[0]).getByRole("button", { name: "删除" }));
    expect(loadViews("nick").map((v) => v.id)).toEqual(["v2", "v3", "v4"]);
    confirmSpy.mockRestore();
  });

  it("编辑快速视图切换来源时复用分类/评分兼容逻辑，不新增作品属性保存字段", async () => {
    const mixedSources: Source[] = [
      ...sources,
      { id: 3, name: "Nyaa 备用源", kind: "nyaa", enabled: true } as Source,
    ];
    saveViews("nick", [{
      id: "v-cross",
      name: "JavDB 条件",
      filters: { ...FEED_DEFAULTS, src: 1, cat: "censored", minRating: 4, tag: "keep-tag" },
      discover: null,
      pinned: false,
    }]);
    const onApply = vi.fn();
    render(
      <QuickViewsBar
        user="nick"
        filters={{ ...FEED_DEFAULTS }}
        discover={null}
        sources={mixedSources}
        onApply={onApply}
        onNotify={() => {}}
      />,
    );
    await userEvent.click(screen.getByRole("button", { name: /管理（1）/ }));
    const manage = screen.getByRole("dialog", { name: "管理快速视图" });
    await userEvent.click(within(manage).getByRole("button", { name: "编辑" }));
    const edit = screen.getByRole("dialog", { name: "编辑快速视图" });
    await userEvent.selectOptions(within(edit).getByLabelText("来源"), "3");
    expect(within(edit).queryByText(/分类：censored/)).toBeNull();
    expect(within(edit).queryByText(/评分 ≥ 4/)).toBeNull();
    await userEvent.click(within(edit).getByRole("button", { name: "保存修改" }));

    const saved = loadViews("nick")[0];
    expect(saved.filters.src).toBe(3);
    expect(saved.filters.cat).toBe("");
    expect(saved.filters.minRating).toBe(0);
    expect(saved.filters.tag).toBe("");
    expect(saved.filters).not.toHaveProperty("workProps");
  });
});

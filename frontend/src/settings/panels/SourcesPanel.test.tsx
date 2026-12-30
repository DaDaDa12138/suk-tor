import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { SourcesPanel } from "./SourcesPanel";

const { sources, sourceHealth, updateSource } = vi.hoisted(() => ({
  sources: vi.fn(),
  sourceHealth: vi.fn(),
  updateSource: vi.fn(),
}));
vi.mock("../../api", () => ({
  api: {
    sources,
    sourceHealth,
    updateSource: (...args: unknown[]) => updateSource(...args),
    categories: async () => ({}),
    sourcePresets: async () => ({ items: [] }),
  },
}));
vi.mock("../../components/ExternalApiCandidate", () => ({ ExternalApiCandidatePanel: () => null }));

const javbus = { id: 1, kind: "javbus", name: "合成甲", enabled: true, url: "", last_count: 99 };
const rss = { ...javbus, id: 2, kind: "rss", name: "合成乙" };
const stats = { items_returned: 4, javbus_share_valid: 3, javbus_latest_share_ymd: 20260301 };
const round = { id: 13, at: Date.parse("2026-02-28T16:03:00Z") / 1000, ok: true, outcome: "ok_no_new", stats };
const health = { ...javbus, status: "ok", status_label: "正常", last_stats: stats, last_attempt_round: round, latest_round: round };

function renderPanel() {
  render(<SourcesPanel toast={vi.fn()} interval={600} delay={1} maxItems={50} workers={1} javdbInterval={3600}
    javdbMinYear={0} onInterval={vi.fn()} onDelay={vi.fn()} onMaxItems={vi.fn()} onWorkers={vi.fn()}
    onJavdbInterval={vi.fn()} onJavdbMinYear={vi.fn()} />);
}

describe("来源设置 JavBus 本轮最新分享日", () => {
  beforeEach(() => {
    sources.mockReset().mockResolvedValue({ items: [javbus, rss] });
    sourceHealth.mockReset().mockResolvedValue({ items: [health, { ...health, ...rss }] });
    updateSource.mockReset();
  });

  it("仅在 JavBus 行按最新轮次显示上海日期，刷新依次区分部分成功、失败、旧轮和真实零", async () => {
    const user = userEvent.setup();
    renderPanel();
    const row = await screen.findByRole("button", { name: /合成甲.*正常/ });
    expect(row).toHaveTextContent(/最新轮次 #13.*本轮最新分享日（上海） 2026-03-01 · 有效日期 3\/4/);
    expect(row).not.toHaveTextContent(/2026-03-01 \d\d:|全站同步|上游最新/);
    expect(screen.getByRole("button", { name: /合成乙/ })).not.toHaveTextContent(/分享日|有效日期|2026-03-01/);
    const cases = [
      [{ ok: false, outcome: "partial", stats: { items_returned: 2, javbus_share_valid: 1, javbus_latest_share_ymd: 20250131 } }, /2025-01-31 · 有效日期 1\/2.*部分成功.*已提交/],
      [{ ok: false, outcome: "failed" }, /失败，无结果/],
      [{ ok: false, outcome: "blocked" }, /被阻止，无结果/],
      [{ stats: { items_returned: 4, javbus_time_ok: 4 } }, /未记录/],
      [{ stats: { items_returned: 4, javbus_share_valid: 0 } }, /无有效日期 · 有效日期 0\/4/],
      [{ stats: { items_returned: 0, javbus_share_valid: 0 } }, /无版本 · 有效日期 0\/0/],
    ] as const;
    for (const [index, [change, expected]] of cases.entries()) {
      sourceHealth.mockResolvedValueOnce({ items: [{ ...health, latest_round: { ...round, ...change, id: 14 + index } }] });
      await user.click(screen.getByRole("button", { name: "刷新" }));
      expect(row).toHaveTextContent(`最新轮次 #${14 + index}`);
      expect(row).toHaveTextContent(expected);
      expect(row).not.toHaveTextContent(/2026-03-01|有效日期 3\/4/);
      if (index > 0) expect(row).not.toHaveTextContent(/2025-01-31|有效日期 1\/2/);
    }
    expect(sourceHealth).toHaveBeenCalledTimes(1 + cases.length);
  });

  it("非法自然日、未来日、非整数、矛盾或残缺计数均不展示日期和比例", async () => {
    const invalid = [
      ...[20250229, 20250431, 20250001, 20251200, 20251301, 20260302, 2025011, 20250101.1, "20250101", undefined]
        .map((javbus_latest_share_ymd) => ({ javbus_latest_share_ymd })),
      ...[-1, 0, 1.5, 5, "3", true, undefined].map((javbus_share_valid) => ({ javbus_share_valid })),
      ...[-1, 0, 4.5, "4", true, 2 ** 53, undefined].map((items_returned) => ({ items_returned })),
    ];
    sources.mockResolvedValue({ items: invalid.map((_, id) => ({ ...javbus, id: id + 1 })) });
    sourceHealth.mockResolvedValue({ items: invalid.map((change, id) => ({
      ...health, id: id + 1, latest_round: { ...round, stats: { ...stats, ...change } },
    })) });
    renderPanel();
    const rows = await screen.findAllByRole("button", { name: /合成甲.*正常/ });
    expect(rows).toHaveLength(invalid.length);
    for (const row of rows) {
      expect(row).toHaveTextContent("本轮最新分享日（上海） 未记录");
      expect(row).not.toHaveTextContent(/有效日期 \d|20\d\d-\d\d-\d\d/);
    }
  });

  it("快照过期、健康读取失败或乱序返回时不会把旧日期当作最新轮次", async () => {
    const user = userEvent.setup();
    renderPanel();
    const row = await screen.findByRole("button", { name: /合成甲.*正常/ });
    expect(row).toHaveTextContent("2026-03-01");
    const refresh = screen.getByRole("button", { name: "刷新" });
    sourceHealth.mockResolvedValueOnce({ stale: true, items: [health] });
    await user.click(refresh);
    expect(row).toHaveTextContent("最新轮次暂不可用");
    expect(row).not.toHaveTextContent("2026-03-01");
    let resolveOld!: (value: unknown) => void;
    sourceHealth.mockReturnValueOnce(new Promise((resolve) => { resolveOld = resolve; }));
    await user.click(refresh);
    sourceHealth.mockRejectedValueOnce(new Error("合成超时"));
    await user.click(refresh);
    await act(async () => { resolveOld({ items: [health] }); });
    expect(row).toHaveTextContent("最新轮次暂不可用");
    expect(row).not.toHaveTextContent("2026-03-01");
    await user.click(refresh);
    expect(row).toHaveTextContent("2026-03-01");
  });

  it("清空非 nyaa 来源关键词会删除 params.query 且保留其它参数", async () => {
    const user = userEvent.setup();
    const rssWithQuery = {
      ...rss,
      params: { query: "old-keyword", title_language: "original", custom: "keep" },
    };
    sources.mockResolvedValue({ items: [rssWithQuery] });
    sourceHealth.mockResolvedValue({ items: [] });
    updateSource.mockResolvedValue({ source: rssWithQuery });
    renderPanel();
    const row = (await screen.findByRole("button", { name: /合成乙/ })).closest(".source-row") as HTMLElement;
    await user.click(within(row).getByRole("button", { name: "编辑" }));
    const keyword = await screen.findByLabelText(/关键词/);
    await user.clear(keyword);
    await user.click(within(row).getByRole("button", { name: "保存修改" }));
    await waitFor(() => expect(updateSource).toHaveBeenCalledTimes(1));
    const payload = updateSource.mock.calls[0][1] as { params: Record<string, unknown> };
    expect(payload.params).not.toHaveProperty("query");
    expect(payload.params.custom).toBe("keep");
    expect(payload.params.title_language).toBe("original");
  });

  it("保存 nyaa 来源不新增或改写 query 参数", async () => {
    const user = userEvent.setup();
    const nyaaSource = {
      id: 3,
      kind: "nyaa",
      name: "Sukebei 合成",
      enabled: false,
      url: "https://sukebei.nyaa.si/?c=2_2&f=2",
      params: { title_language: "original", custom: "keep2" },
      last_count: null,
      last_error: null,
    };
    sources.mockResolvedValue({ items: [nyaaSource] });
    sourceHealth.mockResolvedValue({ items: [] });
    updateSource.mockResolvedValue({ source: nyaaSource });
    renderPanel();
    const row = (await screen.findByRole("button", { name: /Sukebei 合成/ })).closest(".source-row") as HTMLElement;
    await user.click(within(row).getByRole("button", { name: "编辑" }));
    await user.click(within(row).getByRole("button", { name: "保存修改" }));
    await waitFor(() => expect(updateSource).toHaveBeenCalledTimes(1));
    const payload = updateSource.mock.calls[0][1] as { params: Record<string, unknown> };
    expect(payload.params).not.toHaveProperty("query");
    expect(payload.params.custom).toBe("keep2");
    expect(payload.params.title_language).toBe("original");
  });
});

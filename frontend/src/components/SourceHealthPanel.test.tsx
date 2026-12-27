import { act, cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ToastHost } from "../ui";
import { dateTime } from "../format";
import type { SourceHealthItem, SourceHealthSnapshot, SourceRound } from "../types";

const sourceHealth = vi.fn();
const retrySource = vi.fn();
const sourceRounds = vi.fn();
const sourceRound = vi.fn();
const externalApiCandidate = vi.fn();
const sourceCoverage = vi.fn();
const sourceWorks = vi.fn();
const sourceWork = vi.fn();

vi.mock("../api", () => ({
  appPath: (search = "") => { const u = new URL(String(search || "").startsWith("?") ? String(search) : `?${search}`, document.baseURI); return `${u.pathname}${u.search}${u.hash}`; },
  api: {
    sourceHealth: (...args: unknown[]) => sourceHealth(...args),
    retrySource: (...args: unknown[]) => retrySource(...args),
    sourceRounds: (...args: unknown[]) => sourceRounds(...args),
    sourceRound: (...args: unknown[]) => sourceRound(...args),
    externalApiCandidate: (...args: unknown[]) => externalApiCandidate(...args),
    sourceCoverage: (...args: unknown[]) => sourceCoverage(...args),
    sourceWorks: (...args: unknown[]) => sourceWorks(...args),
    sourceWork: (...args: unknown[]) => sourceWork(...args),
  },
}));

import { SourceHealthPanel } from "./SourceHealthPanel";

const NOW = 1_800_000_000;

function item(over: Partial<SourceHealthItem>): SourceHealthItem {
  return {
    id: 1,
    name: "Nyaa 主源",
    kind: "nyaa",
    kind_label: "Nyaa",
    enabled: true,
    status: "ok_empty",
    status_label: "正常但无新结果",
    last_attempt_at: NOW,
    last_ok_at: NOW,
    last_result: "ok",
    last_count: 40,
    last_new: 0,
    last_error: null,
    last_advice: null,
    next_run_at: NOW + 600,
    rate_limit_remaining: 0,
    backoff_remaining: 0,
    retry_allowed: true,
    retry_reason: null,
    retry_after: 0,
    ...over,
  };
}

function snapshot(items: SourceHealthItem[]): SourceHealthSnapshot {
  const counts: Record<string, number> = {};
  for (const row of items) counts[row.status] = (counts[row.status] ?? 0) + 1;
  return {
    generated_at: NOW,
    items,
    summary: {
      total: items.length,
      enabled: items.filter((row) => row.enabled).length,
      healthy: (counts.ok ?? 0) + (counts.ok_empty ?? 0),
      attention: (counts.failed ?? 0) + (counts.rate_limited ?? 0) + (counts.unknown ?? 0)
        + (counts.partial ?? 0) + (counts.auth ?? 0) + (counts.metadata_only ?? 0),
      counts,
    },
    worker: {
      alive: true,
      tick_age: 12,
      last_run: NOW - 10,
      next_run_at: NOW + 600,
      backoff_remaining: 0,
      backoff_until: null,
      running_source_id: null,
      running_source_name: null,
      running_since: null,
      retrying: false,
      error: null,
    },
  };
}

const ROUND_LATEST: SourceRound = {
  id: 11,
  at: NOW - 30,
  ok: false,
  outcome: "blocked",
  outcome_label: "已停止 · 访问限制",
  stop_reason: "rate_limited",
  stop_reason_label: "被限流",
  stop_stage: "detail",
  stop_stage_label: "详情",
  reasons: [{ code: "rate_limited", label: "被限流（429）", count: 1 }],
  stats: {
    details_planned: 40, details_attempted: 1, detail_cache_hits: 0, details_unattempted: 39,
    details_success: 0, details_empty: 0, details_failed: 1,
    identity_matched: 0, identity_mismatched: 1, identity_unreadable: 1,
    identity_evidence_panel_label: 0, identity_evidence_title_prefix: 1,
    identity_evidence_canonical: 0, identity_evidence_structured_attribute: 0,
  },
};

const ROUND_OLDER: SourceRound = {
  id: 10,
  at: NOW - 900,
  ok: true,
  outcome: "ok_no_new",
  outcome_label: "成功 · 无新增",
  reasons: [],
  stats: {
    details_planned: 12, details_attempted: 4, detail_cache_hits: 2, details_unattempted: 6, details_success: 4, details_empty: 0, details_failed: 0,
    identity_matched: 4, identity_mismatched: 0, identity_unreadable: 0,
    identity_evidence_panel_label: 4, identity_evidence_title_prefix: 0,
  },
};

const ROUND_LEGACY: SourceRound = {
  id: 9,
  at: NOW - 1800,
  ok: false,
  stats: { details_planned: 40, details_attempted: 1, details_failed: 1, details_unattempted: 39 },
};

const base = snapshot([
  item({}),
  item({
    id: 2,
    name: "JavDB 有码",
    kind: "javdb",
    kind_label: "JavDB",
    status: "rate_limited",
    status_label: "被限流或退避",
    last_attempt_at: NOW - 30,
    last_ok_at: NOW - 3600,
    last_result: "failed",
    last_count: 0,
    last_new: 0,
    last_error: "429 Too Many Requests",
    last_advice: "请求过于频繁，请等待退避结束后再试。",
    rate_limit_remaining: 600,
    retry_allowed: false,
    retry_reason: "同站访问限制冷却中（被限流），约 600 秒后再试",
    retry_after: 600,
    latest_round_id: 11,
    evidence_quality: "recorded",
    outcome_label: "已停止 · 访问限制",
    stop_stage_label: "详情",
    stop_reason_label: "被限流",
    reasons: [{ code: "rate_limited", label: "被限流（429）", count: 1 }],
    last_valid_commit_at: NOW - 3600,
    next_allowed_at: NOW + 600,
    gate_remaining: 600,
  }),
  item({
    id: 3,
    name: "新订阅源",
    status: "never",
    status_label: "尚未运行",
    last_attempt_at: null,
    last_ok_at: null,
    last_result: null,
    last_count: null,
    last_new: null,
  }),
  item({
    id: 4,
    name: "已停用源",
    enabled: false,
    status: "disabled",
    status_label: "已禁用",
    last_attempt_at: NOW - 7200,
    last_ok_at: null,
    last_result: null,
    last_count: null,
    last_new: null,
    next_run_at: null,
    retry_allowed: false,
    retry_reason: "源已禁用，请先在设置页启用",
  }),
]);

function renderPanel() {
  return render(
    <ToastHost>
      <SourceHealthPanel onClose={() => undefined} />
    </ToastHost>,
  );
}

describe("SourceHealthPanel workbench", () => {
  beforeEach(() => {
    sourceHealth.mockReset().mockResolvedValue(base);
    retrySource.mockReset().mockResolvedValue({ ok: true });
    sourceRounds.mockReset().mockResolvedValue({ source_id: 2, total: 3, limit: 10, offset: 0, items: [ROUND_LATEST, ROUND_OLDER, ROUND_LEGACY] });
    sourceRound.mockReset().mockRejectedValue(new Error("not found"));
    externalApiCandidate.mockReset().mockResolvedValue({
      configured: false, summary_line: "外部 API：未配置", production_enabled: false, credential_set: false,
    });
    sourceWorks.mockReset().mockResolvedValue({ items: [], total: 0, limit: 50, offset: 0 });
    sourceCoverage.mockReset().mockResolvedValue({
      source_id: 1, relations: 0, distinct_hashes: 0, groups: 0, missing_torrents: 0, identity_issue: 0,
      size: { conflict: 0, unknown: 0, out_of_range: 0, in_range: 0 },
      time: { conflict: 0, trusted: 0, unknown: 0 },
      availability: { unknown: 0, known: 0 },
      views: { default: 0, total: 0, preferred: 0, excluded: 0, selected: 0 },
      filters: {},
    });
  });

  afterEach(() => {
    cleanup();
    vi.useRealTimers();
    Object.defineProperty(document, "visibilityState", { configurable: true, get: () => "visible" });
  });

  it("异常源排在前面，详情回答当前结果、阶段、原因与建议", async () => {
    renderPanel();
    expect(await screen.findByText("JavDB 有码")).toBeInTheDocument();
    const master = screen.getByRole("navigation", { name: "采集源列表" });
    const buttons = within(master).getAllByRole("button");
    expect(buttons[0]).toHaveTextContent("JavDB 有码");
    expect(buttons[1]).toHaveTextContent("新订阅源");
    expect(buttons[2]).toHaveTextContent("Nyaa 主源");
    expect(buttons[3]).toHaveTextContent("已停用源");

    const detail = await screen.findByRole("region", { name: "JavDB 有码 采集状态" });
    expect(within(detail).getByText("429 Too Many Requests")).toBeInTheDocument();
    expect(within(detail).getByText("请求过于频繁，请等待退避结束后再试。")).toBeInTheDocument();
    await waitFor(() => expect(detail.textContent).toContain("被限流（429） × 1"));
    expect(detail.textContent).toContain("建议下一步：");
    expect(detail.textContent).toContain("同站冷却剩余");
    const retryBtn = within(detail).getByRole("button", { name: "刷新" });
    expect(retryBtn).toBeDisabled();
    expect(retryBtn).toHaveAttribute("title", "同站访问限制冷却中（被限流），约 600 秒后再试");
    expect(detail.textContent).toContain("同站访问限制冷却中（被限流），约 600 秒后再试");
    await waitFor(() => expect(sourceRounds).toHaveBeenCalledWith(2, 10, 0, expect.anything()));
  });

  it("展示轮次守恒计数，缺失字段不当作 0", async () => {
    renderPanel();
    await screen.findByText("JavDB 有码");
    const detail = await screen.findByRole("region", { name: "JavDB 有码 采集状态" });
    await waitFor(() => expect(detail.textContent).toContain("计划 40"));
    expect(detail.textContent).toContain("= 已尝试 1");
    expect(detail.textContent).toContain("+ 缓存 0");
    expect(detail.textContent).toContain("+ 未尝试 39");
    expect(detail.textContent).toContain("= 已确认 0");
    expect(detail.textContent).toContain("+ 失败 1");
    expect(detail.textContent).not.toContain("计数不守恒");
    expect(detail.textContent).toContain("身份核验摘要");
    expect(detail.textContent).toContain("一致 0");
    expect(detail.textContent).toContain("不一致 1");
    expect(detail.textContent).toContain("无法确认 1");
    expect(detail.textContent).toContain("不会改用页面上的番号");
    expect(detail.textContent).toContain("这不是合法空结果");

    const user = userEvent.setup();
    await user.click(within(detail).getByRole("button", { name: /更早一轮/ }));
    expect(detail.textContent).toContain("查看历史轮次（非当前状态）");
    expect(detail.textContent).toContain("计划 12");
    expect(detail.textContent).toContain("一致 4");
    expect(detail.textContent).toContain("只有一致时才继续核验磁力并保存评分");
    await user.click(within(detail).getByRole("button", { name: /更早一轮/ }));
    expect(detail.textContent).toContain("计划 40");
    expect(detail.textContent).toContain("该轮未记录结构化原因");
    expect(detail.textContent).not.toContain("= 已确认 0");
    await user.click(within(detail).getByRole("button", { name: "返回最新" }));
    expect(detail.textContent).not.toContain("查看历史轮次（非当前状态）");
  });

  it("主视图展示来源覆盖及质量摘要：单位分开、缓存年龄与共享冷却", async () => {
    const user = userEvent.setup();
    const q = {
      units_note: "独立来源数、已知记录数与未知证据数是不同单位，不能相加",
      configured_sources: { total: 4, enabled: 3, disabled: 1, healthy: 2, attention: 1, same_site_groups: 2 },
      groups: [{ kind: "javdb", kind_label: "JavDB", total: 1, enabled: 1, healthy: 1, attention: 0, gate_reason: null, gate_label: null, gate_reason_label: null, gate_remaining: 0, gate_until: null, source_ids: [2] }],
      records: { available: true, basis: "local_db", known_records: 1234, known_records_7d: 12, known_relations: 5678, relation_events_7d: 34, window_days: 7, since: NOW - 604800 },
      unknown_evidence: { sum: 9, parts: { unknown_size: { sum: 4, participants: 2 }, unknown_time: { sum: 5, participants: 2 } }, note: "不同字段计数" },
      last_actual: { counts: { ok: 1, ok_empty: 2, rate_limited: 1 }, gate_blocked_sources: 0, note: "最近一次实际尝试" },
      shared_gates: [{ kind: "javdb", kind_label: "JavDB", total: 1, enabled: 1, healthy: 1, attention: 0, gate_reason: "rate_limited", gate_label: "被限流", gate_reason_label: "被限流", gate_remaining: 600, gate_until: NOW + 600, source_ids: [2] }],
      translation: { total: 100, complete: 80, ok: 70, not_needed: 10, pending: 12, stale: 0, failed: 3, giveup: 5, coverage_pct: 80, sources: 3, exceptions: 8, provider_rate_limited: false, provider_pause_remaining: 0 },
    };
    sourceHealth.mockResolvedValue({ ...base, cache: { ttl_sec: 10, age_sec: 3.2, ttl_remaining_sec: 6.8, hit: true, stale: false, refresh_requested: false, refresh_blocked: false, version: 1, data_as_of: NOW }, summary: { ...base.summary, quality: q } });
    renderPanel();
    const region = await screen.findByRole("region", { name: "来源覆盖及质量摘要" });
    expect(region.textContent).toContain("配置来源");
    expect(region.textContent).toContain("已知记录");
    expect(region.textContent).toContain("1,234");
    expect(region.textContent).not.toContain("未知证据");
    await user.click(within(region).getByRole("button", { name: /展开/ }));
    expect(region.textContent).toContain("未知证据");
    expect(region.textContent).toContain("标题翻译");
    expect(region.textContent).toContain("80");
    expect(region.textContent).toContain("近 7 天新记录 12");
    expect(region.textContent).toContain("同站共享冷却");
    expect(region.textContent).toContain("JavDB");
    expect(region.textContent).toContain("缓存 3.2s / 10s");
  });

  it("默认折叠质量摘要，点击状态芯片按同一口径定位来源", async () => {
    const user = userEvent.setup();
    const snap = snapshot([
      ...base.items,
      item({
        id: 5,
        name: "仅元数据源",
        status: "metadata_only",
        status_label: "仅元数据",
        last_result: "partial",
      }),
    ]);
    sourceHealth.mockResolvedValue(snap);
    renderPanel();
    const stats = await screen.findByLabelText("采集源状态汇总");
    const metadataChip = within(stats).getByRole("button", { name: /仅元数据 1/ });
    await user.click(metadataChip);
    const master = screen.getByRole("navigation", { name: "采集源列表" });
    await waitFor(() => expect(within(master).getAllByRole("button")).toHaveLength(1));
    expect(within(master).getByText("仅元数据源")).toBeInTheDocument();
  });

  it("旧轮次缺结构化原因时明确提示证据缺失", async () => {
    const legacySnap = snapshot([
      item({
        id: 2, name: "旧记录源", status: "failed", status_label: "失败", last_result: "failed",
        last_error: "JavDB 详情页全部失败（40/40）", last_attempt_at: NOW - 60, last_ok_at: null,
        latest_round_id: 9, evidence_quality: "missing", retry_allowed: true,
      }),
    ]);
    sourceHealth.mockResolvedValue(legacySnap);
    sourceRounds.mockResolvedValue({ source_id: 2, total: 1, limit: 10, offset: 0, items: [ROUND_LEGACY] });
    renderPanel();
    const detail = await screen.findByRole("region", { name: "旧记录源 采集状态" });
    expect(detail.textContent).toContain("缺少结构化原因/阶段（旧记录）");
    await waitFor(() => expect(detail.textContent).toContain("该轮未记录结构化原因"));
    expect(detail.textContent).toContain("未记录（旧轮次或本轮未进入详情身份校验）");
    expect(detail.textContent).toContain("身份核验摘要");
    expect(detail.textContent).not.toContain("被限流");
  });

  it("轮询刷新不重置已选中的历史轮次，历史过期时提示并回到最新", async () => {
    const user = userEvent.setup();
    renderPanel();
    const detail = await screen.findByRole("region", { name: "JavDB 有码 采集状态" });
    await waitFor(() => expect(detail.textContent).toContain("计划 40"));
    await user.click(within(detail).getByRole("button", { name: /更早一轮/ }));
    expect(detail.textContent).toContain("查看历史轮次（非当前状态）");

    // 后台轮询刷新（可见时触发）只拉状态，不重拉轮次，历史选择保持不变
    await act(async () => {
      document.dispatchEvent(new Event("visibilitychange"));
      await Promise.resolve(); await Promise.resolve(); await Promise.resolve();
    });
    await waitFor(() => expect(sourceHealth.mock.calls.length).toBeGreaterThanOrEqual(2));
    expect(screen.getByRole("region", { name: "JavDB 有码 采集状态" }).textContent).toContain("查看历史轮次（非当前状态）");

    // 手动刷新时轮次被清理：明确提示并回到最新
    sourceRounds.mockResolvedValue({ source_id: 2, total: 1, limit: 10, offset: 0, items: [ROUND_LATEST] });
    await user.click(screen.getByRole("button", { name: "刷新状态" }));
    await waitFor(() => expect(screen.getByRole("region", { name: "JavDB 有码 采集状态" }).textContent).toContain("所选历史轮次已过期或被清理"));
    expect(screen.getByRole("region", { name: "JavDB 有码 采集状态" }).textContent).not.toContain("查看历史轮次（非当前状态）");
  });

  it("立即检查只提交一次，受冷却/禁用的来源按钮保持禁用", async () => {
    const user = userEvent.setup();
    let release: (() => void) | null = null;
    retrySource.mockImplementation(() => new Promise((resolve) => { release = () => resolve({ ok: true }); }));
    const updated = snapshot([
      item({ id: 1 }),
      item({ ...base.items.find((x) => x.id === 2)!, retry_allowed: false }),
      item({ id: 3, name: "新订阅源", status: "ok", status_label: "正常", last_attempt_at: NOW + 5, last_ok_at: NOW + 5, last_new: 3, last_count: 43 }),
      base.items.find((x) => x.id === 4)!,
    ]);
    sourceHealth.mockResolvedValueOnce(base).mockResolvedValue(updated);
    sourceRounds.mockResolvedValue({ source_id: 3, total: 0, limit: 10, offset: 0, items: [] });
    renderPanel();
    await screen.findByText("JavDB 有码");

    const disabledDetail = await screen.findByRole("region", { name: "JavDB 有码 采集状态" });
    expect(within(disabledDetail).getByRole("button", { name: "刷新" })).toBeDisabled();

    await user.click(within(screen.getByRole("navigation", { name: "采集源列表" })).getByRole("button", { name: /新订阅源/ }));
    const detail = screen.getByRole("region", { name: "新订阅源 采集状态" });
    expect(detail.textContent).toContain("尚未运行");
    const btn = within(detail).getByRole("button", { name: "刷新" });
    expect(btn).toBeEnabled();
    await user.click(btn);
    expect(retrySource).toHaveBeenCalledTimes(1);
    expect(retrySource).toHaveBeenCalledWith(3);
    expect(await within(detail).findByText("提交中…")).toBeInTheDocument();
    await user.click(within(detail).getByText("提交中…"));
    expect(retrySource).toHaveBeenCalledTimes(1);
    await act(async () => { release?.(); });
    await waitFor(() => expect(sourceHealth.mock.calls.length).toBeGreaterThanOrEqual(2));
  });

  it("数据覆盖按来源关系、独立版本、作品组与当前命中分单位显示", async () => {
    const user = userEvent.setup();
    const onPref = vi.fn();
    sourceCoverage.mockResolvedValue({
      source_id: 2, relations: 32, distinct_hashes: 28, groups: 12, source_groups: 12,
      projection_changed_relations: 1, as_of: NOW, data_version: 7, views_consistent: true,
      missing_torrents: 0, identity_issue: 0,
      size: { conflict: 1, unknown: 2, out_of_range: 3, in_range: 26 },
      time: { conflict: 0, trusted: 20, unknown: 12 },
      availability: { unknown: 28, known: 4 },
      views: { default: 12, total: 12, preferred: 8, excluded: 4, selected: 8 },
      filters: { preferred: "preferred" },
    });
    render(<ToastHost><SourceHealthPanel onClose={() => undefined} coverageFilters={{ preferred: "preferred" }} onCoveragePreferred={onPref} /></ToastHost>);
    const detail = await screen.findByRole("region", { name: "JavDB 有码 采集状态" });
    await waitFor(() => expect(detail.textContent).toContain("来源关系 32"));
    expect(detail.textContent).toContain("独立版本 28");
    expect(detail.textContent).toContain("来源原始组 12");
    expect(detail.textContent).toContain("全局投影组 12");
    expect(detail.textContent).toContain("逻辑组（全来源）12");
    expect(detail.textContent).toContain("当前筛选命中 8");
    expect(detail.textContent).toContain("有 1 条关系的全局番号投影已被其他来源改写");
    const preferred = within(detail).getByRole("button", { name: "优选" });
    expect(preferred).toHaveAttribute("aria-pressed", "true");
    await user.click(within(detail).getByRole("button", { name: "未入选" }));
    expect(onPref).toHaveBeenCalledWith("excluded");
  });

  it("覆盖统计的旧响应不会覆盖新筛选结果", async () => {
    const deferred = <T,>() => {
      let resolve!: (value: T) => void;
      const promise = new Promise<T>((r) => { resolve = r; });
      return { promise, resolve };
    };
    const first = deferred<Record<string, unknown>>();
    const second = deferred<Record<string, unknown>>();
    const coverage = (relations: number) => ({
      source_id: 2, relations, distinct_hashes: relations, groups: 1, source_groups: 1,
      logical_groups: 1, projection_changed_relations: 0, as_of: NOW, data_version: 7,
      views_consistent: true, missing_torrents: 0, identity_issue: 0,
      size: { conflict: 0, unknown: 0, out_of_range: 0, in_range: relations },
      time: { conflict: 0, trusted: relations, unknown: 0 },
      availability: { unknown: relations, known: 0 },
      views: { default: 1, total: 1, preferred: 1, excluded: 0, selected: 1 },
      filters: {},
    });
    sourceCoverage.mockImplementationOnce(() => first.promise).mockImplementationOnce(() => second.promise);
    const view = render(
      <ToastHost><SourceHealthPanel onClose={() => undefined} coverageFilters={{ preferred: "preferred" }} /></ToastHost>,
    );
    const detail = await screen.findByRole("region", { name: "JavDB 有码 采集状态" });
    await waitFor(() => expect(sourceCoverage).toHaveBeenCalledTimes(1));
    view.rerender(
      <ToastHost><SourceHealthPanel onClose={() => undefined} coverageFilters={{ preferred: "excluded" }} /></ToastHost>,
    );
    await waitFor(() => expect(sourceCoverage).toHaveBeenCalledTimes(2));
    await act(async () => { second.resolve(coverage(222)); });
    await waitFor(() => expect(detail.textContent).toContain("来源关系 222"));
    await act(async () => { first.resolve(coverage(111)); });
    await act(async () => { await Promise.resolve(); });
    expect(detail.textContent).toContain("来源关系 222");
    expect(detail.textContent).not.toContain("来源关系 111");
  });

  it("作品元数据区显示字段完整度，并可加载仅元数据作品", async () => {
    const user = userEvent.setup();
    sourceCoverage.mockResolvedValue({
      source_id: 2, relations: 47, distinct_hashes: 47, groups: 8, source_groups: 7,
      logical_groups: 7, projection_changed_relations: 2, as_of: NOW, data_version: 2,
      views_consistent: true, missing_torrents: 0, identity_issue: 0,
      size: { conflict: 0, unknown: 0, out_of_range: 1, in_range: 46 },
      time: { conflict: 0, trusted: 47, unknown: 0 },
      availability: { unknown: 26, known: 21 },
      metadata: {
        works: 7, metadata_only: 1, with_versions: 6,
        fields: { title: { valid: 7 }, date: { valid: 5, missing: 2 } },
        properties: { genre: 3, star: 4 },
        capabilities: [{ route: "GET /api/movies/{id}", status: "enabled" }],
        field_labels: { title: "标题", date: "发售日" },
      },
      views: { default: 7, total: 8, preferred: 8, excluded: 0, selected: 8 },
      filters: {},
    });
    sourceWorks.mockResolvedValue({
      items: [{
        source_id: 2, work_key: "TARGET-002", work_id: "TARGET-002", title: "仅元数据作品",
        release_date: "2026-01-01", metadata_status: "detail", properties: [], tags: [],
        similar: [], version_count: 0, metadata_only: true, fields: {},
      }],
      total: 1, limit: 50, offset: 0,
      capabilities: [], field_labels: {},
    });
    render(<ToastHost><SourceHealthPanel onClose={() => undefined} coverageFilters={{ preferred: "all" }} /></ToastHost>);
    const detail = await screen.findByRole("region", { name: "JavDB 有码 采集状态" });
    await waitFor(() => expect(detail.textContent).toContain("仅元数据 1"));
    expect(detail.textContent).toContain("稳定属性 7");
    await user.click(within(detail).getByRole("button", { name: "查看仅元数据作品" }));
    expect(await within(detail).findByText("仅元数据作品")).toBeInTheDocument();
    expect(sourceWorks).toHaveBeenCalledWith(2, { metadata_only: true, limit: 50 });
  });

  it("从来源工作台打开作品资料工作台（只读本地库）", async () => {
    const user = userEvent.setup();
    sourceCoverage.mockResolvedValue({
      source_id: 2, relations: 47, distinct_hashes: 47, groups: 8, source_groups: 7,
      logical_groups: 7, projection_changed_relations: 2, as_of: NOW, data_version: 2,
      views_consistent: true, missing_torrents: 0, identity_issue: 0,
      size: { conflict: 0, unknown: 0, out_of_range: 1, in_range: 46 },
      time: { conflict: 0, trusted: 47, unknown: 0 },
      availability: { unknown: 26, known: 21 },
      metadata: {
        works: 7, metadata_only: 1, with_versions: 6,
        fields: { title: { valid: 7 } }, properties: { genre: 3 },
        capabilities: [], field_labels: { title: "标题" },
      },
      views: { default: 7, total: 8, preferred: 8, excluded: 0, selected: 8 },
      filters: {},
    });
    sourceWorks.mockResolvedValue({
      items: [{
        source_id: 2, work_key: "TARGET-002", work_id: "TARGET-002", title: "仅元数据作品",
        release_date: "2026-01-01", metadata_status: "detail", properties: [], tags: [],
        similar: [], version_count: 0, metadata_only: true, fields: {},
      }],
      total: 1, limit: 20, offset: 0,
      status_options: ["detail"], status_labels: { detail: "详情资料齐全" },
      summary: { total: 1, by_status: { detail: 1 }, with_versions: 0, metadata_only: 1, filtered_total: 1 },
      capabilities: [], field_labels: { title: "标题" },
    });
    render(<ToastHost><SourceHealthPanel onClose={() => undefined} coverageFilters={{ preferred: "all" }} /></ToastHost>);
    const detail = await screen.findByRole("region", { name: "JavDB 有码 采集状态" });
    await user.click(await within(detail).findByRole("button", { name: "打开作品资料工作台" }));
    expect(await screen.findByText("来源作品资料工作台")).toBeInTheDocument();
    expect(await screen.findByText(/本来源作品 1 条/)).toBeInTheDocument();
  });

  it("只读失败时保留上次成功数据和获取时间", async () => {
    const user = userEvent.setup();
    sourceHealth.mockReset();
    sourceHealth.mockResolvedValueOnce(base).mockRejectedValueOnce(new Error("network down"));
    renderPanel();
    expect(await screen.findByText("JavDB 有码")).toBeInTheDocument();
    expect(document.querySelector(".src-health-meta")?.textContent).toContain(`状态获取于 ${dateTime(NOW)}`);

    await user.click(screen.getByRole("button", { name: "刷新状态" }));
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("network down");
    expect(alert).toHaveTextContent("下方保留上次成功获取的数据");
    expect(screen.getAllByText("JavDB 有码").length).toBeGreaterThanOrEqual(1);
    expect(document.querySelector(".src-health-meta")?.textContent).toContain(`状态获取于 ${dateTime(NOW)}`);
  });

  it("JavBus 健康覆盖展示游标重对齐/缺锚点并与轮次技术统计对照", async () => {
    const user = userEvent.setup();
    const coverage = (external: Record<string, unknown>) => ({
      applicable: true, scanned: 3, attempted: 6, persisted: 4, deferred: null, coverage_pct: null,
      pending_oldest_at: null, out_of_range: null, unknown_size: null, unknown_time: null,
      versions_new: null, versions_updated: null,
      external: {
        applicable: true, lists: 3, movies: 20, details_ok: 5, details_failed: 1,
        magnets: 4, magnets_rejected: 0, items: 4, ...external,
      },
    });
    sourceHealth.mockResolvedValue(snapshot([
      item({
        id: 21, name: "JavBus 合成源", kind: "javbus", kind_label: "JavBus",
        status: "ok_empty", status_label: "正常但无新结果",
        coverage: coverage({ cursor_realigned: 2, cursor_anchor_miss: 1 }) as SourceHealthItem["coverage"],
      }),
      item({
        id: 22, name: "JavBus 旧覆盖源", kind: "javbus", kind_label: "JavBus",
        status: "ok_empty", status_label: "正常但无新结果",
        coverage: coverage({ cursor_anchor_miss: 0 }) as SourceHealthItem["coverage"],
      }),
    ]));
    sourceRounds.mockImplementation((sourceId: number) => Promise.resolve({
      source_id: sourceId, total: 2, limit: 10, offset: 0,
      items: [
        { id: 31, at: NOW - 10, ok: true, stats: { javbus_cursor_realigned: 2, javbus_cursor_anchor_miss: 1 } },
        { id: 30, at: NOW - 100, ok: true, stats: { javbus_cursor_realigned: 0 } },
      ],
    }));
    renderPanel();
    const detail = await screen.findByRole("region", { name: "JavBus 合成源 采集状态" });
    await waitFor(() => expect(detail.textContent).toContain("游标重对齐 2"));
    expect(detail.textContent).toContain("游标缺锚点 1");
    const anchorMiss = within(detail).getByTitle(/external\.cursor_anchor_miss/);
    expect(anchorMiss.textContent).toContain("游标缺锚点 1");
    expect(anchorMiss.getAttribute("title")).toContain("上一条 ID");
    expect(anchorMiss.getAttribute("title")).toContain("重对齐");
    expect(detail.textContent).toContain("上一条 ID 仍在当前页时仍会用它重对齐");
    expect(detail.textContent).toContain("JavBus 游标重对齐 2");
    expect(detail.textContent).toContain("JavBus 游标缺锚点 1");
    expect(detail.textContent).toContain("external.cursor_realigned");
    expect(detail.textContent).not.toContain("RSS 跨页重叠");
    await user.click(within(detail).getByRole("button", { name: /更早一轮/ }));
    await waitFor(() => expect(detail.textContent).toContain("JavBus 游标重对齐 0"));
    expect(detail.textContent).toContain("JavBus 游标缺锚点 未知");

    const nav = screen.getByRole("navigation", { name: "采集源列表" });
    await user.click(within(nav).getByRole("button", { name: /JavBus 旧覆盖源/ }));
    const legacy = await screen.findByRole("region", { name: "JavBus 旧覆盖源 采集状态" });
    await waitFor(() => expect(legacy.textContent).toContain("游标重对齐 未知"));
    expect(legacy.textContent).toContain("游标缺锚点 0");
    expect(legacy.textContent).not.toContain("游标重对齐 0");
  });

  it("kind=nyaa 分页 RSS parser 使用中性名称，区分泛丢弃量与跨页重叠，旧轮次缺值未知且实际 0 仍为 0", async () => {
    const user = userEvent.setup();
    const coverage = (parser?: Record<string, unknown>) => ({
      applicable: true, scanned: 3, attempted: 6, persisted: 4, deferred: null, coverage_pct: null,
      pending_oldest_at: null, out_of_range: null, unknown_size: null, unknown_time: null,
      versions_new: null, versions_updated: null,
      parser,
    });
    sourceHealth.mockResolvedValue(snapshot([
      item({
        id: 23, name: "分页 RSS 合成源", kind: "nyaa", kind_label: "Nyaa",
        status: "ok_empty", status_label: "正常但无新结果",
        coverage: coverage({
          entries_seen: 150, items_kept: 133, items_dropped: 17, cross_page_overlap: 5,
        }) as SourceHealthItem["coverage"],
      }),
      item({
        id: 24, name: "分页 RSS 旧覆盖源", kind: "nyaa", kind_label: "Nyaa",
        status: "ok_empty", status_label: "正常但无新结果",
        coverage: coverage({ entries_seen: 150, items_kept: 150, items_dropped: 0 }) as SourceHealthItem["coverage"],
      }),
    ]));
    sourceRounds.mockImplementation((sourceId: number) => Promise.resolve({
      source_id: sourceId, total: 2, limit: 10, offset: 0,
      items: [
        {
          id: 41, at: NOW - 10, ok: true,
          stats: { feed_entries_seen: 150, feed_items_kept: 133, feed_items_dropped: 17, feed_cross_page_overlap: 5 },
        },
        { id: 40, at: NOW - 100, ok: true, stats: { feed_items_dropped: 0 } },
      ],
    }));
    renderPanel();
    const detail = await screen.findByRole("region", { name: "分页 RSS 合成源 采集状态" });
    expect(await screen.findByText("最近一轮分页 RSS 解析")).toBeInTheDocument();
    expect(detail.textContent).not.toContain("Sukebei");
    await waitFor(() => expect(detail.textContent).toContain("跨页重叠（泛丢弃量子集） 5"));
    expect(detail.textContent).toContain("泛丢弃量（含同页与跨页重复） 17");
    expect(detail.textContent).toContain("原始条目 150");
    expect(detail.textContent).toContain("去重保留 133");
    expect(detail.textContent).toContain("RSS 原始条目 150");
    expect(detail.textContent).toContain("RSS 去重保留 133");
    expect(detail.textContent).toContain("RSS 跨页重叠（泛丢弃量子集） 5");
    expect(detail.textContent).toContain("RSS 泛丢弃量（同页+跨页重复） 17");
    expect(detail.textContent).toContain("parser.cross_page_overlap");
    expect(detail.textContent).not.toContain("JavBus 游标重对齐");
    await user.click(within(detail).getByRole("button", { name: /更早一轮/ }));
    await waitFor(() => expect(detail.textContent).toContain("RSS 跨页重叠（泛丢弃量子集） 未知"));
    expect(detail.textContent).toContain("RSS 泛丢弃量（同页+跨页重复） 0");
    expect(detail.textContent).not.toContain("RSS 跨页重叠（泛丢弃量子集） 0");

    const nav = screen.getByRole("navigation", { name: "采集源列表" });
    await user.click(within(nav).getByRole("button", { name: /分页 RSS 旧覆盖源/ }));
    const legacy = await screen.findByRole("region", { name: "分页 RSS 旧覆盖源 采集状态" });
    await waitFor(() => expect(legacy.textContent).toContain("跨页重叠（泛丢弃量子集） 未知"));
    expect(legacy.textContent).toContain("泛丢弃量（含同页与跨页重复） 0");
    expect(legacy.textContent).not.toContain("跨页重叠（泛丢弃量子集） 0");
    expect(legacy.textContent).not.toContain("Sukebei");
  });

  it("通用 RSS 显示原始/保留/丢弃量且不含分页专属跨页重叠，旧轮次未知与实际 0 分明", async () => {
    const user = userEvent.setup();
    const coverage = (parser?: Record<string, unknown>) => ({
      applicable: true, scanned: 3, attempted: 6, persisted: 4, deferred: null, coverage_pct: null,
      pending_oldest_at: null, out_of_range: null, unknown_size: null, unknown_time: null,
      versions_new: null, versions_updated: null,
      parser,
    });
    sourceHealth.mockResolvedValue(snapshot([
      item({
        id: 25, name: "Sukebei 镜像（通用 RSS）", kind: "rss", kind_label: "通用 RSS",
        status: "ok_empty", status_label: "正常但无新结果",
        coverage: coverage({
          entries_seen: 120, items_kept: 101, items_dropped: 19, cross_page_overlap: 7,
        }) as SourceHealthItem["coverage"],
      }),
      item({
        id: 26, name: "通用 RSS 旧覆盖源", kind: "rss", kind_label: "通用 RSS",
        status: "ok_empty", status_label: "正常但无新结果",
        coverage: coverage(undefined) as SourceHealthItem["coverage"],
      }),
    ]));
    sourceRounds.mockImplementation((sourceId: number) => Promise.resolve({
      source_id: sourceId, total: sourceId === 25 ? 2 : 1, limit: 10, offset: 0,
      items: sourceId === 25
        ? [
          {
            id: 51, at: NOW - 10, ok: true,
            stats: {
              feed_entries_seen: 120, feed_items_kept: 101, feed_items_dropped: 19,
              feed_cross_page_overlap: 7,
              javbus_cursor_realigned: 2, javbus_cursor_anchor_miss: 1,
            },
          },
          { id: 50, at: NOW - 100, ok: true, stats: { feed_items_dropped: 0 } },
        ]
        : [{ id: 61, at: NOW - 10, ok: true, stats: {} }],
    }));
    renderPanel();
    const detail = await screen.findByRole("region", { name: "Sukebei 镜像（通用 RSS） 采集状态" });
    expect(await screen.findByText("最近一轮通用 RSS 解析")).toBeInTheDocument();
    expect(detail.textContent).not.toContain("最近一轮 Sukebei RSS 解析");
    expect(detail.textContent).not.toContain("最近一轮分页 RSS 解析");
    await waitFor(() => expect(detail.textContent).toContain("丢弃量（含重复或无法识别身份的条目） 19"));
    expect(detail.textContent).toContain("原始条目 120");
    expect(detail.textContent).toContain("保留条目 101");
    expect(detail.textContent).toContain("无法识别身份的条目");
    expect(detail.textContent).toContain("不显示分页专属指标");
    expect(detail.textContent).not.toContain("跨页重叠");
    expect(detail.textContent).not.toContain("JavBus 游标重对齐");
    expect(detail.textContent).not.toContain("JavBus 游标缺锚点");
    expect(detail.textContent).toContain("RSS 原始条目 120");
    expect(detail.textContent).toContain("RSS 保留条目 101");
    expect(detail.textContent).toContain("RSS 丢弃量（含重复或无法识别身份） 19");
    expect(detail.textContent).not.toContain("RSS 跨页重叠");
    await user.click(within(detail).getByRole("button", { name: /更早一轮/ }));
    await waitFor(() => expect(detail.textContent).toContain("RSS 丢弃量（含重复或无法识别身份） 0"));
    expect(detail.textContent).toContain("RSS 原始条目 未知");
    expect(detail.textContent).toContain("RSS 保留条目 未知");
    expect(detail.textContent).not.toContain("RSS 跨页重叠");
    expect(detail.textContent).not.toContain("JavBus 游标重对齐");

    const nav = screen.getByRole("navigation", { name: "采集源列表" });
    await user.click(within(nav).getByRole("button", { name: /通用 RSS 旧覆盖源/ }));
    const legacy = await screen.findByRole("region", { name: "通用 RSS 旧覆盖源 采集状态" });
    await waitFor(() => expect(legacy.textContent).toContain("原始条目 未知"));
    expect(legacy.textContent).toContain("保留条目 未知");
    expect(legacy.textContent).toContain("丢弃量（含重复或无法识别身份的条目） 未知");
    expect(legacy.textContent).not.toContain("跨页重叠");
    expect(legacy.textContent).not.toContain("JavBus 游标重对齐");
  });

  it("非 RSS 来源不显示解析面板，轮次也不列 feed_* 与 JavBus 专属指标", async () => {
    sourceHealth.mockResolvedValue(snapshot([
      item({
        id: 27, name: "JavDB 无 RSS 源", kind: "javdb", kind_label: "JavDB 番号站",
        status: "ok_empty", status_label: "正常但无新结果",
        coverage: {
          applicable: true, scanned: 1, attempted: 1, persisted: 1, deferred: null,
          coverage_pct: null, pending_oldest_at: null, out_of_range: null,
          unknown_size: null, unknown_time: null, versions_new: null, versions_updated: null,
          parser: { entries_seen: 10, items_kept: 9, items_dropped: 1, cross_page_overlap: 1 },
        } as SourceHealthItem["coverage"],
      }),
    ]));
    sourceRounds.mockResolvedValue({
      source_id: 27, total: 1, limit: 10, offset: 0,
      items: [{
        id: 71, at: NOW - 10, ok: true,
        stats: {
          feed_entries_seen: 120, feed_items_kept: 101, feed_items_dropped: 19,
          feed_cross_page_overlap: 7,
          javbus_cursor_realigned: 2, javbus_cursor_anchor_miss: 1,
        },
      }],
    });
    renderPanel();
    const detail = await screen.findByRole("region", { name: "JavDB 无 RSS 源 采集状态" });
    await waitFor(() => expect(detail.textContent).toContain("来源关系 0"));
    expect(detail.textContent).not.toContain("最近一轮分页 RSS 解析");
    expect(detail.textContent).not.toContain("最近一轮通用 RSS 解析");
    expect(detail.textContent).not.toContain("原始条目");
    expect(detail.textContent).not.toContain("跨页重叠");
    expect(detail.textContent).not.toContain("RSS 原始条目");
    expect(detail.textContent).not.toContain("RSS 保留条目");
    expect(detail.textContent).not.toContain("RSS 丢弃量");
    expect(detail.textContent).not.toContain("JavBus 游标重对齐");
    expect(detail.textContent).not.toContain("JavBus 游标缺锚点");
    const stats = detail.querySelector(".src-health-stats-detail");
    if (stats instanceof HTMLDetailsElement) stats.open = true;
    expect(detail.textContent).toContain("技术统计");
    expect(detail.textContent).not.toContain("JavBus 游标重对齐 2");
    expect(detail.textContent).not.toContain("JavBus 游标缺锚点 1");
    expect(detail.textContent).not.toContain("RSS 跨页重叠（泛丢弃量子集） 7");
  });

  it("自动刷新只在页面可见时发起，且不重复并发", async () => {
    vi.useFakeTimers();
    let visible = "hidden";
    Object.defineProperty(document, "visibilityState", { configurable: true, get: () => visible });
    renderPanel();
    await act(async () => { await Promise.resolve(); await Promise.resolve(); await Promise.resolve(); });
    expect(sourceHealth).toHaveBeenCalledTimes(1);

    await act(async () => { vi.advanceTimersByTime(60_000); await Promise.resolve(); });
    expect(sourceHealth).toHaveBeenCalledTimes(1);

    visible = "visible";
    await act(async () => {
      document.dispatchEvent(new Event("visibilitychange"));
      await Promise.resolve(); await Promise.resolve(); await Promise.resolve();
    });
    expect(sourceHealth).toHaveBeenCalledTimes(2);

    await act(async () => { vi.advanceTimersByTime(30_000); await Promise.resolve(); await Promise.resolve(); await Promise.resolve(); });
    expect(sourceHealth).toHaveBeenCalledTimes(3);
  });
});

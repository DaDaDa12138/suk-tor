import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ToastHost } from "../ui";
import { dateTime } from "../format";
import type { SourceHealthItem, SourceHealthSnapshot, SourceRound, SourceRoundsResponse } from "../types";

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

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (error: Error) => void;
  const promise = new Promise<T>((ok, fail) => { resolve = ok; reject = fail; });
  return { promise, resolve, reject };
}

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
    sourceRound.mockReset().mockRejectedValue(Object.assign(new Error("not found"), { status: 404 }));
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

  it("首次读取和失败不报告零个源，重试成功返回空列表才显示真实零值", async () => {
    const user = userEvent.setup();
    const first = deferred<SourceHealthSnapshot>();
    const retry = deferred<SourceHealthSnapshot>();
    sourceHealth.mockReturnValueOnce(first.promise).mockReturnValueOnce(retry.promise);
    renderPanel();
    const zeroLabels = ["已启用 0 / 共 0 个源", "正常 0", "需关注 0", "有待复检 0", "仅元数据 0", "正在抓取 0"];
    const shownZeros = () => zeroLabels.filter((label) => screen.queryByText(label));
    expect(screen.getByText("正在读取采集源状态…")).toBeInTheDocument();
    expect.soft(shownZeros()).toEqual([]);
    expect(screen.queryByText("还没有配置订阅源。")).not.toBeInTheDocument();

    await act(async () => { first.reject(new Error("首次读取失败")); });
    expect(screen.getByRole("alert")).toHaveTextContent("首次读取失败");
    expect.soft(screen.queryByText(/正在读取状态/)).not.toBeInTheDocument();
    expect(screen.queryByText("正在读取采集源状态…")).not.toBeInTheDocument();
    expect.soft(shownZeros()).toEqual([]);
    expect(screen.queryByText("还没有配置订阅源。")).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "重试" }));
    expect.soft(screen.queryByText("正在读取采集源状态…")).toBeInTheDocument();
    expect.soft(shownZeros()).toEqual([]);
    await act(async () => { retry.resolve(snapshot([])); });
    expect(screen.getByText("还没有配置订阅源。")).toBeInTheDocument();
    expect(shownZeros()).toEqual(zeroLabels);
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(screen.queryByText("正在读取采集源状态…")).not.toBeInTheDocument();
    expect(sourceRounds).not.toHaveBeenCalled();
  });

  it("切源时忽略前一来源的迟到轮次，当前轮次读取失败后重试成功才显示空态", async () => {
    const user = userEvent.setup();
    const previous = deferred<SourceRoundsResponse>();
    const current = deferred<SourceRoundsResponse>();
    const retry = deferred<SourceRoundsResponse>();
    sourceRounds.mockReturnValueOnce(previous.promise).mockReturnValueOnce(current.promise).mockReturnValueOnce(retry.promise);
    renderPanel();
    const list = await screen.findByRole("navigation", { name: "采集源列表" });
    await waitFor(() => expect(sourceRounds).toHaveBeenCalledWith(2, 10, 0, expect.anything()));
    await user.click(within(list).getByRole("button", { name: /Nyaa 主源/ }));
    const detail = screen.getByRole("region", { name: "Nyaa 主源 采集状态" });
    const rounds = within(detail).getByRole("group", { name: "最近抓取轮次" });
    expect(rounds).toHaveTextContent("正在读取轮次…");
    expect(rounds).not.toHaveTextContent("尚无轮次记录");
    await act(async () => { current.reject(new Error("轮次超时")); });
    expect(within(rounds).getByRole("alert")).toHaveTextContent("读取轮次失败：轮次超时");
    expect(rounds).not.toHaveTextContent("正在读取轮次…");
    expect.soft(rounds).not.toHaveTextContent("尚无轮次记录");

    await user.click(screen.getByRole("button", { name: "刷新状态" }));
    expect(rounds).toHaveTextContent("正在读取轮次…");
    expect(rounds).not.toHaveTextContent("尚无轮次记录");
    await act(async () => { retry.resolve({ source_id: 1, total: 0, limit: 10, offset: 0, items: [] }); });
    expect(rounds).toHaveTextContent("尚无轮次记录");
    expect(within(rounds).queryByRole("alert")).not.toBeInTheDocument();
    await act(async () => { previous.resolve({ source_id: 2, total: 1, limit: 10, offset: 0, items: [ROUND_LATEST] }); });
    expect(sourceRounds.mock.calls.map(([id]) => id)).toEqual([2, 1, 1]);
    expect(rounds).toHaveTextContent("尚无轮次记录");
    expect(detail).not.toHaveTextContent(ROUND_LATEST.outcome_label!);
  });

  it("重读失败保留来源汇总、当前选择和已选历史轮次，并分别显示错误", async () => {
    const user = userEvent.setup();
    const refresh = deferred<SourceRoundsResponse>();
    renderPanel();
    const detail = await screen.findByRole("region", { name: "JavDB 有码 采集状态" });
    const rounds = within(detail).getByRole("group", { name: "最近抓取轮次" });
    await waitFor(() => expect(rounds).toHaveTextContent("计划 40"));
    await user.click(within(rounds).getByRole("button", { name: /更早一轮/ }));
    expect(rounds).toHaveTextContent("计划 12");
    sourceHealth.mockRejectedValueOnce(new Error("汇总超时"));
    sourceRounds.mockReturnValueOnce(refresh.promise);
    await user.click(screen.getByRole("button", { name: "刷新状态" }));
    expect.soft(rounds).toHaveTextContent("计划 12");
    await act(async () => { refresh.reject(new Error("历史超时")); });
    expect(screen.getByText(/汇总超时/)).toHaveTextContent("下方保留上次成功获取的数据");
    expect(screen.getByLabelText("采集源状态汇总")).toHaveTextContent("已启用 3 / 共 4 个源");
    expect(detail).toBeInTheDocument();
    expect(within(rounds).getByRole("alert")).toHaveTextContent("历史超时");
    expect(rounds).not.toHaveTextContent("尚无轮次记录");
    expect(rounds).toHaveTextContent("查看历史轮次（非当前状态）");
    expect(rounds).toHaveTextContent("计划 12");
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

  describe("最近真实尝试与所选轮次/闸门时间区分", () => {
    it("查看历史轮次时最近真实尝试保持最新实际轮次，并单独保留所选历史轮次时间", async () => {
      const user = userEvent.setup();
      const latest: SourceRound = {
        ...ROUND_OLDER, id: 30, at: NOW - 10, ok: true, outcome: "ok_no_new", outcome_label: "成功 · 无新增",
      };
      const older: SourceRound = {
        ...ROUND_OLDER, id: 20, at: NOW - 1000, ok: true, outcome: "ok_no_new", outcome_label: "成功 · 无新增",
      };
      sourceHealth.mockResolvedValue(snapshot([
        item({
          id: 1, name: "历史日期源", latest_round: latest, last_attempt_round: latest,
          last_attempt_at: latest.at, last_ok_at: latest.at,
        }),
      ]));
      sourceRounds.mockResolvedValue({ source_id: 1, total: 2, limit: 10, offset: 0, items: [latest, older] });
      renderPanel();
      const detail = await screen.findByRole("region", { name: /历史日期源 采集状态/ });
      await waitFor(() => expect(within(detail).getByRole("button", { name: /更早一轮/ })).toBeEnabled());
      await user.click(within(detail).getByRole("button", { name: /更早一轮/ }));
      const summary = within(detail).getByLabelText("本轮摘要");
      const facts = detail.querySelector(".src-health-facts") as HTMLElement;
      expect(summary.textContent).toContain(`最近真实尝试 ${dateTime(latest.at)}`);
      expect(summary.textContent).toContain(`所选历史轮次 ${dateTime(older.at)} · #20`);
      expect(summary.textContent).not.toContain(`最近真实尝试 ${dateTime(older.at)}`);
      expect(summary.textContent).toContain(dateTime(older.at));
      expect(facts.textContent).toContain(`最近真实尝试${dateTime(latest.at)} · 成功 · 无新增`);
      expect(facts.textContent).not.toContain(dateTime(older.at));
    });

    it("最新轮次是闸门拦截时，最近真实尝试与闸门拦截时间分别展示", async () => {
      const actual: SourceRound = {
        ...ROUND_OLDER, id: 30, at: NOW - 100, ok: true, outcome: "ok_no_new", outcome_label: "成功 · 无新增",
      };
      const blocked: SourceRound = {
        ...ROUND_LATEST, id: 31, at: NOW - 5, ok: false, outcome: "blocked", outcome_label: "已停止 · 访问限制",
        record_kind: "gate_blocked", record_kind_label: "未尝试·闸门拦截", gate_blocked: true,
        stop_reason: "rate_limited", stop_reason_label: "被限流",
        reasons: [{ code: "rate_limited", label: "被限流（429）", count: 1 }],
        stats: { gate_blocked: 1 },
      };
      sourceHealth.mockResolvedValue(snapshot([
        item({
          id: 1, name: "闸门日期源", status: "rate_limited", status_label: "被限流或退避",
          last_result: "failed", latest_round: blocked, last_attempt_round: actual,
          last_attempt_at: actual.at, last_ok_at: actual.at,
          latest_record_kind: "gate_blocked", latest_record_kind_label: "未尝试·闸门拦截",
        }),
      ]));
      sourceRounds.mockResolvedValue({ source_id: 1, total: 2, limit: 10, offset: 0, items: [blocked, actual] });
      renderPanel();
      const detail = await screen.findByRole("region", { name: /闸门日期源 采集状态/ });
      await waitFor(() => expect(detail.textContent).toContain("被限流（429） × 1"));
      const summary = within(detail).getByLabelText("本轮摘要");
      const facts = detail.querySelector(".src-health-facts") as HTMLElement;
      expect(summary.textContent).toContain(`最近真实尝试 ${dateTime(actual.at)}`);
      expect(summary.textContent).toContain(`闸门拦截时间 ${dateTime(blocked.at)}`);
      expect(summary.textContent).not.toContain(`最近真实尝试 ${dateTime(blocked.at)}`);
      expect(facts.textContent).toContain(`最近真实尝试${dateTime(actual.at)} · 成功 · 无新增`);
      expect(detail.textContent).toContain("未尝试（闸门拦截）");
    });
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

  describe("轮次分页", () => {
    function page(sourceId: number, offset: number): SourceRoundsResponse {
      const items = Array.from({ length: 12 }, (_, i) => {
        const id = sourceId * 100 + 12 - i;
        return { ...ROUND_OLDER, id, at: NOW - i * 60, outcome_label: `合成轮次 ${id}` };
      });
      return { source_id: sourceId, total: items.length, limit: 10, offset, items: items.slice(offset, offset + 10) };
    }

    beforeEach(() => {
      sourceHealth.mockResolvedValue(snapshot([item({ name: "甲源" }), item({ id: 2, name: "乙源" })]));
      sourceRounds.mockImplementation(async (sid: number, _limit: number, offset: number) => page(sid, offset));
    });

    async function selectSecondPage() {
      const user = userEvent.setup();
      renderPanel();
      const rounds = await screen.findByRole("group", { name: "最近抓取轮次" });
      await user.click(await within(rounds).findByRole("button", { name: /加载更早轮次/ }));
      await user.click(within(rounds).getByRole("button", { name: /合成轮次 101/ }));
      const detail = within(rounds).getByLabelText("所选轮次详情");
      expect(detail).toHaveTextContent(/历史轮次：.*#101/);
      return { user, rounds, detail, refresh: screen.getByRole("button", { name: "刷新状态" }) };
    }

    it("重读首页后独立核对第二页选择，仍从偏移 10 找回原轮次且不改变最新轮次", async () => {
      const { user, rounds, detail, refresh } = await selectSecondPage();
      const first = deferred<SourceRoundsResponse>();
      const lookup = deferred<SourceRound & { source_id: number }>();
      sourceRounds.mockReturnValueOnce(first.promise);
      sourceRound.mockReturnValueOnce(lookup.promise);
      await user.click(refresh);
      expect(detail).toHaveTextContent(/历史轮次：.*#101/);
      await act(async () => { first.resolve(page(1, 0)); });
      expect.soft(rounds).not.toHaveTextContent("已过期");
      expect.soft(detail).toHaveTextContent(/历史轮次：.*#101/);
      expect(sourceRound).toHaveBeenCalledWith(101, 1, expect.anything());
      await act(async () => { lookup.resolve({ ...page(1, 10).items[1], source_id: 1, outcome_label: "单轮核对成功" }); });
      expect(detail).toHaveTextContent("单轮核对成功");
      expect(rounds).not.toHaveTextContent("已过期");
      expect(within(rounds).getAllByRole("button", { name: /合成轮次/ })).toHaveLength(10);
      await user.click(within(rounds).getByRole("button", { name: /加载更早轮次.*10 \/ 12/ }));
      expect(sourceRounds.mock.calls.map((args) => args[2])).toEqual([0, 10, 0, 10]);
      expect(within(rounds).getAllByRole("button", { name: /合成轮次/ })).toHaveLength(12);
      expect(within(rounds).getByRole("button", { name: /合成轮次 101/ })).toHaveAttribute("aria-pressed", "true");
      await user.click(within(rounds).getByRole("button", { name: "返回最新" }));
      expect(detail).toHaveTextContent(/最新轮次：.*#112/);
    });

    it("单轮暂不可用时保留历史选择，下次核对明确返回 404 才提示过期", async () => {
      const { user, rounds, detail, refresh } = await selectSecondPage();
      sourceRound.mockRejectedValueOnce(Object.assign(new Error("暂不可用"), { status: 503 }));
      await user.click(refresh);
      expect.soft(rounds).not.toHaveTextContent("已过期");
      expect.soft(detail).toHaveTextContent(/历史轮次：.*#101/);
      const lookup = deferred<SourceRound>();
      sourceRound.mockReturnValueOnce(lookup.promise);
      await user.click(refresh);
      expect(sourceRound).toHaveBeenCalledTimes(2);
      expect(rounds).not.toHaveTextContent("已过期");
      await act(async () => { lookup.reject(Object.assign(new Error("已清理"), { status: 404 })); });
      expect(rounds).toHaveTextContent("所选历史轮次已过期或被清理");
      expect(detail).toHaveTextContent(/最新轮次：.*#112/);
    });

    it("第二页已找回选择后，过时的单轮 404 不能再清除选择", async () => {
      const { user, rounds, detail, refresh } = await selectSecondPage();
      const lookup = deferred<SourceRound>();
      sourceRound.mockReturnValueOnce(lookup.promise);
      await user.click(refresh);
      expect(sourceRound).toHaveBeenCalledWith(101, 1, expect.anything());
      await user.click(within(rounds).getByRole("button", { name: /加载更早轮次/ }));
      await act(async () => { lookup.reject(Object.assign(new Error("旧核对"), { status: 404 })); });
      expect(detail).toHaveTextContent(/历史轮次：.*#101/);
      expect(rounds).not.toHaveTextContent("已过期");
    });

    it.each(["成功", "失败"])("甲源分页迟到%s不占用乙源分页，也不提前解除乙源的加载状态", async (result) => {
      const user = userEvent.setup();
      const a = deferred<SourceRoundsResponse>();
      const b = deferred<SourceRoundsResponse>();
      sourceRounds.mockImplementation(async (sid: number, _limit: number, offset: number) =>
        offset === 0 ? page(sid, 0) : sid === 1 ? a.promise : b.promise);
      renderPanel();
      await user.click(await screen.findByRole("button", { name: /加载更早轮次/ }));
      const list = screen.getByRole("navigation", { name: "采集源列表" });
      await user.click(within(list).getByRole("button", { name: /乙源/ }));
      const rounds = screen.getByRole("group", { name: "最近抓取轮次" });
      await user.click(within(rounds).getByRole("button", { name: /合成轮次 208/ }));
      const more = within(rounds).getByRole("button", { name: /加载更早轮次|加载中…/ });
      expect(more).toBeEnabled();
      await user.click(more);
      expect(sourceRounds.mock.calls.map((args) => [args[0], args[2]])).toEqual([[1, 0], [1, 10], [2, 0], [2, 10]]);
      await act(async () => {
        if (result === "成功") a.resolve(page(1, 10));
        else a.reject(new Error("甲源分页错误"));
      });
      expect(more).toBeDisabled();
      expect(more).toHaveTextContent("加载中");
      expect(screen.queryByText(/甲源分页错误/)).not.toBeInTheDocument();
      expect(rounds).not.toHaveTextContent(/合成轮次 1\d\d/);
      expect(within(rounds).getByLabelText("所选轮次详情")).toHaveTextContent(/历史轮次：.*#208/);
      await act(async () => { b.resolve(page(2, 10)); });
      expect(within(rounds).getAllByRole("button", { name: /合成轮次 2/ })).toHaveLength(12);
      expect(within(rounds).getByRole("button", { name: /合成轮次 208/ })).toHaveAttribute("aria-pressed", "true");
      expect(more).not.toBeInTheDocument();
    });

    it("同一来源重读首页时禁用分页，旧分页结束不能解除新分页的加载状态", async () => {
      const user = userEvent.setup();
      const oldPage = deferred<SourceRoundsResponse>();
      const refresh = deferred<SourceRoundsResponse>();
      const newPage = deferred<SourceRoundsResponse>();
      renderPanel();
      const more = await screen.findByRole("button", { name: /加载更早轮次/ });
      sourceRounds.mockReturnValueOnce(oldPage.promise).mockReturnValueOnce(refresh.promise).mockReturnValueOnce(newPage.promise);
      await user.click(more);
      await user.click(screen.getByRole("button", { name: "刷新状态" }));
      expect(more).toBeDisabled();
      await act(async () => { refresh.resolve(page(1, 0)); });
      expect(more).toBeEnabled();
      await user.click(more);
      await act(async () => { oldPage.resolve(page(1, 10)); });
      expect(more).toBeDisabled();
      expect(screen.queryByRole("button", { name: /合成轮次 101/ })).not.toBeInTheDocument();
      await act(async () => { newPage.resolve(page(1, 10)); });
      expect(screen.getByRole("button", { name: /合成轮次 101/ })).toBeInTheDocument();
    });
  });

  describe("轮次快照连续性与分页遗漏", () => {
    function syntheticRound(id: number): SourceRound {
      return { ...ROUND_OLDER, id, at: NOW - id * 60, outcome: "ok_no_new", outcome_label: `合成轮次 ${id}`, reasons: [], stats: {} };
    }
    function syntheticPage(ids: number[], offset: number, total = ids.length): SourceRoundsResponse {
      return { source_id: 1, total, limit: 10, offset, items: ids.slice(offset, offset + 10).map(syntheticRound) };
    }
    function snapshotItem(ids: number[], extra: Partial<SourceHealthItem> = {}): SourceHealthItem {
      const rounds = ids.map(syntheticRound);
      return item({
        id: 1, name: "JavBus 合成源", kind: "javbus", kind_label: "JavBus",
        latest_round: rounds[0], rounds, ...extra,
      });
    }
    function idsOf(rounds: HTMLElement): number[] {
      return within(rounds).getAllByRole("button", { name: /合成轮次 \d+/ })
        .map((btn) => Number(btn.textContent?.match(/合成轮次 (\d+)/)?.[1] ?? 0));
    }
    async function pollHealth() {
      await act(async () => {
        document.dispatchEvent(new Event("visibilitychange"));
        await Promise.resolve(); await Promise.resolve();
      });
    }

    it("自动刷新合并快照中的单条新轮次，保持连续性与正确 total，不额外请求", async () => {
      const serverIds = [10, 9, 8, 7, 6, 5, 4, 3, 2, 1];
      sourceRounds.mockImplementation(async (_sid, _limit, offset: number) => syntheticPage(serverIds, offset));
      sourceHealth.mockResolvedValueOnce(snapshot([snapshotItem([10, 9, 8, 7, 6])]))
        .mockResolvedValueOnce(snapshot([snapshotItem([11, 10, 9, 8, 7])]));
      renderPanel();
      const rounds = await screen.findByRole("group", { name: "最近抓取轮次" });
      await waitFor(() => expect(within(rounds).getByRole("button", { name: /合成轮次 10/ })).toBeInTheDocument());

      await pollHealth();
      await waitFor(() => expect(within(rounds).getByRole("button", { name: /合成轮次 11/ })).toBeInTheDocument());
      expect(idsOf(rounds)).toEqual([11, 10, 9, 8, 7, 6, 5, 4, 3, 2, 1]);
      expect(within(rounds).queryByRole("button", { name: /加载更早轮次/ })).not.toBeInTheDocument();
      expect(sourceRounds.mock.calls.map((args) => args[2])).toEqual([0]);
    });

    it("自动刷新一次合并快照中的多条新轮次，不丢失中间轮次", async () => {
      const serverIds = [12, 11, 10, 9, 8, 7, 6, 5, 4, 3, 2, 1];
      sourceRounds.mockImplementation(async (_sid, _limit, offset: number) => syntheticPage(serverIds.slice(2), offset, 10));
      sourceHealth.mockResolvedValueOnce(snapshot([snapshotItem([10, 9, 8, 7, 6])]))
        .mockResolvedValueOnce(snapshot([snapshotItem([12, 11, 10, 9, 8])]));
      renderPanel();
      const rounds = await screen.findByRole("group", { name: "最近抓取轮次" });
      await waitFor(() => expect(within(rounds).getByRole("button", { name: /合成轮次 10/ })).toBeInTheDocument());

      await pollHealth();
      await waitFor(() => expect(within(rounds).getByRole("button", { name: /合成轮次 12/ })).toBeInTheDocument());
      expect(idsOf(rounds)).toEqual(serverIds);
      expect(within(rounds).queryByRole("button", { name: /加载更早轮次/ })).not.toBeInTheDocument();
      expect(sourceRounds.mock.calls.map((args) => args[2])).toEqual([0]);
    });

    it("超出快照窗口时不猜缺失轮次，有限重读首页并保留加载更早轮次入口", async () => {
      let serverIds = [10, 9, 8, 7, 6, 5, 4, 3, 2, 1];
      sourceRounds.mockImplementation(async (_sid, _limit, offset: number) => syntheticPage(serverIds, offset));
      sourceHealth.mockResolvedValueOnce(snapshot([snapshotItem([10, 9, 8, 7, 6])]))
        .mockResolvedValue(snapshot([snapshotItem([16, 15, 14, 13, 12])]));
      renderPanel();
      const rounds = await screen.findByRole("group", { name: "最近抓取轮次" });
      await waitFor(() => expect(within(rounds).getByRole("button", { name: /合成轮次 10/ })).toBeInTheDocument());

      serverIds = [16, 15, 14, 13, 12, 11, 10, 9, 8, 7, 6, 5, 4, 3, 2, 1];
      await pollHealth();
      await waitFor(() => expect(within(rounds).getByRole("button", { name: /合成轮次 16/ })).toBeInTheDocument());
      await waitFor(() => expect(within(rounds).getByRole("button", { name: /加载更早轮次.*10 \/ 16/ })).toBeInTheDocument());
      expect(idsOf(rounds)).toEqual([16, 15, 14, 13, 12, 11, 10, 9, 8, 7]);
      expect(sourceRounds.mock.calls.map((args) => args[2])).toEqual([0, 0]);

      const user = userEvent.setup();
      await user.click(within(rounds).getByRole("button", { name: /加载更早轮次/ }));
      await waitFor(() => expect(within(rounds).getAllByRole("button", { name: /合成轮次 \d+/ })).toHaveLength(16));
      expect(idsOf(rounds)).toEqual(serverIds);
      expect(sourceRounds.mock.calls.map((args) => args[2])).toEqual([0, 0, 10]);
    });

    it("满保留上限滚动时校准首页与 total=50，不把 total 加到 51/52", async () => {
      let serverIds = Array.from({ length: 50 }, (_, index) => 50 - index);
      sourceRounds.mockImplementation(async (_sid, _limit, offset: number) => syntheticPage(serverIds, offset));
      sourceHealth.mockResolvedValueOnce(snapshot([snapshotItem([50, 49, 48, 47, 46])]))
        .mockResolvedValue(snapshot([snapshotItem([52, 51, 50, 49, 48])]));
      renderPanel();
      const rounds = await screen.findByRole("group", { name: "最近抓取轮次" });
      await waitFor(() => expect(within(rounds).getByRole("button", { name: /加载更早轮次.*10 \/ 50/ })).toBeInTheDocument());

      serverIds = Array.from({ length: 50 }, (_, index) => 52 - index);
      await pollHealth();
      await waitFor(() => expect(within(rounds).getByRole("button", { name: /合成轮次 52/ })).toBeInTheDocument());
      await waitFor(() => expect(within(rounds).getByRole("button", { name: /加载更早轮次.*10 \/ 50/ })).toBeInTheDocument());
      expect(idsOf(rounds)).toEqual([52, 51, 50, 49, 48, 47, 46, 45, 44, 43]);
      expect(sourceRounds.mock.calls.map((args) => args[2])).toEqual([0, 0]);

      const user = userEvent.setup();
      await user.click(within(rounds).getByRole("button", { name: /加载更早轮次/ }));
      await waitFor(() => expect(within(rounds).getByRole("button", { name: /加载更早轮次.*20 \/ 50/ })).toBeInTheDocument());
      expect(idsOf(rounds)).toEqual(Array.from({ length: 20 }, (_, index) => 52 - index));
      expect(sourceRounds.mock.calls.map((args) => args[2])).toEqual([0, 0, 10]);
    });

    it("已加载多页后自动刷新保留已加载轮次、历史选择并修正下一页 offset", async () => {
      const user = userEvent.setup();
      let serverIds = Array.from({ length: 25 }, (_, index) => 25 - index);
      sourceRounds.mockImplementation(async (_sid, _limit, offset: number) => syntheticPage(serverIds, offset));
      sourceHealth.mockResolvedValueOnce(snapshot([snapshotItem([25, 24, 23, 22, 21])]))
        .mockResolvedValue(snapshot([snapshotItem([26, 25, 24, 23, 22])]));
      renderPanel();
      const rounds = await screen.findByRole("group", { name: "最近抓取轮次" });
      await waitFor(() => expect(within(rounds).getByRole("button", { name: /加载更早轮次.*10 \/ 25/ })).toBeInTheDocument());
      await user.click(within(rounds).getByRole("button", { name: /加载更早轮次/ }));
      await waitFor(() => expect(within(rounds).getByRole("button", { name: /加载更早轮次.*20 \/ 25/ })).toBeInTheDocument());
      await user.click(within(rounds).getByRole("button", { name: /合成轮次 7/ }));
      expect(within(rounds).getByLabelText("所选轮次详情")).toHaveTextContent(/历史轮次：.*#7/);

      serverIds = Array.from({ length: 26 }, (_, index) => 26 - index);
      await pollHealth();
      await waitFor(() => expect(within(rounds).getByRole("button", { name: /合成轮次 26/ })).toBeInTheDocument());
      expect(within(rounds).getByLabelText("所选轮次详情")).toHaveTextContent(/历史轮次：.*#7/);
      expect(within(rounds).getByRole("button", { name: /加载更早轮次.*21 \/ 26/ })).toBeInTheDocument();
      expect(idsOf(rounds)).toEqual(serverIds.slice(0, 21));

      await user.click(within(rounds).getByRole("button", { name: /加载更早轮次/ }));
      await waitFor(() => expect(within(rounds).getAllByRole("button", { name: /合成轮次 \d+/ })).toHaveLength(26));
      expect(idsOf(rounds)).toEqual(serverIds);
      expect(within(rounds).getByLabelText("所选轮次详情")).toHaveTextContent(/历史轮次：.*#7/);
      expect(sourceRounds.mock.calls.map((args) => args[2])).toEqual([0, 10, 21]);
      expect(sourceRound).not.toHaveBeenCalled();
    });

    it("分页期间服务端插入新轮次造成 offset 漂移时，有限重读首页恢复连续性与加载入口", async () => {
      const user = userEvent.setup();
      let serverIds = Array.from({ length: 15 }, (_, index) => 15 - index);
      sourceRounds.mockImplementation(async (_sid, _limit, offset: number) => syntheticPage(serverIds, offset));
      sourceHealth.mockResolvedValue(snapshot([snapshotItem([15, 14, 13, 12, 11])]));
      renderPanel();
      const rounds = await screen.findByRole("group", { name: "最近抓取轮次" });
      await waitFor(() => expect(within(rounds).getByRole("button", { name: /加载更早轮次.*10 \/ 15/ })).toBeInTheDocument());

      serverIds = Array.from({ length: 17 }, (_, index) => 17 - index);
      await user.click(within(rounds).getByRole("button", { name: /加载更早轮次/ }));
      await waitFor(() => expect(within(rounds).getByRole("button", { name: /合成轮次 17/ })).toBeInTheDocument());
      await waitFor(() => expect(within(rounds).getByRole("button", { name: /加载更早轮次.*10 \/ 17/ })).toBeInTheDocument());
      expect(idsOf(rounds)).toEqual([17, 16, 15, 14, 13, 12, 11, 10, 9, 8]);
      expect(sourceRounds.mock.calls.map((args) => args[2])).toEqual([0, 10, 0]);

      await user.click(within(rounds).getByRole("button", { name: /加载更早轮次/ }));
      await waitFor(() => expect(within(rounds).getAllByRole("button", { name: /合成轮次 \d+/ })).toHaveLength(17));
      expect(idsOf(rounds)).toEqual(serverIds);
      expect(sourceRounds.mock.calls.map((args) => args[2])).toEqual([0, 10, 0, 10]);
    });

    it("切源时忽略前一来源迟到的校准响应，返回后重新校准当前来源", async () => {
      const user = userEvent.setup();
      const reconcile = deferred<SourceRoundsResponse>();
      let aCalls = 0;
      sourceRounds.mockImplementation(async (sid: number, _limit: number, offset: number) => {
        if (sid === 2) return { source_id: 2, total: 5, limit: 10, offset, items: [20, 19, 18, 17, 16].slice(offset, offset + 10).map(syntheticRound) };
        aCalls += 1;
        if (aCalls === 1) return syntheticPage([10, 9, 8, 7, 6, 5, 4, 3, 2, 1], offset, 10);
        if (aCalls === 2) return reconcile.promise;
        return syntheticPage([16, 15, 14, 13, 12, 11, 10, 9, 8, 7, 6, 5, 4, 3, 2, 1], offset, 16);
      });
      const bItem = item({ id: 2, name: "乙源", kind: "javbus", kind_label: "JavBus", latest_round: syntheticRound(20), rounds: [20, 19, 18, 17, 16].map(syntheticRound) });
      sourceHealth.mockResolvedValueOnce(snapshot([snapshotItem([10, 9, 8, 7, 6]), bItem]))
        .mockResolvedValue(snapshot([snapshotItem([16, 15, 14, 13, 12]), bItem]));
      renderPanel();
      const detail = await screen.findByRole("region", { name: /JavBus 合成源 采集状态/ });
      await waitFor(() => expect(detail.textContent).toContain("#10"));

      await pollHealth();
      await waitFor(() => expect(aCalls).toBe(2));
      await user.click(within(screen.getByRole("navigation", { name: "采集源列表" })).getByRole("button", { name: /乙源/ }));
      const bDetail = await screen.findByRole("region", { name: /乙源 采集状态/ });
      await waitFor(() => expect(bDetail.textContent).toContain("#20"));
      await act(async () => { reconcile.resolve(syntheticPage([16, 15, 14, 13, 12, 11, 10, 9, 8, 7], 0, 16)); });
      expect(bDetail.textContent).toContain("#20");
      expect(bDetail.textContent).not.toContain("#16");

      await user.click(within(screen.getByRole("navigation", { name: "采集源列表" })).getByRole("button", { name: /JavBus 合成源/ }));
      const aDetail = await screen.findByRole("region", { name: /JavBus 合成源 采集状态/ });
      await waitFor(() => expect(aDetail.textContent).toContain("#16"));
      expect(aDetail.textContent).toContain("加载更早轮次（已显示 10 / 16）");
    });

    it("空列表收到满窗5轮快照时有限校准首页，恢复准确 total 与加载更早入口", async () => {
      const user = userEvent.setup();
      sourceRounds.mockResolvedValueOnce({ source_id: 1, total: 0, limit: 10, offset: 0, items: [] });
      sourceHealth.mockResolvedValueOnce(snapshot([item({
        id: 1, name: "空后满窗源", kind: "javbus", kind_label: "JavBus",
        rounds: [], latest_round: null, last_attempt_round: null, last_attempt_at: null,
      })]));
      renderPanel();
      const rounds = await screen.findByRole("group", { name: "最近抓取轮次" });
      await waitFor(() => expect(within(rounds).getByText(/尚无轮次记录/)).toBeInTheDocument());
      const serverIds = [10, 9, 8, 7, 6, 5, 4, 3, 2, 1];
      sourceRounds.mockImplementation(async (_sid, _limit, offset: number) => syntheticPage(serverIds, offset));
      sourceHealth.mockResolvedValue(snapshot([snapshotItem([10, 9, 8, 7, 6], { name: "空后满窗源" })]));
      await pollHealth();
      await waitFor(() => expect(within(rounds).getByRole("button", { name: /合成轮次 10/ })).toBeInTheDocument());
      await waitFor(() => expect(within(rounds).getByRole("button", { name: /加载更早轮次.*5 \/ 10/ })).toBeInTheDocument());
      expect(idsOf(rounds)).toEqual([10, 9, 8, 7, 6]);
      expect(sourceRounds.mock.calls.map((args) => args[2])).toEqual([0, 0]);

      await user.click(within(rounds).getByRole("button", { name: /加载更早轮次/ }));
      await waitFor(() => expect(idsOf(rounds)).toEqual(serverIds));
      expect(sourceRounds.mock.calls.map((args) => args[2])).toEqual([0, 0, 5]);
      expect(within(rounds).queryByRole("button", { name: /加载更早轮次/ })).toBeNull();
    });

    it("total=49 时快照新增2轮跨过50轮保留上限，有限校准为50并保留分页连续性", async () => {
      const user = userEvent.setup();
      let serverIds = Array.from({ length: 49 }, (_, index) => 49 - index);
      sourceRounds.mockImplementation(async (_sid, _limit, offset: number) => syntheticPage(serverIds, offset));
      sourceHealth.mockResolvedValueOnce(snapshot([snapshotItem([49, 48, 47, 46, 45])]))
        .mockResolvedValue(snapshot([snapshotItem([51, 50, 49, 48, 47])]));
      renderPanel();
      const rounds = await screen.findByRole("group", { name: "最近抓取轮次" });
      await waitFor(() => expect(within(rounds).getByRole("button", { name: /加载更早轮次.*10 \/ 49/ })).toBeInTheDocument());

      serverIds = Array.from({ length: 50 }, (_, index) => 51 - index);
      await pollHealth();
      await waitFor(() => expect(within(rounds).getByRole("button", { name: /合成轮次 51/ })).toBeInTheDocument());
      await waitFor(() => expect(within(rounds).getByRole("button", { name: /加载更早轮次.*10 \/ 50/ })).toBeInTheDocument());
      expect(idsOf(rounds)).toEqual([51, 50, 49, 48, 47, 46, 45, 44, 43, 42]);
      expect(sourceRounds.mock.calls.map((args) => args[2])).toEqual([0, 0]);
      expect(within(rounds).queryByText(/\/ 51/)).toBeNull();

      await user.click(within(rounds).getByRole("button", { name: /加载更早轮次/ }));
      await waitFor(() => expect(within(rounds).getByRole("button", { name: /加载更早轮次.*20 \/ 50/ })).toBeInTheDocument());
      expect(idsOf(rounds)).toEqual(Array.from({ length: 20 }, (_, index) => 51 - index));
      expect(new Set(idsOf(rounds)).size).toBe(20);
      expect(sourceRounds.mock.calls.map((args) => args[2])).toEqual([0, 0, 10]);
    });

    it("total=48 时快照新增2轮恰好到50轮上限，不误触发首页校准", async () => {
      let serverIds = Array.from({ length: 48 }, (_, index) => 48 - index);
      sourceRounds.mockImplementation(async (_sid, _limit, offset: number) => syntheticPage(serverIds, offset));
      sourceHealth.mockResolvedValueOnce(snapshot([snapshotItem([48, 47, 46, 45, 44])]))
        .mockResolvedValue(snapshot([snapshotItem([50, 49, 48, 47, 46])]));
      renderPanel();
      const rounds = await screen.findByRole("group", { name: "最近抓取轮次" });
      await waitFor(() => expect(within(rounds).getByRole("button", { name: /加载更早轮次.*10 \/ 48/ })).toBeInTheDocument());

      serverIds = Array.from({ length: 50 }, (_, index) => 50 - index);
      await pollHealth();
      await waitFor(() => expect(within(rounds).getByRole("button", { name: /合成轮次 50/ })).toBeInTheDocument());
      expect(idsOf(rounds)).toEqual([50, 49, 48, 47, 46, 45, 44, 43, 42, 41, 40, 39]);
      expect(within(rounds).getByRole("button", { name: /加载更早轮次.*12 \/ 50/ })).toBeInTheDocument();
      expect(sourceRounds.mock.calls.map((args) => args[2])).toEqual([0]);
    });

    it("校准在途收到更新快照时丢弃旧校准响应，有界重校准到最新首页 10/18", async () => {
      const calibration = deferred<SourceRoundsResponse>();
      const oldIds = [10, 9, 8, 7, 6, 5, 4, 3, 2, 1];
      const latestIds = Array.from({ length: 18 }, (_, index) => 18 - index);
      let calls = 0;
      sourceRounds.mockImplementation(async (_sid, _limit, offset: number) => {
        calls += 1;
        if (calls === 1) return syntheticPage(oldIds, offset);
        if (calls === 2) return calibration.promise;
        return syntheticPage(latestIds, offset);
      });
      sourceHealth.mockResolvedValueOnce(snapshot([snapshotItem([10, 9, 8, 7, 6])]))
        .mockResolvedValue(snapshot([snapshotItem([16, 15, 14, 13, 12])]))
        .mockResolvedValue(snapshot([snapshotItem([18, 17, 16, 15, 14])]));
      renderPanel();
      const rounds = await screen.findByRole("group", { name: "最近抓取轮次" });
      await waitFor(() => expect(idsOf(rounds)).toEqual(oldIds));

      await pollHealth();
      await waitFor(() => expect(calls).toBe(2));
      await pollHealth();
      expect(calls).toBe(2);

      await act(async () => {
        calibration.resolve(syntheticPage([16, 15, 14, 13, 12, 11, 10, 9, 8, 7], 0, 16));
        await Promise.resolve(); await Promise.resolve();
      });
      await waitFor(() => expect(within(rounds).getByRole("button", { name: /加载更早轮次.*10 \/ 18/ })).toBeInTheDocument());
      expect(idsOf(rounds)).toEqual(latestIds.slice(0, 10));
      expect(calls).toBe(3);
      expect(sourceRounds.mock.calls.map((args) => args[2])).toEqual([0, 0, 0]);

      await pollHealth();
      expect(calls).toBe(3);
      expect(within(rounds).getByRole("button", { name: /加载更早轮次.*10 \/ 18/ })).toBeInTheDocument();
    });

    it("空页满窗校准在途收到更新快照时保留合并轮次并校准 total 为 7/12", async () => {
      const user = userEvent.setup();
      const calibration = deferred<SourceRoundsResponse>();
      const serverIds = [12, 11, 10, 9, 8, 7, 6, 5, 4, 3, 2, 1];
      let calls = 0;
      sourceRounds.mockImplementation(async (_sid, _limit, offset: number) => {
        calls += 1;
        if (calls === 1) return { source_id: 1, total: 0, limit: 10, offset: 0, items: [] };
        if (calls === 2) return calibration.promise;
        return syntheticPage(serverIds, offset);
      });
      sourceHealth.mockResolvedValueOnce(snapshot([item({
        id: 1, name: "空页并发源", kind: "javbus", kind_label: "JavBus",
        rounds: [], latest_round: null, last_attempt_round: null, last_attempt_at: null,
      })]))
        .mockResolvedValueOnce(snapshot([snapshotItem([10, 9, 8, 7, 6], { name: "空页并发源" })]))
        .mockResolvedValue(snapshot([snapshotItem([12, 11, 10, 9, 8], { name: "空页并发源" })]));
      renderPanel();
      const rounds = await screen.findByRole("group", { name: "最近抓取轮次" });
      await waitFor(() => expect(within(rounds).getByText(/尚无轮次记录/)).toBeInTheDocument());

      await pollHealth();
      await waitFor(() => expect(calls).toBe(2));
      await pollHealth();
      expect(calls).toBe(2);

      await act(async () => {
        calibration.resolve(syntheticPage([10, 9, 8, 7, 6, 5, 4, 3, 2, 1], 0, 10));
        await Promise.resolve(); await Promise.resolve();
      });
      await waitFor(() => expect(within(rounds).getByRole("button", { name: /加载更早轮次.*7 \/ 12/ })).toBeInTheDocument());
      expect(idsOf(rounds)).toEqual([12, 11, 10, 9, 8, 7, 6]);
      expect(calls).toBe(3);
      expect(sourceRounds.mock.calls.map((args) => args[2])).toEqual([0, 0, 0]);

      await user.click(within(rounds).getByRole("button", { name: /加载更早轮次/ }));
      await waitFor(() => expect(idsOf(rounds)).toEqual(serverIds));
      expect(sourceRounds.mock.calls.map((args) => args[2])).toEqual([0, 0, 0, 7]);
      expect(within(rounds).queryByRole("button", { name: /加载更早轮次/ })).toBeNull();
    });

    it("过期校准响应不覆盖已选历史轮次，修正首页后仍经只读详情核对保留", async () => {
      const user = userEvent.setup();
      const calibration = deferred<SourceRoundsResponse>();
      const oldIds = [10, 9, 8, 7, 6, 5, 4, 3, 2, 1];
      const latestIds = Array.from({ length: 18 }, (_, index) => 18 - index);
      let calls = 0;
      sourceRounds.mockImplementation(async (_sid, _limit, offset: number) => {
        calls += 1;
        if (calls === 1) return syntheticPage(oldIds, offset);
        if (calls === 2) return calibration.promise;
        return syntheticPage(latestIds, offset);
      });
      sourceRound.mockImplementation(async (roundId: number, sourceId: number) => {
        if (roundId === 8 && sourceId === 1) {
          return { ...syntheticRound(8), source_id: 1, outcome_label: "历史保留 #8" };
        }
        throw Object.assign(new Error("not found"), { status: 404 });
      });
      sourceHealth.mockResolvedValueOnce(snapshot([snapshotItem([10, 9, 8, 7, 6])]))
        .mockResolvedValue(snapshot([snapshotItem([16, 15, 14, 13, 12])]))
        .mockResolvedValue(snapshot([snapshotItem([18, 17, 16, 15, 14])]));
      renderPanel();
      const rounds = await screen.findByRole("group", { name: "最近抓取轮次" });
      await waitFor(() => expect(idsOf(rounds)).toEqual(oldIds));
      await user.click(within(rounds).getByRole("button", { name: /合成轮次 8/ }));
      expect(within(rounds).getByLabelText("所选轮次详情")).toHaveTextContent(/历史轮次：.*#8/);

      await pollHealth();
      await waitFor(() => expect(calls).toBe(2));
      await pollHealth();
      await act(async () => {
        calibration.resolve(syntheticPage([16, 15, 14, 13, 12, 11, 10, 9, 8, 7], 0, 16));
        await Promise.resolve(); await Promise.resolve();
      });
      await waitFor(() => expect(calls).toBe(3));
      await waitFor(() => expect(within(rounds).getByLabelText("所选轮次详情")).toHaveTextContent("历史保留 #8"));
      expect(sourceRound).toHaveBeenCalledWith(8, 1, expect.anything());
      expect(within(rounds).getByLabelText("所选轮次详情")).toHaveTextContent(/历史轮次：.*#8/);
      expect(within(rounds).queryByText(/所选历史轮次已过期或被清理/)).toBeNull();
    });

    it("校准响应连续过期时最多自动重试一次，不形成循环请求", async () => {
      const calibration = deferred<SourceRoundsResponse>();
      const oldIds = [10, 9, 8, 7, 6, 5, 4, 3, 2, 1];
      let calls = 0;
      sourceRounds.mockImplementation(async (_sid, _limit, offset: number) => {
        calls += 1;
        if (calls === 1) return syntheticPage(oldIds, offset);
        if (calls === 2) return calibration.promise;
        return syntheticPage([16, 15, 14, 13, 12, 11, 10, 9, 8, 7], offset, 16);
      });
      sourceHealth.mockResolvedValueOnce(snapshot([snapshotItem([10, 9, 8, 7, 6])]))
        .mockResolvedValue(snapshot([snapshotItem([16, 15, 14, 13, 12])]))
        .mockResolvedValue(snapshot([snapshotItem([18, 17, 16, 15, 14])]));
      renderPanel();
      const rounds = await screen.findByRole("group", { name: "最近抓取轮次" });
      await waitFor(() => expect(idsOf(rounds)).toEqual(oldIds));

      await pollHealth();
      await waitFor(() => expect(calls).toBe(2));
      await pollHealth();
      await act(async () => {
        calibration.resolve(syntheticPage([16, 15, 14, 13, 12, 11, 10, 9, 8, 7], 0, 16));
        await Promise.resolve(); await Promise.resolve(); await Promise.resolve();
      });
      await waitFor(() => expect(calls).toBe(3));
      await act(async () => { await Promise.resolve(); await Promise.resolve(); });
      expect(calls).toBe(3);
      expect(sourceRounds.mock.calls.map((args) => args[2])).toEqual([0, 0, 0]);
    });

    it("分页请求在途时快照推进 total，旧 append 保留 22/27、历史选择并续页到 27", async () => {
      const user = userEvent.setup();
      const append = deferred<SourceRoundsResponse>();
      const oldIds = Array.from({ length: 25 }, (_, index) => 25 - index);
      const newIds = [27, 26, ...oldIds];
      let calls = 0;
      sourceRounds.mockImplementation(async (_sid, _limit, offset: number) => {
        calls += 1;
        if (calls === 1) return syntheticPage(oldIds, offset);
        if (calls === 2) return append.promise;
        return syntheticPage(newIds, offset);
      });
      sourceHealth.mockResolvedValueOnce(snapshot([snapshotItem([25, 24, 23, 22, 21])]));
      renderPanel();
      const rounds = await screen.findByRole("group", { name: "最近抓取轮次" });
      await waitFor(() => expect(within(rounds).getByRole("button", { name: /加载更早轮次.*10 \/ 25/ })).toBeInTheDocument());
      await user.click(within(rounds).getByRole("button", { name: /合成轮次 20/ }));
      expect(within(rounds).getByLabelText("所选轮次详情")).toHaveTextContent(/历史轮次：.*#20/);

      await user.click(within(rounds).getByRole("button", { name: /加载更早轮次/ }));
      await waitFor(() => expect(calls).toBe(2));
      sourceHealth.mockResolvedValue(snapshot([snapshotItem([27, 26, 25, 24, 23])]));
      await pollHealth();
      await act(async () => {
        append.resolve(syntheticPage(oldIds, 10, 25));
        await Promise.resolve(); await Promise.resolve(); await Promise.resolve();
      });
      await waitFor(() => expect(within(rounds).getByRole("button", { name: /加载更早轮次.*22 \/ 27/ })).toBeInTheDocument());
      expect(idsOf(rounds)).toEqual(newIds.slice(0, 22));
      expect(within(rounds).getByLabelText("所选轮次详情")).toHaveTextContent(/历史轮次：.*#20/);
      expect(sourceRound).not.toHaveBeenCalled();

      await user.click(within(rounds).getByRole("button", { name: /加载更早轮次/ }));
      await waitFor(() => expect(idsOf(rounds)).toEqual(newIds));
      expect(sourceRounds.mock.calls.map((args) => args[2])).toEqual([0, 10, 22]);
      expect(within(rounds).queryByRole("button", { name: /加载更早轮次/ })).toBeNull();
    });

    it("append 旧页先到、新快照随后推进时仍连续分页不回退", async () => {
      const user = userEvent.setup();
      const append = deferred<SourceRoundsResponse>();
      const oldIds = Array.from({ length: 25 }, (_, index) => 25 - index);
      const newIds = [27, 26, ...oldIds];
      let calls = 0;
      sourceRounds.mockImplementation(async (_sid, _limit, offset: number) => {
        calls += 1;
        if (calls === 1) return syntheticPage(oldIds, offset);
        if (calls === 2) return append.promise;
        return syntheticPage(newIds, offset);
      });
      sourceHealth.mockResolvedValueOnce(snapshot([snapshotItem([25, 24, 23, 22, 21])]));
      renderPanel();
      const rounds = await screen.findByRole("group", { name: "最近抓取轮次" });
      await waitFor(() => expect(within(rounds).getByRole("button", { name: /加载更早轮次.*10 \/ 25/ })).toBeInTheDocument());
      await user.click(within(rounds).getByRole("button", { name: /加载更早轮次/ }));
      await waitFor(() => expect(calls).toBe(2));

      await act(async () => {
        append.resolve(syntheticPage(oldIds, 10, 25));
        await Promise.resolve(); await Promise.resolve();
      });
      await waitFor(() => expect(within(rounds).getByRole("button", { name: /加载更早轮次.*20 \/ 25/ })).toBeInTheDocument());
      sourceHealth.mockResolvedValue(snapshot([snapshotItem([27, 26, 25, 24, 23])]));
      await pollHealth();
      await waitFor(() => expect(within(rounds).getByRole("button", { name: /加载更早轮次.*22 \/ 27/ })).toBeInTheDocument());
      expect(idsOf(rounds)).toEqual(newIds.slice(0, 22));

      await user.click(within(rounds).getByRole("button", { name: /加载更早轮次/ }));
      await waitFor(() => expect(idsOf(rounds)).toEqual(newIds));
      expect(sourceRounds.mock.calls.map((args) => args[2])).toEqual([0, 10, 22]);
    });

    it("append 重叠触发校准失败时保留旧页与 total，不自动循环", async () => {
      const user = userEvent.setup();
      const append = deferred<SourceRoundsResponse>();
      const oldIds = Array.from({ length: 25 }, (_, index) => 25 - index);
      const newIds = [27, 26, ...oldIds];
      let calls = 0;
      sourceRounds.mockImplementation(async (_sid, _limit, offset: number) => {
        calls += 1;
        if (calls === 1) return syntheticPage(oldIds, offset);
        if (calls === 2) return append.promise;
        if (calls === 3) throw new Error("重叠校准失败");
        return syntheticPage(newIds, offset);
      });
      sourceHealth.mockResolvedValueOnce(snapshot([snapshotItem([25, 24, 23, 22, 21])]));
      renderPanel();
      const rounds = await screen.findByRole("group", { name: "最近抓取轮次" });
      await waitFor(() => expect(within(rounds).getByRole("button", { name: /加载更早轮次.*10 \/ 25/ })).toBeInTheDocument());
      await user.click(within(rounds).getByRole("button", { name: /加载更早轮次/ }));
      await waitFor(() => expect(calls).toBe(2));
      await act(async () => {
        append.resolve(syntheticPage(newIds, 10, 27));
        await Promise.resolve(); await Promise.resolve();
      });
      expect(await within(rounds).findByText(/读取轮次失败：重叠校准失败/)).toBeInTheDocument();
      expect(idsOf(rounds)).toEqual(oldIds.slice(0, 10));
      expect(within(rounds).getByRole("button", { name: /加载更早轮次.*10 \/ 25/ })).toBeInTheDocument();
      expect(sourceRounds.mock.calls.map((args) => args[2])).toEqual([0, 10, 0]);
      await act(async () => { await Promise.resolve(); await Promise.resolve(); });
      expect(calls).toBe(3);
    });

    it("满50滚动并发时校准失败保留旧轮次，迟到旧 append 被忽略且同快照不重复触发", async () => {
      const user = userEvent.setup();
      const append = deferred<SourceRoundsResponse>();
      const oldIds = Array.from({ length: 50 }, (_, index) => 50 - index);
      let calls = 0;
      sourceRounds.mockImplementation(async (_sid, _limit, offset: number) => {
        calls += 1;
        if (calls === 1) return syntheticPage(oldIds, offset);
        if (calls === 2) return append.promise;
        throw new Error("滚动校准失败");
      });
      sourceHealth.mockResolvedValueOnce(snapshot([snapshotItem([50, 49, 48, 47, 46])]));
      renderPanel();
      const rounds = await screen.findByRole("group", { name: "最近抓取轮次" });
      await waitFor(() => expect(within(rounds).getByRole("button", { name: /加载更早轮次.*10 \/ 50/ })).toBeInTheDocument());
      await user.click(within(rounds).getByRole("button", { name: /加载更早轮次/ }));
      await waitFor(() => expect(calls).toBe(2));
      sourceHealth.mockResolvedValue(snapshot([snapshotItem([52, 51, 50, 49, 48])]));
      await pollHealth();
      await waitFor(() => expect(within(rounds).getByText(/读取轮次失败：滚动校准失败/)).toBeInTheDocument());
      await act(async () => {
        append.resolve(syntheticPage(oldIds, 10, 50));
        await Promise.resolve(); await Promise.resolve();
      });
      expect(calls).toBe(3);
      expect(idsOf(rounds)).toEqual(oldIds.slice(0, 10));
      expect(within(rounds).getByRole("button", { name: /加载更早轮次.*10 \/ 50/ })).toBeInTheDocument();
      await pollHealth();
      await act(async () => { await Promise.resolve(); await Promise.resolve(); });
      expect(calls).toBe(3);
      expect(sourceRounds.mock.calls.map((args) => args[2])).toEqual([0, 10, 0]);
    });

    it("第二次校准过期后同一快照不再触发，新 ID 可恢复；校准失败后手动刷新可恢复", async () => {
      const user = userEvent.setup();
      const calibration = deferred<SourceRoundsResponse>();
      const oldIds = [10, 9, 8, 7, 6, 5, 4, 3, 2, 1];
      let calls = 0;
      sourceRounds.mockImplementation(async (_sid, _limit, offset: number) => {
        calls += 1;
        if (calls === 1) return syntheticPage(oldIds, offset);
        if (calls === 2) return calibration.promise;
        if (calls === 3) return syntheticPage([16, 15, 14, 13, 12, 11, 10, 9, 8, 7], offset, 16);
        if (calls === 4) return syntheticPage([20, 19, 18, 17, 16, 15, 14, 13, 12, 11], offset, 20);
        return syntheticPage([18, 17, 16, 15, 14, 13, 12, 11, 10, 9], offset, 18);
      });
      sourceHealth.mockResolvedValueOnce(snapshot([snapshotItem([10, 9, 8, 7, 6])]));
      renderPanel();
      const rounds = await screen.findByRole("group", { name: "最近抓取轮次" });
      await waitFor(() => expect(idsOf(rounds)).toEqual(oldIds));
      sourceHealth.mockResolvedValue(snapshot([snapshotItem([16, 15, 14, 13, 12])]));
      await pollHealth();
      await waitFor(() => expect(calls).toBe(2));
      sourceHealth.mockResolvedValue(snapshot([snapshotItem([18, 17, 16, 15, 14])]));
      await pollHealth();
      await act(async () => {
        calibration.resolve(syntheticPage([16, 15, 14, 13, 12, 11, 10, 9, 8, 7], 0, 16));
        await Promise.resolve(); await Promise.resolve(); await Promise.resolve();
      });
      await waitFor(() => expect(calls).toBe(3));
      await pollHealth();
      await act(async () => { await Promise.resolve(); await Promise.resolve(); });
      expect(calls).toBe(3);
      expect(idsOf(rounds)).toEqual(oldIds);

      sourceHealth.mockResolvedValue(snapshot([snapshotItem([20, 19, 18, 17, 16])]));
      await pollHealth();
      await waitFor(() => expect(calls).toBe(4));
      await waitFor(() => expect(within(rounds).getByRole("button", { name: /加载更早轮次.*10 \/ 20/ })).toBeInTheDocument());
      expect(idsOf(rounds)).toEqual([20, 19, 18, 17, 16, 15, 14, 13, 12, 11]);
      await pollHealth();
      await act(async () => { await Promise.resolve(); await Promise.resolve(); });
      expect(calls).toBe(4);

      // 第二次校准失败路径：同一旧快照不重触发，手动刷新强制恢复当前最新 ID
      const failureCal = deferred<SourceRoundsResponse>();
      cleanup();
      let failCalls = 0;
      sourceRounds.mockReset();
      sourceRounds.mockImplementation(async (_sid, _limit, offset: number) => {
        failCalls += 1;
        if (failCalls === 1) return syntheticPage(oldIds, offset);
        if (failCalls === 2) return failureCal.promise;
        if (failCalls === 3) throw new Error("第二次校准失败");
        return syntheticPage([18, 17, 16, 15, 14, 13, 12, 11, 10, 9], offset, 18);
      });
      sourceHealth.mockReset();
      sourceHealth.mockResolvedValueOnce(snapshot([snapshotItem([10, 9, 8, 7, 6])]));
      renderPanel();
      const rounds2 = await screen.findByRole("group", { name: "最近抓取轮次" });
      await waitFor(() => expect(idsOf(rounds2)).toEqual(oldIds));
      sourceHealth.mockResolvedValue(snapshot([snapshotItem([16, 15, 14, 13, 12])]));
      await pollHealth();
      await waitFor(() => expect(failCalls).toBe(2));
      sourceHealth.mockResolvedValue(snapshot([snapshotItem([18, 17, 16, 15, 14])]));
      await pollHealth();
      await act(async () => {
        failureCal.resolve(syntheticPage([16, 15, 14, 13, 12, 11, 10, 9, 8, 7], 0, 16));
        await Promise.resolve(); await Promise.resolve(); await Promise.resolve();
      });
      await waitFor(() => expect(failCalls).toBe(3));
      expect(await within(rounds2).findByText(/读取轮次失败：第二次校准失败/)).toBeInTheDocument();
      await pollHealth();
      await act(async () => { await Promise.resolve(); await Promise.resolve(); });
      expect(failCalls).toBe(3);
      await user.click(screen.getByRole("button", { name: "刷新状态" }));
      await waitFor(() => expect(failCalls).toBe(4));
      await waitFor(() => expect(within(rounds2).getByRole("button", { name: /加载更早轮次.*10 \/ 18/ })).toBeInTheDocument());
      expect(idsOf(rounds2)).toEqual([18, 17, 16, 15, 14, 13, 12, 11, 10, 9]);
      expect(within(rounds2).queryByText(/读取轮次失败/)).toBeNull();
    });

    it("空页满窗校准失败标记总数未知，同 ID 不重试，新 ID 一次有界恢复为 7/12", async () => {
      const user = userEvent.setup();
      const calibration = deferred<SourceRoundsResponse>();
      const serverIds = Array.from({ length: 12 }, (_, index) => 12 - index);
      let calls = 0;
      sourceRounds.mockImplementation(async (_sid, _limit, offset: number) => {
        calls += 1;
        if (calls === 1) return { source_id: 1, total: 0, limit: 10, offset: 0, items: [] };
        if (calls === 2) return calibration.promise;
        return syntheticPage(serverIds, offset);
      });
      sourceHealth.mockResolvedValueOnce(snapshot([item({
        id: 1, name: "空页失败源", kind: "javbus", kind_label: "JavBus",
        rounds: [], latest_round: null, last_attempt_round: null, last_attempt_at: null,
      })]));
      renderPanel();
      const rounds = await screen.findByRole("group", { name: "最近抓取轮次" });
      await waitFor(() => expect(within(rounds).getByText(/尚无轮次记录/)).toBeInTheDocument());
      sourceHealth.mockResolvedValue(snapshot([snapshotItem([10, 9, 8, 7, 6], { name: "空页失败源" })]));
      await pollHealth();
      await waitFor(() => expect(calls).toBe(2));
      await act(async () => {
        calibration.reject(new Error("校准失败"));
        await Promise.resolve(); await Promise.resolve(); await Promise.resolve();
      });
      expect(await within(rounds).findByText(/读取轮次失败：校准失败/)).toBeInTheDocument();
      expect(calls).toBe(2);
      expect(idsOf(rounds)).toEqual([10, 9, 8, 7, 6]);
      expect(within(rounds).getByText(/轮次总数未知/)).toBeInTheDocument();
      expect(within(rounds).queryByRole("button", { name: /加载更早轮次/ })).toBeNull();

      // 同一最新 ID 快照不重复触发校准
      await pollHealth();
      await act(async () => { await Promise.resolve(); await Promise.resolve(); });
      expect(calls).toBe(2);
      expect(within(rounds).getByText(/轮次总数未知/)).toBeInTheDocument();

      // 新 ID 重叠快照允许一次有界恢复，恢复后显示准确 total=12 与加载入口
      sourceHealth.mockResolvedValue(snapshot([snapshotItem([12, 11, 10, 9, 8], { name: "空页失败源" })]));
      await pollHealth();
      await waitFor(() => expect(calls).toBe(3));
      await waitFor(() => expect(within(rounds).getByRole("button", { name: /加载更早轮次.*7 \/ 12/ })).toBeInTheDocument());
      expect(idsOf(rounds)).toEqual([12, 11, 10, 9, 8, 7, 6]);
      expect(within(rounds).queryByText(/轮次总数未知/)).toBeNull();
      expect(within(rounds).queryByText(/读取轮次失败/)).toBeNull();
      expect(sourceRounds.mock.calls.map((args) => args[2])).toEqual([0, 0, 0]);

      await user.click(within(rounds).getByRole("button", { name: /加载更早轮次/ }));
      await waitFor(() => expect(idsOf(rounds)).toEqual(serverIds));
      expect(sourceRounds.mock.calls.map((args) => args[2])).toEqual([0, 0, 0, 7]);
      expect(within(rounds).queryByRole("button", { name: /加载更早轮次/ })).toBeNull();
    });

    it("空页失败后新 ID 校准再失败仍提示未知且同 ID 不循环，手动刷新恢复 10/12", async () => {
      const user = userEvent.setup();
      const calibration = deferred<SourceRoundsResponse>();
      const serverIds = Array.from({ length: 12 }, (_, index) => 12 - index);
      let calls = 0;
      sourceRounds.mockImplementation(async (_sid, _limit, offset: number) => {
        calls += 1;
        if (calls === 1) return { source_id: 1, total: 0, limit: 10, offset: 0, items: [] };
        if (calls === 2) return calibration.promise;
        if (calls === 3) throw new Error("再次校准失败");
        return syntheticPage(serverIds, offset);
      });
      sourceHealth.mockResolvedValueOnce(snapshot([item({
        id: 1, name: "空页二次失败源", kind: "javbus", kind_label: "JavBus",
        rounds: [], latest_round: null, last_attempt_round: null, last_attempt_at: null,
      })]));
      renderPanel();
      const rounds = await screen.findByRole("group", { name: "最近抓取轮次" });
      await waitFor(() => expect(within(rounds).getByText(/尚无轮次记录/)).toBeInTheDocument());
      sourceHealth.mockResolvedValue(snapshot([snapshotItem([10, 9, 8, 7, 6], { name: "空页二次失败源" })]));
      await pollHealth();
      await waitFor(() => expect(calls).toBe(2));
      await act(async () => {
        calibration.reject(new Error("第一次校准失败"));
        await Promise.resolve(); await Promise.resolve();
      });
      expect(await within(rounds).findByText(/读取轮次失败：第一次校准失败/)).toBeInTheDocument();
      sourceHealth.mockResolvedValue(snapshot([snapshotItem([12, 11, 10, 9, 8], { name: "空页二次失败源" })]));
      await pollHealth();
      await waitFor(() => expect(calls).toBe(3));
      expect(await within(rounds).findByText(/读取轮次失败：再次校准失败/)).toBeInTheDocument();
      expect(within(rounds).getByText(/轮次总数未知/)).toBeInTheDocument();
      expect(within(rounds).queryByRole("button", { name: /加载更早轮次/ })).toBeNull();
      expect(calls).toBe(3);

      await pollHealth();
      await act(async () => { await Promise.resolve(); await Promise.resolve(); });
      expect(calls).toBe(3);

      await user.click(screen.getByRole("button", { name: "刷新状态" }));
      await waitFor(() => expect(calls).toBe(4));
      await waitFor(() => expect(within(rounds).getByRole("button", { name: /加载更早轮次.*10 \/ 12/ })).toBeInTheDocument());
      expect(idsOf(rounds)).toEqual([12, 11, 10, 9, 8, 7, 6, 5, 4, 3]);
      expect(within(rounds).queryByText(/轮次总数未知/)).toBeNull();
      expect(within(rounds).queryByText(/读取轮次失败/)).toBeNull();
      expect(sourceRounds.mock.calls.map((args) => args[2])).toEqual([0, 0, 0, 0]);

      await user.click(within(rounds).getByRole("button", { name: /加载更早轮次/ }));
      await waitFor(() => expect(idsOf(rounds)).toEqual(serverIds));
      expect(sourceRounds.mock.calls.map((args) => args[2])).toEqual([0, 0, 0, 0, 10]);
    });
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

  describe("手动重试提示与 JavBus partial/failed 展示合同", () => {
    const initialRetryItem = item({
      id: 3, name: "重试源", kind: "javbus", kind_label: "JavBus",
      status: "never", status_label: "尚未运行", last_attempt_at: null, last_ok_at: null,
      last_result: null, last_count: null, last_new: null, latest_round: null,
      last_attempt_round: null, retry_allowed: true,
    });

    async function runRetry(updated: SourceHealthItem) {
      const user = userEvent.setup();
      sourceHealth.mockResolvedValueOnce(snapshot([initialRetryItem]))
        .mockResolvedValue(snapshot([updated]));
      sourceRounds.mockResolvedValue({ source_id: 3, total: 0, limit: 10, offset: 0, items: [] });
      renderPanel();
      const detail = await screen.findByRole("region", { name: /重试源 采集状态/ });
      await user.click(within(detail).getByRole("button", { name: "刷新" }));
      await waitFor(() => expect(sourceHealth.mock.calls.length).toBeGreaterThanOrEqual(2));
      await waitFor(() => expect(document.querySelectorAll(".toast").length).toBeGreaterThanOrEqual(2));
      const toasts = Array.from(document.querySelectorAll(".toast"));
      return toasts[toasts.length - 1] as HTMLElement;
    }

    it.each([
      ["成功", {
        status: "ok", status_label: "正常", last_result: "ok", outcome: "ok_new", outcome_label: "成功 · 有新入库",
        last_error: null, last_new: 2, last_count: 4,
      }, "toast-ok", /检查完成，新增 2 条/],
      ["部分成功", {
        status: "partial", status_label: "部分失败", last_result: "partial",
        outcome: "partial", outcome_label: "部分成功", last_new: 3, last_count: 5,
        last_error: "JavBus API 部分请求失败（详情 2 条、磁力 0 条），已保留成功解析的版本；失败条目将在后续轮次重试",
      }, "toast-info", /检查部分成功，新增 3 条/],
      ["整轮失败", {
        status: "failed", status_label: "失败", last_result: "failed",
        outcome: "failed", outcome_label: "失败", last_new: 0, last_count: 0,
        last_error: "JavBus API 已尝试 1 个作品，详情失败 1 个、磁力失败 0 个，本次未得到可用磁力",
      }, "toast-err", /检查失败/],
    ] as const)("手动重试完成按%s给出对应提示", async (_label, change, toastClass, text) => {
      const updated = item({ ...initialRetryItem, ...change, last_attempt_at: NOW + 5 });
      const toast = await runRetry(updated);
      expect(toast.className).toContain(toastClass);
      expect(toast.textContent).toMatch(text);
    });

    it("显式 failed 不被 partial 字段覆盖：整轮失败提示优先，前端不改写后端状态字段", async () => {
      const failedRound: SourceRound = {
        id: 61, at: NOW + 5, ok: false, outcome: "failed", outcome_label: "失败",
        stop_reason: "detail_partial", stop_reason_label: "详情页结果不完整",
        reasons: [{ code: "timeout", label: "请求超时", count: 1 }, { code: "detail_partial", label: "详情页结果不完整", count: 1 }],
        stats: { javbus_details_attempted: 1, javbus_details_ok: 0, javbus_details_failed: 1, javbus_items: 0, partial_error: 1 },
      };
      const updated = item({
        ...initialRetryItem,
        status: "partial", status_label: "部分失败", last_result: "partial",
        outcome: "failed", outcome_label: "失败", latest_round: failedRound, last_attempt_round: failedRound,
        last_attempt_at: failedRound.at, last_new: 0, last_count: 0,
        last_error: "JavBus API 已尝试 1 个作品，详情失败 1 个、磁力失败 0 个，本次未得到可用磁力",
      });
      const toast = await runRetry(updated);
      expect(toast.className).toContain("toast-err");
      expect(toast.textContent).toContain("检查失败");
      expect(toast.textContent).not.toContain("部分成功");
      // 前端只读展示后端字段，不根据 javbus_items=0 推断或改写 status/last_result。
      const detail = screen.getByRole("region", { name: /重试源 采集状态/ });
      expect(detail.textContent).toContain("当前状态部分失败");
      expect(detail.textContent).toContain("最近结果失败");
    });

    it("显式 failed 即使没有 last_error 且带 partial 字段也提示整轮失败，不降级为成功/部分成功", async () => {
      const failedRound: SourceRound = {
        id: 62, at: NOW + 6, ok: false, outcome: "failed", outcome_label: "失败",
        reasons: [{ code: "detail_partial", label: "详情页结果不完整", count: 1 }],
        stats: { javbus_details_attempted: 1, javbus_details_ok: 0, javbus_details_failed: 1, javbus_items: 0, partial_error: 1 },
      };
      const updated = item({
        ...initialRetryItem,
        status: "failed", status_label: "失败", last_result: "partial",
        outcome: "failed", outcome_label: "失败", latest_round: failedRound, last_attempt_round: failedRound,
        last_attempt_at: failedRound.at, last_new: 0, last_count: 0, last_error: null,
      });
      const toast = await runRetry(updated);
      expect(toast.className).toContain("toast-err");
      expect(toast.textContent).toContain("检查失败");
      expect(toast.textContent).not.toContain("部分成功");
      expect(toast.textContent).not.toContain("检查完成");
    });

    it("明确成功的重试即使保留旧 last_error 也提示成功并结束检查中", async () => {
      const user = userEvent.setup();
      const oldFailed: SourceRound = {
        id: 31, at: NOW - 60, ok: false, outcome: "failed", outcome_label: "失败",
        stop_reason: "timeout", stop_reason_label: "请求超时",
        reasons: [{ code: "timeout", label: "请求超时", count: 1 }], stats: {},
      };
      const initial = item({
        id: 3, name: "旧错误成功源", status: "failed", status_label: "失败",
        last_attempt_at: oldFailed.at, last_ok_at: NOW - 3600, last_result: "failed",
        last_count: 0, last_new: 0, last_error: "上一轮旧错误：请求超时",
        latest_round: oldFailed, last_attempt_round: oldFailed, latest_round_id: 31,
        outcome: "failed", outcome_label: "失败", retry_allowed: true,
      });
      const newOk: SourceRound = {
        id: 32, at: NOW + 5, ok: true, outcome: "ok_no_new", outcome_label: "成功 · 无新增",
        record_kind: "actual", record_kind_label: "实际尝试", reasons: [], stats: {},
      };
      const updated = item({
        ...initial, status: "ok_empty", status_label: "正常但无新结果",
        last_attempt_at: newOk.at, last_ok_at: newOk.at, last_result: "ok",
        last_count: 5, last_new: 0, last_error: "上一轮旧错误：请求超时",
        latest_round: newOk, last_attempt_round: newOk, latest_round_id: 32,
        outcome: "ok_no_new", outcome_label: "成功 · 无新增",
      });
      sourceHealth.mockResolvedValueOnce(snapshot([initial])).mockResolvedValue(snapshot([updated]));
      sourceRounds.mockResolvedValue({ source_id: 3, total: 2, limit: 10, offset: 0, items: [newOk, oldFailed] });
      renderPanel();
      const detail = await screen.findByRole("region", { name: /旧错误成功源 采集状态/ });
      await user.click(within(detail).getByRole("button", { name: "刷新" }));
      await waitFor(() => expect(sourceHealth.mock.calls.length).toBeGreaterThanOrEqual(2));
      await waitFor(() => expect(document.querySelectorAll(".toast").length).toBeGreaterThanOrEqual(2));
      const toasts = Array.from(document.querySelectorAll(".toast"));
      const toast = toasts[toasts.length - 1] as HTMLElement;
      expect(toast.className).toContain("toast-ok");
      expect(toast.textContent).toContain("检查完成，新增 0 条");
      expect(toast.textContent).not.toContain("检查失败");
      expect(within(detail).queryByText("刷新中…")).toBeNull();
    });

    it("闸门拦截新轮次即使 last_attempt_at 不变也结束检查并提示拦截", async () => {
      const user = userEvent.setup();
      const oldActual: SourceRound = {
        id: 30, at: NOW - 100, ok: true, outcome: "ok_no_new", outcome_label: "成功 · 无新增",
        record_kind: "actual", record_kind_label: "实际尝试", reasons: [], stats: {},
      };
      const initial = item({
        id: 3, name: "闸门重试源", status: "ok_empty", status_label: "正常但无新结果",
        last_attempt_at: oldActual.at, last_ok_at: oldActual.at, last_result: "ok",
        latest_round: oldActual, last_attempt_round: oldActual, latest_round_id: 30,
        outcome: "ok_no_new", outcome_label: "成功 · 无新增", retry_allowed: true,
      });
      const blocked: SourceRound = {
        id: 31, at: NOW - 5, ok: false, outcome: "blocked", outcome_label: "已停止 · 访问限制",
        record_kind: "gate_blocked", record_kind_label: "未尝试·闸门拦截", gate_blocked: true,
        stop_reason: "rate_limited", stop_reason_label: "被限流",
        reasons: [{ code: "rate_limited", label: "被限流", count: 1 }], stats: { gate_blocked: 1 },
      };
      const updated = item({
        ...initial, status: "rate_limited", status_label: "被限流或退避",
        last_result: "failed", last_error: "同站访问限制冷却中（被限流），约 60 秒后再试",
        last_attempt_at: oldActual.at, last_attempt_round: oldActual,
        latest_round: blocked, latest_round_id: 31, outcome: "blocked", outcome_label: "已停止 · 访问限制",
        latest_record_kind: "gate_blocked", latest_record_kind_label: "未尝试·闸门拦截",
        gate_blocked: true, gate_blocked_at: blocked.at, retry_allowed: false,
      });
      sourceHealth.mockResolvedValueOnce(snapshot([initial])).mockResolvedValue(snapshot([updated]));
      sourceRounds.mockResolvedValue({ source_id: 3, total: 2, limit: 10, offset: 0, items: [blocked, oldActual] });
      renderPanel();
      const detail = await screen.findByRole("region", { name: /闸门重试源 采集状态/ });
      await user.click(within(detail).getByRole("button", { name: "刷新" }));
      await waitFor(() => expect(sourceHealth.mock.calls.length).toBeGreaterThanOrEqual(2));
      await waitFor(() => expect(document.querySelectorAll(".toast").length).toBeGreaterThanOrEqual(2));
      const toasts = Array.from(document.querySelectorAll(".toast"));
      const toast = toasts[toasts.length - 1] as HTMLElement;
      expect(toast.textContent).toMatch(/未尝试|闸门|冷却/);
      expect(toast.className).not.toContain("toast-ok");
      expect(within(detail).queryByText("刷新中…")).toBeNull();
    });

    it("闸门拦截新轮次在 last_attempt_at 为 null 时也结束检查并提示拦截", async () => {
      const user = userEvent.setup();
      const initial = item({
        id: 3, name: "空历史闸门源", status: "never", status_label: "尚未运行",
        last_attempt_at: null, last_ok_at: null, last_result: null, last_count: null, last_new: null,
        latest_round: null, last_attempt_round: null, latest_round_id: null, retry_allowed: true,
      });
      const blocked: SourceRound = {
        id: 41, at: NOW - 5, ok: false, outcome: "blocked", outcome_label: "已停止 · 访问限制",
        record_kind: "gate_blocked", record_kind_label: "未尝试·闸门拦截", gate_blocked: true,
        stop_reason: "rate_limited", stop_reason_label: "被限流",
        reasons: [{ code: "rate_limited", label: "被限流", count: 1 }], stats: { gate_blocked: 1 },
      };
      const updated = item({
        ...initial, status: "rate_limited", status_label: "被限流或退避",
        last_result: "failed", last_error: null, last_attempt_at: null, last_attempt_round: null,
        latest_round: blocked, latest_round_id: 41, outcome: "blocked", outcome_label: "已停止 · 访问限制",
        latest_record_kind: "gate_blocked", latest_record_kind_label: "未尝试·闸门拦截",
        gate_blocked: true, gate_blocked_at: blocked.at, retry_allowed: false,
      });
      sourceHealth.mockResolvedValueOnce(snapshot([initial])).mockResolvedValue(snapshot([updated]));
      sourceRounds.mockResolvedValue({ source_id: 3, total: 1, limit: 10, offset: 0, items: [blocked] });
      renderPanel();
      const detail = await screen.findByRole("region", { name: /空历史闸门源 采集状态/ });
      await user.click(within(detail).getByRole("button", { name: "刷新" }));
      await waitFor(() => expect(sourceHealth.mock.calls.length).toBeGreaterThanOrEqual(2));
      await waitFor(() => expect(document.querySelectorAll(".toast").length).toBeGreaterThanOrEqual(2));
      const toasts = Array.from(document.querySelectorAll(".toast"));
      const toast = toasts[toasts.length - 1] as HTMLElement;
      expect(toast.textContent).toMatch(/未尝试|闸门|冷却/);
      expect(toast.className).not.toContain("toast-ok");
      expect(within(detail).queryByText("刷新中…")).toBeNull();
    });

    it("无新轮次身份不提前结算，新增轮次到达后按真实 partial 结算", async () => {
      const user = userEvent.setup();
      const oldRound: SourceRound = {
        id: 30, at: NOW - 100, ok: false, outcome: "failed", outcome_label: "失败",
        record_kind: "actual", record_kind_label: "实际尝试", reasons: [], stats: {},
      };
      const initial = item({
        id: 3, name: "待新轮源", status: "failed", status_label: "失败",
        last_attempt_at: oldRound.at, last_ok_at: null, last_result: "failed", last_new: 0, last_count: 0,
        last_error: "旧错误", latest_round: oldRound, last_attempt_round: oldRound, latest_round_id: 30,
        outcome: "failed", outcome_label: "失败", retry_allowed: true,
      });
      // 同一旧轮身份，即使时间/字段变化也不能提前结算
      const sameOldRound = item({
        ...initial, last_attempt_at: oldRound.at + 1, last_error: "同一旧轮的时间变化",
      });
      const partialRound: SourceRound = {
        id: 31, at: NOW + 5, ok: false, outcome: "partial", outcome_label: "部分成功",
        record_kind: "actual", record_kind_label: "实际尝试",
        reasons: [{ code: "timeout", label: "请求超时", count: 1 }], stats: {},
      };
      const newPartial = item({
        ...initial, status: "partial", status_label: "部分失败", last_result: "partial",
        outcome: "partial", outcome_label: "部分成功", latest_round: partialRound,
        last_attempt_round: partialRound, latest_round_id: 31, last_attempt_at: partialRound.at,
        last_new: 1, last_count: 2, last_error: "JavBus API 部分请求失败",
      });
      sourceHealth.mockResolvedValueOnce(snapshot([initial]))
        .mockResolvedValueOnce(snapshot([sameOldRound]))
        .mockResolvedValue(snapshot([newPartial]));
      sourceRounds.mockResolvedValue({ source_id: 3, total: 2, limit: 10, offset: 0, items: [partialRound, oldRound] });
      renderPanel();
      const detail = await screen.findByRole("region", { name: /待新轮源 采集状态/ });
      await user.click(within(detail).getByRole("button", { name: "刷新" }));
      await waitFor(() => expect(sourceHealth.mock.calls.length).toBeGreaterThanOrEqual(2));
      await act(async () => { await Promise.resolve(); await Promise.resolve(); });
      expect(within(detail).getByText("刷新中…")).toBeInTheDocument();
      expect(document.querySelectorAll(".toast")).toHaveLength(1);
      expect(document.querySelector(".toast")?.textContent).toContain("已开始检查");

      await act(async () => {
        document.dispatchEvent(new Event("visibilitychange"));
        await Promise.resolve(); await Promise.resolve();
      });
      await waitFor(() => expect(sourceHealth.mock.calls.length).toBeGreaterThanOrEqual(3));
      await waitFor(() => expect(document.querySelectorAll(".toast").length).toBeGreaterThanOrEqual(2));
      const toasts = Array.from(document.querySelectorAll(".toast"));
      const toast = toasts[toasts.length - 1] as HTMLElement;
      expect(toast.className).toContain("toast-info");
      expect(toast.textContent).toContain("检查部分成功，新增 1 条");
      expect(within(detail).queryByText("刷新中…")).toBeNull();
    });

    it("多轮快速变化时按最新新增轮次身份结算，不被旧轮状态覆盖", async () => {
      const user = userEvent.setup();
      const oldRound: SourceRound = {
        id: 30, at: NOW - 100, ok: true, outcome: "ok_no_new", outcome_label: "成功 · 无新增",
        record_kind: "actual", record_kind_label: "实际尝试", reasons: [], stats: {},
      };
      const initial = item({
        id: 3, name: "跳号源", status: "ok_empty", status_label: "正常但无新结果",
        last_attempt_at: oldRound.at, last_ok_at: oldRound.at, last_result: "ok",
        latest_round: oldRound, last_attempt_round: oldRound, latest_round_id: 30,
        outcome: "ok_no_new", outcome_label: "成功 · 无新增", retry_allowed: true,
      });
      const failedRound: SourceRound = {
        id: 33, at: NOW + 5, ok: false, outcome: "failed", outcome_label: "失败",
        record_kind: "actual", record_kind_label: "实际尝试",
        reasons: [{ code: "timeout", label: "请求超时", count: 1 }], stats: {},
      };
      const updated = item({
        ...initial, status: "failed", status_label: "失败", last_result: "failed",
        outcome: "failed", outcome_label: "失败", latest_round: failedRound,
        last_attempt_round: failedRound, latest_round_id: 33, last_attempt_at: failedRound.at,
        last_error: "请求超时",
      });
      sourceHealth.mockResolvedValueOnce(snapshot([initial])).mockResolvedValue(snapshot([updated]));
      sourceRounds.mockResolvedValue({ source_id: 3, total: 2, limit: 10, offset: 0, items: [failedRound, oldRound] });
      renderPanel();
      const detail = await screen.findByRole("region", { name: /跳号源 采集状态/ });
      await user.click(within(detail).getByRole("button", { name: "刷新" }));
      await waitFor(() => expect(sourceHealth.mock.calls.length).toBeGreaterThanOrEqual(2));
      await waitFor(() => expect(document.querySelectorAll(".toast").length).toBeGreaterThanOrEqual(2));
      const toasts = Array.from(document.querySelectorAll(".toast"));
      const toast = toasts[toasts.length - 1] as HTMLElement;
      expect(toast.className).toContain("toast-err");
      expect(toast.textContent).toContain("检查失败");
      expect(within(detail).queryByText("刷新中…")).toBeNull();
    });

    it("30f JavBus 真 partial：展示原因计数与失败作品计数，不当作整轮失败", async () => {
      const partialRound: SourceRound = {
        ...ROUND_OLDER, id: 41, at: NOW - 30, ok: false, outcome: "partial", outcome_label: "部分成功",
        stop_reason: null, stop_reason_label: null, stop_stage: null, stop_stage_label: null,
        reasons: [
          { code: "timeout", label: "请求超时", count: 2 },
          { code: "parse_error", label: "页面解析失败", count: 1 },
        ],
        stats: {
          javbus_details_attempted: 5, javbus_details_ok: 3, javbus_details_failed: 2,
          javbus_magnets_failed: 1, javbus_items: 3,
        },
      };
      const partialItem = item({
        id: 1, name: "JavBus 真 partial", kind: "javbus", kind_label: "JavBus",
        status: "partial", status_label: "部分失败", last_result: "partial",
        last_attempt_at: partialRound.at, last_ok_at: NOW - 3600, last_new: 3, last_count: 5,
        last_error: "JavBus API 部分请求失败（详情 2 条、磁力 1 条），已保留成功解析的版本；失败条目将在后续轮次重试",
        outcome: "partial", outcome_label: "部分成功", latest_round: partialRound,
        last_attempt_round: partialRound, reasons: partialRound.reasons, retry_allowed: true,
      });
      sourceHealth.mockResolvedValue(snapshot([partialItem]));
      sourceRounds.mockResolvedValue({ source_id: 1, total: 1, limit: 10, offset: 0, items: [partialRound] });
      renderPanel();
      const detail = await screen.findByRole("region", { name: /JavBus 真 partial 采集状态/ });
      await waitFor(() => expect(detail.textContent).toContain("请求超时 × 2"));
      expect(detail.textContent).toContain("页面解析失败 × 1");
      expect(detail.textContent).toContain("当前状态部分失败");
      expect(detail.textContent).toContain("最近结果部分成功");
      expect(detail.textContent).toContain("JavBus 详情尝试 5");
      expect(detail.textContent).toContain("JavBus 详情成功 3");
      expect(detail.textContent).toContain("JavBus 详情失败 2");
      expect(detail.textContent).toContain("JavBus 磁力失败 1");
      expect(detail.textContent).toContain("JavBus 入库条目 3");
      expect(detail.textContent).not.toContain("该轮未记录结构化原因");
      expect(document.querySelector(".toast")).toBeNull();
    });

    it("零产出 JavBus failed 合同：按显式 failed 与原因计数展示，不臆断改写字段", async () => {
      const failedRound: SourceRound = {
        ...ROUND_OLDER, id: 51, at: NOW - 20, ok: false, outcome: "failed", outcome_label: "失败",
        stop_reason: "detail_partial", stop_reason_label: "详情页结果不完整",
        stop_stage: "detail", stop_stage_label: "详情",
        reasons: [
          { code: "timeout", label: "请求超时", count: 1 },
          { code: "detail_partial", label: "详情页结果不完整", count: 1 },
        ],
        stats: {
          javbus_details_attempted: 1, javbus_details_ok: 0, javbus_details_failed: 1,
          javbus_magnets_failed: 0, javbus_items: 0, partial_error: 1,
        },
      };
      const failedItem = item({
        id: 1, name: "JavBus 零产出 failed", kind: "javbus", kind_label: "JavBus",
        status: "failed", status_label: "失败", last_result: "failed",
        last_attempt_at: failedRound.at, last_ok_at: null, last_new: 0, last_count: 0,
        last_error: "JavBus API 已尝试 1 个作品，详情失败 1 个、磁力失败 0 个，本次未得到可用磁力",
        outcome: "failed", outcome_label: "失败", latest_round: failedRound,
        last_attempt_round: failedRound, reasons: failedRound.reasons,
        stop_reason: "detail_partial", stop_reason_label: "详情页结果不完整",
        result_kind: "unknown", result_kind_label: "尚无记录",
        diagnosis_group: "insufficient_data", diagnosis_advice: "查看源配置、代理和服务日志后再重试。",
      });
      sourceHealth.mockResolvedValue(snapshot([failedItem]));
      sourceRounds.mockResolvedValue({ source_id: 1, total: 1, limit: 10, offset: 0, items: [failedRound] });
      renderPanel();
      const detail = await screen.findByRole("region", { name: /JavBus 零产出 failed 采集状态/ });
      await waitFor(() => expect(detail.textContent).toContain("请求超时 × 1"));
      expect(detail.textContent).toContain("详情页结果不完整 × 1");
      expect(detail.textContent).toContain("当前状态失败");
      expect(detail.textContent).toContain("最近结果失败");
      expect(detail.textContent).toContain("原因详情页结果不完整");
      expect(detail.textContent).toContain("JavBus 详情失败 1");
      expect(detail.textContent).toContain("JavBus 入库条目 0");
      expect(detail.textContent).toContain("查看源配置、代理和服务日志后再重试。");
      expect(detail.textContent).not.toContain("字段不完整或冲突");
      expect(detail.textContent).not.toContain("本轮只有部分条目入库");
      expect(detail.textContent).not.toContain("部分成功");
      expect(detail.textContent).not.toContain("部分失败");
    });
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

  it("作品资料工作台使用被点击来源的 kind，切源后不沿用旧来源时间口径", async () => {
    const user = userEvent.setup();
    const ts = (iso: string) => Math.floor(Date.parse(iso) / 1000);
    sourceHealth.mockResolvedValue(snapshot([
      item({ id: 1, name: "Nyaa 合成源", kind: "nyaa", kind_label: "Nyaa" }),
      item({ id: 2, name: "JavBus 合成源", kind: "javbus", kind_label: "JavBus" }),
    ]));
    sourceCoverage.mockResolvedValue({
      source_id: 2, relations: 1, distinct_hashes: 1, groups: 1,
      missing_torrents: 0, identity_issue: 0,
      size: { conflict: 0, unknown: 0, out_of_range: 0, in_range: 1 },
      time: { conflict: 0, trusted: 1, unknown: 0 },
      availability: { unknown: 0, known: 1 },
      metadata: {
        works: 1, metadata_only: 0, with_versions: 1,
        fields: { title: { valid: 1 } }, properties: {},
        capabilities: [], field_labels: { title: "标题" },
      },
      views: { default: 1, total: 1, preferred: 1, excluded: 0, selected: 1 },
      filters: {},
    });
    sourceWorks.mockResolvedValue({
      source_id: 2, total: 1, limit: 20, offset: 0, status: "",
      status_options: ["detail"], status_labels: { detail: "详情资料齐全" },
      summary: { total: 1, by_status: { detail: 1 }, with_versions: 1, metadata_only: 0, filtered_total: 1 },
      field_labels: { title: "标题" }, capabilities: [],
      items: [{
        source_id: 2, work_key: "WORK-001", work_id: "WORK-001", title: "合成作品",
        title_source: "detail", release_date: "2026-10-01", release_precision: "day",
        duration_min: 120, duration_status: "valid", cover_width: 800, cover_height: 538,
        cover_status: "reference_only", metadata_status: "detail", metadata_revision: 1,
        observed_at: NOW, properties: [], tags: [], similar: [], version_count: 1,
        metadata_only: false, fields: {},
      }],
    });
    sourceWork.mockResolvedValue({
      source_id: 2,
      work: {
        source_id: 2, work_key: "WORK-001", work_id: "WORK-001", title: "合成作品",
        title_source: "detail", release_date: "2026-10-01", release_precision: "day",
        duration_min: 120, duration_status: "valid", cover_width: 800, cover_height: 538,
        cover_status: "reference_only", metadata_status: "detail", metadata_revision: 1,
        observed_at: NOW, properties: [], tags: [], similar: [], version_count: 1,
        metadata_only: false, fields: {},
      },
      fields: {},
      versions: [{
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
      }],
      as_of: NOW, data_version: 1, capabilities: [],
      field_labels: { title: "标题" }, status_labels: { detail: "详情资料齐全" },
    });
    render(<ToastHost><SourceHealthPanel onClose={() => undefined} /></ToastHost>);
    const master = await screen.findByRole("navigation", { name: "采集源列表" });
    await user.click(within(master).getByRole("button", { name: /JavBus 合成源/ }));
    let detail = await screen.findByRole("region", { name: "JavBus 合成源 采集状态" });
    await user.click(await within(detail).findByRole("button", { name: "打开作品资料工作台" }));
    await user.click(await screen.findByRole("button", { name: /合成作品/ }));
    await waitFor(() => expect(screen.getByText("可信时间版本")).toBeInTheDocument());
    let section = screen.getByText("本地版本记录").closest(".wk-section") as HTMLElement;
    let line = section.querySelector(".wk-version-meta")?.textContent ?? "";
    expect(line).toContain("JavBus 分享时间 2026-10-06 10:30:00");
    expect(line).not.toContain("来源发布时间");

    const wbDialog = screen.getByRole("dialog", { name: "来源作品资料工作台" });
    await user.click(within(wbDialog).getByRole("button", { name: "关闭" }));
    await user.click(within(master).getByRole("button", { name: /Nyaa 合成源/ }));
    detail = await screen.findByRole("region", { name: "Nyaa 合成源 采集状态" });
    await user.click(await within(detail).findByRole("button", { name: "打开作品资料工作台" }));
    await user.click(await screen.findByRole("button", { name: /合成作品/ }));
    await waitFor(() => expect(screen.getByText("可信时间版本")).toBeInTheDocument());
    section = screen.getByText("本地版本记录").closest(".wk-section") as HTMLElement;
    line = section.querySelector(".wk-version-meta")?.textContent ?? "";
    expect(line).toContain("来源发布时间 2026-10-06 10:30:00");
    expect(line).not.toContain("JavBus 分享");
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

  describe("未写入轮次历史的尝试与手动检查恢复", () => {
    const L1_T = NOW - 600;
    const L2_OLD_T = NOW - 1200;
    const L2_RUN_T = NOW - 300;
    const L3_T = NOW - 100;
    const oldSuccessRound: SourceRound = {
      id: 46, at: L2_OLD_T, ok: true, outcome: "ok_no_new", outcome_label: "成功 · 无新增",
      record_kind: "actual", record_kind_label: "实际尝试", reasons: [], stats: { items_returned: 1 },
    };
    const oldFailedRound: SourceRound = {
      id: 47, at: L3_T, ok: false, outcome: "failed", outcome_label: "失败",
      record_kind: "actual", record_kind_label: "实际尝试",
      stop_reason: "detail_partial", stop_reason_label: "详情页结果不完整",
      reasons: [{ code: "timeout", label: "请求超时", count: 1 }, { code: "detail_partial", label: "详情页结果不完整", count: 1 }],
      stats: { items_returned: 0, partial_error: 1 },
    };
    const L1_PRE = item({
      id: 9, name: "L1 首次失败丢轮", kind: "javbus", kind_label: "JavBus",
      status: "partial", status_label: "部分失败", last_result: "partial",
      last_attempt_at: L1_T, last_ok_at: null, last_recorded_run_at: L1_T,
      latest_round: null, last_attempt_round: null, latest_round_id: null,
      last_new: null, last_count: 0,
      last_error: "JavBus API 已尝试 1 个作品，详情失败 1 个、磁力失败 0 个，本次未得到可用磁力",
      last_stats: { items_returned: 0, partial_error: 1, javbus_details_failed: 1, ingest_new_hashes: 0 },
      diagnosis_group: "structure_adaptation",
      diagnosis_advice: "本轮只有部分条目入库：检查字段完整性或来源结构。",
      retry_allowed: true,
    });
    const L2_PRE = item({
      id: 10, name: "L2 成功后失败丢轮", kind: "javbus", kind_label: "JavBus",
      status: "partial", status_label: "部分失败", last_result: "partial",
      last_attempt_at: L2_OLD_T, last_ok_at: L2_OLD_T, last_recorded_run_at: L2_RUN_T,
      latest_round: oldSuccessRound, last_attempt_round: oldSuccessRound, latest_round_id: 46,
      outcome: "ok_no_new", outcome_label: "成功 · 无新增", last_new: 0, last_count: 0,
      last_error: "JavBus API 已尝试 1 个作品，详情失败 1 个、磁力失败 0 个，本次未得到可用磁力",
      last_stats: { items_returned: 0, partial_error: 1, javbus_details_failed: 1, ingest_new_hashes: 0 },
      diagnosis_group: "structure_adaptation",
      diagnosis_advice: "本轮只有部分条目入库：检查字段完整性或来源结构。",
      retry_allowed: true,
    });
    const L3_PRE = item({
      id: 11, name: "L3 旧失败后同秒 partial 丢轮", kind: "javbus", kind_label: "JavBus",
      status: "partial", status_label: "部分失败", last_result: "partial",
      last_attempt_at: L3_T, last_ok_at: null, last_recorded_run_at: L3_T,
      latest_round: oldFailedRound, last_attempt_round: oldFailedRound, latest_round_id: 47,
      outcome: "failed", outcome_label: "失败", last_new: null, last_count: 1,
      last_error: "JavBus API 部分请求失败（详情 0 条、磁力 1 条），已保留成功解析的版本；失败条目将在后续轮次重试",
      last_stats: { items_returned: 1, partial_error: 1, javbus_magnets_failed: 1, ingest_new_relations: 1 },
      diagnosis_group: "structure_adaptation",
      diagnosis_advice: "本轮只有部分条目入库：检查字段完整性或来源结构。",
      retry_allowed: true,
    });

    function factsOf(detail: HTMLElement): Record<string, string> {
      const out: Record<string, string> = {};
      detail.querySelectorAll(".src-health-facts > div").forEach((row) => {
        const dt = row.querySelector("dt")?.textContent ?? "";
        const dd = row.querySelector("dd")?.textContent ?? "";
        out[dt] = dd;
      });
      return out;
    }
    async function flush(n = 5) {
      for (let i = 0; i < n; i += 1) await Promise.resolve();
    }
    async function pollHealth() {
      await act(async () => {
        document.dispatchEvent(new Event("visibilitychange"));
        await flush();
      });
    }

    it("L1 首次零产出失败丢轮：显示未写入轮次历史与失败，不报部分入库", async () => {
      sourceHealth.mockResolvedValue(snapshot([L1_PRE]));
      sourceRounds.mockResolvedValue({ source_id: 9, total: 0, limit: 10, offset: 0, items: [] });
      renderPanel();
      const detail = await screen.findByRole("region", { name: /L1 首次失败丢轮 采集状态/ });
      await waitFor(() => expect(detail.textContent).toContain("当前尝试未写入轮次历史"));
      const facts = factsOf(detail);
      expect(facts["当前状态"]).toBe("失败（本次尝试未写入轮次历史）");
      expect(facts["最近结果"]).toBe("失败（本次尝试未写入轮次历史）");
      expect(facts["最近真实尝试"]).toContain("本次尝试未写入轮次历史");
      expect(detail.textContent).not.toContain("本轮只有部分条目入库");
      expect(detail.textContent).not.toContain("当前状态部分失败");
      const master = screen.getByRole("navigation", { name: "采集源列表" });
      expect(within(master).getByRole("button", { name: /L1 首次失败丢轮/ })).toHaveTextContent("失败（本次尝试未写入轮次历史）");
      expect(within(master).getByRole("button", { name: /L1 首次失败丢轮/ })).not.toHaveTextContent("部分失败");
    });

    it("L2 旧成功后失败丢轮：本次失败与旧成功轮分开，历史轮保留，不提前报成功", async () => {
      sourceHealth.mockResolvedValue(snapshot([L2_PRE]));
      sourceRounds.mockResolvedValue({ source_id: 10, total: 1, limit: 10, offset: 0, items: [oldSuccessRound] });
      renderPanel();
      const detail = await screen.findByRole("region", { name: /L2 成功后失败丢轮 采集状态/ });
      await waitFor(() => expect(detail.textContent).toContain("晚于最近已记录轮次 #46"));
      const facts = factsOf(detail);
      expect(facts["当前状态"]).toBe("失败（本次尝试未写入轮次历史）");
      expect(facts["最近结果"]).toBe("失败（本次尝试未写入轮次历史）");
      expect(facts["最近真实尝试"]).toContain(dateTime(L2_RUN_T));
      expect(facts["最近真实尝试"]).toContain("本次尝试未写入轮次历史");
      expect(facts["最近轮次类型"]).toContain("未写入轮次历史");
      expect(facts["最近新增"]).toBe("本次尝试未写入轮次历史");
      expect(facts["上次抓取"]).toBe("本次尝试未写入轮次历史");
      const summary = within(detail).getByLabelText("本轮摘要");
      expect(summary.textContent).toContain(`最近真实尝试 ${dateTime(L2_RUN_T)}（本次尝试未写入轮次历史）`);
      expect(summary.textContent).toContain(`最近已记录轮次时间 ${dateTime(L2_OLD_T)}`);
      expect(within(detail).getByText(/以下为已记录的历史轮次/)).toBeInTheDocument();
      expect(within(detail).getByRole("button", { name: /成功 · 无新增/ })).toBeInTheDocument();
      expect(detail.textContent).not.toContain("本轮只有部分条目入库");
      expect(detail.textContent).toContain("本次未得到可用磁力");
    });

    it("L3 旧失败后同秒 partial 丢轮：区分同秒未写入尝试与旧失败轮", async () => {
      sourceHealth.mockResolvedValue(snapshot([L3_PRE]));
      sourceRounds.mockResolvedValue({ source_id: 11, total: 1, limit: 10, offset: 0, items: [oldFailedRound] });
      renderPanel();
      const detail = await screen.findByRole("region", { name: /L3 旧失败后同秒 partial 丢轮 采集状态/ });
      await waitFor(() => expect(detail.textContent).toContain("与同时间已记录轮次 #47"));
      const facts = factsOf(detail);
      expect(facts["当前状态"]).toBe("部分失败（本次尝试未写入轮次历史）");
      expect(facts["最近结果"]).toBe("未完整（本次尝试未写入轮次历史）");
      expect(facts["最近真实尝试"]).toContain(dateTime(L3_T));
      expect(facts["最近真实尝试"]).toContain("本次尝试未写入轮次历史");
      expect(facts["阶段"]).toBe("未记录（本次尝试未写入轮次历史）");
      expect(facts["原因"]).toBe("未记录（本次尝试未写入轮次历史）");
      expect(detail.textContent).not.toContain("本轮只有部分条目入库");
      expect(within(detail).getByRole("button", { name: /失败/ })).toBeInTheDocument();
    });

    it("L1 重试后仍丢轮：有界结算为失败/未写入历史，不报部分成功", async () => {
      const user = userEvent.setup();
      const post = item({
        ...L1_PRE, last_attempt_at: NOW + 5, last_recorded_run_at: NOW + 5, retry_allowed: false,
        retry_reason: "JavBus API 刷新间隔未到",
      });
      sourceHealth.mockResolvedValueOnce(snapshot([L1_PRE])).mockResolvedValue(snapshot([post]));
      sourceRounds.mockResolvedValue({ source_id: 9, total: 0, limit: 10, offset: 0, items: [] });
      renderPanel();
      const detail = await screen.findByRole("region", { name: /L1 首次失败丢轮 采集状态/ });
      await user.click(within(detail).getByRole("button", { name: "刷新" }));
      await waitFor(() => expect(document.querySelectorAll(".toast").length).toBeGreaterThanOrEqual(2));
      const toasts = Array.from(document.querySelectorAll(".toast"));
      const toast = toasts[toasts.length - 1] as HTMLElement;
      expect(toast.className).toContain("toast-err");
      expect(toast.textContent).toContain("本次尝试未写入轮次历史");
      expect(toast.textContent).not.toContain("检查部分成功");
      expect(toast.textContent).not.toContain("检查完成");
      expect(within(detail).queryByText("刷新中…")).toBeNull();
      expect(sourceHealth).toHaveBeenCalledTimes(2);
    });

    it("L2 重试后仍丢轮：即使 latest_round_id/last_attempt_at 不变也按 last_recorded_run_at 前进结算并停止轮询", async () => {
      const user = userEvent.setup();
      const post = item({
        ...L2_PRE, last_recorded_run_at: NOW + 5, retry_allowed: true,
      });
      sourceHealth.mockResolvedValueOnce(snapshot([L2_PRE])).mockResolvedValue(snapshot([post]));
      sourceRounds.mockResolvedValue({ source_id: 10, total: 1, limit: 10, offset: 0, items: [oldSuccessRound] });
      renderPanel();
      const detail = await screen.findByRole("region", { name: /L2 成功后失败丢轮 采集状态/ });
      await user.click(within(detail).getByRole("button", { name: "刷新" }));
      await waitFor(() => expect(document.querySelectorAll(".toast").length).toBeGreaterThanOrEqual(2));
      const toasts = Array.from(document.querySelectorAll(".toast"));
      const toast = toasts[toasts.length - 1] as HTMLElement;
      expect(toast.className).toContain("toast-err");
      expect(toast.textContent).toContain("本次尝试未写入轮次历史");
      expect(toast.textContent).not.toContain("检查部分成功");
      expect(toast.textContent).not.toContain("检查完成");
      expect(within(detail).queryByText("刷新中…")).toBeNull();
      expect(factsOf(detail)["最近结果"]).toBe("失败（本次尝试未写入轮次历史）");
      expect(factsOf(detail)["最近真实尝试"]).toContain(dateTime(NOW + 5));
      expect(sourceHealth).toHaveBeenCalledTimes(2);
    });

    it("重试完成结算忽略同旧轮变化与过期响应，只在新轮到达后结算", async () => {
      const user = userEvent.setup();
      const oldRound: SourceRound = {
        id: 30, at: NOW - 100, ok: true, outcome: "ok_no_new", outcome_label: "成功 · 无新增",
        record_kind: "actual", record_kind_label: "实际尝试", reasons: [], stats: {},
      };
      const initial = item({
        id: 3, name: "旧快照源", status: "ok_empty", status_label: "正常但无新结果",
        last_result: "ok", last_attempt_at: oldRound.at, last_ok_at: oldRound.at,
        last_recorded_run_at: oldRound.at, latest_round: oldRound, last_attempt_round: oldRound,
        latest_round_id: 30, outcome: "ok_no_new", outcome_label: "成功 · 无新增", retry_allowed: true,
      });
      const stale = item({
        ...initial, latest_round: { ...oldRound, id: 29, at: NOW - 200 }, last_attempt_round: { ...oldRound, id: 29, at: NOW - 200 },
        latest_round_id: 29, last_attempt_at: NOW - 200, last_recorded_run_at: NOW - 200,
      });
      const newRound: SourceRound = {
        ...oldRound, id: 32, at: NOW + 5, outcome: "ok_new", outcome_label: "成功 · 有新入库",
      };
      const fresh = item({
        ...initial, status: "ok", status_label: "正常", last_result: "ok",
        last_attempt_at: newRound.at, last_ok_at: newRound.at, last_recorded_run_at: newRound.at,
        latest_round: newRound, last_attempt_round: newRound, latest_round_id: 32,
        outcome: "ok_new", outcome_label: "成功 · 有新入库", last_new: 1, last_count: 1,
      });
      sourceHealth.mockResolvedValueOnce(snapshot([initial])).mockResolvedValueOnce(snapshot([stale])).mockResolvedValue(snapshot([fresh]));
      sourceRounds.mockResolvedValue({ source_id: 3, total: 1, limit: 10, offset: 0, items: [oldRound] });
      renderPanel();
      const detail = await screen.findByRole("region", { name: /旧快照源 采集状态/ });
      await user.click(within(detail).getByRole("button", { name: "刷新" }));
      await waitFor(() => expect(sourceHealth.mock.calls.length).toBeGreaterThanOrEqual(2));
      await act(async () => { await flush(); });
      expect(within(detail).getByText("刷新中…")).toBeInTheDocument();
      expect(document.querySelectorAll(".toast")).toHaveLength(1);
      await pollHealth();
      await waitFor(() => expect(document.querySelectorAll(".toast").length).toBeGreaterThanOrEqual(2));
      const toasts = Array.from(document.querySelectorAll(".toast"));
      const toast = toasts[toasts.length - 1] as HTMLElement;
      expect(toast.className).toContain("toast-ok");
      expect(toast.textContent).toContain("检查完成，新增 1 条");
      expect(within(detail).queryByText("刷新中…")).toBeNull();
    });

    it("无新轮且时间不变时超时退出快速轮询、提示未确认并可手动重试恢复", async () => {
      vi.useFakeTimers();
      const initial = item({
        id: 3, name: "无变化超时源", status: "ok_empty", status_label: "正常但无新结果",
        last_result: "ok", last_attempt_at: NOW, last_ok_at: NOW, last_recorded_run_at: NOW,
        latest_round: oldSuccessRound, last_attempt_round: oldSuccessRound, latest_round_id: 46,
        outcome: "ok_no_new", outcome_label: "成功 · 无新增", retry_allowed: true, last_new: 0, last_count: 1,
      });
      sourceHealth.mockResolvedValue(snapshot([initial]));
      sourceRounds.mockResolvedValue({ source_id: 3, total: 1, limit: 10, offset: 0, items: [oldSuccessRound] });
      renderPanel();
      await act(async () => { await flush(8); });
      const detail = screen.getByRole("region", { name: /无变化超时源 采集状态/ });
      await act(async () => {
        fireEvent.click(within(detail).getByRole("button", { name: "刷新" }));
        await flush(8);
      });
      expect(within(detail).getByText("刷新中…")).toBeInTheDocument();
      const callsAtStart = sourceHealth.mock.calls.length;
      expect(callsAtStart).toBe(2);
      await act(async () => { await vi.advanceTimersByTimeAsync(11_000); });
      await act(async () => { await flush(8); });
      expect(within(detail).queryByText("刷新中…")).toBeNull();
      expect(within(detail).getByText(/上次手动检查未确认/)).toBeInTheDocument();
      expect(factsOf(detail)["当前状态"]).toContain("本次手动检查未确认");
      const toasts = Array.from(document.querySelectorAll(".toast"));
      const lastToast = toasts[toasts.length - 1] as HTMLElement;
      expect(lastToast.className).toContain("toast-err");
      expect(lastToast.textContent).toContain("检查结果未确认");
      expect(lastToast.textContent).not.toContain("检查完成");
      const callsAtTimeout = sourceHealth.mock.calls.length;
      expect(callsAtTimeout).toBeGreaterThanOrEqual(3);
      expect(callsAtTimeout).toBeLessThanOrEqual(9);
      await act(async () => { await vi.advanceTimersByTimeAsync(8_000); });
      expect(sourceHealth.mock.calls.length).toBe(callsAtTimeout);

      // 手动恢复：再次重试收到真实新轮次，清除未确认警告并结算成功
      const newRound: SourceRound = {
        ...oldSuccessRound, id: 47, at: NOW + 50, outcome: "ok_new", outcome_label: "成功 · 有新入库", stats: {},
      };
      const recovered = item({
        ...initial, status: "ok", status_label: "正常", last_result: "ok",
        last_attempt_at: newRound.at, last_ok_at: newRound.at, last_recorded_run_at: newRound.at,
        latest_round: newRound, last_attempt_round: newRound, latest_round_id: 47,
        outcome: "ok_new", outcome_label: "成功 · 有新入库", last_new: 2, last_count: 2,
      });
      sourceHealth.mockResolvedValue(snapshot([recovered]));
      await act(async () => {
        fireEvent.click(within(detail).getByRole("button", { name: "刷新" }));
        await flush(8);
      });
      expect(within(detail).queryByText(/上次手动检查未确认/)).toBeNull();
      expect(within(detail).queryByText("刷新中…")).toBeNull();
      const toastsAfter = Array.from(document.querySelectorAll(".toast"));
      const finalToast = toastsAfter[toastsAfter.length - 1] as HTMLElement;
      expect(finalToast.className).toContain("toast-ok");
      expect(finalToast.textContent).toContain("检查完成，新增 2 条");
      vi.useRealTimers();
    });

    it("正常长任务有 worker 运行信号时不提前超时，完成后按新轮结算", async () => {
      vi.useFakeTimers();
      const initial = item({
        id: 3, name: "长任务源", status: "ok_empty", status_label: "正常但无新结果",
        last_result: "ok", last_attempt_at: NOW, last_ok_at: NOW, last_recorded_run_at: NOW,
        latest_round: oldSuccessRound, last_attempt_round: oldSuccessRound, latest_round_id: 46,
        outcome: "ok_no_new", outcome_label: "成功 · 无新增", retry_allowed: true,
      });
      const runningSnap = snapshot([
        item({ ...initial, status: "running", status_label: "正在抓取" }),
      ]);
      runningSnap.worker = { ...runningSnap.worker, alive: true, running_source_id: 3, running_source_name: "长任务源", retrying: true };
      sourceHealth.mockResolvedValueOnce(snapshot([initial])).mockResolvedValue(runningSnap);
      sourceRounds.mockResolvedValue({ source_id: 3, total: 1, limit: 10, offset: 0, items: [oldSuccessRound] });
      renderPanel();
      await act(async () => { await flush(8); });
      const detail = screen.getByRole("region", { name: /长任务源 采集状态/ });
      await act(async () => {
        fireEvent.click(within(detail).getByRole("button", { name: "刷新" }));
        await flush(8);
      });
      expect(within(detail).getByText("刷新中…")).toBeInTheDocument();
      await act(async () => { await vi.advanceTimersByTimeAsync(12_000); });
      await act(async () => { await flush(8); });
      expect(within(detail).getByText("刷新中…")).toBeInTheDocument();
      expect(within(detail).queryByText(/上次手动检查未确认/)).toBeNull();

      const newRound: SourceRound = {
        ...oldSuccessRound, id: 48, at: NOW + 50, outcome: "ok_new", outcome_label: "成功 · 有新入库", stats: {},
      };
      const doneSnap = snapshot([
        item({
          ...initial, status: "ok", status_label: "正常", last_result: "ok",
          last_attempt_at: newRound.at, last_ok_at: newRound.at, last_recorded_run_at: newRound.at,
          latest_round: newRound, last_attempt_round: newRound, latest_round_id: 48,
          outcome: "ok_new", outcome_label: "成功 · 有新入库", last_new: 1,
        }),
      ]);
      sourceHealth.mockResolvedValue(doneSnap);
      await act(async () => { await vi.advanceTimersByTimeAsync(2_000); });
      await act(async () => { await flush(10); });
      expect(within(detail).queryByText("刷新中…")).toBeNull();
      const toasts = Array.from(document.querySelectorAll(".toast"));
      const lastToast = toasts[toasts.length - 1] as HTMLElement;
      expect(lastToast.className).toContain("toast-ok");
      expect(lastToast.textContent).toContain("检查完成，新增 1 条");
      vi.useRealTimers();
    });

    it("切源期间保留检查状态并在目标来源快照中结算旧来源检查", async () => {
      const user = userEvent.setup();
      const aRound: SourceRound = { ...oldSuccessRound, id: 30, at: NOW - 100 };
      const bRound: SourceRound = { ...oldSuccessRound, id: 20, at: NOW - 500 };
      const aInitial = item({
        id: 1, name: "甲检查源", status: "ok_empty", status_label: "正常但无新结果",
        last_result: "ok", last_attempt_at: aRound.at, last_ok_at: aRound.at, last_recorded_run_at: aRound.at,
        latest_round: aRound, last_attempt_round: aRound, latest_round_id: 30,
        outcome: "ok_no_new", outcome_label: "成功 · 无新增", retry_allowed: true,
      });
      const bInitial = item({
        ...aInitial, id: 2, name: "乙检查源", last_attempt_at: bRound.at, last_ok_at: bRound.at,
        last_recorded_run_at: bRound.at, latest_round: bRound, last_attempt_round: bRound, latest_round_id: 20,
      });
      const initial = snapshot([aInitial, bInitial]);
      const aNew: SourceRound = { ...oldSuccessRound, id: 31, at: NOW + 5, outcome: "ok_new", outcome_label: "成功 · 有新入库", stats: {} };
      const aDone = item({
        ...aInitial, status: "ok", status_label: "正常", last_result: "ok",
        last_attempt_at: aNew.at, last_ok_at: aNew.at, last_recorded_run_at: aNew.at,
        latest_round: aNew, last_attempt_round: aNew, latest_round_id: 31,
        outcome: "ok_new", outcome_label: "成功 · 有新入库", last_new: 1,
      });
      const updated = snapshot([aDone, bInitial]);
      sourceHealth.mockResolvedValueOnce(initial).mockResolvedValueOnce(initial).mockResolvedValue(updated);
      sourceRounds.mockResolvedValue({ source_id: 1, total: 1, limit: 10, offset: 0, items: [aRound] });
      renderPanel();
      const aDetail = await screen.findByRole("region", { name: /甲检查源 采集状态/ });
      await user.click(within(aDetail).getByRole("button", { name: "刷新" }));
      await waitFor(() => expect(within(aDetail).getByText("刷新中…")).toBeInTheDocument());
      await user.click(within(screen.getByRole("navigation", { name: "采集源列表" })).getByRole("button", { name: /乙检查源/ }));
      const bDetail = await screen.findByRole("region", { name: /乙检查源 采集状态/ });
      expect(bDetail.textContent).not.toContain("刷新中…");
      await pollHealth();
      await waitFor(() => expect(document.querySelectorAll(".toast").length).toBeGreaterThanOrEqual(2));
      expect(bDetail.textContent).not.toContain("刷新中…");
      expect(document.body.textContent).not.toContain("检查结果未确认");
      await user.click(within(screen.getByRole("navigation", { name: "采集源列表" })).getByRole("button", { name: /甲检查源/ }));
      const aBack = await screen.findByRole("region", { name: /甲检查源 采集状态/ });
      expect(within(aBack).queryByText("刷新中…")).toBeNull();
    });

    it("重试请求失败不启动快速轮询，可再次手动重试；卸载后迟到成功不发起新请求", async () => {
      const user = userEvent.setup();
      const initial = item({
        id: 3, name: "请求失败源", status: "ok_empty", status_label: "正常但无新结果",
        last_result: "ok", last_attempt_at: NOW, last_ok_at: NOW, last_recorded_run_at: NOW,
        latest_round: oldSuccessRound, last_attempt_round: oldSuccessRound, latest_round_id: 46,
        outcome: "ok_no_new", outcome_label: "成功 · 无新增", retry_allowed: true,
      });
      sourceHealth.mockResolvedValue(snapshot([initial]));
      sourceRounds.mockResolvedValue({ source_id: 3, total: 1, limit: 10, offset: 0, items: [oldSuccessRound] });
      const pendingRetry = deferred<{ ok: boolean }>();
      retrySource.mockReturnValueOnce(pendingRetry.promise);
      const view = renderPanel();
      const detail = await screen.findByRole("region", { name: /请求失败源 采集状态/ });
      await user.click(within(detail).getByRole("button", { name: "刷新" }));
      expect(retrySource).toHaveBeenCalledTimes(1);
      expect(within(detail).getByText("提交中…")).toBeInTheDocument();
      await act(async () => {
        pendingRetry.reject(new Error("retry 请求失败"));
        await flush();
      });
      await waitFor(() => expect(screen.getByText(/retry 请求失败/)).toBeInTheDocument());
      await waitFor(() => expect(within(detail).getByRole("button", { name: "刷新" })).toBeEnabled());
      expect(sourceHealth).toHaveBeenCalledTimes(2);
      // 卸载时仍有 retry 在途：resolve 后不得再 load
      const secondRetry = deferred<{ ok: boolean }>();
      retrySource.mockReturnValueOnce(secondRetry.promise);
      await user.click(within(detail).getByRole("button", { name: "刷新" }));
      expect(within(detail).getByText("提交中…")).toBeInTheDocument();
      const callsBeforeUnmount = sourceHealth.mock.calls.length;
      view.unmount();
      await act(async () => {
        secondRetry.resolve({ ok: true });
        await flush();
      });
      expect(sourceHealth.mock.calls.length).toBe(callsBeforeUnmount);
    });

    it("L4 last_attempt_recorded=false 同秒同失败：当前使用来源行阶段/原因/错误，不冒用旧轮详情", async () => {
      const oldRound: SourceRound = {
        ...oldFailedRound, id: 50, at: L3_T, outcome: "failed", outcome_label: "失败",
        stop_reason: "detail_partial", stop_reason_label: "详情页结果不完整", stop_stage: "detail", stop_stage_label: "详情页",
        reasons: [{ code: "timeout", label: "请求超时", count: 1 }, { code: "detail_partial", label: "详情页结果不完整", count: 1 }],
        stats: { items_returned: 0, partial_error: 1 },
      };
      const l4 = item({
        id: 12, name: "L4 同秒同类别失败丢轮", kind: "javbus", kind_label: "JavBus",
        status: "failed", status_label: "失败", last_result: "failed",
        last_attempt_recorded: false,
        last_attempt_at: L3_T, last_ok_at: null, last_recorded_run_at: L3_T,
        latest_round: oldRound, last_attempt_round: oldRound, latest_round_id: 50,
        outcome: "failed", outcome_label: "失败", last_new: null, last_count: 0,
        last_error: "synthetic business exception",
        last_stats: { outcome: "failed", reasons: { unknown_result: 1 }, round_recorded: 0, stop_reason: "unknown_result", stop_stage: "list" },
        reasons: oldRound.reasons, stop_reason_label: "详情页结果不完整", stop_stage_label: "详情页",
        diagnosis_advice: "查看源配置、代理和服务日志后再重试。", retry_allowed: true,
      });
      sourceHealth.mockResolvedValue(snapshot([l4]));
      sourceRounds.mockResolvedValue({ source_id: 12, total: 1, limit: 10, offset: 0, items: [oldRound] });
      renderPanel();
      const detail = await screen.findByRole("region", { name: /L4 同秒同类别失败丢轮 采集状态/ });
      await waitFor(() => expect(detail.textContent).toContain("当前尝试未写入轮次历史"));
      expect(detail.textContent).toContain("同时间最近已记录轮次 #50");
      const facts = factsOf(detail);
      expect(facts["当前状态"]).toBe("失败（本次尝试未写入轮次历史）");
      expect(facts["最近结果"]).toBe("失败（本次尝试未写入轮次历史）");
      expect(facts["阶段"]).toBe("列表页");
      expect(facts["原因"]).toBe("未知失败 × 1");
      expect(facts["阶段"]).not.toContain("详情页");
      expect(facts["原因"]).not.toContain("详情页结果不完整");
      expect(facts["原因"]).not.toContain("请求超时");
      expect(detail.textContent).toContain("synthetic business exception");
      // 旧轮 #50 详情保留在历史轮次列表
      expect(within(detail).getByRole("button", { name: /详情页结果不完整/ })).toBeInTheDocument();
    });

    it("L4 false 信号下选择旧轮历史：#50 详情仅作历史，当前尝试阶段/原因保持来源行", async () => {
      const user = userEvent.setup();
      const oldRound: SourceRound = {
        ...oldFailedRound, id: 50, at: L3_T, stop_reason: "detail_partial", stop_reason_label: "详情页结果不完整",
        stop_stage: "detail", stop_stage_label: "详情页",
        reasons: [{ code: "timeout", label: "请求超时", count: 1 }, { code: "detail_partial", label: "详情页结果不完整", count: 1 }],
      };
      const l4 = item({
        id: 18, name: "L4 历史选择源", kind: "javbus", kind_label: "JavBus",
        status: "failed", status_label: "失败", last_result: "failed", last_attempt_recorded: false,
        last_attempt_at: L3_T, last_ok_at: null, last_recorded_run_at: L3_T,
        latest_round: oldRound, last_attempt_round: oldRound, latest_round_id: 50,
        outcome: "failed", outcome_label: "失败", last_error: "synthetic business exception",
        last_stats: { outcome: "failed", reasons: { unknown_result: 1 }, round_recorded: 0, stop_reason: "unknown_result", stop_stage: "list" },
        retry_allowed: true,
      });
      sourceHealth.mockResolvedValue(snapshot([l4]));
      sourceRounds.mockResolvedValue({ source_id: 18, total: 1, limit: 10, offset: 0, items: [oldRound] });
      renderPanel();
      const detail = await screen.findByRole("region", { name: /L4 历史选择源 采集状态/ });
      await waitFor(() => expect(within(detail).getByRole("button", { name: /详情页结果不完整/ })).toBeInTheDocument());
      await user.click(within(detail).getByRole("button", { name: /详情页结果不完整/ }));
      expect(within(detail).getByLabelText("所选轮次详情")).toHaveTextContent(/历史轮次：.*#50/);
      expect(within(detail).getByLabelText("所选轮次详情")).toHaveTextContent("详情页结果不完整");
      const facts = factsOf(detail);
      expect(facts["阶段"]).toBe("列表页");
      expect(facts["原因"]).toBe("未知失败 × 1");
      expect(detail.textContent).toContain("当前尝试未写入轮次历史");
      await user.click(within(detail).getByRole("button", { name: "返回最新" }));
      expect(factsOf(detail)["阶段"]).toBe("列表页");
      expect(detail.textContent).toContain("当前尝试未写入轮次历史");
    });

    it("last_attempt_recorded=true 的 metadata_only 正常结果不显示未写入警告或部分失败", async () => {
      const metadataRound: SourceRound = {
        id: 2, at: NOW - 20, ok: false, outcome: "ok_metadata", outcome_label: "成功·仅元数据",
        record_kind: "actual", record_kind_label: "实际尝试", reasons: [], stats: {},
      };
      const metadataItem = item({
        id: 13, name: "仅元数据正常源", kind: "rss", kind_label: "RSS",
        status: "metadata_only", status_label: "仅文章元数据", last_result: "partial",
        last_attempt_recorded: true,
        last_attempt_at: metadataRound.at, last_ok_at: null, last_recorded_run_at: metadataRound.at,
        latest_round: metadataRound, last_attempt_round: metadataRound, latest_round_id: 2,
        outcome: "ok_metadata", outcome_label: "成功·仅元数据", last_new: null, last_count: 0,
        last_error: "订阅可解析但条目缺少可验证身份字段（仅文章元数据，未入库）",
        last_stats: { feed_entries_seen: 2, feed_metadata_only: 1, partial_error: 1, round_recorded: 1 },
        reasons: [], diagnosis_group: "reachable_no_parsable",
        diagnosis_advice: "来源可达但未产生可入库版本：检查内容过滤、标题语言或来源结构。",
        retry_allowed: true,
      });
      sourceHealth.mockResolvedValue(snapshot([metadataItem]));
      sourceRounds.mockResolvedValue({ source_id: 13, total: 1, limit: 10, offset: 0, items: [metadataRound] });
      renderPanel();
      const detail = await screen.findByRole("region", { name: /仅元数据正常源 采集状态/ });
      await waitFor(() => expect(detail.textContent).toContain("当前状态仅文章元数据"));
      expect(detail.textContent).not.toContain("未写入轮次历史");
      expect(detail.textContent).not.toContain("部分失败");
      expect(detail.textContent).not.toContain("未完整");
      const facts = factsOf(detail);
      expect(facts["当前状态"]).toBe("仅文章元数据");
      expect(facts["最近结果"]).toBe("成功·仅元数据");
      expect(facts["最近真实尝试"]).toContain("成功·仅元数据");
      expect(detail.textContent).toContain("订阅只有文章元数据");
      expect(within(detail).getByRole("button", { name: /成功·仅元数据/ })).toBeInTheDocument();
    });

    it("last_attempt_recorded=true 的 metadata_only 重试完成提示成功，不误报部分成功", async () => {
      const user = userEvent.setup();
      const beforeRound: SourceRound = {
        id: 1, at: NOW - 100, ok: true, outcome: "ok_no_new", outcome_label: "成功·无新增",
        record_kind: "actual", record_kind_label: "实际尝试", reasons: [], stats: {},
      };
      const before = item({
        id: 14, name: "元数据重试源", kind: "rss", kind_label: "RSS",
        status: "ok_empty", status_label: "正常但无新结果", last_result: "ok",
        last_attempt_recorded: true,
        last_attempt_at: beforeRound.at, last_ok_at: beforeRound.at, last_recorded_run_at: beforeRound.at,
        latest_round: beforeRound, last_attempt_round: beforeRound, latest_round_id: 1,
        outcome: "ok_no_new", outcome_label: "成功·无新增", retry_allowed: true,
      });
      const metaRound: SourceRound = {
        id: 2, at: NOW + 5, ok: false, outcome: "ok_metadata", outcome_label: "成功·仅元数据",
        record_kind: "actual", record_kind_label: "实际尝试", reasons: [], stats: {},
      };
      const after = item({
        ...before, status: "metadata_only", status_label: "仅文章元数据", last_result: "partial",
        last_attempt_recorded: true,
        last_attempt_at: metaRound.at, last_ok_at: null, last_recorded_run_at: metaRound.at,
        latest_round: metaRound, last_attempt_round: metaRound, latest_round_id: 2,
        outcome: "ok_metadata", outcome_label: "成功·仅元数据",
        last_error: "订阅可解析但条目缺少可验证身份字段（仅文章元数据，未入库）",
        last_stats: { feed_metadata_only: 1, partial_error: 1, round_recorded: 1 },
      });
      sourceHealth.mockResolvedValueOnce(snapshot([before])).mockResolvedValue(snapshot([after]));
      sourceRounds.mockResolvedValue({ source_id: 14, total: 2, limit: 10, offset: 0, items: [metaRound, beforeRound] });
      renderPanel();
      const detail = await screen.findByRole("region", { name: /元数据重试源 采集状态/ });
      await user.click(within(detail).getByRole("button", { name: "刷新" }));
      await waitFor(() => expect(document.querySelectorAll(".toast").length).toBeGreaterThanOrEqual(2));
      const toasts = Array.from(document.querySelectorAll(".toast"));
      const lastToast = toasts[toasts.length - 1] as HTMLElement;
      expect(lastToast.className).toContain("toast-ok");
      expect(lastToast.textContent).toContain("检查完成，新增 0 条");
      expect(lastToast.textContent).not.toContain("检查部分成功");
      expect(detail.textContent).not.toContain("未写入轮次历史");
      expect(within(detail).queryByText("刷新中…")).toBeNull();
    });

    it("last_attempt_recorded=null 维持未运行语义，不显示未写入历史警告", async () => {
      const never = item({
        id: 15, name: "未运行空信号源", kind: "rss", kind_label: "RSS",
        status: "never", status_label: "尚未运行", last_result: null,
        last_attempt_recorded: null,
        last_attempt_at: null, last_ok_at: null, last_recorded_run_at: null,
        latest_round: null, last_attempt_round: null, latest_round_id: null,
        last_new: null, last_count: null, retry_allowed: true,
      });
      sourceHealth.mockResolvedValue(snapshot([never]));
      sourceRounds.mockResolvedValue({ source_id: 15, total: 0, limit: 10, offset: 0, items: [] });
      renderPanel();
      const detail = await screen.findByRole("region", { name: /未运行空信号源 采集状态/ });
      await waitFor(() => expect(detail.textContent).toContain("当前状态尚未运行"));
      expect(detail.textContent).not.toContain("未写入轮次历史");
      const facts = factsOf(detail);
      expect(facts["最近结果"]).toBe("尚无记录");
      expect(facts["最近真实尝试"]).toBe("尚无记录");
      expect(detail.textContent).toContain("尚未运行");
    });

    it("L4 false 信号重试时间前进：结算为未写入历史失败提示且保留旧轮历史", async () => {
      const user = userEvent.setup();
      const oldRound: SourceRound = {
        ...oldFailedRound, id: 50, at: L3_T, stop_reason: "detail_partial", stop_reason_label: "详情页结果不完整",
        stop_stage: "detail", stop_stage_label: "详情页",
        reasons: [{ code: "timeout", label: "请求超时", count: 1 }, { code: "detail_partial", label: "详情页结果不完整", count: 1 }],
      };
      const pre = item({
        id: 16, name: "L4 重试丢轮源", kind: "javbus", kind_label: "JavBus",
        status: "failed", status_label: "失败", last_result: "failed", last_attempt_recorded: false,
        last_attempt_at: L3_T, last_ok_at: null, last_recorded_run_at: L3_T,
        latest_round: oldRound, last_attempt_round: oldRound, latest_round_id: 50,
        outcome: "failed", outcome_label: "失败", last_error: "synthetic business exception",
        last_stats: { outcome: "failed", reasons: { unknown_result: 1 }, round_recorded: 0, stop_reason: "unknown_result", stop_stage: "list" },
        retry_allowed: true,
      });
      const post = item({
        ...pre, last_attempt_at: NOW + 5, last_recorded_run_at: NOW + 5,
        last_error: "synthetic retry exception", retry_allowed: false,
      });
      sourceHealth.mockResolvedValueOnce(snapshot([pre])).mockResolvedValue(snapshot([post]));
      sourceRounds.mockResolvedValue({ source_id: 16, total: 1, limit: 10, offset: 0, items: [oldRound] });
      renderPanel();
      const detail = await screen.findByRole("region", { name: /L4 重试丢轮源 采集状态/ });
      await user.click(within(detail).getByRole("button", { name: "刷新" }));
      await waitFor(() => expect(document.querySelectorAll(".toast").length).toBeGreaterThanOrEqual(2));
      const toasts = Array.from(document.querySelectorAll(".toast"));
      const lastToast = toasts[toasts.length - 1] as HTMLElement;
      expect(lastToast.className).toContain("toast-err");
      expect(lastToast.textContent).toContain("本次尝试未写入轮次历史");
      expect(lastToast.textContent).not.toContain("检查完成");
      expect(lastToast.textContent).not.toContain("检查部分成功");
      expect(within(detail).queryByText("刷新中…")).toBeNull();
      const facts = factsOf(detail);
      expect(facts["阶段"]).toBe("列表页");
      expect(facts["原因"]).toBe("未知失败 × 1");
      expect(facts["最近真实尝试"]).toContain(dateTime(NOW + 5));
      expect(within(detail).getByRole("button", { name: /详情页结果不完整/ })).toBeInTheDocument();
    });

    it("L4 false 同秒同快照不凭标记结算，10 秒超时为未确认", async () => {
      vi.useFakeTimers();
      const oldRound: SourceRound = {
        ...oldFailedRound, id: 50, at: L3_T, stop_reason: "detail_partial", stop_reason_label: "详情页结果不完整",
        stop_stage: "detail", stop_stage_label: "详情页",
      };
      const l4 = item({
        id: 17, name: "L4 同秒超时源", kind: "javbus", kind_label: "JavBus",
        status: "failed", status_label: "失败", last_result: "failed", last_attempt_recorded: false,
        last_attempt_at: L3_T, last_ok_at: null, last_recorded_run_at: L3_T,
        latest_round: oldRound, last_attempt_round: oldRound, latest_round_id: 50,
        outcome: "failed", outcome_label: "失败", last_error: "synthetic business exception",
        last_stats: { outcome: "failed", reasons: { unknown_result: 1 }, round_recorded: 0, stop_reason: "unknown_result", stop_stage: "list" },
        retry_allowed: true,
      });
      sourceHealth.mockResolvedValue(snapshot([l4]));
      sourceRounds.mockResolvedValue({ source_id: 17, total: 1, limit: 10, offset: 0, items: [oldRound] });
      renderPanel();
      await act(async () => { await flush(8); });
      const detail = screen.getByRole("region", { name: /L4 同秒超时源 采集状态/ });
      await act(async () => {
        fireEvent.click(within(detail).getByRole("button", { name: "刷新" }));
        await flush(8);
      });
      expect(within(detail).getByText("刷新中…")).toBeInTheDocument();
      await act(async () => { await vi.advanceTimersByTimeAsync(9_000); });
      await act(async () => { await flush(6); });
      expect(within(detail).getByText("刷新中…")).toBeInTheDocument();
      expect(within(detail).queryByText(/上次手动检查未确认/)).toBeNull();
      await act(async () => { await vi.advanceTimersByTimeAsync(1_500); });
      await act(async () => { await flush(8); });
      expect(within(detail).queryByText("刷新中…")).toBeNull();
      expect(within(detail).getByText(/上次手动检查未确认/)).toBeInTheDocument();
      const toasts = Array.from(document.querySelectorAll(".toast"));
      const lastToast = toasts[toasts.length - 1] as HTMLElement;
      expect(lastToast.className).toContain("toast-err");
      expect(lastToast.textContent).toContain("检查结果未确认");
      expect(lastToast.textContent).not.toContain("检查完成");
      vi.useRealTimers();
    });
  });

  describe("手动检查等待上限与健康请求超时恢复", () => {
    async function flush(n = 10) {
      for (let i = 0; i < n; i += 1) await Promise.resolve();
    }
    function baseRound(id: number): SourceRound {
      return {
        id, at: NOW - 100, ok: true, outcome: "ok_no_new", outcome_label: "成功 · 无新增",
        record_kind: "actual", record_kind_label: "实际尝试", reasons: [], stats: {},
      };
    }
    function baseHealthItem(name: string): SourceHealthItem {
      const round = baseRound(30);
      return item({
        id: 1, name, kind: "javbus", kind_label: "JavBus",
        status: "ok_empty", status_label: "正常但无新结果", last_result: "ok",
        last_attempt_at: round.at, last_ok_at: round.at, last_recorded_run_at: round.at,
        latest_round: round, last_attempt_round: round, latest_round_id: 30,
        outcome: "ok_no_new", outcome_label: "成功 · 无新增", retry_allowed: true,
        last_new: 0, last_count: 1,
      });
    }

    it.each([
      ["retrying=true", { retrying: true, running_source_id: null, running_source_name: null }],
      ["running_source_id=当前源", { retrying: false, running_source_id: 1, running_source_name: "持久运行源" }],
    ] as const)("持久 active worker 信号（%s）：20 秒降频有界，60 秒退出未确认并停止快速轮询", async (_label, workerOver) => {
      vi.useFakeTimers();
      const initial = baseHealthItem("持久运行源");
      const persistent = snapshot([initial]);
      persistent.worker = { ...persistent.worker, ...workerOver };
      sourceHealth.mockReset().mockResolvedValueOnce(snapshot([initial])).mockResolvedValue(persistent);
      sourceRounds.mockResolvedValue({ source_id: 1, total: 1, limit: 10, offset: 0, items: [baseRound(30)] });
      renderPanel();
      await act(async () => { await flush(8); });
      const detail = screen.getByRole("region", { name: /持久运行源 采集状态/ });
      await act(async () => {
        fireEvent.click(within(detail).getByRole("button", { name: "刷新" }));
        await flush(10);
      });
      expect(within(detail).getByText("刷新中…")).toBeInTheDocument();
      const callsAtStart = sourceHealth.mock.calls.length;
      expect(callsAtStart).toBe(2);

      await act(async () => { await vi.advanceTimersByTimeAsync(20_000); await flush(12); });
      expect(within(detail).getByText("刷新中…")).toBeInTheDocument();
      expect(within(detail).queryByText(/上次手动检查未确认/)).toBeNull();
      const callsAt20 = sourceHealth.mock.calls.length;
      expect(callsAt20).toBeGreaterThan(callsAtStart);
      expect(callsAt20).toBeLessThanOrEqual(callsAtStart + 8);

      await act(async () => { await vi.advanceTimersByTimeAsync(880_000); await flush(16); });
      expect(within(detail).queryByText("刷新中…")).toBeNull();
      expect(within(detail).getByText(/上次手动检查未确认/)).toBeInTheDocument();
      const toasts = Array.from(document.querySelectorAll(".toast"));
      const lastToast = toasts[toasts.length - 1] as HTMLElement;
      expect(lastToast.className).toContain("toast-err");
      expect(lastToast.textContent).toContain("检查结果未确认");
      expect(lastToast.textContent).toContain("等待上限");
      expect(lastToast.textContent).not.toContain("检查完成");
      const callsAtTimeout = sourceHealth.mock.calls.length;

      await act(async () => { await vi.advanceTimersByTimeAsync(8_000); await flush(12); });
      expect(sourceHealth.mock.calls.length).toBe(callsAtTimeout);
      vi.useRealTimers();
    });

    it("健康请求永久在途：10 秒超时解除 loading 并中止请求，顶部刷新可点击且手动恢复", async () => {
      vi.useFakeTimers();
      const initial = baseHealthItem("健康挂起源");
      const recoveredRound = { ...baseRound(30), id: 31, at: NOW + 50, outcome: "ok_new", outcome_label: "成功 · 有新入库" };
      const recovered = item({
        ...initial, status: "ok", status_label: "正常", last_result: "ok",
        last_attempt_at: recoveredRound.at, last_ok_at: recoveredRound.at, last_recorded_run_at: recoveredRound.at,
        latest_round: recoveredRound, last_attempt_round: recoveredRound, latest_round_id: 31,
        outcome: "ok_new", outcome_label: "成功 · 有新入库", last_new: 1, last_count: 1,
      });
      const never = new Promise<SourceHealthSnapshot>(() => undefined);
      sourceHealth.mockReset().mockResolvedValueOnce(snapshot([initial])).mockReturnValueOnce(never).mockResolvedValue(snapshot([recovered]));
      sourceRounds.mockResolvedValue({ source_id: 1, total: 1, limit: 10, offset: 0, items: [baseRound(30)] });
      renderPanel();
      await act(async () => { await flush(8); });
      const detail = screen.getByRole("region", { name: /健康挂起源 采集状态/ });
      await act(async () => {
        fireEvent.click(within(detail).getByRole("button", { name: "刷新" }));
        await flush(10);
      });
      expect(within(detail).getByText("刷新中…")).toBeInTheDocument();
      expect(sourceHealth.mock.calls.length).toBe(2);
      const signal = sourceHealth.mock.calls[1][0] as AbortSignal;
      expect(signal).toBeInstanceOf(AbortSignal);
      expect(signal.aborted).toBe(false);
      const topRefresh = screen.getByRole("button", { name: "刷新状态" }) as HTMLButtonElement;
      expect(topRefresh.disabled).toBe(true);

      await act(async () => { await vi.advanceTimersByTimeAsync(5_000); await flush(12); });
      expect(sourceHealth.mock.calls.length).toBe(2);
      expect(within(detail).getByText("刷新中…")).toBeInTheDocument();
      expect(topRefresh.disabled).toBe(true);

      await act(async () => { await vi.advanceTimersByTimeAsync(5_000); await flush(16); });
      expect(within(detail).queryByText("刷新中…")).toBeNull();
      expect(within(detail).getByText(/上次手动检查未确认/)).toBeInTheDocument();
      expect(sourceHealth.mock.calls.length).toBe(2);
      expect(signal.aborted).toBe(true);
      const toasts = Array.from(document.querySelectorAll(".toast"));
      const lastToast = toasts[toasts.length - 1] as HTMLElement;
      expect(lastToast.className).toContain("toast-err");
      expect(lastToast.textContent).toContain("检查结果未确认");
      expect(screen.getByText(/读取采集源状态超时/)).toBeInTheDocument();
      expect(topRefresh.disabled).toBe(false);
      expect(topRefresh.textContent).toBe("刷新状态");

      await act(async () => { await vi.advanceTimersByTimeAsync(8_000); await flush(12); });
      expect(sourceHealth.mock.calls.length).toBe(2);

      await act(async () => {
        fireEvent.click(topRefresh);
        await flush(12);
      });
      expect(sourceHealth.mock.calls.length).toBe(3);
      expect(within(detail).queryByText(/上次手动检查未确认/)).toBeNull();
      expect(screen.queryByText(/读取采集源状态超时/)).toBeNull();
      expect(topRefresh.disabled).toBe(false);
      vi.useRealTimers();
    });

    it("初始健康请求永久在途：超时后清除加载并显示错误与可重试按钮", async () => {
      vi.useFakeTimers();
      const never = new Promise<SourceHealthSnapshot>(() => undefined);
      sourceHealth.mockReset().mockReturnValueOnce(never).mockResolvedValue(snapshot([baseHealthItem("初始挂起源")]));
      renderPanel();
      await act(async () => { await flush(8); });
      expect(screen.getByText("正在读取采集源状态…")).toBeInTheDocument();
      await act(async () => { await vi.advanceTimersByTimeAsync(10_000); await flush(12); });
      expect(screen.queryByText("正在读取采集源状态…")).toBeNull();
      expect(screen.getByRole("alert")).toHaveTextContent("读取采集源状态超时");
      const retryBtn = screen.getByRole("button", { name: "重试" });
      expect(retryBtn).toBeEnabled();
      await act(async () => { fireEvent.click(retryBtn); await flush(12); });
      expect(sourceHealth.mock.calls.length).toBe(2);
      expect(screen.getAllByText("初始挂起源").length).toBeGreaterThan(0);
      vi.useRealTimers();
    });
  });

  describe("JavBus 本轮最新分享日", () => {
    const latest = { ...ROUND_OLDER, id: 28, stats: { items_returned: 7, javbus_share_valid: 5, javbus_latest_share_ymd: 20261004 } };
    const older = { ...ROUND_OLDER, id: 27, at: NOW - 1800, ok: false, outcome: "partial", outcome_label: "部分成功",
      stats: { items_returned: 3, javbus_share_valid: 2, javbus_latest_share_ymd: 20240229 } };
    const javbus = item({ name: "合成甲", kind: "javbus", kind_label: "JavBus", latest_round: latest, last_stats: latest.stats });

    it("切换历史、最新及来源只展示所选轮已提交版本，区分未记录、零、失败和拦截", async () => {
      const user = userEvent.setup();
      const history = [latest, older,
        { ...ROUND_OLDER, id: 26, stats: { items_returned: 7, javbus_time_ok: 7 } },
        { ...ROUND_OLDER, id: 25, stats: { items_returned: 0, javbus_share_valid: 0 } },
        { ...ROUND_OLDER, id: 24, stats: { items_returned: 9, javbus_share_valid: 0 } },
        { ...latest, id: 23, ok: false, outcome: "failed" },
        { ...latest, id: 22, ok: false, outcome: "blocked" },
        { ...latest, id: 21, gate_blocked: true },
      ];
      sourceHealth.mockResolvedValue(snapshot([javbus, item({ id: 2, name: "合成乙", latest_round: latest })]));
      sourceRounds.mockImplementation(async (id: number) => ({ source_id: id, total: history.length, items: history }));
      renderPanel();
      const summary = await screen.findByLabelText("本轮摘要");
      const earlier = await screen.findByRole("button", { name: /更早一轮/ });
      await waitFor(() => expect(earlier).toBeEnabled());
      expect(summary).toHaveTextContent("本轮最新分享日（上海） 2026-10-04 · 有效日期 5/7");
      expect(summary).not.toHaveTextContent(/2026-10-04 \d\d:|上游最新|全站同步/);
      await user.click(earlier);
      expect(summary).toHaveTextContent(/历史轮次 #27.*2024-02-29 · 有效日期 2\/3.*部分成功.*已提交/);
      expect(summary).not.toHaveTextContent("2026-10-04");
      for (const text of ["未记录", "无版本 · 有效日期 0/0", "无有效日期 · 有效日期 0/9", "失败，无结果", "被阻止，无结果", "被阻止，无结果"]) {
        await user.click(earlier);
        expect(summary).toHaveTextContent(`本轮最新分享日（上海） ${text}`);
        expect(summary).not.toHaveTextContent(/2024-02-29|2026-10-04/);
        if (!text.includes("/")) expect(summary).not.toHaveTextContent(/有效日期 \d/);
      }
      await user.click(screen.getByRole("button", { name: "返回最新" }));
      expect(summary).toHaveTextContent("2026-10-04 · 有效日期 5/7");
      await user.click(earlier);
      const nav = within(screen.getByRole("navigation", { name: "采集源列表" }));
      await user.click(nav.getByRole("button", { name: /合成乙/ }));
      expect(screen.getByLabelText("本轮摘要")).not.toHaveTextContent(/分享日|有效日期|2024-02-29|2026-10-04/);
      await user.click(nav.getByRole("button", { name: /合成甲/ }));
      expect(screen.getByLabelText("本轮摘要")).toHaveTextContent("2026-10-04 · 有效日期 5/7");
      expect(sourceRounds).toHaveBeenCalledTimes(2);
      expect(sourceHealth).toHaveBeenCalledTimes(1);
      expect(sourceRound).not.toHaveBeenCalled();
    });

    it("轮询收到更新的同源失败轮，保留历史选择，返回最新不沿用缓存首页日期", async () => {
      const user = userEvent.setup();
      const failure = { ...latest, id: 29, ok: false, outcome: "failed", stats: {} };
      sourceHealth.mockResolvedValueOnce(snapshot([javbus])).mockResolvedValue(snapshot([{ ...javbus, latest_round: failure }]));
      sourceRounds.mockResolvedValue({ source_id: 1, total: 2, items: [latest, older] });
      renderPanel();
      const earlier = await screen.findByRole("button", { name: /更早一轮/ });
      await waitFor(() => expect(earlier).toBeEnabled());
      await user.click(earlier);
      await act(async () => { document.dispatchEvent(new Event("visibilitychange")); });
      const detail = screen.getByLabelText("所选轮次详情");
      expect(detail).toHaveTextContent(/历史轮次：.*#27/);
      expect(detail).toHaveTextContent("2024-02-29 · 有效日期 2/3");
      await user.click(screen.getByRole("button", { name: "返回最新" }));
      expect(detail).toHaveTextContent(/最新轮次：.*#29/);
      expect(detail).toHaveTextContent("失败，无结果");
      expect(screen.getByLabelText("本轮摘要")).not.toHaveTextContent(/2024-02-29|2026-10-04|有效日期 \d/);
      expect(sourceRounds).toHaveBeenCalledTimes(1);
      expect(sourceRound).not.toHaveBeenCalled();
    });

    it.each(["快照过期", "健康读取失败"])("分享日复验：%s且分页 503 时，两处均撤下旧日期，恢复后使用新轮次", async (failure) => {
      const user = userEvent.setup();
      const initial = snapshot([javbus]);
      const page = (round: SourceRound) => ({ source_id: 1, total: 1, limit: 10, offset: 0, items: [round] });
      sourceHealth.mockResolvedValue(initial);
      const initialPage = deferred<SourceRoundsResponse>();
      sourceRounds.mockReturnValueOnce(initialPage.promise);
      renderPanel();
      const summary = await screen.findByLabelText("本轮摘要");
      const detail = screen.getByLabelText("所选轮次详情");
      const refresh = screen.getByRole("button", { name: "刷新状态" });
      const share = "本轮最新分享日（上海）";
      expect(screen.getByText("正在读取轮次…")).toBeInTheDocument();
      await act(async () => { initialPage.resolve(page(latest)); });
      for (const region of [summary, detail]) expect(region).toHaveTextContent(`${share} 2026-10-04 · 有效日期 5/7`);
      const unavailable = (message: string) => Object.assign(new Error(message), { status: 503 });
      const failedHealth = deferred<SourceHealthSnapshot>();
      const failedPage = deferred<SourceRoundsResponse>();
      sourceHealth.mockReturnValueOnce(failedHealth.promise);
      sourceRounds.mockReturnValueOnce(failedPage.promise);
      await user.click(refresh);
      expect(sourceHealth).toHaveBeenCalledTimes(2);
      expect(sourceRounds).toHaveBeenCalledTimes(2);
      const stale = failure === "快照过期";
      const finishHealth = async () => {
        if (stale) {
          failedHealth.resolve({
            ...initial, stale: true,
            cache: { ttl_sec: 30, age_sec: 60, ttl_remaining_sec: 0, hit: true, stale: true,
              refresh_requested: true, refresh_blocked: false, version: 1, data_as_of: NOW },
          });
        } else {
          failedHealth.reject(unavailable("合成健康 503"));
        }
      };
      const failPage = async () => { failedPage.reject(unavailable("合成首页 503")); };
      // 两条分支以相反顺序完成。两边都提交后才核对显示状态。
      for (const finish of stale ? [finishHealth, failPage] : [failPage, finishHealth]) await act(finish);
      expect(screen.getByText(/读取轮次失败：合成首页 503/)).toBeInTheDocument();
      for (const region of [summary, detail]) {
        expect.soft(region).not.toHaveTextContent(/2026-10-04|有效日期 5\/7/);
        expect.soft(region).toHaveTextContent(`${share} 最新轮次暂不可用`);
        expect.soft(region).toHaveTextContent(/缓存轮次.*#28/);
      }
      const recovered = { ...latest, id: 29, stats: { items_returned: 2, javbus_share_valid: 1, javbus_latest_share_ymd: 20261103 } };
      const recoveryHealth = deferred<SourceHealthSnapshot>();
      const recoveryPage = deferred<SourceRoundsResponse>();
      sourceHealth.mockReturnValueOnce(recoveryHealth.promise);
      sourceRounds.mockReturnValueOnce(recoveryPage.promise);
      await user.click(refresh);
      for (const region of [summary, detail]) expect(region).not.toHaveTextContent(/2026-10-04|有效日期 5\/7/);
      const settleHealth = async () => { recoveryHealth.resolve({ ...initial, stale: true }); };
      const settlePage = async () => { recoveryPage.resolve(page(recovered)); };
      for (const finish of stale ? [settlePage, settleHealth] : [settleHealth, settlePage]) await act(finish);
      for (const region of [summary, detail]) {
        expect(region).toHaveTextContent(/最新轮次.*#29/);
        expect(region).toHaveTextContent(`${share} 2026-11-03 · 有效日期 1/2`);
      }
      expect(sourceHealth).toHaveBeenCalledTimes(3);
      expect(sourceRounds.mock.calls.map(([id, limit, offset]) => [id, limit, offset])).toEqual(Array.from({ length: 3 }, () => [1, 10, 0]));
      expect(sourceRound).not.toHaveBeenCalled();
    });

    it("分享日复验：页外历史核对成功后新快照不再读取详情，手动刷新仍可核对已清理轮次", async () => {
      const user = userEvent.setup();
      const initial = snapshot([javbus]);
      const page = (items: SourceRound[]): SourceRoundsResponse => ({ source_id: 1, total: items.length, limit: 10, offset: 0, items });
      sourceHealth.mockResolvedValue(initial);
      sourceRounds.mockResolvedValueOnce(page([latest, older]));
      renderPanel();
      const earlier = await screen.findByRole("button", { name: /更早一轮/ });
      await waitFor(() => expect(earlier).toBeEnabled());
      await user.click(earlier);
      const detail = screen.getByLabelText("所选轮次详情");
      expect(detail).toHaveTextContent(/历史轮次：.*#27/);

      const newer = Array.from({ length: 10 }, (_, index) => ({ ...latest, id: 38 - index }));
      const lookup = deferred<SourceRound & { source_id: number }>();
      const manualHealth = deferred<SourceHealthSnapshot>();
      sourceHealth.mockReturnValueOnce(manualHealth.promise);
      sourceRounds.mockResolvedValue(page(newer));
      sourceRound.mockReturnValueOnce(lookup.promise).mockResolvedValue({ ...older, source_id: 1 });
      const refresh = screen.getByRole("button", { name: "刷新状态" });
      await user.click(refresh);
      await waitFor(() => expect(sourceRound).toHaveBeenCalledExactlyOnceWith(27, 1, expect.any(AbortSignal)));
      await act(async () => { lookup.resolve({ ...older, source_id: 1, outcome_label: "合成页外核对成功" }); });
      expect(detail).toHaveTextContent("合成页外核对成功");

      const failure = { ...latest, id: 39, ok: false, outcome: "failed", stats: {} };
      const updated = snapshot([{ ...javbus, latest_round: failure }]);
      const polledHealth = deferred<SourceHealthSnapshot>();
      // 列表和详情可先完成；手动健康读取结束后才能发起轮询。
      expect(sourceHealth).toHaveBeenCalledTimes(2);
      await act(async () => { manualHealth.resolve(initial); });
      sourceHealth.mockReturnValueOnce(polledHealth.promise).mockResolvedValue(updated);
      await act(async () => { document.dispatchEvent(new Event("visibilitychange")); });
      expect(sourceHealth).toHaveBeenCalledTimes(3);
      await act(async () => { polledHealth.resolve(updated); });
      expect(detail).toHaveTextContent(/历史轮次：.*#27/);
      expect.soft(detail).toHaveTextContent("合成页外核对成功");
      expect(detail).toHaveTextContent("2024-02-29 · 有效日期 2/3");
      expect.soft(sourceRound).toHaveBeenCalledTimes(1);

      const expiredLookup = deferred<SourceRound>();
      sourceRounds.mockResolvedValueOnce(page([failure, ...newer.slice(0, 9)]));
      sourceRound.mockReturnValueOnce(expiredLookup.promise);
      await user.click(refresh);
      await waitFor(() => expect(sourceRound).toHaveBeenCalledTimes(2));
      expect(detail).toHaveTextContent(/历史轮次：.*#27/);
      // 请求发出后，交付 404 并等待 React 提交回退状态。
      await act(async () => { expiredLookup.reject(Object.assign(new Error("合成已清理"), { status: 404 })); });
      expect(sourceRound.mock.calls.map(([id, sourceId]) => [id, sourceId])).toEqual([[27, 1], [27, 1]]);
      expect(screen.getByText(/所选历史轮次已过期或被清理/)).toBeInTheDocument();
      expect(detail).toHaveTextContent(/最新轮次：.*#39/);
      expect(detail).toHaveTextContent("失败，无结果");
      expect(sourceHealth).toHaveBeenCalledTimes(4);
      expect(sourceRounds.mock.calls.map(([id, limit, offset]) => [id, limit, offset])).toEqual(Array.from({ length: 3 }, () => [1, 10, 0]));
    });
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

  it("切源立即解除仅元数据作品加载，旧请求成功不覆盖新来源", async () => {
    const user = userEvent.setup();
    sourceHealth.mockResolvedValue(snapshot([
      item({ id: 1, name: "来源一", kind: "javdb", kind_label: "JavDB" }),
      item({ id: 2, name: "来源二", kind: "javdb", kind_label: "JavDB" }),
    ]));
    sourceCoverage.mockResolvedValue(metadataCoverage());
    const first = deferred<unknown>();
    const second = deferred<unknown>();
    sourceWorks.mockImplementationOnce(() => first.promise).mockImplementationOnce(() => second.promise);
    renderPanel();
    const detail1 = await screen.findByRole("region", { name: "来源一 采集状态" });
    await within(detail1).findByRole("button", { name: "查看仅元数据作品" });
    await user.click(within(detail1).getByRole("button", { name: "查看仅元数据作品" }));
    await waitFor(() => expect(sourceWorks).toHaveBeenCalledTimes(1));

    await user.click(screen.getByRole("button", { name: /来源二/ }));
    const detail2 = await screen.findByRole("region", { name: "来源二 采集状态" });
    await within(detail2).findByRole("button", { name: "查看仅元数据作品" });
    await user.click(within(detail2).getByRole("button", { name: "查看仅元数据作品" }));
    await waitFor(() => expect(sourceWorks).toHaveBeenCalledTimes(2));
    expect(sourceWorks).toHaveBeenLastCalledWith(2, { metadata_only: true, limit: 50 });
    expect(within(detail2).getByText("读取仅元数据作品…")).toBeInTheDocument();

    await act(async () => {
      first.resolve(metadataWorks("旧来源作品", "OLD-1"));
      await Promise.resolve();
    });
    expect(within(detail2).queryByText("旧来源作品")).toBeNull();
    expect(within(detail2).getByText("读取仅元数据作品…")).toBeInTheDocument();

    await act(async () => {
      second.resolve(metadataWorks("新来源作品", "NEW-2"));
      await Promise.resolve();
    });
    expect(await within(detail2).findByText("新来源作品")).toBeInTheDocument();
    expect(within(detail2).queryByText("旧来源作品")).toBeNull();
  });

  it("旧来源作品请求迟到失败不清除新来源加载/结果", async () => {
    const user = userEvent.setup();
    sourceHealth.mockResolvedValue(snapshot([
      item({ id: 1, name: "来源一", kind: "javdb", kind_label: "JavDB" }),
      item({ id: 2, name: "来源二", kind: "javdb", kind_label: "JavDB" }),
    ]));
    sourceCoverage.mockResolvedValue(metadataCoverage());
    const first = deferred<unknown>();
    sourceWorks.mockImplementationOnce(() => first.promise)
      .mockResolvedValueOnce(metadataWorks("新来源作品", "NEW-2"));
    renderPanel();
    const detail1 = await screen.findByRole("region", { name: "来源一 采集状态" });
    await within(detail1).findByRole("button", { name: "查看仅元数据作品" });
    await user.click(within(detail1).getByRole("button", { name: "查看仅元数据作品" }));
    await waitFor(() => expect(sourceWorks).toHaveBeenCalledTimes(1));

    await user.click(screen.getByRole("button", { name: /来源二/ }));
    const detail2 = await screen.findByRole("region", { name: "来源二 采集状态" });
    await within(detail2).findByRole("button", { name: "查看仅元数据作品" });
    await user.click(within(detail2).getByRole("button", { name: "查看仅元数据作品" }));
    expect(await within(detail2).findByText("新来源作品")).toBeInTheDocument();

    await act(async () => {
      first.reject(new Error("旧来源迟到失败"));
      await Promise.resolve();
    });
    expect(within(detail2).getByText("新来源作品")).toBeInTheDocument();
    expect(within(detail2).queryByText(/旧来源迟到失败/)).toBeNull();
    expect(within(detail2).queryByRole("alert")).toBeNull();
  });
});

function metadataCoverage() {
  return {
    source_id: 1, relations: 1, distinct_hashes: 1, groups: 1, missing_torrents: 0, identity_issue: 0,
    size: { conflict: 0, unknown: 0, out_of_range: 0, in_range: 1 },
    time: { conflict: 0, trusted: 1, unknown: 0 },
    availability: { unknown: 0, known: 1 },
    metadata: {
      works: 1, metadata_only: 1, with_versions: 0,
      fields: {}, properties: {}, capabilities: [], field_labels: {},
    },
    views: { default: 1, total: 1, preferred: 1, excluded: 0, selected: 1 },
    filters: {},
  };
}

function metadataWorks(title: string, key: string) {
  return {
    items: [{
      source_id: 1, work_key: key, work_id: key, title,
      release_date: "2026-01-01", metadata_status: "detail", properties: [], tags: [],
      similar: [], version_count: 0, metadata_only: true, fields: {},
    }],
    total: 1, limit: 50, offset: 0, capabilities: [], field_labels: {},
  };
}

import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ToastHost } from "../ui";
import type { Torrent } from "../types";

const feed = vi.fn();
const bootstrapMeta = vi.fn();
const javdbFacets = vi.fn();
const sourceHealth = vi.fn();
const feedScope = vi.fn();
const smartDownload = vi.fn();
const smartOperations = vi.fn();

vi.mock("../api", () => ({
  ApiError: class ApiError extends Error {},
  api: {
    feed: (...args: unknown[]) => feed(...args),
    bootstrapMeta: (...args: unknown[]) => bootstrapMeta(...args),
    javdbFacets: (...args: unknown[]) => javdbFacets(...args),
    sourceHealth: (...args: unknown[]) => sourceHealth(...args),
    feedScope: (...args: unknown[]) => feedScope(...args),
    smartDownload: (...args: unknown[]) => smartDownload(...args),
    smartOperations: (...args: unknown[]) => smartOperations(...args),
    retrySource: vi.fn(),
    externalApiCandidate: vi.fn().mockResolvedValue({
      configured: false, summary_line: "外部 API：未配置", production_enabled: false, credential_set: false,
    }),
    refresh: vi.fn(),
  },
}));

import { FeedPage } from "./FeedPage";
import { rememberSmartRef, resetSmartStore } from "../smart";

const row = {
  infohash: "a".repeat(40),
  title: "SSIS-001 テスト",
  code: "SSIS-001",
  code_key: "SSIS-001",
  size_bytes: 1024 ** 3,
  seeders: 12,
  leechers: 1,
  published_at: 1_800_000_000,
  source_kind: "nyaa",
  tags: [],
} as unknown as Torrent;

describe("FeedPage", () => {
  beforeEach(() => {
    window.scrollTo = vi.fn();
    window.matchMedia = vi.fn().mockReturnValue({
      matches: false,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    });
    class RO {
      observe() {}
      disconnect() {}
    }
    (globalThis as unknown as { ResizeObserver: typeof RO }).ResizeObserver = RO;
    window.localStorage.clear();
    window.history.replaceState(null, "", "/");
    resetSmartStore();
    feedScope.mockReset();
    smartDownload.mockReset();
    smartOperations.mockReset().mockResolvedValue({ ok: true, items: [], total: 0, limit: 40, offset: 0 });
    feed.mockReset().mockResolvedValue({
      items: [row],
      total: 1,
      page: 1,
      pages: 1,
      next_cursor: "",
    });
    bootstrapMeta.mockReset().mockResolvedValue({
      sources: { items: [] },
      presets: { items: [] },
      categories: { categories: [], filters: [] },
    });
    javdbFacets.mockReset().mockResolvedValue(null);
    sourceHealth.mockReset().mockResolvedValue({
      generated_at: 1_800_000_000,
      items: [],
      summary: { total: 0, enabled: 0, healthy: 0, attention: 0, counts: {} },
      worker: {
        alive: true,
        tick_age: 5,
        last_run: 1_799_999_990,
        next_run_at: 1_800_000_600,
        backoff_remaining: 0,
        backoff_until: null,
        running_source_id: null,
        running_source_name: null,
        running_since: null,
        retrying: false,
        error: null,
      },
    });
  });

  it("首屏渲染卡片，并把筛选参数交给接口", async () => {
    render(
      <ToastHost>
        <FeedPage
          blur={false}
          pageSize={48}
          onOpen={() => undefined}
          onDownload={async () => true}
          busy={new Set()}
          refreshToken={0}
          onStats={() => undefined}
        />
      </ToastHost>,
    );
    expect(await screen.findByText("SSIS-001 テスト")).toBeInTheDocument();
    await waitFor(() => expect(feed).toHaveBeenCalled());
    expect(feed.mock.calls[0][0]).toMatchObject({ page: 1, limit: 48, sort: "date" });
  });

  it("点筛选打开面板，勾选后重新请求", async () => {
    const user = userEvent.setup();
    const { container } = render(
      <ToastHost>
        <FeedPage
          blur={false}
          pageSize={48}
          onOpen={() => undefined}
          onDownload={async () => true}
          busy={new Set()}
          refreshToken={0}
          onStats={() => undefined}
        />
      </ToastHost>,
    );
    await screen.findByText("SSIS-001 テスト");
    await user.click(container.querySelector(".filter-toggle") as HTMLElement);
    expect(screen.getByRole("dialog", { name: "筛选工作台" })).toBeInTheDocument();
    // 浮层必须锚在 .toolbar（position:relative）里，否则桌面端会落到视口外
    expect(container.querySelector(".toolbar #filter-sheet")).not.toBeNull();
    const before = feed.mock.calls.length;
    await user.click(screen.getByLabelText("隐藏已浏览"));
    // v2026-12-23t：只改草稿，不发请求、不写 URL
    expect(feed.mock.calls.length).toBe(before);
    expect(screen.getAllByText("已修改 1 项").length).toBeGreaterThan(0);
    await user.click(screen.getByRole("button", { name: "应用筛选" }));
    await waitFor(() =>
      expect(feed.mock.calls.at(-1)?.[0]).toMatchObject({ hide_viewed: true }),
    );
  });

  it("取消筛选工作台：草稿不生效，也不产生请求", async () => {
    const user = userEvent.setup();
    const { container } = render(
      <ToastHost>
        <FeedPage
          blur={false}
          pageSize={48}
          onOpen={() => undefined}
          onDownload={async () => true}
          busy={new Set()}
          refreshToken={0}
          onStats={() => undefined}
        />
      </ToastHost>,
    );
    await screen.findByText("SSIS-001 テスト");
    await user.click(container.querySelector(".filter-toggle") as HTMLElement);
    const sheet = screen.getByRole("dialog", { name: "筛选工作台" });
    const before = feed.mock.calls.length;
    await user.selectOptions(within(sheet).getByRole("combobox", { name: "下载记录" }), "current");
    expect(feed.mock.calls.length).toBe(before);
    await user.click(within(sheet).getByRole("button", { name: "取消" }));
    expect(screen.queryByRole("dialog", { name: "筛选工作台" })).toBeNull();
    expect(feed.mock.calls.length).toBe(before);
    await user.click(container.querySelector(".filter-toggle") as HTMLElement);
    expect(
      (screen.getByRole("dialog", { name: "筛选工作台" }).querySelector("select[title]") as HTMLSelectElement),
    ).toBeTruthy();
  });

  it("点采集源状态打开健康面板", async () => {
    const user = userEvent.setup();
    const { container } = render(
      <ToastHost>
        <FeedPage
          blur={false}
          pageSize={48}
          onOpen={() => undefined}
          onDownload={async () => true}
          busy={new Set()}
          refreshToken={0}
          onStats={() => undefined}
        />
      </ToastHost>,
    );
    await screen.findByText("SSIS-001 テスト");
    await user.click(container.querySelector(".source-health-toggle") as HTMLElement);
    expect(screen.getByRole("dialog", { name: "采集源状态" })).toBeInTheDocument();
    await waitFor(() => expect(sourceHealth).toHaveBeenCalledTimes(1));
    expect(await screen.findByText("还没有配置订阅源。")).toBeInTheDocument();
  });

  it("默认请求优选视图，切换主视图会重新请求", async () => {
    const user = userEvent.setup();
    render(
      <ToastHost>
        <FeedPage
          blur={false}
          pageSize={48}
          onOpen={() => undefined}
          onDownload={async () => true}
          busy={new Set()}
          refreshToken={0}
          onStats={() => undefined}
        />
      </ToastHost>,
    );
    await screen.findByText("SSIS-001 テスト");
    await waitFor(() => expect(feed).toHaveBeenCalled());
    expect(feed.mock.calls.at(-1)?.[0]).toMatchObject({ preferred: "preferred", limit: 48 });
    const group = screen.getByRole("group", { name: "主视图" });
    await user.click(within(group).getByRole("button", { name: "全部" }));
    await waitFor(() =>
      expect(feed.mock.calls.at(-1)?.[0]).toMatchObject({ preferred: "" }),
    );
  });

  it("优选视图与 ≥10 GiB 冲突时给出提示，不悄悄改用户设置", async () => {
    const user = userEvent.setup();
    render(
      <ToastHost>
        <FeedPage
          blur={false}
          pageSize={48}
          onOpen={() => undefined}
          onDownload={async () => true}
          busy={new Set()}
          refreshToken={0}
          onStats={() => undefined}
        />
      </ToastHost>,
    );
    await screen.findByText("SSIS-001 テスト");
    await user.click(screen.getByRole("button", { name: /^筛选/ }));
    const sheet = screen.getByRole("dialog", { name: "筛选工作台" });
    const before = feed.mock.calls.length;
    await user.selectOptions(within(sheet).getByLabelText("体积"), String(10 * 1024 ** 3));
    // 草稿里就给出冲突提示；尚未应用，所以还没有新请求
    expect(screen.getByText(/草稿里「优选」只包含 1–10 GiB/)).toBeInTheDocument();
    expect(feed.mock.calls.length).toBe(before);
    await user.click(within(sheet).getByRole("button", { name: "应用筛选" }));
    await waitFor(() =>
      expect(feed.mock.calls.at(-1)?.[0]).toMatchObject({ preferred: "preferred", min_size: 10 * 1024 ** 3 }),
    );
  });

  it("智能下载一次点击：先取范围凭证，再提交精确请求，成功只补丁选中 hash", async () => {
    const user = userEvent.setup();
    const onSmartDone = vi.fn();
    const onDownload = vi.fn(async () => true);
    const onGoDownloads = vi.fn();
    feedScope.mockResolvedValue({
      ok: true, scope_token: "scope-token", expires_at: 1_800_000_600, mode: "work", target: "SSIS-001",
    });
    const selected = {
      code: "SSIS-001", code_key: "SSIS-001", infohash: "b".repeat(40), source_id: 1,
      evidence_rev: "rev-b", source_name: "JavDB 主源", quality_label: "4K",
      size_bytes: 6 * 1024 ** 3, seeders: 7, checked_at: 1_800_000_000,
    };
    smartDownload.mockResolvedValue({
      ok: true, request_id: "req-1", status: "sent", selected,
      candidate_summary: { included: 3, excluded: 0, probed: 3, available: 1, unknown: 0, truncated: false },
      qbit_result: { ok: true, accepted: true },
    });
    render(
      <ToastHost>
        <FeedPage
          blur={false}
          pageSize={48}
          onOpen={() => undefined}
          onDownload={onDownload}
          busy={new Set()}
          refreshToken={0}
          onStats={() => undefined}
          onSmartDone={onSmartDone}
          onGoDownloads={onGoDownloads}
        />
      </ToastHost>,
    );
    await screen.findByText("SSIS-001 テスト");
    await user.click(screen.getByRole("button", { name: "一键发送：SSIS-001" }));
    await waitFor(() => expect(feedScope).toHaveBeenCalledTimes(1));
    expect(feedScope.mock.calls[0][1]).toMatchObject({ mode: "work", code_key: "SSIS-001" });
    expect(feedScope.mock.calls[0][0]).toMatchObject({ preferred: "preferred", limit: 48 });
    await waitFor(() => expect(smartDownload).toHaveBeenCalledTimes(1));
    const body = smartDownload.mock.calls[0][0];
    expect(body).toMatchObject({ mode: "work", code_key: "SSIS-001", scope_token: "scope-token" });
    expect(body.request_id).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
    expect(body.infohash).toBeUndefined();
    await waitFor(() => expect(onSmartDone).toHaveBeenCalledWith(selected, "sent"));
    expect(onDownload).not.toHaveBeenCalled();
    const done = screen.getByRole("button", { name: "查看任务：SSIS-001" });
    expect(done).toBeEnabled();
    expect(await screen.findAllByText(/已送入 qB · 6.0 GiB/)).toBeTruthy();
    expect(screen.getByText(/已核验 3 \/ 候选 3/)).toBeInTheDocument();
    await user.click(done);
    expect(onGoDownloads).toHaveBeenCalledWith(selected.infohash);
  });

  it("智能下载未命中时不打已发送补丁，也不调用手动发送", async () => {
    const user = userEvent.setup();
    const onSmartDone = vi.fn();
    const onDownload = vi.fn(async () => true);
    feedScope.mockResolvedValue({ ok: true, scope_token: "t", expires_at: 1, mode: "work", target: "SSIS-001" });
    smartDownload.mockResolvedValue({
      ok: false, request_id: "req-2", status: "no_live", submit_disposition: "not_attempted", error: "实测做种均低于阈值",
      candidate_summary: { included: 2, excluded: 1, probed: 2, available: 0, unknown: 0, truncated: false },
    });
    render(
      <ToastHost>
        <FeedPage
          blur={false}
          pageSize={48}
          onOpen={() => undefined}
          onDownload={onDownload}
          busy={new Set()}
          refreshToken={0}
          onStats={() => undefined}
          onSmartDone={onSmartDone}
        />
      </ToastHost>,
    );
    await screen.findByText("SSIS-001 テスト");
    await user.click(screen.getByRole("button", { name: "一键发送：SSIS-001" }));
    await waitFor(() => expect(onDownload).not.toHaveBeenCalled());
    await waitFor(() => expect(screen.getAllByText(/实测做种均低于阈值/).length).toBeGreaterThan(0));
    expect(onSmartDone).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "重试发送：SSIS-001" })).toBeEnabled();
  });

  it("服务端证明未提交的 unknown 可显式重新核验，且生成新请求编号", async () => {
    const user = userEvent.setup();
    feedScope.mockResolvedValue({ ok: true, scope_token: "t", expires_at: 1, mode: "work", target: "SSIS-001" });
    smartDownload
      .mockResolvedValueOnce({
        ok: false, request_id: "req-u1", status: "unknown", submit_disposition: "not_attempted",
        error: "实测做种结果已过期，未提交种子；请刷新后重试",
        candidate_summary: { included: 1, excluded: 0, probed: 1, verified: 0, available: 0, unknown: 1, truncated: false },
      })
      .mockResolvedValueOnce({
        ok: false, request_id: "req-u2", status: "no_live", submit_disposition: "not_attempted",
        error: "实测做种均低于阈值", candidate_summary: { included: 1, excluded: 0, probed: 1, verified: 1, available: 0, below: 1, unknown: 0, truncated: false },
      });
    render(
      <ToastHost>
        <FeedPage
          blur={false}
          pageSize={48}
          onOpen={() => undefined}
          onDownload={async () => true}
          busy={new Set()}
          refreshToken={0}
          onStats={() => undefined}
        />
      </ToastHost>,
    );
    await screen.findByText("SSIS-001 テスト");
    await user.click(screen.getByRole("button", { name: "一键发送：SSIS-001" }));
    const retry = await screen.findByRole("button", { name: "重新核验：SSIS-001" });
    expect(retry).toBeEnabled();
    expect(smartDownload).toHaveBeenCalledTimes(1);
    await user.click(retry);
    await waitFor(() => expect(smartDownload).toHaveBeenCalledTimes(2));
    expect(smartDownload.mock.calls[1][0].request_id).not.toBe(smartDownload.mock.calls[0][0].request_id);
    expect(smartDownload.mock.calls[1][0]).toMatchObject({ mode: "work", code_key: "SSIS-001", scope_token: "t" });
  });

  it("旧记录 unknown 没有提交证明时只给查看发送记录，不给重试按钮", async () => {
    rememberSmartRef({
      request_id: "legacyreq123", user: null, key: "c:SSIS-001", mode: "work",
      code_key: "SSIS-001", infohash: row.infohash, created_at: Date.now() - 6000,
    });
    smartOperations.mockResolvedValue({
      ok: true,
      items: [{
        request_id: "legacyreq123", user: null, mode: "work", code_key: "SSIS-001", infohash: row.infohash,
        status: "unknown", stage: "done", policy_version: 3, created_at: Math.floor(Date.now() / 1000) - 6,
        error: "处理异常，未确认是否已提交",
      }],
      total: 1, limit: 40, offset: 0,
    });
    render(
      <ToastHost>
        <FeedPage
          blur={false}
          pageSize={48}
          onOpen={() => undefined}
          onDownload={async () => true}
          onGoSendHistory={() => undefined}
          busy={new Set()}
          refreshToken={0}
          onStats={() => undefined}
        />
      </ToastHost>,
    );
    await screen.findByText("SSIS-001 テスト");
    expect(await screen.findByRole("button", { name: "查看发送记录：SSIS-001" })).toBeEnabled();
    expect(screen.queryByRole("button", { name: /重新核验|重试发送/ })).toBeNull();
  });

  it("取范围令牌失败可证明未提交，不调用发送接口", async () => {
    const user = userEvent.setup();
    feedScope.mockRejectedValue(new Error("范围接口失败"));
    render(
      <ToastHost>
        <FeedPage
          blur={false}
          pageSize={48}
          onOpen={() => undefined}
          onDownload={async () => true}
          busy={new Set()}
          refreshToken={0}
          onStats={() => undefined}
        />
      </ToastHost>,
    );
    await screen.findByText("SSIS-001 テスト");
    await user.click(screen.getByRole("button", { name: "一键发送：SSIS-001" }));
    await waitFor(() => expect(screen.getAllByText(/未提交：范围接口失败/).length).toBeGreaterThan(0));
    expect(smartDownload).not.toHaveBeenCalled();
    expect(screen.queryByText(/可重新发起/)).not.toBeInTheDocument();
  });

  it("POST 响应丢失按未确认处理，不宣称未提交", async () => {
    const user = userEvent.setup();
    feedScope.mockResolvedValue({ ok: true, scope_token: "t", expires_at: 1, mode: "work", target: "SSIS-001" });
    smartDownload.mockRejectedValue(new Error("Failed to fetch"));
    render(
      <ToastHost>
        <FeedPage
          blur={false}
          pageSize={48}
          onOpen={() => undefined}
          onDownload={async () => true}
          busy={new Set()}
          refreshToken={0}
          onStats={() => undefined}
        />
      </ToastHost>,
    );
    await screen.findByText("SSIS-001 テスト");
    await user.click(screen.getByRole("button", { name: "一键发送：SSIS-001" }));
    await waitFor(() => expect(screen.getAllByText(/提交结果未确认/).length).toBeGreaterThan(0));
    expect(smartDownload).toHaveBeenCalledTimes(1);
    expect(screen.queryByText(/未提交：Failed to fetch/)).not.toBeInTheDocument();
    expect(screen.queryByText(/可重新发起/)).not.toBeInTheDocument();
  });

  it("服务端查不到记录时只显示未确认，不推断未提交", async () => {
    rememberSmartRef({
      request_id: "soldreq12345",
      user: null,
      key: "c:SSIS-001",
      mode: "work",
      code_key: "SSIS-001",
      infohash: row.infohash,
      created_at: Date.now() - 6000,
    });
    render(
      <ToastHost>
        <FeedPage
          blur={false}
          pageSize={48}
          onOpen={() => undefined}
          onDownload={async () => true}
          busy={new Set()}
          refreshToken={0}
          onStats={() => undefined}
        />
      </ToastHost>,
    );
    await screen.findByText("SSIS-001 テスト");
    await waitFor(() => expect(smartOperations).toHaveBeenCalled());
    expect((await screen.findAllByText(/暂未找到操作记录/)).length).toBeGreaterThan(0);
    expect(screen.queryByText(/未提交种子/)).not.toBeInTheDocument();
    expect(screen.queryByText(/可重新发起/)).not.toBeInTheDocument();
  });

  it("应用快速视图：原子替换筛选、进入/退出新发现并回到第一页", async () => {
    const user = userEvent.setup();
    render(
      <ToastHost>
        <FeedPage
          blur={false}
          pageSize={48}
          onOpen={() => undefined}
          onDownload={async () => true}
          busy={new Set()}
          refreshToken={0}
          onStats={() => undefined}
        />
      </ToastHost>,
    );
    await screen.findByText("SSIS-001 テスト");
    const search = screen.getByPlaceholderText(/搜索标题/);
    await user.type(search, "SSIS");
    await waitFor(() => expect(feed.mock.calls.at(-1)?.[0]).toMatchObject({ q: "SSIS" }), { timeout: 2000 });
    const before = feed.mock.calls.length;
    const qv = within(screen.getByRole("region", { name: "快速视图" }));

    await user.click(qv.getByRole("button", { name: /近24h新版本/ }));
    await waitFor(() => expect(feed.mock.calls.length).toBeGreaterThan(before));
    const discoverCall = feed.mock.calls.at(-1)?.[0];
    expect(discoverCall).toMatchObject({ page: 1, q: "", discover: "new_version", days: 1, preferred: "preferred" });
    expect(discoverCall.window_anchor).toBeGreaterThan(1_700_000_000);

    await user.click(qv.getByRole("button", { name: /只看关注/ }));
    await waitFor(() => expect(feed.mock.calls.at(-1)?.[0]).toMatchObject({ page: 1, watch: true }));
    expect(feed.mock.calls.at(-1)?.[0].discover).toBeUndefined();

    await user.click(qv.getByRole("button", { name: /全部优选/ }));
    await waitFor(() => expect(feed.mock.calls.at(-1)?.[0]).toMatchObject({ page: 1, preferred: "preferred" }));
    expect(feed.mock.calls.at(-1)?.[0].watch).toBeUndefined();
  });

  it("首屏加载失败时显示错误与重试，不误报空列表", async () => {
    const user = userEvent.setup();
    feed.mockRejectedValueOnce(new Error("网络暂时不可用"));
    render(
      <ToastHost>
        <FeedPage
          blur={false}
          pageSize={48}
          onOpen={() => undefined}
          onDownload={async () => true}
          busy={new Set()}
          refreshToken={0}
          onStats={() => undefined}
        />
      </ToastHost>,
    );
    expect(await screen.findByText(/加载失败：网络暂时不可用/)).toBeInTheDocument();
    expect(screen.queryByText("没有匹配的种子")).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "重试" }));
    expect(await screen.findByText("SSIS-001 テスト")).toBeInTheDocument();
  });

describe("FeedPage v2026-12-23r 超大确认与卡片来源", () => {
  it("exact 智能发送遇到 confirmation_required：先显示确认框，确认后用新 request_id + token 再提交", async () => {
    window.history.replaceState(null, "", "/?allver=1");
    const user = userEvent.setup();
    const onSmartDone = vi.fn();
    feedScope.mockResolvedValue({ ok: true, scope_token: "scope-1", expires_at: 1_800_000_600, mode: "exact", target: "a".repeat(40) });
    const big = "c".repeat(40);
    const sel = {
      code: "SSIS-001", code_key: "SSIS-001", infohash: big, source_id: 14, evidence_rev: "rev-big",
      source_name: "JavBus 正式源", quality_label: "12 GiB", size_bytes: 12 * 1024 ** 3, seeders: 9,
      checked_at: 1_800_000_000,
    };
    smartDownload
      .mockResolvedValueOnce({
        ok: false, request_id: "req-1", status: "confirmation_required", reason: "oversize",
        selected: sel, confirmation_token: "tok-1", expires_at: 1_800_000_300,
        target: { savepath: "/downloads", category: "jav" },
        error: "该版本超过默认 10 GiB，需要再次确认后才会发送；本次未提交种子",
        submit_disposition: "not_attempted",
      })
      .mockResolvedValueOnce({
        ok: true, request_id: "req-2", status: "sent", selected: sel, submit_disposition: "attempted",
        candidate_summary: { included: 1, excluded: 0, probed: 1, available: 1, unknown: 0, truncated: false },
      });
    render(
      <ToastHost>
        <FeedPage
          blur={false}
          pageSize={48}
          onOpen={() => undefined}
          onDownload={async () => true}
          busy={new Set()}
          refreshToken={0}
          onStats={() => undefined}
          onSmartDone={onSmartDone}
        />
      </ToastHost>,
    );
    await screen.findByText("SSIS-001 テスト");
    // 全版本视图：卡片智能按钮走 exact 模式（发送此版本）
    await user.click(screen.getByRole("button", { name: "发送此版本：SSIS-001" }));
    await waitFor(() => expect(smartDownload).toHaveBeenCalledTimes(1));
    const dialog = await screen.findByRole("dialog", { name: /超过默认 10 GiB/ });
    expect(within(dialog).getByText(/不代表大小证据缺失/)).toBeTruthy();
    await user.click(within(dialog).getByRole("button", { name: "确认发送" }));
    await waitFor(() => expect(smartDownload).toHaveBeenCalledTimes(2));
    const second = smartDownload.mock.calls[1][0];
    expect(second.confirmation_token).toBe("tok-1");
    expect(second.scope_token).toBe("scope-1");
    expect(second.request_id).not.toBe(smartDownload.mock.calls[0][0].request_id);
    await waitFor(() => expect(onSmartDone).toHaveBeenCalledWith(sel, "sent"));
  });

  it("卡片上选择的来源进入 feedScope 与 smartDownload 请求，不改全局来源筛选", async () => {
    const user = userEvent.setup();
    const rel = (sid: number, name: string, selected: boolean) => ({
      source_id: sid, display_name: name, kind: "javbus", enabled: true, via: selected ? "owner" : "relation",
      has_magnet: true, size_bytes: 5 * 1024 ** 3, evidence_status: "verified", can_send: true, selected, reason: "",
    });
    feed.mockResolvedValue({
      items: [{ ...row, source_relations: [rel(14, "JavBus 正式源", true), rel(15, "备用源", false)] }],
      total: 1, page: 1, pages: 1, next_cursor: "",
    });
    feedScope.mockResolvedValue({ ok: true, scope_token: "scope-2", expires_at: 1_800_000_600, mode: "work", target: "SSIS-001" });
    smartDownload.mockResolvedValue({
      ok: true, request_id: "req-3", status: "no_live", submit_disposition: "not_attempted",
      error: "实测做种均低于阈值",
      candidate_summary: { included: 1, excluded: 0, probed: 1, available: 0, unknown: 0, truncated: false },
    });
    render(
      <ToastHost>
        <FeedPage
          blur={false}
          pageSize={48}
          onOpen={() => undefined}
          onDownload={async () => true}
          busy={new Set()}
          refreshToken={0}
          onStats={() => undefined}
        />
      </ToastHost>,
    );
    await screen.findByText("SSIS-001 テスト");
    await user.click(screen.getByRole("button", { name: /JavBus 正式源/ }));
    await user.click(screen.getByRole("option", { name: /备用源/ }));
    await user.click(screen.getByRole("button", { name: "一键发送：SSIS-001" }));
    await waitFor(() => expect(feedScope).toHaveBeenCalledTimes(1));
    expect(feedScope.mock.calls[0][0]).toMatchObject({ source_id: 15 });
    await waitFor(() => expect(smartDownload).toHaveBeenCalledTimes(1));
    expect(smartDownload.mock.calls[0][0]).toMatchObject({ source_id: 15, code_key: "SSIS-001" });
    // 全局列表请求没有被来源选择改写（仍是原来的 feed 调用）
    expect(feed.mock.calls.at(-1)?.[0]).not.toMatchObject({ source_id: 15 });
  });
});


  it("切换筛选时保留旧卡片并标明上次结果，失败后可恢复上一有效筛选", async () => {
    const user = userEvent.setup();
    let rejectIt: (err: Error) => void = () => undefined;
    const { container } = render(
      <ToastHost>
        <FeedPage
          blur={false}
          pageSize={48}
          onOpen={() => undefined}
          onDownload={async () => true}
          busy={new Set()}
          refreshToken={0}
          onStats={() => undefined}
        />
      </ToastHost>,
    );
    await screen.findByText("SSIS-001 テスト");
    await user.click(container.querySelector(".filter-toggle") as HTMLElement);
    const sheet = screen.getByRole("dialog", { name: "筛选工作台" });
    feed.mockImplementationOnce(
      () => new Promise((_resolve, reject) => { rejectIt = reject; }),
    );
    await user.selectOptions(within(sheet).getByRole("combobox", { name: "下载记录" }), "other");
    await user.click(within(sheet).getByRole("button", { name: "应用筛选" }));
    // 新筛选在途：旧卡片还在，但界面明确说这是上一次筛选结果
    expect(await screen.findByText(/正在加载新筛选结果/)).toBeInTheDocument();
    expect(screen.getByText("SSIS-001 テスト")).toBeInTheDocument();
    await act(async () => { rejectIt(new Error("后端 502")); });
    expect(await screen.findByText(/新筛选未加载成功：后端 502/)).toBeInTheDocument();
    expect(screen.getByText("SSIS-001 テスト")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "恢复上一有效筛选" }));
    await waitFor(() => expect(feed.mock.calls.at(-1)?.[0]?.history).toBeUndefined());
    await waitFor(() => expect(screen.queryByText(/新筛选未加载成功/)).toBeNull());
  });

  it("首屏超时单独提示，不与普通失败混在一起", async () => {
    feed.mockRejectedValueOnce(new Error("请求超时（超过 30 秒）"));
    render(
      <ToastHost>
        <FeedPage
          blur={false}
          pageSize={48}
          onOpen={() => undefined}
          onDownload={async () => true}
          busy={new Set()}
          refreshToken={0}
          onStats={() => undefined}
        />
      </ToastHost>,
    );
    expect(await screen.findByText(/加载失败：请求超时（超过 30 秒）/)).toBeInTheDocument();
    expect(screen.getByText(/30 秒内没有返回，本次请求已中止/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "重试" })).toBeInTheDocument();
  });
});

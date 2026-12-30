import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { Category, Source, Torrent } from "../types";
import { ToastHost } from "../ui";

const feed = vi.fn();
const bootstrapMeta = vi.fn();
const javdbFacets = vi.fn();
const sourceHealth = vi.fn();
const sourceCoverage = vi.fn();
const feedScope = vi.fn();
const smartDownload = vi.fn();
const smartOperations = vi.fn();
const codeVersions = vi.fn();
const codeLive = vi.fn();
const waitDeferred = vi.fn();
const refresh = vi.fn();
const sourceWorks = vi.fn();
const sourceWork = vi.fn();
const torrentRelations = vi.fn();

vi.mock("../api", () => ({
  ApiError: class ApiError extends Error {
    status: number;
    code?: string;
    body?: unknown;
    constructor(message: string, status = 0, code?: string, body?: unknown) {
      super(message);
      this.status = status;
      this.code = code;
      this.body = body;
    }
  },
  api: {
    feed: (...args: unknown[]) => feed(...args),
    bootstrapMeta: (...args: unknown[]) => bootstrapMeta(...args),
    javdbFacets: (...args: unknown[]) => javdbFacets(...args),
    sourceHealth: (...args: unknown[]) => sourceHealth(...args),
    sourceCoverage: (...args: unknown[]) => sourceCoverage(...args),
    feedScope: (...args: unknown[]) => feedScope(...args),
    smartDownload: (...args: unknown[]) => smartDownload(...args),
    smartOperations: (...args: unknown[]) => smartOperations(...args),
    codeVersions: (...args: unknown[]) => codeVersions(...args),
    codeLive: (...args: unknown[]) => codeLive(...args),
    waitDeferred: (...args: unknown[]) => waitDeferred(...args),
    retrySource: vi.fn(),
    externalApiCandidate: vi.fn().mockResolvedValue({
      configured: false, summary_line: "外部 API：未配置", production_enabled: false, credential_set: false,
    }),
    refresh: (...args: unknown[]) => refresh(...args),
    sourceWorks: (...args: unknown[]) => sourceWorks(...args),
    sourceWork: (...args: unknown[]) => sourceWork(...args),
    torrentRelations: (...args: unknown[]) => torrentRelations(...args),
  },
}));

import { ApiError } from "../api";
import { FeedPage } from "./FeedPage";
import { getSmart, loadSmartRefs, rememberSmartRef, resetSmartStore } from "../smart";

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

const selectedExact = {
  code: "SSIS-001", code_key: "SSIS-001", infohash: row.infohash, source_id: 12,
  evidence_rev: "rev-exact", source_name: "SUK", quality_label: "4K",
  size_bytes: 12 * 1024 ** 3, seeders: 9, checked_at: 1_800_000_000,
};

function pending<T>() {
  let resolve!: (value: T) => void;
  let reject!: (err: unknown) => void;
  const promise = new Promise<T>((ok, fail) => { resolve = ok; reject = fail; });
  return { promise, resolve, reject };
}

function flush(n = 6) {
  return act(async () => {
    for (let i = 0; i < n; i += 1) await Promise.resolve();
  });
}

function storedRefs(): {
  request_id: string; user: string; key: string; mode?: string; submit_attempted?: boolean; error?: string;
}[] {
  return JSON.parse(window.localStorage.getItem("suk.smart.refs.v1") || "[]");
}

function metaResponse(sources: Source[], categories: Category[] = []) {
  return {
    sources: { items: sources, count: sources.length },
    presets: { items: [] },
    categories: { categories, filters: [] },
  };
}

function op(
  request_id: string,
  status: string,
  options: {
    user?: string;
    mode?: "work" | "exact" | "manual";
    code_key?: string;
    infohash?: string;
    selected?: typeof selectedExact;
    submit_disposition?: string;
  } = {},
) {
  const mode = options.mode ?? "work";
  const sel = options.selected ?? selectedExact;
  const disposition = options.submit_disposition ?? (
    status === "sent" ? "confirmed_present"
      : status === "uncertain" ? "may_have_submitted"
        : status === "confirmation_required" || status === "not_sent" || status === "failed" ? "not_attempted"
          : ""
  );
  return {
    request_id,
    user: options.user ?? "alice",
    mode,
    code_key: options.code_key ?? "SSIS-001",
    infohash: options.infohash ?? sel.infohash,
    status,
    stage: "done",
    created_at: Math.floor(Date.now() / 1000),
    updated_at: Math.floor(Date.now() / 1000),
    selected: sel,
    submit_disposition: disposition,
    result: {
      ok: status === "sent",
      request_id,
      status,
      selected: sel,
      submit_disposition: disposition,
    },
  };
}

function tree(user?: string | null, onSmartDone?: (selected: typeof selectedExact, status: string) => void) {
  return (
    <ToastHost>
      <FeedPage
        blur={false}
        pageSize={48}
        onOpen={() => undefined}
        onDownload={async () => true}
        busy={new Set()}
        refreshToken={0}
        onStats={() => undefined}
        onSmartDone={onSmartDone as never}
        onGoDownloads={() => undefined}
        onGoSendHistory={() => undefined}
        onGoDeferred={() => undefined}
        user={user}
      />
    </ToastHost>
  );
}

function renderF10(user?: string | null, onSmartDone?: (selected: typeof selectedExact, status: string) => void) {
  return render(tree(user, onSmartDone));
}

function confirmRequiredResponse(request_id: string, token = "tok-1") {
  return {
    ok: false,
    request_id,
    status: "confirmation_required",
    reason: "oversize",
    selected: selectedExact,
    confirmation_token: token,
    expires_at: 1_800_000_300,
    target: { savepath: "/downloads", category: "jav" },
    submit_disposition: "not_attempted",
    error: "需要再次确认",
  };
}

function scopeResponse(mode: "work" | "exact" = "work") {
  return {
    ok: true, scope_token: "t", expires_at: 1_800_000_600,
    mode, target: mode === "exact" ? row.infohash : "SSIS-001",
  };
}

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
  sourceCoverage.mockReset().mockResolvedValue(null);
  smartDownload.mockReset();
  smartOperations.mockReset().mockResolvedValue({ ok: true, items: [], total: 0, limit: 40, offset: 0 });
  codeVersions.mockReset().mockResolvedValue({
    code: "SSIS-001", code_key: "SSIS-001", items: [], threshold: 2, probed: false,
  });
  codeLive.mockReset().mockResolvedValue({
    code: "SSIS-001", code_key: "SSIS-001", items: [], checked_at: 1_800_000_000, cached: false,
  });
  waitDeferred.mockReset().mockResolvedValue({ ok: true });
  refresh.mockReset().mockResolvedValue({ ok: true, new: 0 });
  sourceWorks.mockReset();
  sourceWork.mockReset();
  torrentRelations.mockReset().mockResolvedValue({ total: 0, items: [], limit: 20, offset: 0 });
  feed.mockReset().mockResolvedValue({ items: [row], total: 1, page: 1, pages: 1, next_cursor: "" });
  bootstrapMeta.mockReset().mockResolvedValue(metaResponse([]));
  javdbFacets.mockReset().mockResolvedValue(null);
  sourceHealth.mockReset().mockResolvedValue({
    generated_at: 1_800_000_000, items: [],
    summary: { total: 0, enabled: 0, healthy: 0, attention: 0, counts: {} },
    worker: {
      alive: true, tick_age: 5, last_run: 1_799_999_990, next_run_at: 1_800_000_600,
      backoff_remaining: 0, backoff_until: null, running_source_id: null,
      running_source_name: null, running_since: null, retrying: false, error: null,
    },
  });
});

describe("F10 revision guard coverage (mock-only)", () => {
  it("retry proven not-sent closes old confirm, cleans only that request ref, and unlocks card retry", async () => {
    vi.useFakeTimers();
    try {
      window.history.replaceState(null, "", "/?allver=1");
      rememberSmartRef({
        request_id: "bob-old-same-key", user: "bob", key: "h:" + row.infohash, mode: "exact",
        code_key: "SSIS-001", infohash: row.infohash, created_at: Date.now(),
      });
      feedScope.mockResolvedValue(scopeResponse("exact"));
      smartDownload.mockImplementationOnce(async ({ request_id }) => confirmRequiredResponse(request_id));
      smartDownload.mockImplementationOnce(async ({ request_id }) => ({
        ok: false, request_id, status: "not_sent", submit_disposition: "confirmed_not_sent",
        error: "发送前检查未提交",
      }));
      smartDownload.mockImplementationOnce(async ({ request_id }) => ({
        ok: true, request_id, status: "sent", selected: selectedExact, submit_disposition: "confirmed_present",
      }));
      renderF10("alice");
      await flush(6);
      expect(smartDownload).not.toHaveBeenCalled();
      fireEvent.click(screen.getByRole("button", { name: "发送此版本：SSIS-001" }));
      await flush(8);
      fireEvent.click(screen.getByRole("button", { name: "确认发送" }));
      await flush(8);
      expect(smartDownload).toHaveBeenCalledTimes(2);
      const retryId = smartDownload.mock.calls[1][0].request_id;
      expect(screen.queryByRole("dialog", { name: /超过默认 10 GiB/ })).toBeNull();
      expect(getSmart("h:" + row.infohash)?.status).toBe("not_sent");
      const aliceRefs = loadSmartRefs("alice");
      expect(aliceRefs.some((ref) => ref.request_id === retryId)).toBe(false);
      expect(loadSmartRefs("bob").map((ref) => ref.request_id)).toEqual(["bob-old-same-key"]);
      const retry = screen.getByRole("button", { name: "重试发送：SSIS-001" });
      expect(retry).toBeEnabled();
      expect(smartDownload).toHaveBeenCalledTimes(2);
      fireEvent.click(retry);
      await flush(8);
      expect(smartDownload).toHaveBeenCalledTimes(3);
      expect(smartDownload.mock.calls[2][0].request_id).not.toBe(retryId);
      expect(getSmart("h:" + row.infohash)?.status).toBe("sent");
    } finally {
      vi.useRealTimers();
    }
  });

  it("cancel during pending retry: late failure records uncertain, keeps retry ref, never auto-resends", async () => {
    vi.useFakeTimers();
    try {
      window.history.replaceState(null, "", "/?allver=1");
      feedScope.mockResolvedValue(scopeResponse("exact"));
      smartDownload.mockImplementationOnce(async ({ request_id }) => confirmRequiredResponse(request_id));
      const retry = pending<unknown>();
      smartDownload.mockImplementationOnce(() => retry.promise);
      renderF10("alice");
      await flush(6);
      fireEvent.click(screen.getByRole("button", { name: "发送此版本：SSIS-001" }));
      await flush(8);
      fireEvent.click(screen.getByRole("button", { name: "确认发送" }));
      await flush(2);
      const retryId = smartDownload.mock.calls[1][0].request_id;
      fireEvent.click(screen.getByRole("button", { name: "取消" }));
      await flush(2);
      expect(screen.queryByRole("dialog", { name: /超过默认 10 GiB/ })).toBeNull();
      await act(async () => {
        retry.reject(new Error("Failed to fetch"));
        await Promise.resolve();
        await Promise.resolve();
      });
      await flush(4);
      expect(getSmart("h:" + row.infohash)?.status).toBe("uncertain");
      expect(getSmart("h:" + row.infohash)?.result?.submit_disposition).toBe("may_have_submitted");
      expect(storedRefs().find((ref) => ref.user === "alice")?.request_id).toBe(retryId);
      expect(screen.queryByRole("dialog", { name: /超过默认 10 GiB/ })).toBeNull();
      expect(screen.queryByRole("button", { name: /重试发送|重新核验|一键发送|发送此版本/ })).toBeNull();
      await act(async () => { vi.advanceTimersByTime(60_000); await Promise.resolve(); });
      expect(smartDownload).toHaveBeenCalledTimes(2);
    } finally {
      vi.useRealTimers();
    }
  });

  it("cancel during pending retry: late confirmation_required records result without reopening stale dialog", async () => {
    vi.useFakeTimers();
    try {
      window.history.replaceState(null, "", "/?allver=1");
      feedScope.mockResolvedValue(scopeResponse("exact"));
      smartDownload.mockImplementationOnce(async ({ request_id }) => confirmRequiredResponse(request_id));
      const retry = pending<unknown>();
      smartDownload.mockImplementationOnce(() => retry.promise);
      renderF10("alice");
      await flush(6);
      fireEvent.click(screen.getByRole("button", { name: "发送此版本：SSIS-001" }));
      await flush(8);
      fireEvent.click(screen.getByRole("button", { name: "确认发送" }));
      await flush(2);
      const retryId = smartDownload.mock.calls[1][0].request_id;
      fireEvent.click(screen.getByRole("button", { name: "取消" }));
      await flush(2);
      await act(async () => {
        retry.resolve(confirmRequiredResponse(retryId, "tok-late"));
        await Promise.resolve();
        await Promise.resolve();
      });
      await flush(4);
      expect(getSmart("h:" + row.infohash)?.status).toBe("confirmation_required");
      expect(screen.queryByRole("dialog", { name: /超过默认 10 GiB/ })).toBeNull();
      expect(screen.queryByRole("button", { name: "确认发送" })).toBeNull();
      expect(smartDownload).toHaveBeenCalledTimes(2);
      expect(smartOperations).not.toHaveBeenCalled();
    } finally {
      vi.useRealTimers();
    }
  });

  it("cancel before confirm disables the old closure and leaves no new POST or retry ref", async () => {
    vi.useFakeTimers();
    try {
      window.history.replaceState(null, "", "/?allver=1");
      feedScope.mockResolvedValue(scopeResponse("exact"));
      smartDownload.mockImplementationOnce(async ({ request_id }) => confirmRequiredResponse(request_id));
      renderF10("alice");
      await flush(6);
      fireEvent.click(screen.getByRole("button", { name: "发送此版本：SSIS-001" }));
      await flush(8);
      const firstId = smartDownload.mock.calls[0][0].request_id;
      fireEvent.click(screen.getByRole("button", { name: "取消" }));
      await flush(2);
      expect(storedRefs().find((ref) => ref.user === "alice")?.request_id).toBe(firstId);
      expect(screen.queryByRole("dialog", { name: /超过默认 10 GiB/ })).toBeNull();
      expect(smartDownload).toHaveBeenCalledTimes(1);
    } finally {
      vi.useRealTimers();
    }
  });

  it("account A->B->A invalidates pending retry without cross-account state or stale modal", async () => {
    vi.useFakeTimers();
    try {
      window.history.replaceState(null, "", "/?allver=1");
      feedScope.mockResolvedValue(scopeResponse("exact"));
      smartDownload.mockImplementationOnce(async ({ request_id }) => confirmRequiredResponse(request_id));
      const retry = pending<unknown>();
      smartDownload.mockImplementationOnce(() => retry.promise);
      const view = renderF10("alice", vi.fn());
      await flush(6);
      fireEvent.click(screen.getByRole("button", { name: "发送此版本：SSIS-001" }));
      await flush(8);
      fireEvent.click(screen.getByRole("button", { name: "确认发送" }));
      await flush(2);
      const retryId = smartDownload.mock.calls[1][0].request_id;
      view.rerender(tree("bob"));
      await flush(4);
      view.rerender(tree("alice"));
      await flush(4);
      await act(async () => {
        retry.resolve(confirmRequiredResponse(retryId, "tok-stale-account"));
        await Promise.resolve();
        await Promise.resolve();
      });
      await flush(4);
      expect(screen.queryByRole("dialog", { name: /超过默认 10 GiB/ })).toBeNull();
      expect(getSmart("h:" + row.infohash)).toBeUndefined();
      expect(smartDownload).toHaveBeenCalledTimes(2);
      expect(storedRefs().find((ref) => ref.user === "alice")?.request_id).toBe(retryId);
    } finally {
      vi.useRealTimers();
    }
  });

  it("400 matching failed with may_have_submitted disposition stays uncertain and locked", async () => {
    vi.useFakeTimers();
    try {
      feedScope.mockResolvedValue(scopeResponse("work"));
      smartDownload.mockImplementation(async ({ request_id }) => {
        throw new ApiError("代理错误", 400, undefined, {
          request_id, status: "failed", submit_disposition: "may_have_submitted", error: "代理错误",
        });
      });
      renderF10("alice");
      await flush(6);
      fireEvent.click(screen.getByRole("button", { name: "一键发送：SSIS-001" }));
      await flush(8);
      expect(smartDownload).toHaveBeenCalledTimes(1);
      expect(getSmart("c:SSIS-001")?.status).toBe("uncertain");
      expect(screen.getAllByText(/提交结果未确认/).length).toBeGreaterThan(0);
      expect(screen.getByRole("button", { name: "查看发送记录：SSIS-001" })).toBeEnabled();
      expect(screen.queryByRole("button", { name: /重试发送|重新核验|一键发送|发送此版本/ })).toBeNull();
      expect(storedRefs().some((ref) => ref.user === "alice")).toBe(true);
    } finally {
      vi.useRealTimers();
    }
  });

  it("500 matching failed body conservatively stays uncertain and locks", async () => {
    vi.useFakeTimers();
    try {
      feedScope.mockResolvedValue(scopeResponse("work"));
      smartDownload.mockImplementation(async ({ request_id }) => {
        throw new ApiError("上游异常", 500, undefined, {
          request_id, status: "failed", error: "上游异常",
        });
      });
      renderF10("alice");
      await flush(6);
      fireEvent.click(screen.getByRole("button", { name: "一键发送：SSIS-001" }));
      await flush(8);
      expect(smartDownload).toHaveBeenCalledTimes(1);
      expect(getSmart("c:SSIS-001")?.status).toBe("uncertain");
      expect(screen.getAllByText(/提交结果未确认/).length).toBeGreaterThan(0);
      expect(screen.queryByRole("button", { name: /重试发送|重新核验|一键发送|发送此版本/ })).toBeNull();
      expect(storedRefs().some((ref) => ref.user === "alice")).toBe(true);
    } finally {
      vi.useRealTimers();
    }
  });

  it("scope failure marker reload unlocks only that marker and preserves other account/scope refs", async () => {
    vi.useFakeTimers();
    try {
      rememberSmartRef({
        request_id: "alice-other-key", user: "alice", key: "c:OTHER001", mode: "work",
        code_key: "OTHER001", infohash: row.infohash, created_at: Date.now(),
      });
      rememberSmartRef({
        request_id: "bob-same-key", user: "bob", key: "c:SSIS-001", mode: "work",
        code_key: "SSIS-001", infohash: row.infohash, created_at: Date.now(),
      });
      feedScope.mockRejectedValue(new Error("范围接口失败"));
      const first = renderF10("alice");
      await flush(6);
      fireEvent.click(screen.getByRole("button", { name: "一键发送：SSIS-001" }));
      await flush(8);
      expect(smartDownload).not.toHaveBeenCalled();
      const marker = loadSmartRefs("alice").find((ref) => ref.key === "c:SSIS-001");
      expect(marker?.submit_attempted).toBe(false);
      expect(loadSmartRefs("alice").some((ref) => ref.request_id === "alice-other-key")).toBe(true);
      expect(loadSmartRefs("bob").map((ref) => ref.request_id)).toContain("bob-same-key");
      first.unmount();
      resetSmartStore();
      smartOperations.mockReset().mockResolvedValue({ ok: true, items: [], total: 0, limit: 40, offset: 0 });
      renderF10("alice");
      await flush(8);
      expect(loadSmartRefs("alice").some((ref) => ref.request_id === marker?.request_id)).toBe(false);
      expect(loadSmartRefs("alice").some((ref) => ref.request_id === "alice-other-key")).toBe(true);
      expect(loadSmartRefs("bob").map((ref) => ref.request_id)).toContain("bob-same-key");
      expect(screen.getByRole("button", { name: /重试发送：SSIS-001|一键发送：SSIS-001/ })).toBeEnabled();
      // 只有真正已尝试未决的 alice-other-key 参与回查；本地未尝试标记不贡献查询编号。
      expect(smartOperations).toHaveBeenCalledTimes(1);
      expect(smartOperations.mock.calls[0][0].request_ids).toBe("alice-other-key");
      expect(String(smartOperations.mock.calls[0][0].request_ids)).not.toContain(marker?.request_id);
      expect(smartDownload).not.toHaveBeenCalled();
    } finally {
      vi.useRealTimers();
    }
  });

  it("local unattempted marker alone: refresh shows explicit retry with zero GET; only allowed click sends", async () => {
    vi.useFakeTimers();
    try {
      rememberSmartRef({
        request_id: "local-unattempted-marker", user: "alice", key: "c:SSIS-001", mode: "work",
        code_key: "SSIS-001", infohash: row.infohash, created_at: Date.now() - 60_000,
        submit_attempted: false, error: "未提交：范围接口失败",
      });
      renderF10("alice");
      await flush(8);
      expect(smartOperations).not.toHaveBeenCalled();
      expect(smartDownload).not.toHaveBeenCalled();
      expect(getSmart("c:SSIS-001")?.status).toBe("not_sent");
      expect(getSmart("c:SSIS-001")?.result?.submit_disposition).toBe("not_attempted");
      const retry = screen.getByRole("button", { name: "重试发送：SSIS-001" });
      expect(retry).toBeEnabled();
      await act(async () => {
        vi.advanceTimersByTime(120_000);
        document.dispatchEvent(new Event("visibilitychange"));
        await Promise.resolve();
      });
      await flush(4);
      expect(smartOperations).not.toHaveBeenCalled();
      expect(smartDownload).not.toHaveBeenCalled();

      feedScope.mockResolvedValue(scopeResponse("work"));
      smartDownload.mockImplementationOnce(async ({ request_id }) => ({
        ok: true, request_id, status: "sent", selected: selectedExact, submit_disposition: "confirmed_present",
      }));
      fireEvent.click(retry);
      await flush(8);
      expect(smartDownload).toHaveBeenCalledTimes(1);
      expect(smartDownload.mock.calls[0][0].request_id).not.toBe("local-unattempted-marker");
      expect(getSmart("c:SSIS-001")?.status).toBe("sent");
      expect(smartOperations).not.toHaveBeenCalled();
    } finally {
      vi.useRealTimers();
    }
  });

  it("local marker plus a real pending ref queries only the real ref id", async () => {
    vi.useFakeTimers();
    try {
      rememberSmartRef({
        request_id: "local-marker-2", user: "alice", key: "c:SSIS-001", mode: "work",
        code_key: "SSIS-001", infohash: row.infohash, created_at: Date.now() - 60_000,
        submit_attempted: false, error: "未提交：范围接口失败",
      });
      rememberSmartRef({
        request_id: "real-attempted-pending", user: "alice", key: "c:OTHER001", mode: "work",
        code_key: "OTHER001", infohash: row.infohash, created_at: Date.now() - 60_000,
        submit_attempted: true,
      });
      smartOperations.mockResolvedValueOnce({
        ok: true,
        items: [op("real-attempted-pending", "sent", { mode: "work", code_key: "OTHER001" })],
        total: 1, limit: 40, offset: 0,
      });
      renderF10("alice");
      await flush(8);
      expect(smartOperations).toHaveBeenCalledTimes(1);
      expect(smartOperations.mock.calls[0][0].request_ids).toBe("real-attempted-pending");
      expect(getSmart("c:OTHER001")?.status).toBe("sent");
      expect(getSmart("c:SSIS-001")?.status).toBe("not_sent");
      expect(loadSmartRefs("alice").some((ref) => ref.request_id === "local-marker-2")).toBe(false);
      expect(smartDownload).not.toHaveBeenCalled();
    } finally {
      vi.useRealTimers();
    }
  });

  it("manual mode shared-ledger entries are never assigned to work or exact refs", async () => {
    vi.useFakeTimers();
    try {
      // exact ref + manual entry whose request_id is the lowercase fallback alias: must not write.
      rememberSmartRef({
        request_id: "MANUAL-COLLIDE", user: "alice", key: "h:" + row.infohash, mode: "exact",
        code_key: "SSIS-001", infohash: row.infohash, created_at: Date.now() - 60_000,
      });
      smartOperations.mockResolvedValueOnce({
        ok: true,
        items: [{
          ...op("manual-collide", "uncertain", { mode: "manual", code_key: "SSIS-001" }),
          request_id: "manual-collide", mode: "manual",
        }],
        total: 1, limit: 40, offset: 0,
      });
      const first = renderF10("alice");
      await flush(8);
      expect(getSmart("h:" + row.infohash)).toBeUndefined();
      expect(screen.queryByRole("button", { name: /查看发送记录|重试发送|重新核验/ })).toBeNull();
      expect(screen.getByRole("button", { name: "一键发送：SSIS-001" })).toBeEnabled();
      expect(smartDownload).not.toHaveBeenCalled();
      first.unmount();
      window.localStorage.clear();
      resetSmartStore();

      // work ref + manual entry with a different request_id: only own ref uncertainty, never manual id.
      rememberSmartRef({
        request_id: "REQ-WORK-1", user: "alice", key: "c:SSIS-001", mode: "work",
        code_key: "SSIS-001", infohash: row.infohash, created_at: Date.now() - 60_000,
      });
      smartOperations.mockReset().mockResolvedValueOnce({
        ok: true,
        items: [{
          ...op("manual-uuid-1", "uncertain", { mode: "manual", code_key: "SSIS-001" }),
          request_id: "manual-uuid-1", mode: "manual",
        }],
        total: 1, limit: 40, offset: 0,
      });
      renderF10("alice");
      await flush(8);
      expect(smartOperations).toHaveBeenCalledTimes(1);
      expect(smartOperations.mock.calls[0][0].request_ids).toBe("REQ-WORK-1");
      expect(getSmart("c:SSIS-001")?.status).toBe("uncertain");
      expect(getSmart("c:SSIS-001")?.requestId).toBe("REQ-WORK-1");
      expect(getSmart("c:SSIS-001")?.result?.request_id).toBe("REQ-WORK-1");
      expect(getSmart("c:SSIS-001")?.requestId).not.toBe("manual-uuid-1");
      expect(smartDownload).not.toHaveBeenCalled();
    } finally {
      vi.useRealTimers();
    }
  });

  it("duplicate legacy lowercase matches are ambiguous and write nothing", async () => {
    vi.useFakeTimers();
    try {
      rememberSmartRef({
        request_id: "LEGACY-DUP-1", user: "alice", key: "c:SSIS001", mode: "work",
        code_key: "SSIS001", infohash: row.infohash, created_at: Date.now() - 6000,
      });
      smartOperations.mockResolvedValueOnce({
        ok: true,
        items: [
          op("legacy-dup-1", "sent", { mode: "work", code_key: "SSIS001" }),
          op("legacy-dup-1", "uncertain", { mode: "work", code_key: "SSIS001" }),
        ],
        total: 2, limit: 40, offset: 0,
      });
      renderF10("alice");
      await flush(6);
      expect(smartOperations).toHaveBeenCalledTimes(1);
      expect(getSmart("c:SSIS001")).toBeUndefined();
      expect(screen.queryByRole("button", { name: /查看任务|查看发送记录/ })).toBeNull();
      expect(smartDownload).not.toHaveBeenCalled();
    } finally {
      vi.useRealTimers();
    }
  });

  it("lowercase legacy fallback rejects wrong normalized code or source for the same request id", async () => {
    vi.useFakeTimers();
    try {
      rememberSmartRef({
        request_id: "LEGACY-WRONG-CODE", user: "alice", key: "c:SSIS001", mode: "work",
        code_key: "SSIS001", source_id: 12, infohash: row.infohash, created_at: Date.now() - 6000,
      });
      smartOperations.mockResolvedValueOnce({
        ok: true,
        items: [op("legacy-wrong-code", "sent", { mode: "work", code_key: "OTHER001" })],
        total: 1, limit: 40, offset: 0,
      });
      const first = renderF10("alice");
      await flush(6);
      expect(getSmart("c:SSIS001")).toBeUndefined();
      first.unmount();
      window.localStorage.clear();
      resetSmartStore();
      smartOperations.mockReset().mockResolvedValueOnce({
        ok: true,
        items: [op("legacy-wrong-source", "sent", { mode: "work", code_key: "SSIS001", selected: { ...selectedExact, source_id: 99 } })],
        total: 1, limit: 40, offset: 0,
      });
      rememberSmartRef({
        request_id: "LEGACY-WRONG-SOURCE", user: "alice", key: "c:SSIS001", mode: "work",
        code_key: "SSIS001", source_id: 12, infohash: row.infohash, created_at: Date.now() - 6000,
      });
      renderF10("alice");
      await flush(6);
      expect(getSmart("c:SSIS001")).toBeUndefined();
      expect(smartDownload).not.toHaveBeenCalled();
    } finally {
      vi.useRealTimers();
    }
  });

  it("exact request_id beats a lowercase alias returned in the same response", async () => {
    vi.useFakeTimers();
    try {
      rememberSmartRef({
        request_id: "LEGACY-EXACT-A", user: "alice", key: "c:SSIS001", mode: "work",
        code_key: "SSIS001", infohash: row.infohash, created_at: Date.now() - 6000,
      });
      smartOperations.mockResolvedValueOnce({
        ok: true,
        items: [
          op("legacy-exact-a", "confirmation_required", { mode: "work", code_key: "SSIS001" }),
          op("LEGACY-EXACT-A", "sent", { mode: "work", code_key: "SSIS001" }),
        ],
        total: 2, limit: 40, offset: 0,
      });
      renderF10("alice");
      await flush(6);
      expect(getSmart("c:SSIS001")?.status).toBe("sent");
      expect(screen.getByRole("button", { name: "查看任务：SSIS-001" })).toBeEnabled();
      expect(smartDownload).not.toHaveBeenCalled();
    } finally {
      vi.useRealTimers();
    }
  });

  it("source switch drops an in-flight recovery reply; later cadence recovers with the new source epoch", async () => {
    vi.useFakeTimers();
    try {
      const javdbSource = { id: 11, name: "JavDB 主源", kind: "javdb", enabled: true } as Source;
      const sukSource = { id: 12, name: "SUK", kind: "nyaa", enabled: true } as Source;
      bootstrapMeta.mockReset().mockResolvedValue(metaResponse([javdbSource, sukSource]));
      window.history.replaceState(null, "", "/?src=12");
      rememberSmartRef({
        request_id: "sreq-source-old", user: "alice", key: "c:SSIS-001", mode: "work",
        code_key: "SSIS-001", infohash: row.infohash, created_at: Date.now() - 6000,
      });
      const oldOps = pending<unknown>();
      smartOperations.mockReset()
        .mockImplementationOnce(() => oldOps.promise)
        .mockResolvedValueOnce({
          ok: true, items: [op("sreq-source-old", "sent", { mode: "work" })],
          total: 1, limit: 40, offset: 0,
        });
      renderF10("alice");
      await flush(8);
      expect(smartOperations).toHaveBeenCalledTimes(1);
      const srcBar = screen.getByRole("group", { name: "订阅源" });
      fireEvent.click(within(srcBar).getByRole("button", { name: /JavDB/ }));
      await flush(6);
      await act(async () => {
        oldOps.resolve({
          ok: true, items: [op("sreq-source-old", "sent", { mode: "work" })],
          total: 1, limit: 40, offset: 0,
        });
        await Promise.resolve();
        await Promise.resolve();
      });
      await flush(4);
      expect(getSmart("c:SSIS-001")).toBeUndefined();
      fireEvent.click(within(srcBar).getByRole("button", { name: /^SUK/ }));
      await flush(6);
      await act(async () => { vi.advanceTimersByTime(30_000); await Promise.resolve(); });
      await flush(6);
      expect(smartOperations).toHaveBeenCalledTimes(2);
      expect(getSmart("c:SSIS-001")?.status).toBe("sent");
      expect(smartDownload).not.toHaveBeenCalled();
    } finally {
      vi.useRealTimers();
    }
  });

  it("no pending refs after terminal recovery stays at zero queries and never triggers writes", async () => {
    vi.useFakeTimers();
    try {
      rememberSmartRef({
        request_id: "alice-terminal", user: "alice", key: "c:SSIS-001", mode: "work",
        code_key: "SSIS-001", infohash: row.infohash, created_at: Date.now() - 6000,
      });
      smartOperations.mockResolvedValueOnce({
        ok: true, items: [op("alice-terminal", "sent", { mode: "work" })],
        total: 1, limit: 40, offset: 0,
      });
      renderF10("alice");
      await flush(8);
      expect(smartOperations).toHaveBeenCalledTimes(1);
      expect(getSmart("c:SSIS-001")?.status).toBe("sent");
      await act(async () => {
        vi.advanceTimersByTime(120_000);
        document.dispatchEvent(new Event("visibilitychange"));
        await Promise.resolve();
      });
      await flush(4);
      expect(smartOperations).toHaveBeenCalledTimes(1);
      expect(smartDownload).not.toHaveBeenCalled();
    } finally {
      vi.useRealTimers();
    }
  });
});

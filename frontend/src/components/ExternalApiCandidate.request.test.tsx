import { StrictMode } from "react";
import { act, cleanup, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "../api";
import { ExternalApiCandidateBar } from "./ExternalApiCandidate";

// 保留实际 API 和请求封装，只在 fetch 边界模拟等待、响应和中止。
function pendingFetch(_input: RequestInfo | URL, init?: RequestInit) {
  return new Promise<Response>((_resolve, reject) => {
    const abort = () => reject(new DOMException("Aborted", "AbortError"));
    if (init?.signal?.aborted) abort();
    else init?.signal?.addEventListener("abort", abort, { once: true });
  });
}

const fetchMock = vi.fn(pendingFetch);
const signalAt = (index: number) => fetchMock.mock.calls[index][1]?.signal;
const success = (summary: string) => new Response(JSON.stringify({ configured: true, summary_line: summary }));
const advance = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["setInterval", "clearInterval", "setTimeout", "clearTimeout"] });
  vi.stubGlobal("fetch", fetchMock.mockReset());
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe("ExternalApiCandidateBar 候选读取", () => {
  it("悬置 60 秒后中止并合并补读，持续悬置也不会紧密重试", async () => {
    const { rerender, unmount } = render(<ExternalApiCandidateBar />);
    await advance(35_000);
    rerender(<ExternalApiCandidateBar refreshKey={1} />);
    await advance(24_999);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(screen.getByText(/读取中/)).toBeInTheDocument();
    await advance(1);
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(signalAt(0)?.aborted).toBe(true);
    expect(signalAt(1)?.aborted).toBe(false);
    expect(screen.getByText(/正在重试/)).toBeInTheDocument();
    await advance(59_999);
    expect(fetchMock).toHaveBeenCalledTimes(2);
    fetchMock.mockResolvedValueOnce(success("超时后恢复"));
    await advance(1);
    expect(signalAt(1)?.aborted).toBe(true);
    expect(fetchMock).toHaveBeenCalledTimes(3);
    expect(screen.getByText("超时后恢复")).toBeInTheDocument();
    expect(screen.queryByText(/重试|超时（|失败/)).not.toBeInTheDocument();
    expect(vi.getTimerCount()).toBe(1);
    unmount();
    expect(vi.getTimerCount()).toBe(0);
    expect(signalAt(2)?.aborted).toBe(false);
  });

  it("35 秒慢成功可见；补读隐藏时超时保留摘要，恢复可见后清错", async () => {
    const visibility = vi.spyOn(document, "visibilityState", "get").mockReturnValue("visible");
    fetchMock.mockImplementationOnce(() => new Promise((resolve) => {
      setTimeout(() => resolve(success("慢读成功")), 35_000);
    }));
    render(<ExternalApiCandidateBar />);
    await advance(35_000);
    expect(screen.getByText("慢读成功")).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledTimes(2);
    await advance(25_000);
    visibility.mockReturnValue("hidden");
    document.dispatchEvent(new Event("visibilitychange"));
    await advance(65_000);
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(signalAt(0)?.aborted).toBe(false);
    expect(signalAt(1)?.aborted).toBe(true);
    expect(screen.getByText("慢读成功")).toBeInTheDocument();
    expect(screen.getByText("请求超时（超过 60 秒）")).toBeInTheDocument();
    expect(vi.getTimerCount()).toBe(1);
    fetchMock.mockResolvedValueOnce(success("重新可见"));
    visibility.mockReturnValue("visible");
    await act(async () => { document.dispatchEvent(new Event("visibilitychange")); });
    expect(screen.getByText("重新可见")).toBeInTheDocument();
    expect(screen.queryByText(/请求超时|重试/)).not.toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledTimes(3);
  });

  it("严格模式仅首读一次，实际卸载中止已排队的读取并清除定时器", async () => {
    const { unmount } = render(<StrictMode><ExternalApiCandidateBar refreshKey={1} /></StrictMode>);
    await advance(30_000);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    unmount();
    expect(signalAt(0)?.aborted).toBe(true);
    await advance(0);
    expect(vi.getTimerCount()).toBe(0);
    fetchMock.mockResolvedValueOnce(success("新挂载"));
    const next = render(<StrictMode><ExternalApiCandidateBar /></StrictMode>);
    await advance(0);
    expect(screen.getByText("新挂载")).toBeInTheDocument();
    next.unmount();
    await advance(120_000);
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(signalAt(1)?.aborted).toBe(false);
    expect(vi.getTimerCount()).toBe(0);
  });
});

describe("api.externalApiCandidate", () => {
  it("不传参数时保持原有读取，普通 HTTP 错误保留原始状态及消息", async () => {
    fetchMock.mockResolvedValueOnce(success("普通读取"));
    await expect(api.externalApiCandidate()).resolves.toMatchObject({ summary_line: "普通读取" });
    expect(String(fetchMock.mock.calls[0][0])).toMatch(/\/api\/external-api\/candidate$/);
    expect(signalAt(0)).toBeUndefined();
    fetchMock.mockResolvedValueOnce(new Response(JSON.stringify({ detail: "暂不可用" }), { status: 503 }));
    await expect(api.externalApiCandidate({ timeoutMs: 60_000 })).rejects.toMatchObject({
      status: 503, message: "暂不可用", code: undefined,
    });
    expect(vi.getTimerCount()).toBe(0);
  });

  it("主动取消和到期中止返回不同错误，结算后无残留定时器", async () => {
    const controller = new AbortController();
    const cancelled = api.externalApiCandidate({ signal: controller.signal, timeoutMs: 60_000 }).catch(err => err);
    controller.abort();
    expect(signalAt(0)?.aborted).toBe(true);
    await expect(cancelled).resolves.toMatchObject({ code: "cancelled", status: 0 });
    expect(vi.getTimerCount()).toBe(0);
    const timeout = api.externalApiCandidate({ timeoutMs: 1_000 }).catch(err => err);
    await vi.advanceTimersByTimeAsync(1_000);
    expect(signalAt(1)?.aborted).toBe(true);
    await expect(timeout).resolves.toMatchObject({ code: "timeout", status: 0 });
    expect(vi.getTimerCount()).toBe(0);
  });
});

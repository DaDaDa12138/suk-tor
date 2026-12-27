import { afterEach, describe, expect, it, vi } from "vitest";
import { api, ApiError } from "./api";

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("api.feed cursor_invalid", () => {
  it("解析后端实际 HTTP 400 JSON 响应的 code=cursor_invalid", async () => {
    const detail = "排序或筛选条件已变化，请从第一页重新加载";
    const fetchMock = vi.fn(async () => new Response(
      JSON.stringify({ ok: false, code: "cursor_invalid", error: detail, detail }),
      { status: 400, headers: { "content-type": "application/json" } },
    ));
    vi.stubGlobal("fetch", fetchMock);
    let caught: unknown;
    try {
      await api.feed({
        page: 2,
        limit: 48,
        q: "",
        sort: "source_order",
        min_seeders: 0,
        cover: "any",
        cursor: "old-cursor",
      });
    } catch (err) {
      caught = err;
    }
    expect(caught).toBeInstanceOf(ApiError);
    expect(caught).toMatchObject({
      status: 400,
      code: "cursor_invalid",
      message: detail,
    });
  });
});

describe("api.torrent source_id", () => {
  it("已提交来源视图传 source_id；全局/混合不传", async () => {
    const fetchMock = vi.fn(async (_input: RequestInfo | URL, _init?: RequestInit) => new Response(
      JSON.stringify({ infohash: "a".repeat(40) }),
      { status: 200, headers: { "content-type": "application/json" } },
    ));
    vi.stubGlobal("fetch", fetchMock);
    await api.torrent("a".repeat(40), false, 11);
    expect(String(fetchMock.mock.calls[0][0])).toContain("/api/torrents/");
    expect(String(fetchMock.mock.calls[0][0])).toContain("source_id=11");
    await api.torrent("a".repeat(40));
    expect(String(fetchMock.mock.calls[1][0])).not.toContain("source_id");
  });
});

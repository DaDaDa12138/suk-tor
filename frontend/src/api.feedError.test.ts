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

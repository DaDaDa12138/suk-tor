import { afterEach, describe, expect, it, vi } from "vitest";
import { api } from "./api";

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("api.deferred query", () => {
  it("keeps an explicitly empty status so the API can return all statuses", async () => {
    const fetchMock = vi.fn(async (_input: RequestInfo | URL, _init?: RequestInit) => new Response(
      JSON.stringify({ ok: true, stats: {}, items: [] }),
      { status: 200, headers: { "content-type": "application/json" } },
    ));
    vi.stubGlobal("fetch", fetchMock);

    await api.deferred({ status: "", limit: 50, offset: 0, q: "", sort: "next_at" });

    const target = String(fetchMock.mock.calls[0][0]);
    expect(target).toContain("status=&");
    expect(target).toContain("limit=50");
    expect(target).toContain("sort=next_at");
  });
});

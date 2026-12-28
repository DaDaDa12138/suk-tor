import { afterEach, describe, expect, it, vi } from "vitest";
import { api } from "./api";

afterEach(() => {
  vi.unstubAllGlobals();
});

function mockFetch() {
  const fetchMock = vi.fn(async (_input: RequestInfo | URL, _init?: RequestInit) => new Response(
    JSON.stringify({ ok: true, status: "pending" }),
    { status: 200, headers: { "content-type": "application/json" } },
  ));
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

function requestTargets(fetchMock: ReturnType<typeof vi.fn>): string[] {
  return fetchMock.mock.calls.map((call) => {
    const parsed = new URL(String(call[0]));
    return `${parsed.pathname}${parsed.search}`;
  });
}

describe("api.buildGallery 图集请求序列化", () => {
  const infohash = "a".repeat(40);

  it("全局/无来源保持原始 URL（不带 source_id，refresh 仍为 refresh=true）", async () => {
    const fetchMock = mockFetch();
    await api.buildGallery(infohash);
    await api.buildGallery(infohash, true);

    expect(requestTargets(fetchMock)).toEqual([
      `/api/torrents/${infohash}/gallery`,
      `/api/torrents/${infohash}/gallery?refresh=true`,
    ]);
    expect(fetchMock.mock.calls[0][1]).toMatchObject({ method: "POST" });
    expect(fetchMock.mock.calls[1][1]).toMatchObject({ method: "POST" });
    expect(fetchMock.mock.calls[0][1]?.body).toBeUndefined();
    expect(fetchMock.mock.calls[1][1]?.body).toBeUndefined();
  });

  it("来源视图追加 source_id，普通生成与 refresh 均保持", async () => {
    const fetchMock = mockFetch();
    await api.buildGallery(infohash, false, 7);
    await api.buildGallery(infohash, true, 7);

    expect(requestTargets(fetchMock)).toEqual([
      `/api/torrents/${infohash}/gallery?source_id=7`,
      `/api/torrents/${infohash}/gallery?refresh=true&source_id=7`,
    ]);
    expect(fetchMock.mock.calls[0][1]).toMatchObject({ method: "POST" });
    expect(fetchMock.mock.calls[1][1]).toMatchObject({ method: "POST" });
  });

  it("sourceId=0 仍按全局/无来源语义处理", async () => {
    const fetchMock = mockFetch();
    await api.buildGallery(infohash, false, 0);
    await api.buildGallery(infohash, true, 0);

    expect(requestTargets(fetchMock)).toEqual([
      `/api/torrents/${infohash}/gallery`,
      `/api/torrents/${infohash}/gallery?refresh=true`,
    ]);
  });
});

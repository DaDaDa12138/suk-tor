import { describe, expect, it } from "vitest";
import { siteRankOf } from "./siteRank";
import type { Torrent } from "./types";

function item(over: Partial<Torrent> = {}): Torrent {
  return {
    infohash: "a".repeat(40),
    title: "rank",
    ...over,
  } as Torrent;
}

describe("siteRankOf", () => {
  it("来源视图区分 current / historical，并保留位次与采样时间", () => {
    const current = siteRankOf(item({
      site_rank: 0, site_rank_at: 1_800_000_000,
      site_rank_current: true, site_rank_state: "current",
    }), true);
    expect(current).toMatchObject({ state: "current", rankNumber: 1, label: "当前采样" });
    expect(current?.title).toContain("当前采样");
    expect(current?.title).toContain("位次采样时间");

    const historical = siteRankOf(item({
      site_rank: 3, site_rank_at: 1_700_000_000,
      site_rank_current: false, site_rank_state: "historical",
    }), true);
    expect(historical).toMatchObject({ state: "historical", rankNumber: 4, label: "历史位次" });
    expect(historical?.title).toContain("历史位次");
  });

  it("none 与缺少实际榜位都不显示；旧响应缺字段不猜为当前", () => {
    expect(siteRankOf(item({
      site_rank_current: false, site_rank_state: "none",
    }), true)).toBeNull();
    expect(siteRankOf(item({
      site_rank_current: false, site_rank_state: "none", site_rank_at: 1_800_000_000,
    }), true)).toBeNull();

    const legacy = siteRankOf(item({
      site_rank: 2, site_rank_at: 1_800_000_000,
    }), true);
    expect(legacy).toMatchObject({ state: "unknown", label: "采样状态未记录" });
    expect(legacy?.title).toContain("不推断为当前");
    expect(legacy?.title).not.toContain("当前采样");
  });

  it("非来源视图即使带 rank 字段也不显示伪榜位", () => {
    expect(siteRankOf(item({
      site_rank: 0, site_rank_at: 1_800_000_000,
      site_rank_current: true, site_rank_state: "current",
    }), false)).toBeNull();
  });

  it("没有有效实际位次数值绝不猜第 1 位", () => {
    expect(siteRankOf(item({
      site_rank: undefined, site_rank_at: 1_800_000_000,
      site_rank_current: true, site_rank_state: "current",
    }), true)).toBeNull();
    expect(siteRankOf(item({
      site_rank: null, site_rank_at: 1_800_000_000,
      site_rank_current: false, site_rank_state: "historical",
    }), true)).toBeNull();
    expect(siteRankOf(item({
      site_rank: -1, site_rank_at: 1_800_000_000,
      site_rank_current: true, site_rank_state: "current",
    }), true)).toBeNull();
    expect(siteRankOf(item({
      site_rank: Number.NaN, site_rank_at: 1_800_000_000,
      site_rank_current: true, site_rank_state: "current",
    }), true)).toBeNull();
    expect(siteRankOf(item({
      site_rank: 0, site_rank_at: 1_800_000_000,
      site_rank_current: true, site_rank_state: "current",
    }), true)?.rankNumber).toBe(1);
  });
});

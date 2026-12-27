import { dateTime } from "./format";
import type { Torrent } from "./types";

export type SiteRankState = "current" | "historical" | "none" | "unknown";

export type SiteRankDisplay = {
  state: Exclude<SiteRankState, "none">;
  rankNumber: number;
  rankAt: number;
  /** 短标签：当前采样 / 历史位次 / 采样状态未记录 */
  label: string;
  title: string;
};

/**
 * 站点位次只属于来源视图；旧响应缺 site_rank_state/site_rank_current 时
 * 绝不猜为当前采样，统一降级为“采样状态未记录”。
 */
export function siteRankOf(item: Torrent, sourceView: boolean): SiteRankDisplay | null {
  if (!sourceView) return null;
  const rank = item.site_rank;
  // 后端位次是 0 基整数；缺失/非数字/负数时绝不猜成第 1 位。
  const validRank = typeof rank === "number" && Number.isFinite(rank) && rank >= 0;
  if (!validRank) return null;
  const rawState = item.site_rank_state;
  let state: SiteRankState;
  if (rawState === "current" || rawState === "historical" || rawState === "none") {
    state = rawState;
  } else if (typeof item.site_rank_current === "boolean") {
    state = item.site_rank_current ? "current" : "historical";
  } else {
    state = "unknown";
  }
  if (state === "none") return null;

  const rankNumber = rank + 1;
  const rankAt = typeof item.site_rank_at === "number" && Number.isFinite(item.site_rank_at)
    ? item.site_rank_at
    : 0;
  const label = state === "current"
    ? "当前采样"
    : state === "historical"
      ? "历史位次"
      : "采样状态未记录";
  const title = state === "current"
    ? `站点位次（当前采样）：第 ${rankNumber} 位 · 位次采样时间：${dateTime(rankAt)}（当前完整样本快照，不是种子发布时间、分享时间或收录时间）`
    : state === "historical"
      ? `站点位次（历史位次）：第 ${rankNumber} 位 · 位次采样时间：${dateTime(rankAt)}（已不在当前采样，保留历史位次；不是种子发布时间、分享时间或收录时间）`
      : `站点位次（旧响应未记录采样状态，不推断为当前）：第 ${rankNumber} 位 · 位次采样时间：${dateTime(rankAt)}（不是种子发布时间、分享时间或收录时间）`;
  return { state, rankNumber, rankAt, label, title };
}

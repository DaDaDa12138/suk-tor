import { dateOnly } from "./format";
import type { SourceRound } from "./types";

// 已是上海自然日。只用 UTC 校验日历溢出，展示时不转换时区或补时间。
function shareDay(ymd: number, at: number): string | null {
  if (!Number.isSafeInteger(ymd) || ymd < 19700101 || ymd > 99991231) return null;
  if (!Number.isSafeInteger(at) || at <= 0 || !Number.isFinite(new Date(at * 1000).getTime())) return null;
  const digits = String(ymd);
  const day = `${digits.slice(0, 4)}-${digits.slice(4, 6)}-${digits.slice(6)}`;
  const parsed = new Date(day);
  if (!Number.isFinite(parsed.getTime()) || parsed.toISOString().slice(0, 10) !== day) return null;
  return day <= dateOnly(at) ? day : null;
}

/** 只读取所选轮的提交统计；解析阶段计数和来源上次成功记录均不能补缺。 */
export function javbusRoundShare(round: SourceRound): string {
  const { stats, outcome } = round;
  if (round.gate_blocked || round.record_kind === "gate_blocked" || outcome === "blocked") return "被阻止，无结果";
  if (round.legacy || outcome === "unknown") return "未记录";
  const partial = outcome === "partial";
  if (outcome === "failed" || (!round.ok && !partial)) return "失败，无结果";

  const missing = partial ? "未记录（部分成功）" : "未记录";
  const total = stats?.items_returned;
  const valid = stats?.javbus_share_valid;
  const ymd = stats?.javbus_latest_share_ymd;
  if (!Number.isSafeInteger(total) || total < 0 || !Number.isSafeInteger(valid) || valid < 0 || valid > total) return missing;
  if (valid === 0 && ymd !== undefined) return missing;
  const day = valid ? shareDay(ymd, round.at) : total ? "无有效日期" : "无版本";
  if (!day) return missing;
  return `${day} · 有效日期 ${valid}/${total} · ${partial ? "部分成功，" : ""}仅计本轮返回且已提交的版本`;
}

import { ApiError } from "./api";

/** 详情弹窗发送按钮的显式结果，不允许用布尔值糊过去。 */
export type SendOutcomeKind = "sent" | "already_present" | "confirmed_not_sent" | "uncertain" | "blocked";
export type SendOutcome = { kind: SendOutcomeKind; message?: string };

/** 把后端 4xx 明确拒绝与网络/5xx/超时区分开：前者确认未提交，后者可能已提交。 */
export function sendOutcomeFromError(err: unknown): SendOutcome {
  const notice = downloadErrorNotice(err);
  if (notice) return { kind: "blocked", message: notice };
  const message = err instanceof Error ? err.message : "发送失败";
  if (err instanceof ApiError && err.status >= 400 && err.status < 500) {
    return { kind: "confirmed_not_sent", message };
  }
  return { kind: "uncertain", message: `${message}（结果未确认，请先检查 qBittorrent 任务列表，勿重复提交）` };
}

/**
 * 立即发送失败时，按后端机器码给出下一步。
 * 返回 null 表示不是这三种「未执行发送」的契约错误，交给调用方显示原始错误。
 * 绝不根据中文文案做判断，也不在这里自动登记候补。
 */
export function downloadErrorNotice(err: unknown): string | null {
  if (!(err instanceof ApiError)) return null;
  const code = err.code || "";
  let hint = "";
  if (code === "duplicate_check_unavailable") {
    hint = "暂时无法确认 qB 中是否已有该任务，未发送；请稍后重试。";
  } else if (code === "probe_unknown") {
    hint = "无法确认该版本当前做种数，未发送；请稍后重试，或在版本面板明确登记等待。";
  } else if (code === "availability_insufficient") {
    hint = "当前未确认足够做种，未发送；如需等待，请在版本面板点「等待此种可用」明确登记候补。";
  } else {
    return null;
  }
  return `${err.message || "发送未执行"} ${hint}`;
}

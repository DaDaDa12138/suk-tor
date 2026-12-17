import { ApiError } from "./api";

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

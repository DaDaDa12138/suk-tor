import { ApiError } from "./api";

/** 详情弹窗发送按钮的显式结果，不允许用布尔值糊过去。 */
export type SendOutcomeKind = "sent" | "already_present" | "confirmed_not_sent" | "uncertain" | "blocked";
export type SendOutcome = {
  kind: SendOutcomeKind;
  message?: string;
  requestId?: string;
  /** 504 手动未确认的持久化/回退元信息；只用于固定内置只读核对入口，不执行响应体 URL */
  historyAvailable?: boolean;
  reconciliationRequired?: boolean;
  persistenceState?: "operation_ledger" | "download_log_fallback" | "insufficient";
  persisted?: boolean;
  persistenceWarning?: string;
  /** 409 unresolved_operation：后端零提交但已有未确认历史，不能作为可直接安全重发入口 */
  retryDisabled?: boolean;
};

function submitUncertainInfo(err: unknown): {
  requestId?: string;
  historyAvailable?: boolean;
  reconciliationRequired: boolean;
  persistenceState?: "operation_ledger" | "download_log_fallback" | "insufficient";
  persisted?: boolean;
  persistenceWarning?: string;
} | null {
  if (!(err instanceof ApiError) || err.status !== 504 || err.code !== "submit_uncertain") return null;
  const body = err.body && typeof err.body === "object" ? err.body as Record<string, unknown> : null;
  const rawId = typeof body?.request_id === "string" ? body.request_id.trim() : "";
  const safeId = rawId && /^[A-Za-z0-9_-]{8,64}$/.test(rawId) ? rawId : undefined;
  const rawState = typeof body?.persistence_state === "string" ? body.persistence_state : "";
  const persistenceState = rawState === "operation_ledger" || rawState === "download_log_fallback" || rawState === "insufficient"
    ? rawState
    : undefined;
  const historyAvailable = typeof body?.history_available === "boolean" ? body.history_available : undefined;
  const persisted = typeof body?.persisted === "boolean" ? body.persisted : undefined;
  const verifyMode = body?.verify_mode === "operation" || body?.verify_mode === "reconcile"
    ? body.verify_mode
    : undefined;
  const historyUsable = historyAvailable !== false
    && verifyMode !== "reconcile"
    && persistenceState !== "download_log_fallback"
    && persistenceState !== "insufficient";
  const requestId = historyUsable ? safeId : undefined;
  const warning = typeof body?.persistence_warning === "string"
    ? body.persistence_warning.trim().slice(0, 300)
    : undefined;
  const reconciliationRequired = verifyMode === "reconcile"
    || persistenceState === "download_log_fallback"
    || persistenceState === "insufficient"
    || !requestId;
  return {
    ...(requestId ? { requestId } : {}),
    ...(historyAvailable !== undefined ? { historyAvailable } : {}),
    ...(persistenceState ? { persistenceState } : {}),
    ...(persisted !== undefined ? { persisted } : {}),
    ...(warning ? { persistenceWarning: warning } : {}),
    reconciliationRequired,
  };
}

/** 把后端 4xx 明确拒绝与网络/5xx/超时区分开：前者确认未提交，后者可能已提交。 */
export function sendOutcomeFromError(err: unknown): SendOutcome {
  const notice = downloadErrorNotice(err);
  if (notice) return { kind: "blocked", message: notice };
  const message = err instanceof Error ? err.message : "发送失败";
  if (err instanceof ApiError && err.status === 409 && err.code === "unresolved_operation") {
    // 后端已证明本次零提交，但同 hash/番号存在未确认历史；不能把“重试”作为安全重发入口。
    return {
      kind: "confirmed_not_sent",
      message,
      retryDisabled: true,
      reconciliationRequired: true,
    };
  }
  if (err instanceof ApiError && err.status >= 400 && err.status < 500) {
    return { kind: "confirmed_not_sent", message };
  }
  const info = submitUncertainInfo(err);
  const meta: Pick<SendOutcome, "requestId" | "historyAvailable" | "persistenceState" | "persisted" | "persistenceWarning"> = {};
  if (info?.requestId) meta.requestId = info.requestId;
  if (info?.historyAvailable !== undefined) meta.historyAvailable = info.historyAvailable;
  if (info?.persistenceState) meta.persistenceState = info.persistenceState;
  if (info?.persisted !== undefined) meta.persisted = info.persisted;
  if (info?.persistenceWarning) meta.persistenceWarning = info.persistenceWarning;
  return {
    kind: "uncertain",
    message: `${message}（结果未确认，请先检查 qBittorrent 任务列表，勿重复提交）`,
    ...meta,
    ...(info?.reconciliationRequired ? { reconciliationRequired: true } : {}),
  };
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

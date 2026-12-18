import { beforeEach, describe, expect, it } from "vitest";
import type { SmartResult, Torrent } from "./types";
import {
  getSmart,
  isSmartBusy,
  newRequestId,
  resetSmartStore,
  setSmart,
  smartResultLine,
  smartSuccess,
  smartTarget,
} from "./smart";

const row = { infohash: "a".repeat(40), code_key: "ABC001", code: "ABC-001" } as Torrent;

describe("smart download state", () => {
  beforeEach(() => resetSmartStore());

  it("work 模式按番号分组，全部版本与无番号按精确 hash 分组", () => {
    expect(smartTarget(row, false)).toEqual({ key: "c:ABC001", mode: "work" });
    expect(smartTarget(row, true)).toEqual({ key: "h:" + row.infohash, mode: "exact" });
    expect(smartTarget({ ...row, code_key: "" }, false)).toEqual({ key: "h:" + row.infohash, mode: "exact" });
  });

  it("请求编号满足服务端约束，且重复请求编号不会复用", () => {
    const a = newRequestId();
    const b = newRequestId();
    expect(a).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
    expect(b).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
    expect(a).not.toBe(b);
  });

  it("状态按 group key 隔离，busy 判定只覆盖 checking/verifying", () => {
    setSmart("c:ABC001", { key: "c:ABC001", requestId: "req-1", status: "checking", startedAt: 1 });
    setSmart("h:abc", { key: "h:abc", requestId: "req-2", status: "sent", startedAt: 2 });
    expect(isSmartBusy(getSmart("c:ABC001"))).toBe(true);
    expect(isSmartBusy(getSmart("h:abc"))).toBe(false);
    expect(isSmartBusy(undefined)).toBe(false);
  });

  it("成功结果只来自 sent/already_present，文案带清晰度、体积、实测做种与来源", () => {
    const result: SmartResult = {
      ok: true, request_id: "req-1", status: "sent",
      selected: {
        code: "ABC-001", code_key: "ABC001", infohash: row.infohash, source_id: 1,
        evidence_rev: "rev", source_name: "JavDB 主源", quality_label: "4K",
        size_bytes: 6 * 1024 ** 3, seeders: 7, checked_at: 1_800_000_000,
      },
    };
    expect(smartSuccess(result)).toBe(true);
    expect(smartResultLine(result)).toBe("已送入 qB · 6.0 GiB · 实测 7 做种 · 来源 JavDB 主源 · 清晰度 4K（不影响发送）");
    expect(smartSuccess({ ...result, status: "no_live" })).toBe(false);
    expect(smartSuccess({ ...result, status: "uncertain" })).toBe(false);
  });
});

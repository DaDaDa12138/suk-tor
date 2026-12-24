import { describe, expect, it } from "vitest";
import { downloadBadge } from "./components/TorrentCard";

describe("downloadBadge", () => {
  it("qB 清掉任务后靠 finished_at 仍标「已下载过」", () => {
    const badge = downloadBadge({
      downloaded: true,
      download_status: "removed",
      download_finished_at: 1700000000,
    });
    expect(badge?.badge).toBe("✓ 已下载过");
  });

  it("任务没了且没有完成证据时说「已添加过」", () => {
    const badge = downloadBadge({ downloaded: true, download_status: "removed" });
    expect(badge?.badge).toBe("✓ 已添加过");
  });

  it("进度 100% 但状态没来得及更新也算已下载", () => {
    const badge = downloadBadge({ downloaded: true, download_status: "removed", download_progress: 1 });
    expect(badge?.badge).toBe("✓ 已下载过");
  });

  it("下载中显示百分比", () => {
    const badge = downloadBadge({ downloaded: true, download_status: "added", download_progress: 0.42 });
    expect(badge?.badge).toBe("⬇ 42%");
  });

  it("只有同番号台账命中时给软标", () => {
    const badge = downloadBadge({
      downloaded: false,
      code_downloaded: true,
      code_status: "completed",
    });
    expect(badge?.soft).toBe(true);
    expect(badge?.badge).toContain("同番号");
  });

  it("死种候补显示已登记，但允许手动重试", () => {
    const badge = downloadBadge({ downloaded: false, deferred: true });
    expect(badge?.button).toBe("立即检查");
    expect(badge?.disabled).toBe(false);
    expect(badge?.badge).toContain("已登记");
  });

  it("什么都没下过就不显示", () => {
    expect(downloadBadge({ downloaded: false })).toBeNull();
  });
});

describe("downloadBadge v2026-12-23r 双层语义", () => {
  it("completed 的主状态只说当前版本已完成", () => {
    const badge = downloadBadge({ downloaded: true, download_state: "completed" });
    expect(badge?.badge).toBe("✓ 当前版本已完成");
    expect(badge?.soft).toBeFalsy();
  });

  it("removed 用「曾添加后移除」而不是伪装成完成", () => {
    expect(downloadBadge({ downloaded: true, download_state: "removed" })?.badge).toBe("↻ 当前版本曾添加后移除");
  });

  it("added 的主状态是当前版本已添加", () => {
    expect(downloadBadge({ downloaded: true, download_state: "added" })?.badge).toBe("✓ 当前版本已添加");
  });

  it("active 显示进行中百分比", () => {
    expect(downloadBadge({ downloaded: true, download_state: "active", download_progress: 0.42 })?.badge).toBe("⬇ 当前版本进行中 42%");
  });

  it("unknown 是 soft 状态，不宣称已发送", () => {
    const badge = downloadBadge({ downloaded: false, download_state: "unknown" });
    expect(badge?.badge).toBe("? 当前版本状态未确认");
    expect(badge?.soft).toBe(true);
  });

  it("never 不在封面显示主徽章（同番号历史在卡片软提示里）", () => {
    expect(downloadBadge({ downloaded: false, download_state: "never", same_code_history: { exists: true, count: 2 } })).toBeNull();
  });
});

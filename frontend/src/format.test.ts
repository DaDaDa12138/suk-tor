import { describe, expect, it } from "vitest";
import { bytes, compactDateTime, eta, percent, quality, speed, stateLabel } from "./format";

describe("bytes", () => {
  it("按 1024 进位，小单位保留一位小数", () => {
    expect(bytes(1024)).toBe("1.0 KiB");
    expect(bytes(1536)).toBe("1.5 KiB");
    expect(bytes(3 * 1024 ** 3)).toBe("3.0 GiB");
  });

  it("字节数取整，不做 1.0 这种没意义的精度", () => {
    expect(bytes(512)).toBe("512 B");
  });

  it("空值和 0 都给破折号", () => {
    expect(bytes(0)).toBe("—");
    expect(bytes(undefined)).toBe("—");
    expect(bytes(null)).toBe("—");
  });
});

describe("speed", () => {
  it("没速度时给破折号，有速度时带 /s", () => {
    expect(speed(0)).toBe("—");
    expect(speed(1024 * 1024)).toBe("1.0 MiB/s");
  });
});

describe("eta", () => {
  it("按量级换单位", () => {
    expect(eta(45)).toBe("45s");
    expect(eta(90)).toBe("1m 30s");
    expect(eta(3700)).toBe("1h 1m");
  });

  it("无穷和空值有专门的说法", () => {
    expect(eta(0)).toBe("—");
    expect(eta(undefined)).toBe("—");
    expect(eta(8640000)).toBe("∞");
  });
});

describe("percent", () => {
  it("保留一位小数", () => {
    expect(percent(0.456)).toBe("45.6%");
    expect(percent(1)).toBe("100%");
    expect(percent(undefined)).toBe("0%");
  });
});

describe("quality", () => {
  it("只认分辨率关键词，不猜字幕", () => {
    expect(quality("[4K] ABC-123 标题")).toBe("4K");
    expect(quality("ABC-123 2160p 标题")).toBe("4K");
    expect(quality("ABC-123 [FHD] 标题")).toBe("1080p");
    expect(quality("ABC-123 [720p] 标题")).toBe("720p");
  });

  it("认不出来就返回 null，不要瞎猜", () => {
    expect(quality("ABC-123 [中字] 标题")).toBeNull();
    expect(quality("ABC-123 没有标签")).toBeNull();
  });
});

describe("stateLabel", () => {
  it("认识的映射成中文，不认识的原样透出", () => {
    expect(stateLabel("downloading")).toBe("下载中");
    expect(stateLabel("stalledUP")).toBe("空闲做种");
    expect(stateLabel("somethingElse")).toBe("somethingElse");
    expect(stateLabel(undefined)).toBe("未知");
  });
});

describe("compactDateTime", () => {
  it("按上海时区输出两位年 + 月日时分", () => {
    // 2026-12-02 14:31:00 +08:00
    expect(compactDateTime(1796193060)).toBe("26-12-02 14:31");
  });

  it("空时间给破折号", () => {
    expect(compactDateTime(0)).toBe("—");
  });
});
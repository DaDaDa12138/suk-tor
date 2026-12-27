import { afterEach, describe, expect, it } from "vitest";
import { appPath } from "./api";

describe("appPath", () => {
  afterEach(() => {
    document.querySelectorAll("base").forEach((el) => el.remove());
  });

  it("根路径部署时返回以 / 开头的应用内地址", () => {
    expect(appPath("?tab=downloads")).toBe("/?tab=downloads");
  });

  it("子路径部署（<base href=\"/suk/\">）时保留前缀", () => {
    const base = document.createElement("base");
    base.href = "/suk/";
    document.head.appendChild(base);
    expect(appPath("?tab=settings&group=sources&source=2")).toBe(
      "/suk/?tab=settings&group=sources&source=2",
    );
    expect(appPath("?source_health=1")).toBe("/suk/?source_health=1");
  });

  it("空字符串返回当前应用根路径", () => {
    expect(appPath()).toBe("/");
    expect(appPath("tab=feed")).toBe("/?tab=feed");
  });
});

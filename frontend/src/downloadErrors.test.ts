import { describe, expect, it } from "vitest";
import { ApiError } from "./api";
import { downloadErrorNotice } from "./downloadErrors";

describe("downloadErrorNotice", () => {
  it("按机器码提示下一步，不依赖中文文案", () => {
    for (const code of ["availability_insufficient", "probe_unknown", "duplicate_check_unavailable"]) {
      const msg = downloadErrorNotice(new ApiError("任意服务端文案", 409, code));
      expect(msg).toBeTruthy();
      expect(msg).toContain("未发送");
    }
  });

  it("普通错误交给调用方，不伪造候补登记提示", () => {
    expect(downloadErrorNotice(new ApiError("已按这个原始 infohash 登记候补", 409))).toBeNull();
    expect(downloadErrorNotice(new Error("network"))).toBeNull();
  });
});

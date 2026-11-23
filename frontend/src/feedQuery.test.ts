import { describe, expect, it } from "vitest";
import { feedQueryFrom, feedStateToInputs } from "./feedQuery";
import { FEED_DEFAULTS, type FeedState } from "./urlState";

const base: FeedState = { ...FEED_DEFAULTS };

describe("feedQueryFrom", () => {
  it("把界面状态摊成接口参数", () => {
    const query = feedQueryFrom(
      { ...base, q: "SSIS", sort: "added", seeders: 5, size: 3, days: 30, tag: "高清" },
      { page: 2, limit: 48 },
    );
    expect(query.page).toBe(2);
    expect(query.limit).toBe(48);
    expect(query.q).toBe("SSIS");
    expect(query.sort).toBe("added");
    expect(query.min_seeders).toBe(5);
    expect(query.min_size).toBe(3);
    expect(query.days).toBe(30);
    expect(query.tag).toBe("高清");
  });

  it("封面开关翻译成 yes/any 而不是布尔", () => {
    expect(feedQueryFrom({ ...base, cover: true }, { page: 1, limit: 48 }).cover).toBe("yes");
    expect(feedQueryFrom({ ...base, cover: false }, { page: 1, limit: 48 }).cover).toBe("any");
  });

  it("没有游标时不下发空串", () => {
    expect(feedQueryFrom(base, { page: 1, limit: 48, cursor: "" }).cursor).toBeUndefined();
    expect(feedQueryFrom(base, { page: 1, limit: 48, cursor: "abc" }).cursor).toBe("abc");
  });

  it("hideBefore 只在下拉刷新时才有值", () => {
    expect(feedQueryFrom(base, { page: 1, limit: 48 }).hide_before).toBeUndefined();
    expect(feedQueryFrom(base, { page: 1, limit: 48, hideBefore: 123 }).hide_before).toBe(123);
  });
});

describe("feedStateToInputs", () => {
  it("lang 只认 src，其它一律回落 zh", () => {
    expect(feedStateToInputs({ ...base, lang: "src" }).lang).toBe("src");
    expect(feedStateToInputs({ ...base, lang: "zh" }).lang).toBe("zh");
    expect(feedStateToInputs({ ...base, lang: "乱写" }).lang).toBe("zh");
  });

  it("catFilter 空值时给 0，避免受控组件变成 uncontrolled", () => {
    expect(feedStateToInputs({ ...base, flt: "" }).catFilter).toBe("0");
    expect(feedStateToInputs({ ...base, flt: "7" }).catFilter).toBe("7");
  });
});

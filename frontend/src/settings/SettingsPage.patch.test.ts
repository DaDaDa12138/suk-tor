import { describe, expect, it } from "vitest";
import { changedSettingsPatch, dirtyGroups } from "../components/SettingsPage";
import { EMPTY, type Form } from "./types";

describe("settings master-detail patch", () => {
  it("只提交发生变化的键，未改动不携带", () => {
    const base = { ...EMPTY };
    const next = { ...base, workers: 5, webhook: "https://example.invalid/hook" };
    expect(changedSettingsPatch(next, base)).toEqual({
      "cover.workers": 5,
      "notify.webhook": "https://example.invalid/hook",
    });
  });

  it("密码留空表示保持原值，填写才算修改", () => {
    const base = { ...EMPTY, password: "", apiKey: "" };
    expect(changedSettingsPatch(base, base)).toEqual({});
    const next = { ...base, password: "  synthetic-pass  ", apiKey: "  key  " };
    expect(changedSettingsPatch(next, base)).toEqual({
      "qbit.password": "synthetic-pass",
      "qbit.api_key": "key",
    });
  });

  it("按分组标出未保存状态", () => {
    const base = { ...EMPTY };
    const next: Form = { ...base, interval: 900, blur: true };
    const dirty = dirtyGroups(next, base);
    expect(dirty.sources).toBe(true);
    expect(dirty.intelligence).toBe(true);
    expect(dirty.download).toBe(false);
    expect(dirty.maintenance).toBe(false);
  });
});

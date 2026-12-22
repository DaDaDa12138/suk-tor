import { useEffect, useMemo, useRef, useState } from "react";
import { api } from "../api";
import type { SettingsMap } from "../types";
import { Spinner, useToast } from "../ui";
import { SETTINGS_GROUPS, SettingsNav, type SettingsGroupId } from "../settings/nav";
import { PageHeader } from "./PageHeader";
import { EMPTY, fromSettings, type Form } from "../settings/types";
import { QbitPanel } from "../settings/panels/QbitPanel";
import { MaintenancePanel } from "../settings/panels/MaintenancePanel";
import { SourcesPanel } from "../settings/panels/SourcesPanel";
import { DownloadedCodesPanel } from "../settings/panels/DownloadedCodesPanel";
import { DuplicatesPanel } from "../settings/panels/DuplicatesPanel";
import { JavdbPanel } from "../settings/panels/JavdbPanel";
import { NetworkPanel } from "../settings/panels/NetworkPanel";
import { RatingPanel } from "../settings/panels/RatingPanel";
import { TranslatePanel } from "../settings/panels/TranslatePanel";
import { SecurityPanel } from "../settings/panels/SecurityPanel";
import { UiPanel } from "../settings/panels/UiPanel";
import { NotifyPanel } from "../settings/panels/NotifyPanel";
import { DataMaintenancePanel } from "../settings/panels/DataMaintenancePanel";

const GROUP_KEYS: Record<SettingsGroupId, (keyof Form)[]> = {
  download: [
    "url", "username", "password", "apiKey", "trackers", "savepath", "category",
    "deferredEnabled", "deferredMinSeeders", "deferredInterval", "deferredDays",
  ],
  sources: ["interval", "maxItems", "javdbInterval", "javdbMinYear"],
  intelligence: ["delay", "workers", "blur", "pageSize"],
  maintenance: ["retainDays", "galleryOn", "galleryMax", "notifyOn", "notifyNew", "notifyDone", "webhook", "telegram", "bark"],
  security: [],
};

const SETTING_KEY: Record<keyof Form, string> = {
  url: "qbit.url", username: "qbit.username", password: "qbit.password", apiKey: "qbit.api_key",
  trackers: "qbit.trackers", savepath: "qbit.savepath", category: "qbit.category",
  deferredEnabled: "qbit.deferred_enabled", deferredMinSeeders: "qbit.deferred_min_seeders",
  deferredInterval: "qbit.deferred_interval", deferredDays: "qbit.deferred_days",
  interval: "feed.interval_sec", maxItems: "feed.max_items",
  javdbInterval: "feed.javdb_interval_sec", javdbMinYear: "feed.javdb_min_year",
  delay: "cover.delay_sec", workers: "cover.workers", blur: "ui.blur", pageSize: "ui.page_size",
  retainDays: "db.retain_days", galleryOn: "gallery.enabled", galleryMax: "gallery.max_images",
  notifyOn: "notify.enabled", notifyNew: "notify.on_new", notifyDone: "notify.on_done",
  webhook: "notify.webhook", telegram: "notify.telegram", bark: "notify.bark",
};

function pickGroupFromLocation(): SettingsGroupId {
  const params = new URLSearchParams(window.location.search);
  const raw = params.get("group") || window.location.hash.replace(/^#/, "");
  return SETTINGS_GROUPS.some((g) => g.id === raw) ? (raw as SettingsGroupId) : "download";
}

/** 只按真正变化的键生成保存补丁；密码/API Key 留空表示保持原值。 */
export function changedSettingsPatch(form: Form, baseline: Form): SettingsMap {
  const patch: SettingsMap = {};
  for (const key of Object.keys(SETTING_KEY) as (keyof Form)[]) {
    if (key === "password" || key === "apiKey") {
      if (String(form[key] ?? "").trim()) patch[SETTING_KEY[key]] = String(form[key]).trim();
      continue;
    }
    if (form[key] !== baseline[key]) patch[SETTING_KEY[key]] = form[key] as SettingsMap[string];
  }
  return patch;
}

export function dirtyGroups(form: Form, baseline: Form): Record<SettingsGroupId, boolean> {
  const out = {} as Record<SettingsGroupId, boolean>;
  for (const group of SETTINGS_GROUPS) {
    out[group.id] = GROUP_KEYS[group.id].some((key) => {
      if (key === "password" || key === "apiKey") return Boolean(String(form[key] ?? "").trim());
      return form[key] !== baseline[key];
    });
  }
  return out;
}

export function SettingsPage({
  onSaved,
  onDirtyChange,
}: {
  onSaved: (settings: SettingsMap) => void;
  onDirtyChange?: (dirty: boolean) => void;
}) {
  const toast = useToast();
  const [form, setForm] = useState<Form>(EMPTY);
  const [baseline, setBaseline] = useState<Form>(EMPTY);
  const [passwordSet, setPasswordSet] = useState(false);
  const [apiKeySet, setApiKeySet] = useState(false);
  const [account, setAccount] = useState("admin");
  const [group, setGroup] = useState<SettingsGroupId>(() => pickGroupFromLocation());
  const [maintenanceView, setMaintenanceView] = useState<"overview" | "settings">("overview");
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState("");
  const [saving, setSaving] = useState(false);
  const [round, setRound] = useState(0);
  const lenient = (window as unknown as { __SUSPEND_BEFOREUNLOAD__?: boolean }).__SUSPEND_BEFOREUNLOAD__ === true;
  const dirtyByGroup = useMemo(() => dirtyGroups(form, baseline), [form, baseline]);
  const dirty = !loading && SETTINGS_GROUPS.some((g) => dirtyByGroup[g.id]);
  const savedRef = useRef(baseline);
  savedRef.current = baseline;

  useEffect(() => {
    onDirtyChange?.(dirty);
  }, [dirty, onDirtyChange]);

  useEffect(() => {
    if (!dirty || lenient) return;
    const onBeforeUnload = (event: BeforeUnloadEvent) => {
      event.preventDefault();
      event.returnValue = "";
    };
    window.addEventListener("beforeunload", onBeforeUnload);
    return () => window.removeEventListener("beforeunload", onBeforeUnload);
  }, [dirty, lenient]);

  useEffect(() => {
    let alive = true;
    setLoading(true);
    setLoadError("");
    api
      .settings()
      .then(({ settings }) => {
        if (!alive) return;
        const next = fromSettings(settings);
        setForm(next);
        setBaseline(next);
        setApiKeySet(Boolean(settings["qbit.api_key_set"]));
        setAccount(String(settings["auth.username"] ?? "admin"));
        setPasswordSet(Boolean(settings["qbit.password_set"]));
      })
      .catch((err: Error) => {
        if (!alive) return;
        setLoadError(err.message || "读取设置失败");
      })
      .finally(() => { if (alive) setLoading(false); });
    return () => { alive = false; };
  }, [toast, round]);

  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    if (group === "download") params.delete("group");
    else params.set("group", group);
    const next = `${window.location.pathname}${params.toString() ? `?${params.toString()}` : ""}`;
    window.history.replaceState(null, "", next);
  }, [group]);

  const set = <K extends keyof Form>(key: K, value: Form[K]) =>
    setForm((prev) => ({ ...prev, [key]: value }));

  const save = async () => {
    const patch = changedSettingsPatch(form, savedRef.current);
    if (Object.keys(patch).length === 0) {
      toast("info", "没有需要保存的修改");
      return;
    }
    setSaving(true);
    try {
      const result = await api.saveSettings(patch);
      const nextForm = { ...form, password: "", apiKey: "" };
      setForm(nextForm);
      setBaseline(nextForm);
      setPasswordSet(Boolean(result.settings["qbit.password_set"]));
      setApiKeySet(Boolean(result.settings["qbit.api_key_set"]));
      onSaved(result.settings);
      toast("ok", `已保存 ${Object.keys(patch).length} 项设置`);
    } catch (err) {
      toast("err", (err as Error).message);
    } finally {
      setSaving(false);
    }
  };

  if (loading) {
    return <div className="page"><Spinner label="读取设置…" /></div>;
  }
  if (loadError) {
    return (
      <div className="page">
        <PageHeader title="设置" subtitle="下载器、抓取、封面、代理与账号。" />
        <div className="panel settings-load-error" role="alert">
          <p className="error">读取设置失败：{loadError}</p>
          <p className="muted">当前没有加载到任何设置，避免用默认值覆盖已有配置；请检查后端连接后重试。</p>
          <button className="primary-btn" type="button" onClick={() => setRound((n) => n + 1)}>重新读取设置</button>
        </div>
      </div>
    );
  }

  const active = SETTINGS_GROUPS.find((g) => g.id === group) ?? SETTINGS_GROUPS[0];
  return (
    <div className="page settings">
      <PageHeader
        title="设置"
        subtitle="下载器、抓取、封面、代理与账号。按分组编辑，改动不会自动保存。"
      />
      <div className="settings-layout">
        <SettingsNav active={group} onChange={setGroup} dirty={dirtyByGroup} />
        <div className="settings-content">
          <div className="settings-group-head">
            <h2>{active.label}</h2>
            <p className="muted">{active.hint}</p>
          </div>
          {group === "download" ? (
            <>
              <QbitPanel form={form} set={set} passwordSet={passwordSet} apiKeySet={apiKeySet} toast={toast} />
              <NetworkPanel toast={toast} />
            </>
          ) : null}
          {group === "sources" ? (
            <>
              <SourcesPanel
                toast={toast}
                interval={form.interval}
                delay={form.delay}
                maxItems={form.maxItems}
                workers={form.workers}
                javdbInterval={form.javdbInterval}
                onInterval={(value) => set("interval", value)}
                onDelay={(value) => set("delay", value)}
                onMaxItems={(value) => set("maxItems", value)}
                onWorkers={(value) => set("workers", value)}
                onJavdbInterval={(value) => set("javdbInterval", value)}
                javdbMinYear={form.javdbMinYear}
                onJavdbMinYear={(value) => set("javdbMinYear", value)}
              />
              <JavdbPanel toast={toast} />
              <DownloadedCodesPanel toast={toast} />
              <DuplicatesPanel />
            </>
          ) : null}
          {group === "intelligence" ? (
            <>
              <RatingPanel toast={toast} />
              <TranslatePanel toast={toast} />
              <UiPanel form={form} set={set} />
            </>
          ) : null}
          {group === "maintenance" ? (
            <>
              <div className="settings-subtabs" role="tablist" aria-label="数据与维护视图">
                <button
                  type="button"
                  role="tab"
                  aria-selected={maintenanceView === "overview"}
                  className={"chip" + (maintenanceView === "overview" ? " active" : "")}
                  onClick={() => setMaintenanceView("overview")}
                >只读总览</button>
                <button
                  type="button"
                  role="tab"
                  aria-selected={maintenanceView === "settings"}
                  className={"chip" + (maintenanceView === "settings" ? " active" : "")}
                  onClick={() => setMaintenanceView("settings")}
                >维护设置</button>
              </div>
              {maintenanceView === "overview" ? (
                <DataMaintenancePanel onOpenTranslation={() => setGroup("intelligence")} />
              ) : (
                <>
                  <MaintenancePanel
                    toast={toast}
                    retainDays={form.retainDays}
                    onRetainDays={(value) => set("retainDays", value)}
                    galleryOn={form.galleryOn}
                    galleryMax={form.galleryMax}
                    onGalleryOn={(value) => set("galleryOn", value)}
                    onGalleryMax={(value) => set("galleryMax", value)}
                  />
                  <NotifyPanel form={form} set={set} />
                </>
              )}
            </>
          ) : null}
          {group === "security" ? <SecurityPanel toast={toast} username={account} /> : null}
        </div>
      </div>

      {group !== "maintenance" || maintenanceView === "settings" ? (
        <div className={`save-bar${dirty ? " dirty" : ""}`}>
          <span className="hint">
            {dirty
              ? `有未保存的修改（${SETTINGS_GROUPS.filter((g) => dirtyByGroup[g.id]).map((g) => g.label).join("、")}），离开这一页会丢失。`
              : "配置保存在本地 SQLite，密码加密后落盘；保存后立即生效。"}
          </span>
          <button className="primary-btn" onClick={save} disabled={saving || !dirty}>
            {saving ? "保存中…" : dirty ? "保存修改" : "已保存"}
          </button>
        </div>
      ) : null}
    </div>
  );
}

import { useEffect, useState } from "react";
import { api } from "../api";
import type { SettingsMap } from "../types";
import { Spinner, useToast } from "../ui";
import { SettingsNav } from "../settings/nav";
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
import { DiskPanel } from "../settings/panels/DiskPanel";

export function SettingsPage({
  onSaved,
}: {
  onSaved: (settings: SettingsMap) => void;
}) {
  const toast = useToast();
  const [form, setForm] = useState<Form>(EMPTY);
  const [passwordSet, setPasswordSet] = useState(false);
  const [apiKeySet, setApiKeySet] = useState(false);
  const [account, setAccount] = useState("admin");
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    api
      .settings()
      .then(({ settings }) => {
        setForm(fromSettings(settings));
        setApiKeySet(Boolean(settings["qbit.api_key_set"]));
        setAccount(String(settings["auth.username"] ?? "admin"));
        setPasswordSet(Boolean(settings["qbit.password_set"]));
      })
      .catch((err: Error) => toast("err", err.message))
      .finally(() => setLoading(false));
  }, [toast]);

  const set = <K extends keyof Form>(key: K, value: Form[K]) =>
    setForm((prev) => ({ ...prev, [key]: value }));

  const save = async () => {
    setSaving(true);
    try {
      const patch: SettingsMap = {
        "qbit.url": form.url,
        "qbit.username": form.username,
        "qbit.savepath": form.savepath,
        "qbit.category": form.category,
        "qbit.tags": form.tags,
        "qbit.start_paused": form.startPaused,
        "qbit.only_video": form.onlyVideo,
        "qbit.drop_small_videos": form.dropSmallVideos,
        "qbit.small_video_mb": form.smallVideoMb,
        "qbit.max_active": form.maxActive,
        "qbit.global_dl_limit": form.globalLimit,
        "feed.interval_sec": form.interval,
        "feed.max_items": form.maxItems,
        "feed.javdb_interval_sec": form.javdbInterval,
        "feed.javdb_min_year": form.javdbMinYear,
        "cover.delay_sec": form.delay,
        "cover.workers": form.workers,
        "ui.blur": form.blur,
        "ui.page_size": form.pageSize,
        "db.retain_days": form.retainDays,
        "gallery.enabled": form.galleryOn,
        "gallery.max_images": form.galleryMax,
        "notify.enabled": form.notifyOn,
        "notify.on_new": form.notifyNew,
        "notify.on_done": form.notifyDone,
        "notify.webhook": form.webhook,
        "notify.telegram": form.telegram,
        "notify.bark": form.bark,
      };
      if (form.password.trim()) patch["qbit.password"] = form.password.trim();
      if (form.apiKey.trim()) patch["qbit.api_key"] = form.apiKey.trim();
    patch["qbit.trackers"] = form.trackers;
      const result = await api.saveSettings(patch);
      onSaved(result.settings);
      set("password", "");
      set("apiKey", "");
      setPasswordSet(Boolean(result.settings["qbit.password_set"]));
      setApiKeySet(Boolean(result.settings["qbit.api_key_set"]));
      toast("ok", "设置已保存");
    } catch (err) {
      toast("err", (err as Error).message);
    } finally {
      setSaving(false);
    }
  };

  if (loading) {
    return (
      <div className="page">
        <Spinner label="读取设置…" />
      </div>
    );
  }

  return (
    <div className="page narrow">
      <SettingsNav />

      <DiskPanel />

      <QbitPanel
        form={form}
        set={set}
        passwordSet={passwordSet}
        apiKeySet={apiKeySet}
        toast={toast}
      />

      <MaintenancePanel
        toast={toast}
        retainDays={form.retainDays}
        onRetainDays={(value) => set("retainDays", value)}
        galleryOn={form.galleryOn}
        galleryMax={form.galleryMax}
        onGalleryOn={(value) => set("galleryOn", value)}
        onGalleryMax={(value) => set("galleryMax", value)}
      />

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

      <DownloadedCodesPanel toast={toast} />

      <DuplicatesPanel />

      <JavdbPanel toast={toast} />

      <RatingPanel toast={toast} />
      <NetworkPanel toast={toast} />

      <TranslatePanel toast={toast} />

      <SecurityPanel toast={toast} username={account} />

      <UiPanel form={form} set={set} />

      <NotifyPanel form={form} set={set} />

      <div className="save-bar">
        <span className="hint">
          配置保存在本地 SQLite，密码加密后落盘；保存后立即生效。
        </span>
        <button className="primary-btn" onClick={save} disabled={saving}>
          {saving ? "保存中…" : "保存设置"}
        </button>
      </div>
    </div>
  );
}

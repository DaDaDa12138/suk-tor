import { useEffect, useMemo, useState } from "react";
import type { FeedState } from "../urlState";
import type { Source } from "../types";
import { sourceCompatibilityPatch } from "../feedFilters";
import {
  BUILTIN_VIEWS, QUICK_VIEW_LIMIT, QUICK_VIEW_NAME_LIMIT, QUICK_VIEW_PIN_LIMIT,
  describeQuickView, filtersFromFeed, loadViews, saveViews,
  viewMatches, type QuickDiscover, type QuickView,
} from "../quickViews";

type Props = {
  user?: string | null;
  filters: FeedState;
  discover: QuickDiscover | null;
  sources: Source[];
  onApply: (view: QuickView) => void;
  onNotify: (message: string, kind?: "ok" | "warn") => void;
};

function newId(): string {
  return "qv-" + Date.now().toString(36) + "-" + Math.random().toString(36).slice(2, 8);
}

export function QuickViewsBar({ user, filters, discover, sources, onApply, onNotify }: Props) {
  const [views, setViews] = useState<QuickView[]>([]);
  const [activeId, setActiveId] = useState("");
  const [panel, setPanel] = useState<"" | "save" | "edit" | "manage">("");
  const [editId, setEditId] = useState("");
  const [name, setName] = useState("");
  const [useCurrent, setUseCurrent] = useState(false);
  const [editSrc, setEditSrc] = useState(0);
  const [error, setError] = useState("");
  const [more, setMore] = useState("");

  // Per-account storage; switching account drops the previous account's UI state.
  useEffect(() => {
    setViews(loadViews(user));
    setActiveId("");
    setPanel("");
    setMore("");
  }, [user]);

  const sourceName = useMemo(() => {
    const map: Record<number, string> = {};
    for (const s of sources) map[s.id] = s.name;
    return map;
  }, [sources]);

  const active = useMemo(
    () => [...BUILTIN_VIEWS, ...views].find((v) => v.id === activeId) || null,
    [activeId, views],
  );
  const adjusted = Boolean(active && !viewMatches(active, filters, discover));

  const allViews = [...BUILTIN_VIEWS, ...views];
  const pinned = views.filter((v) => v.pinned);
  const unpinned = views.filter((v) => !v.pinned);
  const shown = views.filter((v) => v.pinned || v.id === activeId);

  const persist = (next: QuickView[]): boolean => {
    if (!saveViews(user, next)) {
      setError("浏览器本地存储不可用，视图没有保存。");
      return false;
    }
    setViews(next);
    return true;
  };

  const sourceIssue = (view: QuickView): string => {
    if (view.filters.src <= 0) return "";
    const src = sources.find((s) => s.id === view.filters.src);
    if (!src) return "这个视图的来源已删除，请编辑并重新选择来源。";
    if (!src.enabled) return "这个视图的来源已禁用，请编辑并重新选择来源。";
    return "";
  };

  const apply = (view: QuickView) => {
    const issue = sourceIssue(view);
    if (issue) {
      onNotify(issue, "warn");
      setActiveId(view.id);
      openEdit(view);
      return;
    }
    setActiveId(view.id);
    onApply(view);
  };

  const displayFilters = (view: QuickView, useCurrent: boolean, nextSrc: number) => {
    const base = useCurrent ? filtersFromFeed(filters) : view.filters;
    if (base.src === nextSrc) return { ...base, src: nextSrc };
    return {
      ...base,
      ...sourceCompatibilityPatch(nextSrc, sources, {
        currentSourceId: base.src,
        currentCat: base.cat,
      }),
    };
  };

  const openSave = () => {
    setEditId("");
    setName("");
    setUseCurrent(false);
    setEditSrc(0);
    setError("");
    setPanel("save");
  };

  const openEdit = (view: QuickView) => {
    setEditId(view.id);
    setName(view.name);
    setUseCurrent(false);
    setEditSrc(view.filters.src);
    setError("");
    setPanel("edit");
  };

  const validateName = (raw: string, exceptId: string): string => {
    const trimmed = raw.trim();
    if (!trimmed) return "请填写视图名称。";
    if (trimmed.length > QUICK_VIEW_NAME_LIMIT) return "名称最多 " + QUICK_VIEW_NAME_LIMIT + " 个字。";
    const lower = trimmed.toLowerCase();
    if (allViews.some((v) => v.id !== exceptId && v.name.toLowerCase() === lower)) {
      return "已有同名视图，请换一个名称。";
    }
    return "";
  };

  const submitSave = () => {
    const bad = validateName(name, "");
    if (bad) { setError(bad); return; }
    if (views.length >= QUICK_VIEW_LIMIT) {
      setError("最多保存 " + QUICK_VIEW_LIMIT + " 个自定义视图，请先删除不用的。");
      return;
    }
    const view: QuickView = {
      id: newId(),
      name: name.trim(),
      filters: filtersFromFeed(filters),
      discover: discover ? { ...discover } : null,
      pinned: false,
      updated_at: Date.now(),
    };
    if (!persist([...views, view])) return;
    setActiveId(view.id);
    setPanel("");
    onNotify("已保存视图「" + view.name + "」", "ok");
  };

  const submitEdit = () => {
    const view = views.find((v) => v.id === editId);
    if (!view) { setPanel(""); return; }
    const bad = validateName(name, editId);
    if (bad) { setError(bad); return; }
    const src = sources.find((s) => s.id === editSrc);
    if (editSrc > 0 && (!src || !src.enabled)) {
      setError("请选择一个当前启用的来源，或选择「不限来源」。");
      return;
    }
    const nextView: QuickView = {
      ...view,
      name: name.trim(),
      filters: displayFilters(view, useCurrent, editSrc),
      discover: useCurrent ? (discover ? { ...discover } : null) : (view.discover ?? null),
      updated_at: Date.now(),
    };
    if (!persist(views.map((v) => (v.id === editId ? nextView : v)))) return;
    setPanel("");
    onNotify("已更新视图「" + nextView.name + "」", "ok");
    if (activeId === nextView.id) onApply(nextView);
  };

  const togglePin = (view: QuickView) => {
    if (!view.pinned && pinned.length >= QUICK_VIEW_PIN_LIMIT) {
      onNotify("最多置顶 " + QUICK_VIEW_PIN_LIMIT + " 个视图。", "warn");
      return;
    }
    persist(views.map((v) => (v.id === view.id ? { ...v, pinned: !v.pinned } : v)));
  };

  const remove = (view: QuickView) => {
    if (typeof window !== "undefined" && !window.confirm("删除视图「" + view.name + "」？")) return;
    persist(views.filter((v) => v.id !== view.id));
    if (activeId === view.id) setActiveId("");
    onNotify("已删除视图「" + view.name + "」", "ok");
  };

  const pickMore = (id: string) => {
    setMore("");
    const view = views.find((v) => v.id === id);
    if (view) apply(view);
  };

  const chip = (view: QuickView, extraClass = "") => {
    const isActive = activeId === view.id && !adjusted;
    return (
      <button
        key={view.id}
        type="button"
        className={"qv-chip" + (isActive ? " on" : "") + (activeId === view.id && adjusted ? " adjusted" : "") + (extraClass ? " " + extraClass : "")}
        title={describeQuickView(view, { source: sourceName[view.filters.src] }).join(" · ")}
        aria-pressed={isActive}
        onClick={() => apply(view)}
      >
        {view.name}
        {view.builtin ? <span className="qv-builtin">内置</span> : null}
        {activeId === view.id && adjusted ? <span className="qv-adjust">已调整</span> : null}
      </button>
    );
  };

  return (
    <div className="qv-bar" role="region" aria-label="快速视图">
      <div className="qv-row">
        <span className="qv-label">快速视图</span>
        <div className="qv-chips">
          {BUILTIN_VIEWS.map((v) => chip(v))}
          {shown.map((v) => chip(v))}
          {active && !active.builtin && !shown.some((v) => v.id === active.id) ? chip(active) : null}
          {unpinned.length > 0 ? (
            <select
              className="qv-more"
              aria-label="更多快速视图"
              value={more}
              onChange={(e) => pickMore(e.target.value)}
            >
              <option value="">更多视图（{unpinned.length}）</option>
              {unpinned.map((v) => <option key={v.id} value={v.id}>{v.name}</option>)}
            </select>
          ) : null}
        </div>
        <div className="qv-actions">
          <button type="button" className="ghost-btn" onClick={openSave}>保存当前筛选</button>
          <button type="button" className="ghost-btn" onClick={() => { setPanel(panel === "manage" ? "" : "manage"); setError(""); }}>
            管理{views.length ? "（" + views.length + "）" : ""}
          </button>
        </div>
      </div>

      {panel === "save" || panel === "edit" ? (
        <div className="qv-panel" role="dialog" aria-label={panel === "save" ? "保存快速视图" : "编辑快速视图"}>
          <label className="qv-field">
            <span>名称（最多 {QUICK_VIEW_NAME_LIMIT} 字）</span>
            <input
              type="text"
              value={name}
              maxLength={QUICK_VIEW_NAME_LIMIT}
              autoFocus
              placeholder="例如：只看 4K 新片"
              onChange={(e) => { setName(e.target.value); setError(""); }}
            />
          </label>
          {panel === "edit" ? (
            <>
              <label className="qv-field">
                <span>来源</span>
                <select value={editSrc} onChange={(e) => { setEditSrc(Number(e.target.value)); setError(""); }}>
                  <option value={0}>不限来源</option>
                  {sources.filter((s) => s.enabled || s.id === editSrc).map((s) => (
                    <option key={s.id} value={s.id}>{s.name}{s.enabled ? "" : "（已禁用）"}</option>
                  ))}
                </select>
              </label>
              <label className="qv-check">
                <input type="checkbox" checked={useCurrent} onChange={(e) => setUseCurrent(e.target.checked)} />
                <span>用当前筛选更新条件（不勾选只改名称/来源）</span>
              </label>
            </>
          ) : null}
          <div className="qv-preview">
            <span className="muted">条件预览</span>
            <div className="qv-preview-chips">
              {describeQuickView(
                panel === "edit"
                  ? {
                      ...(views.find((v) => v.id === editId) || { id: "", name: "", filters: filtersFromFeed(filters) }),
                      filters: panel === "edit"
                        ? displayFilters(
                            views.find((v) => v.id === editId) || { id: "", name: "", filters: filtersFromFeed(filters) },
                            useCurrent,
                            editSrc,
                          )
                        : filtersFromFeed(filters),
                      discover: panel === "edit" && !useCurrent ? (views.find((v) => v.id === editId)?.discover ?? null) : (discover ? { ...discover } : null),
                    }
                  : { id: "", name: "", filters: filtersFromFeed(filters), discover: discover ? { ...discover } : null },
                { source: sourceName[editSrc] },
              ).map((line) => <span key={line} className="qv-cond">{line}</span>)}
            </div>
            <p className="muted qv-note">只保存筛选语义；不会保存登录态、游标、范围令牌、hash 或磁力链接。时间窗口在每次应用时重新计算。</p>
          </div>
          {error ? <p className="error qv-error" role="alert">{error}</p> : null}
          <div className="qv-panel-btns">
            <button type="button" className="primary-btn" onClick={panel === "save" ? submitSave : submitEdit}>
              {panel === "save" ? "保存视图" : "保存修改"}
            </button>
            <button type="button" className="ghost-btn" onClick={() => setPanel("")}>取消</button>
          </div>
        </div>
      ) : null}

      {panel === "manage" ? (
        <div className="qv-panel" role="dialog" aria-label="管理快速视图">
          <p className="muted qv-note">内置视图固定只读；修改内置条件后点「保存当前筛选」另存为自己的视图。最多 {QUICK_VIEW_LIMIT} 个自定义视图，置顶 {QUICK_VIEW_PIN_LIMIT} 个。</p>
          {views.length === 0 ? <p className="muted">还没有自定义视图。</p> : (
            <ul className="qv-manage-list">
              {views.map((v) => (
                <li key={v.id}>
                  <div className="qv-manage-main">
                    <strong>{v.name}</strong>
                    <span className="muted">{describeQuickView(v, { source: sourceName[v.filters.src] }).join(" · ")}</span>
                  </div>
                  <div className="qv-manage-btns">
                    <button type="button" className="ghost-btn" onClick={() => togglePin(v)}>
                      {v.pinned ? "取消置顶" : "置顶"}
                    </button>
                    <button type="button" className="ghost-btn" onClick={() => openEdit(v)}>编辑</button>
                    <button type="button" className="ghost-btn danger" onClick={() => remove(v)}>删除</button>
                  </div>
                </li>
              ))}
            </ul>
          )}
          <div className="qv-panel-btns">
            <button type="button" className="ghost-btn" onClick={() => setPanel("")}>关闭</button>
          </div>
        </div>
      ) : null}
    </div>
  );
}

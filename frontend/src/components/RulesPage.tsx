import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../api";
import { PageHeader } from "./PageHeader";
import { bytes, dateTime, relative } from "../format";
import type { Rule, RuleHit, RulePreview } from "../types";
import { Modal, Spinner, useToast } from "../ui";

const GB = 1024 ** 3;

type Draft = {
  name: string;
  pattern: string;
  exclude: string;
  minGb: string;
  maxGb: string;
  minSeeders: string;
  wantTags: string;
  excludeTags: string;
  wantMaker: string;
  minScore: string;
  minVotes: string;
  maxPerRun: string;
  category: string;
  savepath: string;
  tags: string;
  paused: "inherit" | "paused" | "start";
  enabled: boolean;
  dryRun: boolean;
};

const EMPTY: Draft = {
  name: "",
  pattern: "",
  exclude: "",
  minGb: "",
  maxGb: "",
  minSeeders: "",
  wantTags: "",
  excludeTags: "",
  wantMaker: "",
  minScore: "",
  minVotes: "",
  maxPerRun: "3",
  category: "",
  savepath: "",
  tags: "",
  paused: "inherit",
  enabled: true,
  dryRun: false,
};

function toDraft(rule: Rule): Draft {
  return {
    name: rule.name,
    pattern: rule.pattern,
    exclude: rule.exclude,
    minGb: rule.min_size ? String(+(rule.min_size / GB).toFixed(2)) : "",
    maxGb: rule.max_size ? String(+(rule.max_size / GB).toFixed(2)) : "",
    minSeeders: rule.min_seeders ? String(rule.min_seeders) : "",
    wantTags: rule.want_tags ?? "",
    excludeTags: rule.exclude_tags ?? "",
    wantMaker: rule.want_maker ?? "",
    minScore: rule.min_score ? String(rule.min_score) : "",
    minVotes: rule.min_votes ? String(rule.min_votes) : "",
    maxPerRun: String(rule.max_per_run ?? 0),
    category: rule.category,
    savepath: rule.savepath,
    tags: rule.tags,
    paused: rule.start_paused === null ? "inherit" : rule.start_paused ? "paused" : "start",
    enabled: rule.enabled,
    dryRun: rule.dry_run,
  };
}

function toBody(draft: Draft): Partial<Rule> {
  const num = (value: string) => {
    const parsed = Number(value);
    return Number.isFinite(parsed) && parsed > 0 ? parsed : 0;
  };
  return {
    name: draft.name.trim() || "未命名规则",
    pattern: draft.pattern.trim(),
    exclude: draft.exclude.trim(),
    min_size: Math.round(num(draft.minGb) * GB),
    max_size: Math.round(num(draft.maxGb) * GB),
    min_seeders: Math.round(num(draft.minSeeders)),
    want_tags: draft.wantTags.trim(),
    exclude_tags: draft.excludeTags.trim(),
    want_maker: draft.wantMaker.trim(),
    min_score: Number(draft.minScore) > 0 ? Number(draft.minScore) : 0,
    min_votes: Math.round(num(draft.minVotes)),
    max_per_run: Math.round(num(draft.maxPerRun)),
    category: draft.category.trim(),
    savepath: draft.savepath.trim(),
    tags: draft.tags.trim(),
    start_paused: draft.paused === "inherit" ? null : draft.paused === "paused",
    enabled: draft.enabled,
    dry_run: draft.dryRun,
  };
}

const ACTION_LABEL: Record<string, string> = {
  added: "已发送",
  dry: "试跑命中",
  dup: "已存在",
  limit: "超出配额",
  dead: "无活种",
  error: "失败",
};

export function RulesPage() {
  const toast = useToast();
  const [rules, setRules] = useState<Rule[] | null>(null);
  const [hits, setHits] = useState<RuleHit[]>([]);
  const [loadError, setLoadError] = useState("");
  const [editing, setEditing] = useState<{ id: number | null; draft: Draft } | null>(null);
  const requestSeq = useRef(0);

  const load = useCallback(async () => {
    const seq = ++requestSeq.current;
    try {
      const data = await api.rules();
      if (seq !== requestSeq.current) return;
      setRules(data.items);
      setHits(data.hits);
      setLoadError("");
    } catch (err) {
      if (seq !== requestSeq.current) return;
      setLoadError((err as Error).message || "读取规则失败");
      toast("err", (err as Error).message);
    }
  }, [toast]);

  useEffect(() => {
    void load();
    const timer = window.setInterval(() => void load(), 20000);
    return () => {
      requestSeq.current += 1;
      window.clearInterval(timer);
    };
  }, [load]);

  const toggle = async (rule: Rule) => {
    try {
      await api.updateRule(rule.id, { enabled: !rule.enabled });
      await load();
    } catch (err) {
      toast("err", (err as Error).message);
    }
  };

  const scan = async (rule?: Rule) => {
    if (!window.confirm(rule ? `按「${rule.name}」扫描最近 30 条？` : "按所有启用规则扫描最近 30 条？"))
      return;
    try {
      const result = await api.scanRules(30, rule?.id);
      const added = result.results.filter((r) => r.action === "added").length;
      toast(result.ok ? "ok" : "err", result.ok ? `扫描 ${result.scanned} 条，新下载 ${added} 条` : "没有启用的规则");
      await load();
    } catch (err) {
      toast("err", (err as Error).message);
    }
  };

  const remove = async (rule: Rule) => {
    if (!window.confirm(`删除规则「${rule.name}」？已下载的任务不受影响。`)) return;
    try {
      await api.deleteRule(rule.id);
      toast("ok", "规则已删除");
      await load();
    } catch (err) {
      toast("err", (err as Error).message);
    }
  };

  return (
    <div className="page narrow">
      <PageHeader
        title="订阅规则"
        subtitle="新种子进库后按顺序匹配并记录/通知命中结果；规则不会自动向 qBittorrent 提交任务，发送始终需要你在版本面板明确选择。"
        actions={
          <>
            <button className="ghost-btn" onClick={() => void scan()}>
              扫描历史
            </button>
            <button
              className="primary-btn"
              onClick={() => setEditing({ id: null, draft: { ...EMPTY } })}
            >
              新建规则
            </button>
          </>
        }
      />

      <section className="panel rules-panel">
        {loadError ? (
          <div className="feed-error" role="alert">
            <span>
              读取规则失败：{loadError}
              {rules ? "（下方保留上次成功获取的规则与命中）" : ""}
            </span>
            <button className="ghost-btn" type="button" onClick={() => void load()}>
              重试
            </button>
          </div>
        ) : null}
        {rules === null && !loadError ? <Spinner label="加载规则…" /> : null}

        {rules?.length === 0 && !loadError ? (
          <p className="muted small" style={{ padding: "4px 2px 0" }}>
            还没有规则。先建一条「追番号」的：匹配 `SIRO`，分类 `suk`，先勾上试跑观察几天。
          </p>
        ) : null}

        <div className="rules">
          {rules?.map((rule) => (
            <div key={rule.id} className={`rule${rule.enabled ? "" : " off"}`}>
              <div className="rule-head">
                <label className="switch" title={rule.enabled ? "已启用" : "已停用"}>
                  <input
                    type="checkbox"
                    checked={rule.enabled}
                    onChange={() => void toggle(rule)}
                  />
                  <span />
                </label>
                <div className="rule-title">
                  <strong>{rule.name}</strong>
                  <div className="rule-tags">
                    {rule.dry_run ? <span className="chip chip-warn">试跑</span> : null}
                    {rule.pattern ? (
                      <span className="chip chip-code">{rule.pattern}</span>
                    ) : (
                      <span className="chip">无匹配词=全部</span>
                    )}
                    {rule.exclude ? <span className="chip">排除 {rule.exclude}</span> : null}
                    {rule.min_size ? (
                      <span className="chip chip-size">≥ {bytes(rule.min_size)}</span>
                    ) : null}
                    {rule.max_size ? (
                      <span className="chip chip-size">≤ {bytes(rule.max_size)}</span>
                    ) : null}
                    {rule.min_seeders ? (
                      <span className="chip chip-seed">▲≥ {rule.min_seeders}</span>
                    ) : null}
                    {rule.want_tags ? <span className="chip chip-tag">#{rule.want_tags}</span> : null}
                    {rule.exclude_tags ? <span className="chip chip-tag">≠#{rule.exclude_tags}</span> : null}
                    {rule.want_maker ? <span className="chip chip-tag">{rule.want_maker}</span> : null}
                    {rule.min_score ? <span className="chip chip-score">★≥ {rule.min_score}</span> : null}
                    {rule.min_votes ? <span className="chip chip-score">{rule.min_votes} 人评过</span> : null}
                    <span className="chip">每轮 ≤ {rule.max_per_run || "∞"}</span>
                    {rule.last_match ? (
                      <span className="muted small">上次命中 {relative(rule.last_match)}</span>
                    ) : null}
                  </div>
                </div>
                <div className="rule-actions">
                  <button
                    className="ghost-btn"
                    onClick={() => setEditing({ id: rule.id, draft: toDraft(rule) })}
                  >
                    编辑
                  </button>
                  <button className="ghost-btn" onClick={() => void scan(rule)}>
                    扫描
                  </button>
                  <button className="ghost-btn danger" onClick={() => void remove(rule)}>
                    删除
                  </button>
                </div>
              </div>
            </div>
          ))}
        </div>
      </section>

      <section className="panel">
        <header className="panel-head">
          <div>
            <h2>最近命中</h2>
            <p className="muted small">规则每一次尝试都会记一行，出问题先看这里。</p>
          </div>
          <button className="ghost-btn" onClick={() => void load()}>
            刷新
          </button>
        </header>
        {hits.length === 0 ? (
          <p className="muted small">还没有命中记录。</p>
        ) : (
          <div className="hits">
            {hits.map((hit) => (
              <div key={hit.id} className="hit">
                <span className={`hit-action act-${hit.action}`}>
                  {ACTION_LABEL[hit.action] ?? hit.action}
                </span>
                <div className="hit-main">
                  <div className="hit-title" title={hit.title}>
                    {hit.title}
                  </div>
                  <div className="muted small">
                    {hit.rule_name ?? `规则 #${hit.rule_id}`} · {dateTime(hit.created_at)}
                    {hit.detail ? ` · ${hit.detail}` : ""}
                  </div>
                </div>
              </div>
            ))}
          </div>
        )}
      </section>

      {editing ? (
        <RuleEditor
          ruleId={editing.id}
          initial={editing.draft}
          onClose={() => setEditing(null)}
          onSaved={async () => {
            setEditing(null);
            await load();
          }}
        />
      ) : null}
    </div>
  );
}

function RuleEditor({
  ruleId,
  initial,
  onClose,
  onSaved,
}: {
  ruleId: number | null;
  initial: Draft;
  onClose: () => void;
  onSaved: () => Promise<void>;
}) {
  const toast = useToast();
  const [draft, setDraft] = useState<Draft>(initial);
  const [saving, setSaving] = useState(false);
  const [preview, setPreview] = useState<RulePreview | null>(null);
  const [busy, setBusy] = useState(false);

  const set = <K extends keyof Draft>(key: K, value: Draft[K]) =>
    setDraft((prev) => ({ ...prev, [key]: value }));

  const save = async () => {
    setSaving(true);
    try {
      const body = toBody(draft);
      if (ruleId === null) await api.createRule(body);
      else await api.updateRule(ruleId, body);
      toast("ok", ruleId === null ? "规则已创建" : "规则已保存");
      await onSaved();
    } catch (err) {
      toast("err", (err as Error).message);
    } finally {
      setSaving(false);
    }
  };

  const runPreview = async () => {
    setBusy(true);
    try {
      setPreview(await api.previewRule(toBody(draft)));
    } catch (err) {
      toast("err", (err as Error).message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal
      title={ruleId === null ? "新建规则" : "编辑规则"}
      subtitle="匹配词支持番号（SIRO-5715 / FC2-PPV-5004007）与普通关键词，空格分隔取「或」"
      onClose={onClose}
      wide
    >
      <div className="form-grid">
        <label className="span-2">
          名称
          <input value={draft.name} onChange={(e) => set("name", e.target.value)} placeholder="例如：追 SIRO 新片" />
        </label>
        <label className="span-2">
          匹配词
          <input
            value={draft.pattern}
            onChange={(e) => set("pattern", e.target.value)}
            placeholder="SIRO 300MIUM FC2-PPV   （留空=所有新种子）"
          />
        </label>
        <label className="span-2">
          排除词
          <input value={draft.exclude} onChange={(e) => set("exclude", e.target.value)} placeholder="例如：720p 或者 合集" />
        </label>
        <label>
          最小体积（GiB）
          <input value={draft.minGb} onChange={(e) => set("minGb", e.target.value)} placeholder="0" inputMode="decimal" />
        </label>
        <label>
          最大体积（GiB）
          <input value={draft.maxGb} onChange={(e) => set("maxGb", e.target.value)} placeholder="不限" inputMode="decimal" />
        </label>
        <label>
          最少做种
          <input value={draft.minSeeders} onChange={(e) => set("minSeeders", e.target.value)} placeholder="0" inputMode="numeric" />
        </label>
        <label>
          要的番号标签
          <input
            value={draft.wantTags}
            onChange={(e) => set("wantTags", e.target.value)}
            placeholder="高清,中出（任一命中就算）"
          />
        </label>
        <label>
          不要的番号标签
          <input value={draft.excludeTags} onChange={(e) => set("excludeTags", e.target.value)} placeholder="破解" />
        </label>
        <label>
          片商
          <input value={draft.wantMaker} onChange={(e) => set("wantMaker", e.target.value)} placeholder="S1 / MOODYZ（包含即算）" />
        </label>
        <label>
          最低评分
          <input
            value={draft.minScore}
            onChange={(e) => set("minScore", e.target.value)}
            placeholder="4.0（还没抓到分的不算）"
            inputMode="decimal"
          />
        </label>
        <label>
          最少评分人数
          <input value={draft.minVotes} onChange={(e) => set("minVotes", e.target.value)} placeholder="0" inputMode="numeric" />
        </label>
        <label>
          每轮最多下载
          <input value={draft.maxPerRun} onChange={(e) => set("maxPerRun", e.target.value)} placeholder="3" inputMode="numeric" />
        </label>
        <label>
          分类
          <input value={draft.category} onChange={(e) => set("category", e.target.value)} placeholder="留空=用全局设置" />
        </label>
        <label>
          保存路径
          <input value={draft.savepath} onChange={(e) => set("savepath", e.target.value)} placeholder="留空=用全局设置" />
        </label>
        <label>
          qB 标签
          <input value={draft.tags} onChange={(e) => set("tags", e.target.value)} placeholder="留空=用全局设置" />
        </label>
        <label>
          添加后
          <select value={draft.paused} onChange={(e) => set("paused", e.target.value as Draft["paused"])}>
            <option value="inherit">跟随全局设置</option>
            <option value="start">立即开始</option>
            <option value="paused">先暂停</option>
          </select>
        </label>
        <label className="check span-2">
          <input type="checkbox" checked={draft.dryRun} onChange={(e) => set("dryRun", e.target.checked)} />
          <span>试跑模式（只记录命中，不真的下载）</span>
        </label>
        <label className="check span-2">
          <input type="checkbox" checked={draft.enabled} onChange={(e) => set("enabled", e.target.checked)} />
          <span>启用这条规则</span>
        </label>
      </div>

      <div className="preview-box">
        <div className="row-between">
          <span className="muted small">拿最近 500 条种子试跑，不会真的加种</span>
          <button className="ghost-btn" onClick={() => void runPreview()} disabled={busy}>
            {busy ? "扫描中…" : "试跑"}
          </button>
        </div>
        {preview ? (
          <div className="preview-result">
            <p>
              扫描 {preview.scanned} 条，命中 <strong>{preview.matched}</strong> 条
            </p>
            {preview.sample.slice(0, 5).map((item) => (
              <div key={item.infohash} className="preview-item">
                <span className="chip chip-size">{bytes(item.size_bytes)}</span>
                <span className="preview-title" title={item.title}>
                  {item.title}
                </span>
              </div>
            ))}
          </div>
        ) : null}
      </div>

      <div className="modal-foot">
        <button className="ghost-btn" onClick={onClose}>
          取消
        </button>
        <button className="primary-btn" onClick={() => void save()} disabled={saving}>
          {saving ? "保存中…" : "保存规则"}
        </button>
      </div>
    </Modal>
  );
}

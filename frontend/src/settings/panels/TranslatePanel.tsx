// 标题翻译面板：翻译通道、目标语言、批量与端点，以及测试与全量排队。
import { useCallback, useEffect, useState } from "react";
import { api } from "../../api";
import type { TranslateInfo } from "../../types";
import type { ToastFn } from "../types";

export function TranslatePanel({
  toast,
}: {
  toast: ToastFn;
}) {
  const [info, setInfo] = useState<TranslateInfo | null>(null);
  const [enabled, setEnabled] = useState(true);
  const [provider, setProvider] = useState("oneshot");
  const [target, setTarget] = useState("zh-Hans");
  const [endpoint, setEndpoint] = useState("");
  const [batch, setBatch] = useState(20);
  const [delay, setDelay] = useState(1);
  const [fallback, setFallback] = useState(true);
  const [busy, setBusy] = useState(false);
  const [sample, setSample] = useState<{ ok: boolean; text: string } | null>(null);

  const load = useCallback(() => {
    api
      .translateStatus()
      .then((data) => {
        setInfo(data);
        const st = data.status;
        setEnabled(st.enabled);
        setProvider(st.provider);
        setTarget(st.target);
        setEndpoint(st.endpoint);
        setBatch(st.batch);
        setDelay(st.delay);
        setFallback((st.fallback ?? []).length > 0);
      })
      .catch(() => undefined);
  }, []);

  useEffect(load, [load]);

  async function save() {
    setBusy(true);
    try {
      await api.saveSettings({
        "translate.enabled": enabled,
        "translate.provider": provider,
        "translate.target": target,
        "translate.endpoint": endpoint.trim(),
        "translate.batch": batch,
        "translate.delay_sec": delay,
        "translate.fallback": fallback ? "mymemory,google" : "",
      });
      toast("ok", "翻译设置已保存");
      load();
    } catch (error) {
      toast("err", error instanceof Error ? error.message : "保存失败");
    } finally {
      setBusy(false);
    }
  }

  async function test() {
    setBusy(true);
    try {
      const out = await api.translateTest();
      if (out.ok) {
        setSample({ ok: true, text: `${out.source} → ${out.result}（${out.ms} ms）` });
        toast("ok", "翻译通道正常");
      } else {
        setSample({ ok: false, text: out.error ?? "翻译失败" });
        toast("err", out.error ?? "翻译失败");
      }
      load();
    } catch (error) {
      toast("err", error instanceof Error ? error.message : "翻译失败");
    } finally {
      setBusy(false);
    }
  }

  async function runAll() {
    setBusy(true);
    try {
      const out = await api.translateRun();
      toast("ok", `已排队 ${out.queued} 条（共扫描 ${out.total ?? "—"} 条），后台按来源分批补全`);
      load();
    } catch (error) {
      toast("err", error instanceof Error ? error.message : "排队失败");
    } finally {
      setBusy(false);
    }
  }

  const st = info?.status;
  const worker = info?.worker;
  const overview = info?.overview;

  return (
    <section className="panel">
      <header className="panel-head">
        <div>
          <h2>标题翻译</h2>
          <p className="muted small">
            每个启用来源只使用自己的标题与来源内译文：中文优先显示为主标题，原文保留在下面一行；已经中文、纯番号或无需翻译的标题计入完成。
            通道走服务端，不需要 API key；也可以指向自建的 DLX / DeepLX-Serverless 端点。
            上游挂了会自动切到 MyMemory / Google；429 不消耗尝试次数，失败按指数退避重试。
          </p>
        </div>
      </header>

      {overview ? (
        <div className="translate-overview">
          <p className="small">
            <b>启用源覆盖 {overview.totals.coverage_pct}%</b>
            ：完成（已翻译 + 无需翻译）{overview.totals.complete} / 可翻译 {overview.totals.total}
            （已翻译 {overview.totals.ok} · 无需翻译 {overview.totals.not_needed} · 待翻译 {overview.totals.pending} · 已过期 {overview.totals.stale} · 失败 {overview.totals.failed} · 已放弃 {overview.totals.giveup}）
            ，覆盖 {overview.source_count} 个启用来源；显式保留原文的来源不计入。
          </p>
          <details>
            <summary className="muted small">按来源查看覆盖</summary>
            <ul className="translate-source-list small">
              {overview.sources.map((src) => (
                <li key={src.source_id}>
                  <b>{src.name}</b>（#{src.source_id}）· {src.title_language === "original" ? "保留原文" : "中文优先"}
                  {src.explicit ? " · 显式设置" : ""} · 完成 {src.counts.complete ?? 0}/{src.counts.total ?? 0}（{src.counts.coverage_pct ?? 0}%）
                  {" "}· 已翻译 {src.counts.ok ?? 0} · 无需翻译 {src.counts.not_needed ?? 0} · 待翻译 {src.counts.pending ?? 0} · 已过期 {src.counts.stale ?? 0} · 失败 {src.counts.failed ?? 0} · 已放弃 {src.counts.giveup ?? 0}
                </li>
              ))}
            </ul>
          </details>
        </div>
      ) : null}

      {st ? (
        <p className="muted small">
          {worker ? `后台队列 ${worker.queued}` : "后台翻译队列未运行"}
          {st.paused ? " · 已暂停（连续失败，10 分钟后自动重试）" : ""}
          {st.cooling?.length
            ? ` · ${st.cooling.map((c) => `${c.provider} 冷却 ${c.seconds}s`).join("、")}`
            : ""}
          {st.last?.at ? ` · 上次 ${st.last.ok ? "成功" : "失败"}` : ""}
        </p>
      ) : null}

      <div className="form-grid">
        <label>
          <span>启用</span>
          <input type="checkbox" checked={enabled} onChange={(e) => setEnabled(e.target.checked)} />
        </label>
        <label>
          <span>通道</span>
          <select value={provider} onChange={(e) => setProvider(e.target.value)}>
            {(info?.providers ?? [{ key: "oneshot", label: "DeepL 免密钥（直连）" }]).map((item) => (
              <option key={item.key} value={item.key}>
                {item.label}
              </option>
            ))}
          </select>
        </label>
        <label>
          <span>目标语言</span>
          <select value={target} onChange={(e) => setTarget(e.target.value)}>
            {(info?.targets ?? [{ key: "zh-Hans", label: "简体中文" }]).map((item) => (
              <option key={item.key} value={item.key}>
                {item.label}
              </option>
            ))}
          </select>
        </label>
        <label>
          <span>每批条数</span>
          <input
            type="number"
            min={1}
            max={50}
            value={batch}
            onChange={(e) => setBatch(Number(e.target.value))}
          />
        </label>
        <label>
          <span>批间隔（秒）</span>
          <input
            type="number"
            min={0.2}
            max={10}
            step={0.2}
            value={delay}
            onChange={(e) => setDelay(Number(e.target.value))}
          />
        </label>
        <label className="span-2">
          <span>端点</span>
          <input
            value={endpoint}
            onChange={(e) => setEndpoint(e.target.value)}
            placeholder="https://oneshot-free.www.deepl.com/v1/translate"
          />
        </label>
        <label className="span-2">
          <span>上游失败时自动切换备用通道</span>
          <span className="check tight">
            <input type="checkbox" checked={fallback} onChange={(e) => setFallback(e.target.checked)} />
            <em>顺序 MyMemory → Google（都不需要 key）；刚失败的通道冷却 10 分钟</em>
          </span>
        </label>
      </div>

      {sample ? (
        <div className="preview-box">
          <p className={sample.ok ? "preview-result" : "preview-result err"}>{sample.text}</p>
        </div>
      ) : null}

      <div className="row-btns">
        <button className="primary-btn" disabled={busy} onClick={() => void save()}>
          保存翻译设置
        </button>
        <button className="ghost-btn" disabled={busy} onClick={() => void test()}>
          测试翻译
        </button>
        <button className="ghost-btn" disabled={busy} onClick={() => void runAll()}>
          继续补全启用源
        </button>
      </div>
    </section>
  );
}

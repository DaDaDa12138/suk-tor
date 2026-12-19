// JavDB 观众评分：覆盖度、补抓节奏、手动补一批、单条现取。
//
// 这个面板的设置是「点一下立刻生效」而不是跟着页面底部的保存条走：补抓是有成本的操作
// （搜索端点会限流），用户调预算时通常就是想立刻看到数字变化。
import { useCallback, useEffect, useState } from "react";
import { api } from "../../api";
import { dateTime } from "../../format";
import type { RatingList, RatingSummary } from "../../types";
import { Spinner } from "../../ui";
import type { ToastFn } from "../types";

const BAND: { min: number; label: string }[] = [
  { min: 4.5, label: "神作" },
  { min: 4.2, label: "很好" },
  { min: 3.8, label: "还行" },
  { min: 0, label: "一般" },
];

function band(score: number): string {
  return BAND.find((row) => score >= row.min)?.label ?? "";
}

// 切换设置分组会卸载面板；未保存的评分参数草稿保留在模块内存中。
let ratingDraftCache: Partial<RatingSummary> = {};

export function RatingPanel({ toast }: { toast: ToastFn }) {
  const [data, setData] = useState<RatingList | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState("");
  const [draft, setDraft] = useState<Partial<RatingSummary>>(() => ({ ...ratingDraftCache }));

  useEffect(() => {
    ratingDraftCache = draft;
  }, [draft]);

  const load = useCallback(() => {
    api
      .ratings(10)
      .then((res) => {
        setData(res);
        setError("");
      })
      .catch((err: Error) => setError(err.message));
  }, []);

  useEffect(load, [load]);

  const summary = data?.summary;
  const value = <K extends keyof RatingSummary>(key: K): RatingSummary[K] =>
    (draft[key] ?? summary?.[key] ?? 0) as RatingSummary[K];

  const save = async (patch: Record<string, number | boolean>) => {
    try {
      await api.saveSettings(patch);
      setDraft({});
      toast("ok", "评分设置已保存");
      load();
    } catch (err) {
      toast("err", (err as Error).message);
    }
  };

  const saveNumbers = () =>
    save({
      "rating.batch": Number(value("batch")),
      "rating.interval_sec": Number(value("interval_sec")),
      "rating.delay_ms": Number(value("delay_ms")),
      "rating.daily_budget": Number(value("daily_budget")),
      "rating.ttl_days": Number(value("ttl_days")),
    });

  const backfill = async () => {
    setBusy("batch");
    try {
      const out = await api.backfillRatings(Number(value("batch")));
      if (out.blocked) {
        toast("err", out.reason || "JavDB 正在限流，稍后再试");
      } else {
        toast(
          "ok",
          `跑了 ${out.tried} 个：成功 ${out.ok}，无评分 ${out.missing}，失败 ${out.error}` +
            (out.reason ? ` · ${out.reason}` : ""),
        );
      }
      load();
    } catch (err) {
      toast("err", (err as Error).message);
    } finally {
      setBusy("");
    }
  };

  const takeOne = async (codeKey: string, url?: string | null) => {
    setBusy(codeKey);
    try {
      const one = await api.fetchRating(codeKey, url ?? undefined);
      if (one.status === "ok" && one.score) {
        toast("ok", `${codeKey}：${one.score.toFixed(2)} 分（${one.votes} 人）`);
      } else {
        toast("err", `${codeKey}：${one.error || "没有拿到评分"}`);
      }
      load();
    } catch (err) {
      toast("err", (err as Error).message);
    } finally {
      setBusy("");
    }
  };

  return (
    <section className="panel">
      <h3>JavDB 评分</h3>
      <p className="muted small">
        观众评分来自 JavDB 详情页的「評分」一行（0–5 分）。抓 JavDB 列表时本来就会下载详情页，评分顺手就存下了；
        只有「库里只有 nyaa 的片子」才需要额外搜索一次换链接——那条路会限流，所以按批慢慢补。
      </p>

      {error ? <p className="error">{error}</p> : null}
      {!summary && !error ? <Spinner label="读取评分状态…" /> : null}

      {summary ? (
        <>
          <div className="rules">
            <div>
              有番号 <b>{summary.codes}</b> 个 · 已评分 <b>{summary.rated}</b> · 站点没给分{" "}
              <b>{summary.missing}</b> · 需登录 <b>{summary.login}</b> · 抓失败{" "}
              <b>{summary.error}</b> · 待抓 <b>{summary.pending}</b>
            </div>
            <div className="muted small">
              平均 {summary.avg_score ? summary.avg_score.toFixed(2) : "—"} 分
              {summary.last_at ? ` · 最近一次 ${dateTime(summary.last_at)}` : ""}
              {` · 今日已用 ${summary.used_today}/${summary.daily_budget} 次请求，剩 ${summary.budget_left}`}
              {summary.backoff_until
                ? ` · 限流退避到 ${dateTime(summary.backoff_until)}`
                : ""}
            </div>
          </div>

          <div className="rating-form">
            <label className="check">
              <input
                type="checkbox"
                checked={Boolean(value("enabled"))}
                onChange={(event) => save({ "rating.enabled": event.target.checked })}
              />
              后台自动补抓
            </label>
            <label>
              每轮
              <input
                type="number"
                min={1}
                max={200}
                value={Number(value("batch"))}
                onChange={(event) => setDraft((prev) => ({ ...prev, batch: Number(event.target.value) }))}
              />
              个
            </label>
            <label>
              每
              <input
                type="number"
                min={60}
                max={86400}
                step={60}
                value={Number(value("interval_sec"))}
                onChange={(event) =>
                  setDraft((prev) => ({ ...prev, interval_sec: Number(event.target.value) }))
                }
              />
              秒一轮
            </label>
            <label>
              请求间隔
              <input
                type="number"
                min={1000}
                max={60000}
                step={500}
                value={Number(value("delay_ms"))}
                onChange={(event) => setDraft((prev) => ({ ...prev, delay_ms: Number(event.target.value) }))}
              />
              ms
            </label>
            <label>
              每日预算
              <input
                type="number"
                min={0}
                max={5000}
                step={50}
                value={Number(value("daily_budget"))}
                onChange={(event) =>
                  setDraft((prev) => ({ ...prev, daily_budget: Number(event.target.value) }))
                }
              />
            </label>
            <label>
              有效期
              <input
                type="number"
                min={1}
                max={3650}
                value={Number(value("ttl_days"))}
                onChange={(event) => setDraft((prev) => ({ ...prev, ttl_days: Number(event.target.value) }))}
              />
              天
            </label>
            <button className="primary-btn" onClick={saveNumbers}>
              保存
            </button>
            <button className="ghost-btn" onClick={backfill} disabled={busy === "batch"}>
              {busy === "batch" ? "补抓中…" : `立刻补 ${Number(value("batch"))} 个`}
            </button>
          </div>

          {data && data.pending.length > 0 ? (
            <div className="rules">
              <div className="muted small">接下来要抓的（点一下单抓，慢但可控）：</div>
              {data.pending.map((row) => (
                <div key={row.code_key} className="rule rating-row">
                  <b>{row.code || row.code_key}</b>
                  <span className="muted small">{row.title ?? ""}</span>
                  <button
                    className="link-btn"
                    disabled={busy === row.code_key}
                    onClick={() => takeOne(row.code_key, row.url)}
                  >
                    {busy === row.code_key ? "取分中…" : "取分"}
                  </button>
                </div>
              ))}
            </div>
          ) : null}

          {data && data.top.length > 0 ? (
            <div className="rules">
              <div className="muted small">目前最高分：</div>
              <div className="rating-top">
                {data.top.map((row) => (
                  <span key={row.code_key} className="rating-chip" title={`${row.votes} 人评价`}>
                    {row.code || row.code_key}
                    <b>★ {row.score.toFixed(2)}</b>
                    <i>{band(row.score)}</i>
                  </span>
                ))}
              </div>
            </div>
          ) : null}

          <p className="muted small">
            评分过期（超过有效期）会重新排队；JavDB 上没给分的会记成「没分」而不是 0 分，列表里按评分排序时排在最后。
          </p>
        </>
      ) : null}
    </section>
  );
}

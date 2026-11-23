// 通知面板：Webhook / Telegram / Bark 三个通道、开关与测试发送。
import { useEffect, useState } from "react";
import { api } from "../../api";
import type { Form } from "../types";

export function NotifyPanel({
  form,
  set,
}: {
  form: Form;
  set: <K extends keyof Form>(key: K, value: Form[K]) => void;
}) {
  const [notifyProbe, setNotifyProbe] = useState<string>("");
  const [state, setState] = useState<Awaited<ReturnType<typeof api.notifyState>> | null>(null);

  const loadState = () => {
    api.notifyState().then(setState).catch(() => setState(null));
  };
  useEffect(() => {
    loadState();
  }, []);

  const testNotify = async () => {
    setNotifyProbe("发送中…");
    try {
      const result = await api.testNotify();
      if (result.ok) {
        const sent = Object.entries(result.channels ?? {})
          .map(([name, value]) => `${name} ${value.ok ? "✓" : `✗ ${value.detail}`}`)
          .join(" · ");
        setNotifyProbe(`已发送：${sent}`);
      } else {
        setNotifyProbe(`未发送：${result.error ?? result.skipped ?? "没有可用通道"}`);
      }
    } catch (err) {
      setNotifyProbe(`失败：${(err as Error).message}`);
    }
    loadState();
  };

  return (
    <section className="panel">
      <header className="panel-head">
        <div>
          <h2>通知</h2>
          <p className="muted small">
            新片命中规则、下载完成时推一条。三个通道可任选，留空即跳过。
          </p>
        </div>
        <button className="ghost-btn" onClick={testNotify}>
          发测试通知
        </button>
      </header>

      <label className="check">
        <input
          type="checkbox"
          checked={form.notifyOn}
          onChange={(event) => set("notifyOn", event.target.checked)}
        />
        启用通知
      </label>

      <div className="form-grid">
        <label>
          <span>Webhook</span>
          <input
            value={form.webhook}
            onChange={(event) => set("webhook", event.target.value)}
            placeholder="https://example.com/hook"
            spellCheck={false}
          />
          <em>POST JSON：title / body / kind / ts</em>
        </label>

        <label>
          <span>Telegram</span>
          <input
            value={form.telegram}
            onChange={(event) => set("telegram", event.target.value)}
            placeholder="bot_token|chat_id"
            spellCheck={false}
          />
          <em>token 本身带冒号，用竖线分隔</em>
        </label>

        <label className="span-2">
          <span>Bark</span>
          <input
            value={form.bark}
            onChange={(event) => set("bark", event.target.value)}
            placeholder="https://api.day.app/你的key"
            spellCheck={false}
          />
          {notifyProbe ? <em>{notifyProbe}</em> : null}
        </label>
      </div>

      <label className="check">
        <input
          type="checkbox"
          checked={form.notifyOn}
          onChange={(event) => set("notifyOn", event.target.checked)}
        />
        <strong>启用通知</strong>（总开关；关着时下面两个勾选都不会发出去）
      </label>
      <label className="check">
        <input
          type="checkbox"
          checked={form.notifyNew}
          onChange={(event) => set("notifyNew", event.target.checked)}
        />
        新片命中时通知
      </label>
      <label className="check">
        <input
          type="checkbox"
          checked={form.notifyDone}
          onChange={(event) => set("notifyDone", event.target.checked)}
        />
        下载完成时通知（后台每 60 秒查一次）
      </label>

      {state ? (
        <div className="muted small">
          通道：{Object.entries(state.channels).filter(([, on]) => on).map(([name]) => name).join(" / ") || "都还没填"}
          {" · "}
          最近检查：{state.status.last_check ? new Date(state.status.last_check * 1000).toLocaleString() : "还没跑过"}
          {state.recent.length ? (
            <ul className="notify-log">
              {state.recent.slice(0, 5).map((row, index) => (
                <li key={index}>
                  {row.ok ? "✓" : "✗"} {row.kind} · {row.channel} · {row.detail || "—"}
                </li>
              ))}
            </ul>
          ) : (
            <div>还没有发过通知（配好通道后点「发一条测试」）。</div>
          )}
        </div>
      ) : null}
    </section>
  );
}

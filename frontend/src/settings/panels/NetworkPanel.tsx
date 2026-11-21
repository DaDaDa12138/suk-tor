// 项目自带代理池：贴一条 Clash 订阅，镜像里的 mihomo 把它展开成 N 个本地 HTTP
// 槽位，抓 JavDB 时按槽位分流。关掉开关就退回 22a 的行为（全直连）。
import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../../api";
import { dateTime } from "../../format";
import type { NetStatus } from "../../types";
import { Spinner } from "../../ui";
import type { ToastFn } from "../types";

function pretty(seconds: number): string {
  if (!seconds) return "—";
  if (seconds < 60) return `${seconds} 秒`;
  if (seconds < 3600) return `${Math.round(seconds / 60)} 分钟`;
  return `${(seconds / 3600).toFixed(1)} 小时`;
}

export function NetworkPanel({ toast }: { toast: ToastFn }) {
  const [data, setData] = useState<NetStatus | null>(null);
  const [error, setError] = useState("");
  const [url, setUrl] = useState<string | null>(null);
  const [busy, setBusy] = useState("");
  const [probes, setProbes] = useState<Record<string, string>>({});
  const timer = useRef<number | null>(null);

  const load = useCallback(
    (quiet = false) => {
      api
        .netStatus()
        .then((res) => {
          setData(res);
          setError("");
          if (!quiet) setUrl((prev) => prev ?? res.settings.sub_url);
        })
        .catch((err: Error) => setError(err.message));
    },
    [],
  );

  useEffect(() => {
    load();
    timer.current = window.setInterval(() => load(true), 8000);
    return () => {
      if (timer.current) window.clearInterval(timer.current);
    };
  }, [load]);

  const settings = data?.settings;
  const core = data?.core;

  const run = async (key: string, task: () => Promise<unknown>, done?: string) => {
    setBusy(key);
    try {
      await task();
      if (done) toast("ok", done);
      load(true);
    } catch (err) {
      toast("err", (err as Error).message);
    } finally {
      setBusy("");
    }
  };

  const saveSub = () =>
    run(
      "sub",
      async () => {
        const out = await api.saveNetSubscription((url ?? "").trim());
        setData(out);
        setUrl(out.settings.sub_url);
      },
      "订阅已保存",
    );

  const toggle = (checked: boolean) =>
    run("enabled", () => api.saveNetSubscription((url ?? "").trim(), checked), checked ? "代理池已开启" : "代理池已关闭");

  const saveNumbers = (patch: Record<string, number | boolean | string>) =>
    run("numbers", () => api.saveSettings(patch), "代理设置已保存");

  const test = () =>
    run(
      "test",
      async () => {
        const out = await api.testNet();
        const map: Record<string, string> = {};
        for (const item of out.items) {
          map[item.slot] = item.ok ? `${item.ip || "?"} · ${item.ms}ms` : `失败：${item.error || "?"}`;
        }
        setProbes(map);
        toast(
          out.ok ? "ok" : "err",
          `测了 ${out.tested} 个槽位，通 ${out.passed} 个，出口 IP ${out.unique_ips} 个互不相同`,
        );
      },
      "",
    );

  const rotateAll = () =>
    run("rotate", () => api.rotateNet(), "所有槽位已换节点（出口 IP 会变）");

  const resetAll = () => run("reset", () => api.resetNet(), "冷却已清空");

  const restart = () => run("restart", () => api.restartNet(), "代理内核已重启");

  return (
    <section className="panel">
      <h3>代理池</h3>
      <p className="muted small">
        镜像里自带 mihomo 内核。贴一条 Clash 订阅链接，它会被展开成若干个本地 HTTP 端口，
        抓 JavDB 时轮流用不同出口 IP；某个 IP 被 403/429 就记账、冷却、换节点。
        不需要宿主机装任何东西，也不依赖外部代理池——换一台机器部署照样能用。
      </p>

      {error ? <p className="error">{error}</p> : null}
      {!data && !error ? <Spinner label="读取代理状态…" /> : null}

      {data && settings ? (
        <>
          <div className="rules">
            <div>
              内核{" "}
              <b>
                {core?.available
                  ? core.running
                    ? `运行中 · ${core.version || "mihomo"}`
                    : "已安装未启动"
                  : "镜像里没有 mihomo"}
              </b>
              {core?.running ? ` · pid ${core.pid} · 已运行 ${pretty(core.uptime)}` : ""}
              {core?.restarts ? ` · 重拉 ${core.restarts} 次` : ""}
            </div>
            <div className="muted small">
              订阅节点 <b>{data.provider.nodes || 0}</b> 个
              {data.provider.updated_at ? ` · 更新于 ${dateTime(data.provider.updated_at)}` : ""}
              {` · 槽位 ${data.pool.slots} 个（冷却 ${data.pool.cooling}）· 并发 ${data.pool.parallel}`}
              {data.settings.enabled ? "" : " · 开关是关的，抓取仍走直连"}
            </div>
            {core?.last_exit ? <div className="muted small">上次退出：{core.last_exit}</div> : null}
          </div>

          <div className="rating-form">
            <label className="check">
              <input
                type="checkbox"
                checked={settings.enabled}
                onChange={(event) => toggle(event.target.checked)}
              />
              启用代理池
            </label>
            <label className="grow">
              订阅链接
              <input
                type="text"
                placeholder="https://example.com/sub/xxxx?format=clash"
                value={url ?? ""}
                onChange={(event) => setUrl(event.target.value)}
                spellCheck={false}
              />
            </label>
            <button className="primary-btn" onClick={saveSub} disabled={busy === "sub"}>
              {busy === "sub" ? "保存中…" : "保存订阅"}
            </button>
            <button className="ghost-btn" onClick={restart} disabled={busy === "restart"}>
              {busy === "restart" ? "重启中…" : "重启内核"}
            </button>
          </div>

          <div className="rating-form">
            <label>
              槽位
              <input
                type="number"
                min={1}
                max={8}
                defaultValue={settings.slots}
                onBlur={(event) => saveNumbers({ "net.slots": Number(event.target.value) })}
              />
            </label>
            <label>
              并发
              <input
                type="number"
                min={1}
                max={8}
                defaultValue={settings.proxy_parallel}
                onBlur={(event) => saveNumbers({ "net.proxy_parallel": Number(event.target.value) })}
              />
            </label>
            <label>
              订阅刷新
              <input
                type="number"
                min={1}
                max={168}
                defaultValue={settings.sub_hours}
                onBlur={(event) => saveNumbers({ "net.sub_hours": Number(event.target.value) })}
              />
              小时
            </label>
            <label>
              冷却基数
              <input
                type="number"
                min={60}
                max={86400}
                step={60}
                defaultValue={settings.proxy_cooldown_sec}
                onBlur={(event) =>
                  saveNumbers({ "net.proxy_cooldown_sec": Number(event.target.value) })
                }
              />
              秒
            </label>
            <label>
              每分钟换节点
              <input
                type="number"
                min={1}
                max={120}
                defaultValue={settings.rotate_per_min}
                onBlur={(event) => saveNumbers({ "net.rotate_per_min": Number(event.target.value) })}
              />
            </label>
            <label className="check">
              <input
                type="checkbox"
                defaultChecked={settings.rotate_on_block}
                onChange={(event) => saveNumbers({ "net.rotate_on_block": event.target.checked })}
              />
              被封就自动换节点
            </label>
          </div>

          <div className="rating-form">
            <label className="grow">
              走代理的域名（逗号分隔，* 表示全部）
              <input
                type="text"
                defaultValue={settings.proxy_hosts}
                onBlur={(event) => saveNumbers({ "net.proxy_hosts": event.target.value })}
              />
            </label>
            <label className="grow">
              节点过滤（mihomo filter 正则，留空 = 全要）
              <input
                type="text"
                placeholder="HK|TW|JP|SG"
                defaultValue={settings.node_filter}
                onBlur={(event) => saveNumbers({ "net.node_filter": event.target.value })}
              />
            </label>
            <label className="grow">
              外部代理（一行一条，http:// 或 socks5://，可留空）
              <input
                type="text"
                defaultValue={settings.extra_proxies}
                onBlur={(event) => saveNumbers({ "net.extra_proxies": event.target.value })}
              />
            </label>
          </div>

          <div className="rules">
            <div className="muted small">
              槽位状态（点「测出口」会顺带把 IP 写回来）：
            </div>
            <table className="net-table">
              <thead>
                <tr>
                  <th>槽位</th>
                  <th>节点</th>
                  <th>出口 IP</th>
                  <th>失败</th>
                  <th>冷却</th>
                  <th>最近</th>
                </tr>
              </thead>
              <tbody>
                {data.slots.map((row) => (
                  <tr key={row.slot}>
                    <td>
                      <code>{row.slot}</code>
                      {row.port ? <span className="muted small"> :{row.port}</span> : null}
                    </td>
                    <td className="ellipsis" title={row.node}>
                      {row.node || "—"}
                    </td>
                    <td>
                      {probes[row.slot] ? (
                        <span className={probes[row.slot].startsWith("失败") ? "error" : ""}>
                          {probes[row.slot]}
                        </span>
                      ) : row.ip ? (
                        <code>{row.ip}</code>
                      ) : (
                        "—"
                      )}
                    </td>
                    <td>{row.fails || ""}</td>
                    <td>{row.cooldown ? pretty(row.cooldown) : ""}</td>
                    <td className="muted small">
                      {row.last_code ? `${row.last_code}` : ""}
                      {row.last_ms ? ` · ${row.last_ms}ms` : ""}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
            <div className="rating-form">
              <button className="primary-btn" onClick={test} disabled={busy === "test"}>
                {busy === "test" ? "测试中…" : "测出口"}
              </button>
              <button className="ghost-btn" onClick={rotateAll} disabled={busy === "rotate"}>
                {busy === "rotate" ? "换节点中…" : "全部换节点"}
              </button>
              <button className="ghost-btn" onClick={resetAll} disabled={busy === "reset"}>
                清冷却
              </button>
            </div>
          </div>

          {data.log.length > 0 ? (
            <details className="net-log">
              <summary className="muted small">内核日志（最近 {data.log.length} 行）</summary>
              <pre>{data.log.join("\n")}</pre>
            </details>
          ) : null}

          <p className="muted small">
            详情页可以直连猛刷，真正被打的是 <code>/search</code>（一个 IP 连打五次左右就 403，二十分钟都缓不过来）。
            所以后台补评分时会先用「已经有详情页链接」的番号，剩下的才靠槽位轮换去搜。
          </p>
        </>
      ) : null}
    </section>
  );
}

// 项目自带代理池：贴一条 Clash 订阅，镜像里的 mihomo 把它展开成 N 个本地 HTTP
// 槽位，抓 JavDB 时按槽位分流。关掉开关就退回 22a 的行为（全直连）。
import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../../api";
import { dateTime } from "../../format";
import type { NetNode, NetNodeList, NetStatus } from "../../types";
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
  const [nodes, setNodes] = useState<NetNodeList | null>(null);
  const [nodeBusy, setNodeBusy] = useState("");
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

  const loadNodes = useCallback(() => {
    api
      .netNodes("blocked", 60)
      .then(setNodes)
      .catch(() => undefined);
  }, []);

  useEffect(() => {
    load();
    loadNodes();
    timer.current = window.setInterval(() => {
      load(true);
      loadNodes();
    }, 8000);
    return () => {
      if (timer.current) window.clearInterval(timer.current);
    };
  }, [load, loadNodes]);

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

  const sweep = async () => {
    setNodeBusy("sweep");
    try {
      const out = await api.sweepNet();
      if (!out.ok) {
        toast("err", out.reason || "测活没跑起来");
      } else {
        toast(
          out.slow + out.dead > 0 ? "err" : "ok",
          `测了 ${out.tested} 个节点：通 ${out.ok_count}、太慢 ${out.slow}、不通 ${out.dead}；黑名单累计 ${out.blocked}`,
        );
      }
      load(true);
      loadNodes();
    } catch (err) {
      toast("err", (err as Error).message);
    } finally {
      setNodeBusy("");
    }
  };

  const unblock = async (nodes: string[], label: string) => {
    setNodeBusy(label);
    try {
      const out = await api.unblockNodes(nodes);
      toast("ok", `解封 ${out.unblocked} 个节点`);
      load(true);
      loadNodes();
    } catch (err) {
      toast("err", (err as Error).message);
    } finally {
      setNodeBusy("");
    }
  };

  const prune = async () => {
    setNodeBusy("prune");
    try {
      const out = await api.pruneNet();
      if (!out.ok) {
        toast("err", out.reason || "清理没做成");
        return;
      }
      toast(
        "ok",
        out.removed
          ? `清掉 ${out.removed} 个已经不在订阅里的节点（保留 ${out.kept} 个）`
          : `没有失效节点（订阅里 ${out.kept} 个）`,
      );
      load(true);
      loadNodes();
    } catch (err) {
      toast("err", (err as Error).message);
    } finally {
      setNodeBusy("");
    }
  };

  return (
    <section className="panel">
      <h3>代理池</h3>
      <p className="muted small">
        镜像里自带 mihomo 内核。贴一条 Clash 订阅链接，它会被展开成若干个本地 HTTP 端口，
        抓 JavDB 时轮流用不同出口 IP；某个 IP 被 403/429 就记账、冷却、换节点。
        不需要宿主机装任何东西，也不依赖外部代理池——换一台机器部署照样能用。
        订阅里的节点会定期测活，连不上或太慢的直接进拉黑名单，之后不再选到它们。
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
              {nodes ? ` · 已测 ${nodes.stats.total}（活 ${nodes.stats.alive} / 太慢 ${nodes.stats.slow} / 黑名单 ${nodes.stats.blocked}）` : ""}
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
            <label>
              太慢的界线
              <input
                type="number"
                min={200}
                max={60000}
                step={100}
                defaultValue={settings.max_delay_ms}
                onBlur={(event) => saveNumbers({ "net.max_delay_ms": Number(event.target.value) })}
              />
              毫秒
            </label>
            <label>
              每轮测活
              <input
                type="number"
                min={1}
                max={2000}
                defaultValue={settings.sweep_limit}
                onBlur={(event) => saveNumbers({ "net.sweep_limit": Number(event.target.value) })}
              />
              个节点
            </label>
            <label>
              测活并发
              <input
                type="number"
                min={1}
                max={64}
                defaultValue={settings.sweep_parallel}
                onBlur={(event) => saveNumbers({ "net.sweep_parallel": Number(event.target.value) })}
              />
            </label>
            <label>
              自动测活间隔
              <input
                type="number"
                min={1}
                max={168}
                defaultValue={settings.sweep_hours}
                onBlur={(event) => saveNumbers({ "net.sweep_hours": Number(event.target.value) })}
              />
              小时
            </label>
            <label>
              拉黑后多久复检
              <input
                type="number"
                min={1}
                max={720}
                defaultValue={settings.unblock_hours}
                onBlur={(event) => saveNumbers({ "net.unblock_hours": Number(event.target.value) })}
              />
              小时
            </label>
            <label>
              清理失效节点
              <input
                type="number"
                min={0}
                max={720}
                defaultValue={settings.prune_hours}
                onBlur={(event) => saveNumbers({ "net.prune_hours": Number(event.target.value) })}
              />
              小时一次（0 = 不清理）
            </label>
            <label className="check">
              <input
                type="checkbox"
                defaultChecked={settings.sweep_auto}
                onChange={(event) => saveNumbers({ "net.sweep_auto": event.target.checked })}
              />
              后台自动测活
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
              <button className="ghost-btn" onClick={sweep} disabled={nodeBusy === "sweep"}>
                {nodeBusy === "sweep" ? "测活中…" : "测活节点"}
              </button>
              <button className="ghost-btn" onClick={resetAll} disabled={busy === "reset"}>
                清冷却
              </button>
            </div>
          </div>

          <div className="rules">
            <div className="muted small">
              拉黑名单（测活不通或超过 <b>{nodes?.max_delay ?? settings.max_delay_ms}</b> ms 的节点会被跳过，
              不再参与选路）：
              {nodes && nodes.stats.blocked > 0 ? ` 共 ${nodes.stats.blocked} 个` : ""}
            </div>
            {nodes && nodes.items.length > 0 ? (
              <table className="net-table">
                <thead>
                  <tr>
                    <th>节点</th>
                    <th>延迟</th>
                    <th>原因</th>
                    <th>测于</th>
                    <th />
                  </tr>
                </thead>
                <tbody>
                  {nodes.items.map((row: NetNode) => (
                    <tr key={row.node}>
                      <td className="ellipsis" title={row.node}>
                        {row.node}
                      </td>
                      <td>{row.delay_ms ? `${row.delay_ms}ms` : "—"}</td>
                      <td className="ellipsis" title={row.blocked_reason}>
                        {row.blocked_reason || "—"}
                      </td>
                      <td className="muted small">{row.tested_at ? dateTime(row.tested_at) : "—"}</td>
                      <td>
                        <button
                          className="ghost-btn tiny"
                          onClick={() => unblock([row.node], row.node)}
                          disabled={nodeBusy === row.node}
                        >
                          解封
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            ) : (
              <div className="muted small">还没有被拉黑的节点。</div>
            )}
            <div className="rating-form">
              <button
                className="ghost-btn"
                onClick={() => unblock([], "all")}
                disabled={nodeBusy === "all" || !nodes || nodes.stats.blocked === 0}
              >
                {nodeBusy === "all" ? "解封中…" : "全部解封"}
              </button>
              <button
                className="ghost-btn"
                onClick={prune}
                disabled={nodeBusy === "prune"}
                title="把已经不在订阅里的节点从表里删掉；订阅突然变少时不会动手"
              >
                {nodeBusy === "prune" ? "清理中…" : "清理失效节点"}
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

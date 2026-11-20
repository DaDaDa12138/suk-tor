// 重复番号面板：多版本番号总览与「同一个文件发了两遍」的统计。
import { useEffect, useState } from "react";
import { api } from "../../api";
import { bytes } from "../../format";
import type { DuplicateList } from "../../types";
import { Spinner } from "../../ui";

/** 重复番号总览：多版本番号、以及「同一个文件发了两遍」的行数。 */
export function DuplicatesPanel() {
  const [data, setData] = useState<DuplicateList | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    let alive = true;
    api
      .duplicates(8)
      .then((res) => {
        if (alive) setData(res);
      })
      .catch((err: Error) => {
        if (alive) setError(err.message);
      });
    return () => {
      alive = false;
    };
  }, []);

  const summary = data?.summary;

  return (
    <section className="panel">
      <h3>重复番号</h3>
      <p className="muted small">
        一个番号常有 4K / 1080p / 中字几个真不同版本，这是应该的；但两个站把<b>同一个文件</b>各发一遍时，
        体积差不到 1%，封面和译文都不必存两份。
      </p>

      {error ? <p className="error">{error}</p> : null}
      {!summary && !error ? <Spinner label="统计中…" /> : null}

      {summary ? (
        <>
          <div className="rules">
            <div>
              <b>{summary.codes}</b> 个番号有多个版本，共 <b>{summary.rows}</b> 条种子，其中{" "}
              <b>{summary.same_file_rows}</b> 条与别的行是<b>同一份文件</b>（按体积桶认出来的）
            </div>
          </div>

          {data && data.items.length > 0 ? (
            <div className="rules">
              {data.items.map((row) => (
                <div key={row.code_key} className="rule dup-row">
                  <div className="dup-head">
                    <b>{row.code ?? row.code_key}</b>
                    <span className="muted small">
                      {row.rows} 条 · {row.payloads} 份文件
                    </span>
                  </div>
                  <div className="muted small">
                    {bytes(row.bytes)} · 最多 ▲ {row.seeders}
                    {row.rows > row.payloads ? ` · 其中 ${row.rows - row.payloads} 条重复` : ""}
                  </div>
                </div>
              ))}
            </div>
          ) : null}

          <p className="muted small">
            同一份文件的封面已经合成一份（硬链接，`/covers/…` 的 URL 全部照旧）；抓新封面时会先看兄弟行有没有现成的，
            有就直接复用，不再重复下载。
          </p>
        </>
      ) : null}
    </section>
  );
}

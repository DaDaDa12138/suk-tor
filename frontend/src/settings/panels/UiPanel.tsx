// 界面面板：默认遮罩封面与每页数量。
import type { Form } from "../types";

export function UiPanel({
  form,
  set,
}: {
  form: Form;
  set: <K extends keyof Form>(key: K, value: Form[K]) => void;
}) {
  return (
    <section className="panel">
      <header className="panel-head">
        <div>
          <h2>界面</h2>
          <p className="muted small">默认遮罩封面，适合公共场合打开。</p>
        </div>
      </header>

      <label className="check">
        <input
          type="checkbox"
          checked={form.blur}
          onChange={(event) => set("blur", event.target.checked)}
        />
        默认模糊封面
      </label>

      <div className="form-grid">
        <label>
          <span>每页数量</span>
          <input
            type="number"
            min={12}
            max={200}
            value={form.pageSize}
            onChange={(event) => set("pageSize", Number(event.target.value))}
          />
        </label>
      </div>
    </section>
  );
}

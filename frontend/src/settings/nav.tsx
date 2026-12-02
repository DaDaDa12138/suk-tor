// 设置页顶部的分节目录：按滚动位置高亮，点一下跳到对应面板。
import { useEffect, useRef, useState } from "react";

/** 设置页的目录：11 个面板、一万多像素长，没有跳转只能靠滚。 */
export function SettingsNav() {
  const els = useRef<HTMLElement[]>([]);
  const [titles, setTitles] = useState<string[]>([]);
  const [active, setActive] = useState(0);

  useEffect(() => {
    const panels = Array.from(document.querySelectorAll<HTMLElement>("section.panel"));
    els.current = panels;
    setTitles(
      panels.map(
        (panel, index) => panel.querySelector("h2, h3")?.textContent?.trim() || `第 ${index + 1} 节`,
      ),
    );
    const onScroll = () => {
      let current = 0;
      els.current.forEach((panel, index) => {
        // 目录本身 46px 高 + 顶栏 56px，命中线要留出这段，否则刚跳过去高亮还停在上一个
        if (panel.getBoundingClientRect().top <= 200) current = index;
      });
      setActive(current);
    };
    onScroll();
    window.addEventListener("scroll", onScroll, { passive: true });
    return () => window.removeEventListener("scroll", onScroll);
  }, []);

  if (titles.length < 3) return null;
  return (
    <nav className="settings-nav" aria-label="设置分节">
      {titles.map((title, index) => (
        <button
          key={`${index}-${title}`}
          className={`cat-chip${index === active ? " active" : ""}`}
          aria-current={index === active ? "true" : undefined}
          onClick={() => els.current[index]?.scrollIntoView({ behavior: "smooth", block: "start" })}
          title={title}
        >
          {title}
        </button>
      ))}
    </nav>
  );
}

import { useEffect, useRef, useState, type PointerEvent, type ReactNode } from "react";

type Bounds = { left: number; top: number; width: number; height: number };
type Gesture = { id: number; x: number; y: number; start: Bounds; resizing: boolean };

function clamp(value: number, min: number, max: number) {
  return Math.max(min, Math.min(value, max));
}

// 浏览器缩小或旋转时，把窗口和拖动把手一起留在可见区域。
function fit(bounds: Bounds): Bounds {
  const vw = document.documentElement.clientWidth;
  const vh = window.innerHeight;
  const width = clamp(bounds.width, Math.min(300, vw), vw);
  const height = clamp(bounds.height, Math.min(320, vh), vh);
  return { width, height, left: clamp(bounds.left, 0, vw - width), top: clamp(bounds.top, 0, vh - height) };
}

export default function AssistantWindow({ children }: { children: ReactNode }) {
  const [bounds, setBounds] = useState<Bounds | null>(null);
  const gesture = useRef<Gesture | null>(null);

  useEffect(() => {
    const adjust = () => setBounds(previous => previous && fit(previous));
    const dock = () => setBounds(null);
    window.addEventListener("shop:checkout", dock);
    window.addEventListener("resize", adjust);
    return () => { window.removeEventListener("resize", adjust); window.removeEventListener("shop:checkout", dock); };
  }, []);

  function begin(event: PointerEvent<HTMLDivElement>) {
    if (!event.isPrimary || event.button !== 0 || !(event.target instanceof Element)) return;
    const resizing = !!event.target.closest(".assistant-resize");
    if (!resizing && (!event.target.closest(".assistant-heading") || event.target.closest("button"))) return;
    const start = fit(event.currentTarget.getBoundingClientRect());
    gesture.current = { id: event.pointerId, x: event.clientX, y: event.clientY, start, resizing };
    event.currentTarget.setPointerCapture(event.pointerId);
  }

  function move(event: PointerEvent<HTMLDivElement>) {
    const active = gesture.current;
    if (!active || active.id !== event.pointerId) return;
    const dx = event.clientX - active.x;
    const dy = event.clientY - active.y;
    if (!dx && !dy && !bounds) return;
    const { start } = active;
    if (active.resizing) {
      // 默认停靠在右侧，拖左下角时固定右上角，向左即可加宽窗口。
      const right = start.left + start.width;
      const left = clamp(start.left + dx, 0, right - Math.min(300, start.width));
      const height = clamp(start.height + dy, Math.min(320, start.height), window.innerHeight - start.top);
      setBounds(fit({ left, top: start.top, width: right - left, height }));
    } else {
      setBounds(fit({ ...start, left: start.left + dx, top: start.top + dy }));
    }
  }

  return <div className={`assistant-container${bounds ? " floating" : ""}`} style={bounds ?? undefined}
    onPointerDown={begin} onPointerMove={move}
    onLostPointerCapture={event => { if (gesture.current?.id === event.pointerId) gesture.current = null; }}>
    {children}
    <span className="assistant-resize" title="拖动调整窗口大小" aria-hidden="true" />
    {bounds && <button className="assistant-dock" onClick={() => setBounds(null)}>恢复停靠</button>}
  </div>;
}

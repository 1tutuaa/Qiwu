import { useEffect, useState } from "react";
import { shop, dateTime, type SessionSummary } from "./client";

export default function SessionHistory({ current, select, close }: {
  current: string; select: (id: string) => void; close: () => void;
}) {
  const [items, setItems] = useState<SessionSummary[] | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    let active = true;
    shop.sessions().then(data => { if (active) setItems(data.sessions); })
      .catch(() => { if (active) setError("暂时无法读取历史，请稍后重试。"); });
    return () => { active = false; };
  }, []);
  return <section className="session-history" aria-label="历史对话列表" onKeyDown={e => { if (e.key === "Escape") close(); }}>
    <div className="history-title"><strong>历史对话</strong><button onClick={close}>收起</button></div>
    {error ? <p role="alert">{error}</p> : items === null ? <p>正在读取…</p> : !items.length ? <p>还没有聊过的对话。</p> :
      items.map(item => <button className="history-entry" key={item.id} aria-current={item.id === current || undefined}
        onClick={() => select(item.id)}>
        <span>{item.title}</span><small>{dateTime(item.updatedAt)}{item.id === current ? " · 当前对话" : ""}</small>
      </button>)}
  </section>;
}

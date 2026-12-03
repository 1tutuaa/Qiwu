import { useEffect, useRef, useState } from "react";
import Icon from "../components/Icon";
import { shop } from "./client";
import type { ChatMessage, Evidence, PendingAction, StreamEvent, Product } from "./client";
import BagSummary from "./BagSummary";
import type { ShoppingBag } from "./useShoppingBag";
import SessionHistory from "./SessionHistory";
import { ActionAttachment, ProductAttachment } from "./AssistantCards";
const TOOL_NAMES: Record<string, string> = {
  search_agent: "查找并比较商品",
  trade_agent: "核对订单与确认内容",
  get_product_detail: "核对商品规格",
  list_my_orders: "查询我的订单",
  product_search_tool: "查找商品",
  get_order: "查看订单详情",
  get_order_timeline: "核对交易记录",
  get_cancel_preview: "检查取消条件",
  search_shopping_knowledge: "检索购物指南",
  prepare_cart_order: "核对购物袋并准备确认单",
  prepare_order: "生成订单确认单",
  prepare_cancel: "整理取消确认卡",
};

/** 每个登录用户独立会话；消息从原生 checkpoint 恢复，确认卡从业务表恢复。 */
interface Props {
  bag: ShoppingBag;
  checkout: () => void;
  userId: string | number;
  onChanged: () => void;
  onAdd: (product: Product) => void;
}
export default function Assistant(props: Props) {
  const { userId } = props;
  const [session, setSession] = useState(
    () =>
      localStorage.getItem(`shop_session_${userId}`) || crypto.randomUUID(),
  );
  useEffect(() => {
    localStorage.setItem(`shop_session_${userId}`, session);
  }, [userId, session]);
  // 切换窗口时卸载上个窗口的流、草稿与未完成的读取，迟到的结果不会覆盖新会话。
  return <SessionChat key={session} {...props} session={session} select={setSession} />;
}

function SessionChat({ session, select, onChanged, onAdd, bag, checkout }: Props & {session: string; select: (id: string) => void}) {
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [showHistory, setShowHistory] = useState(false);
  const [loading, setLoading] = useState(true);
  const [resumable, setResumable] = useState(false);
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [health, setHealth] = useState("正在连接");
  const [progress, setProgress] = useState("正在为你处理…");
  const [liveSteps, setLiveSteps] = useState<{ id: string; tool: string; status: string }[]>([]);
  const streamController = useRef<AbortController | null>(null);
  const [liveProducts, setLiveProducts] = useState<Product[]>([]);
  const [liveCards, setLiveCards] = useState<PendingAction[]>([]);
  const liveSources = useRef<Evidence[]>([]);
  const scroll = useRef<HTMLDivElement>(null);
  const mounted = useRef(true);
  const locked = useRef(false);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      streamController.current?.abort();
    };
  }, []);
  useEffect(() => {
    let active = true;
    shop
      .session(session)
      .then((data) => {
        if (active) {
          setMessages(data.messages);
          setResumable(data.resumable);
        }
      })
      .catch((e) => {
        if (active) setError(e.message);
      }).finally(() => { if (active) setLoading(false); });
    fetch("/shop-agent/health")
      .then((r) => r.json())
      .then((h) => {
        if (active)
          setHealth(h.model_configured ? "在线 · 随时帮忙" : "等待模型配置");
      })
      .catch(() => {
        if (active) setHealth("助手暂未连接");
      });
    return () => {
      active = false;
    };
  }, [session]);
  useEffect(() => {
    scroll.current?.scrollTo({
      top: scroll.current.scrollHeight,
      behavior: "smooth",
    });
  }, [messages, liveCards, liveProducts, busy, liveSteps]);
  function receive(event: StreamEvent) {
    if (!mounted.current) return;
    if (event.event === "status") setProgress("已连接，正在等待处理…");
    if (event.event === "message_start") setProgress("正在组织回答…");
    if (event.event === "products") setLiveProducts(old =>
      [...new Map([...old, ...event.data].map(p => [p.skuId, p])).values()]);
    if (event.event === "sources") {
      liveSources.current = [...new Map([...liveSources.current, ...event.data].map(item => [item.id, item])).values()];
    }
    if (event.event === "token") {
      setProgress("正在回答…");
      setMessages(old => {
        const index = old.findIndex(m => m.id === event.data.id);
        if (index < 0) return [...old, { id: event.data.id, role: "assistant", text: event.data.text, sources: liveSources.current }];
        return old.map((m, i) => i === index ? { ...m, text: m.text + event.data.text } : m);
      });
    }
    if (event.event === "tool_start" || event.event === "tool_end") {
      const item = { ...event.data, status: event.event === "tool_start" ? "running" : event.data.status || "ok" };
      setLiveSteps(old => [...old.filter(s => s.id !== item.id), item]);
      setProgress(item.status === "running" ? `正在${TOOL_NAMES[item.tool] || "查询购物信息"}…` : "查询已返回，正在继续处理…");
    }
    if (event.event === "action") {
      bag.accept(event.data);
      setLiveCards(old => [...old.filter(c => c.id !== event.data.id), event.data]);
    }
  }
  // 同一窗口内串行提交，避免“上一轮还没结束，下一轮覆盖会话”的学习陷阱。
  async function send(value = input) {
    if (!value.trim() || locked.current || resumable || loading) return;
    locked.current = true;
    setShowHistory(false);
    setBusy(true);
    setError("");
    setLiveSteps([]);
    setLiveProducts([]);
    setLiveCards([]);
    setProgress("正在连接助手…");
    liveSources.current = [];
    const controller = new AbortController();
    streamController.current = controller;
    setInput("");
    setMessages((old) => [...old, { role: "user", text: value }]);
    try {
      const result = await shop.chatStream(session, value, bag.snapshot(), receive, controller.signal);
      if (!mounted.current) return;
      setMessages(result.messages);
      setResumable(result.resumable);
    } catch (e) {
      if (mounted.current) {
        setError(e instanceof Error ? e.message : "回复暂未完成");
        setInput(value);
        await refreshSession();
      }
    } finally {
      streamController.current = null;
      setLiveSteps([]);
      setLiveProducts([]);
      setLiveCards([]);
      locked.current = false;
      if (mounted.current) setBusy(false);
    }
  }
  async function refreshSession() {
    try {
      const data = await shop.session(session);
      if (!mounted.current) return;
      setMessages(data.messages);
      setResumable(data.resumable);
    } catch {
      // 离线时保留当前内容；重新打开页面会再次从服务端恢复。
    }
  }
  async function resume() {
    if (locked.current) return;
    locked.current = true;
    setShowHistory(false);
    setBusy(true);
    setError("");
    setLiveSteps([]);
    setLiveProducts([]);
    setLiveCards([]);
    setProgress("正在继续上次回答…");
    liveSources.current = [];
    const controller = new AbortController();
    streamController.current = controller;
    try {
      const result = await shop.resumeStream(session, receive, controller.signal);
      if (!mounted.current) return;
      setMessages(result.messages);
      setResumable(result.resumable);
      setInput("");
    } catch (e) {
      if (mounted.current) setError(e instanceof Error ? e.message : "恢复暂未完成");
      await refreshSession();
    } finally {
      streamController.current = null;
      setLiveSteps([]);
      setLiveProducts([]);
      setLiveCards([]);
      locked.current = false;
      if (mounted.current) setBusy(false);
    }
  }
  async function decide(card: PendingAction, approved: boolean) {
    if (locked.current) return;
    locked.current = true;
    setShowHistory(false);
    setBusy(true);
    setError("");
    setProgress("正在确认操作结果…");
    try {
      const result = await shop.decision(card.id, approved, bag.snapshot()?.revision);
      bag.accept(result);
      if (!mounted.current) return;
      setMessages(old => old.map(m => m.actions?.some(a => a.id === card.id)
        ? { ...m, actions: m.actions.map(a => a.id === card.id ? result : a) } : m));
      // 决策接口已拿到 Java 回执即可刷新订单列表，不必等聊天历史再读取一次。
      if (approved && result.status === "DONE") onChanged();
      await refreshSession();
    } catch (e) {
      if (mounted.current) {
        setError(e instanceof Error ? e.message : "操作结果待确认");
        await refreshSession();
      }
    } finally {
      locked.current = false;
      if (mounted.current) setBusy(false);
    }
  }
  // 流式阶段只拼接本轮刚产生的附件。done/刷新后则全部使用服务端的逐消息归属。
  const displayed = [...messages];
  if (busy && (liveProducts.length || liveCards.length)) {
    const last = displayed[displayed.length - 1];
    const reply: ChatMessage = last?.role === "assistant" ? { ...displayed.pop()! } : { role: "assistant", text: "" };
    reply.products = [...new Map([...(reply.products || []), ...liveProducts].map(p => [p.skuId, p])).values()];
    const previous = new Set(displayed.flatMap(m => (m.actions || []).map(a => a.id)));
    reply.actions = [...new Map([...(reply.actions || []), ...liveCards].filter(a => !previous.has(a.id)).map(a => [a.id, a])).values()];
    displayed.push(reply);
  }
  const lastUser = displayed.reduce((last, m, i) => m.role === "user" ? i : last, -1);
  return (
    <aside className="assistant-panel" aria-label="栖物智能导购">
      <header className="assistant-heading" title="拖动标题栏移动窗口">
        <span className="ai-avatar">
          <Icon name="spark" size={23} />
        </span>
        <div>
          <h2>栖物导购</h2>
          <span>
            <i />
            {health}
          </span>
        </div>
        <button className="icon-only history-button" title="历史对话" aria-label="历史对话" aria-expanded={showHistory}
          disabled={busy} onClick={() => setShowHistory(v => !v)}><Icon name="clock" /></button>
        <button
          className="icon-only"
          title="开启新对话"
          aria-label="开启新对话"
          disabled={busy}
          onClick={() => select(crypto.randomUUID())}
        >
          <Icon name="plus" />
        </button>
      </header>
      {showHistory && <SessionHistory current={session} close={() => setShowHistory(false)}
        select={id => { setShowHistory(false); select(id); }} />}
      <div className="assistant-scroll" ref={scroll}>
        {loading && <p className="subtle" role="status">正在读取对话…</p>}
        {!loading && !messages.length && (
          <div className="assistant-welcome">
            <div className="welcome-orbit">
              <Icon name="spark" size={32} />
            </div>
            <h3>说说你需要什么帮助</h3>
            <p>
              帮你挑选好物、比较规格，
              <br />
              从选购到下单，都有据可查。
            </p>
            <div className="suggestions">
              {[
                "帮我找 20 港元以内的方包",
                "帮我查一下我的购物订单",
                "订单没付款能取消吗？",
              ].map((s) => (
                <button key={s} disabled={busy} onClick={() => void send(s)}>
                  {s}
                  <Icon name="arrow-right" size={14} />
                </button>
              ))}
            </div>
          </div>
        )}
        {displayed.map((m, i) => (
          <article key={m.id || i} className={`chat-message ${m.role}`}>
            <div className="message-by">
              {m.role === "user" ? "你" : "栖物导购"}
            </div>
            {!!m.steps?.length && (
              <div className="tool-steps">
                {m.steps.map((s, j) => (
                  <span key={j}>
                    <Icon
                      name={s.status === "ok" ? "check" : "info"}
                      size={12}
                    />
                    {TOOL_NAMES[s.tool] || "查询购物信息"}
                  </span>
                ))}
              </div>
            )}
            {!!m.text && <div className="message-text">
              <MessageText text={m.text} />
            </div>}
            {!!m.sources?.length && (
              <details className="sources">
                <summary>查看依据 · {m.sources.length} 条</summary>
                {m.sources.map((s) => (
                  <div key={s.id}>
                    <strong>
                      {s.title} · {s.section}
                    </strong>
                    <small>{s.versions.join(" / ")}</small>
                    {s.source_type === "web" && /^https?:\/\//i.test(s.source) && (
                      <a href={s.source} target="_blank" rel="noopener noreferrer">查看网页原文</a>
                    )}
                    <p>{s.content}</p>
                  </div>
                ))}
              </details>
            )}
            {!!m.products?.length && <div className="chat-products" role="region" aria-label="推荐商品" tabIndex={0}>
              {m.products.map(p => <ProductAttachment key={p.skuId} product={p} add={onAdd} />)}
            </div>}
            {m.actions?.map(card => <ActionAttachment key={card.id} card={card} stale={card.kind === "order" && !!card.payload.cartRevision && card.payload.cartRevision !== bag.revision && card.status === "PENDING"} current={i > lastUser}
              busy={busy} decide={decide} />)}
          </article>
        ))}
        {busy && (
          <div role="status" aria-live="polite">
            {!!liveSteps.length && <div className="tool-steps">
              {liveSteps.map(step => <span key={step.id}>
                <Icon name={step.status === "ok" ? "check" : "info"} size={12} />
                {TOOL_NAMES[step.tool] || "查询购物信息"} · {step.status === "running" ? "进行中" : step.status === "ok" ? "已完成" : "未完成"}
              </span>)}
            </div>}
          <div className="thinking">
            <span />
            <span />
            <span /> {progress}
          </div>
          </div>
        )}
      </div>
      <div className="assistant-compose">
        <BagSummary bag={bag} checkout={checkout} />
        {resumable && (
          <div className="confirmation-card">
            <p>上次回答尚未完成，可以继续处理，或开启新对话。</p>
            <button className="primary" disabled={busy} onClick={() => void resume()}>
              继续上次回答
            </button>
          </div>
        )}
        {error && (
          <div className="inline-error" role="alert">
            {error}
          </div>
        )}
        <form
          onSubmit={(e) => {
            e.preventDefault();
            void send();
          }}
        >
          <textarea
            aria-label="告诉助手你的需求"
            placeholder="例如：30 港元以内的牛奶…"
            value={input}
            maxLength={3000}
            disabled={loading || busy || resumable}
            onChange={(e) => setInput(e.target.value)}
            onKeyDown={(e) => {
              if (
                e.key === "Enter" &&
                !e.shiftKey &&
                !e.nativeEvent.isComposing
              ) {
                e.preventDefault();
                void send();
              }
            }}
          />
          <button
            className="send-button"
            aria-label="发送消息"
            disabled={loading || busy || resumable || !input.trim()}
          >
            <Icon name="arrow-up" size={19} />
          </button>
        </form>
        <small>下单与取消前请核对确认，付款由你操作。</small>
      </div>
    </aside>
  );
}

/** 只把加粗、列表与换行转成 React 节点，不使用 innerHTML 执行模型返回的 HTML。 */
function MessageText({ text }: { text: string }) {
  return (
    <>
      {text.split("\n").map((line, index) => (
        <div key={index}>
          {line
            .replace(/^[-*] /, "• ")
            .split(/(\*\*[^*]+\*\*)/g)
            .map((part, i) =>
              part.startsWith("**") && part.endsWith("**") ? (
                <strong key={i}>{part.slice(2, -2)}</strong>
              ) : (
                part
              ),
            )}
          {!line && <br />}
        </div>
      ))}
    </>
  );
}

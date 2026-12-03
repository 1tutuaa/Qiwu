import { useEffect, useState } from "react";
import { shop, money, dateTime, type Order } from "./client";
export const STATUS: Record<string, string> = { PENDING_PAYMENT: "待付款", PAID: "已付款", CANCELLED: "已关闭", REFUNDED: "已退款" };

export default function Orders({ refresh, changed }: { refresh: number; changed: () => void }) {
  const [orders, setOrders] = useState<Order[]>([]), [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  useEffect(() => {
    let active = true;
    const load = () => shop.orders().then(data => { if (active) { setOrders(data); setError(""); } }).catch(e => { if (active) setError(e.message); }).finally(() => { if (active) setLoading(false); });
    void load(); const timer = setInterval(() => void load(), 5000);
    return () => { active = false; clearInterval(timer); };
  }, [refresh]);
  return <section><div className="section-title"><div><span className="kicker">YOUR ORDERS</span><h1>我的订单</h1></div><button className="secondary" onClick={changed}>刷新订单</button></div>
    {error && <p className="inline-error" role="alert">{error}</p>}
    {loading ? <div className="empty-state">正在读取订单…</div> : !orders.length ? <div className="empty-state">还没有订单，去发现一些日常好物吧。</div> : orders.map(o => <OrderCard key={o.orderId} order={o} changed={changed} />)}
  </section>;
}

function OrderCard({ order: o, changed }: { order: Order; changed: () => void }) {
  const [intent, setIntent] = useState<"pay" | "cancel" | "refund" | null>(null), [busy, setBusy] = useState(false), [error, setError] = useState("");
  const [timeline, setTimeline] = useState<Awaited<ReturnType<typeof shop.timeline>> | null>(null);
  async function execute() {
    if (busy || !intent) return; setBusy(true); setError("");
    try { await shop[intent](o.orderId); setIntent(null); setTimeline(null); changed(); }
    catch (e) { setError(e instanceof Error ? e.message : "结果待确认，请重试"); }
    finally { setBusy(false); }
  }
  return <article className="order-card">
    <div className="order-heading"><div><small>订单编号</small><strong>{o.orderId}</strong></div><span className={`status-tag ${o.status}`}>{STATUS[o.status] || o.status}</span></div>
    {o.items.map(i => <div className="order-item" key={i.skuId}><div><b>{i.title}</b><span>{i.specification} × {i.quantity}</span></div><strong>{money(i.priceCents * i.quantity, i.skuId)}</strong></div>)}
    <div className="order-meta"><p>收货地址：{o.address}</p><p>创建时间：{dateTime(o.createdAt)}</p>
      {o.status === "PENDING_PAYMENT" && <p>付款截止：{dateTime(o.expiresAt)}</p>}
      {o.status === "CANCELLED" && <p>{o.closeReason === "PAYMENT_TIMEOUT" ? "超时未付款，库存已释放" : "订单已取消，库存已释放"}</p>}
      {o.status === "PAID" && <p>付款时间：{dateTime(o.paidAt!)} · 演示余额支付</p>}
    </div>
    <div className="order-footer"><strong>合计 {money(o.totalCents, o.items[0]?.skuId)}</strong><div className="button-row">
      <button className="text-button" onClick={() => void shop.timeline(o.orderId).then(setTimeline).catch(e => setError(e.message))}>交易记录</button>
      {o.status === "PENDING_PAYMENT" && <><button className="secondary" disabled={busy} onClick={() => setIntent("cancel")}>取消订单</button><button className="primary" disabled={busy} onClick={() => setIntent("pay")}>余额付款</button></>}
      {o.status === "PAID" && <button className="secondary" disabled={busy} onClick={() => setIntent("refund")}>申请整单退款</button>}
    </div></div>
    {intent && (o.status === "PENDING_PAYMENT" || (intent === "refund" && o.status === "PAID")) && <div className="payment-confirm"><p>{intent === "pay" ? `将从演示钱包支付 ${money(o.totalCents, o.items[0]?.skuId)}，请核对商品与金额。` : intent === "refund" ? "确认将整单金额退回钱包并返还库存？" : "确认取消这张待付款订单并释放库存？"}</p><div className="button-row"><button className="primary" disabled={busy} onClick={() => void execute()}>{busy ? "正在处理…" : intent === "pay" ? `确认支付 ${money(o.totalCents, o.items[0]?.skuId)}` : intent === "refund" ? "确认退款" : "确认取消订单"}</button><button className="secondary" disabled={busy} onClick={() => setIntent(null)}>返回</button></div></div>}
    {error && <p className="inline-error" role="alert">{error}</p>}
    {timeline && <ol className="timeline">{timeline.map((e, i) => <li key={i}><b>{STATUS[e.toStatus] || e.toStatus}</b><span>{dateTime(e.createdAt)}</span></li>)}</ol>}
  </article>;
}

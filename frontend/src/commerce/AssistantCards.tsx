import { useEffect, useState } from "react";
import { money, dateTime, type Product, type PendingAction } from "./client";

export function ProductAttachment({ product: p, add }: {product: Product; add: (p: Product) => void}) {
  return <div className="chat-product">
    {/* 沿用服务端编号，不根据价格、推荐顺序或异步到达时间重新排序。 */}
    <div><strong>商品 {p.displayIndex} · {p.title}</strong><small>{p.specification}</small><b>{p.priceSource === "catalog" ? "参考价 " : ""}{money(p.priceCents, p.skuId)}</b></div>
    <button className="secondary" disabled={p.available === 0} onClick={() => add(p)}>加入购物袋</button>
  </div>;
}

export function ActionAttachment({ card, current, busy, decide, stale = false }: {
  stale?: boolean; card: PendingAction; current: boolean; busy: boolean; decide: (card: PendingAction, approved: boolean) => void;
}) {
  const deadline = card.expiresAt ?? (card.kind === "order" ? card.payload.expiresAt : undefined);
  const [, tick] = useState(0);
  useEffect(() => {
    if (card.status !== "PENDING" || !deadline || deadline <= Date.now()) return;
    const timer = window.setTimeout(() => tick(n => n + 1), deadline - Date.now() + 1);
    return () => window.clearTimeout(timer);
  }, [card.status, deadline]);
  const expired = card.status === "EXPIRED" || (card.status === "PENDING" && deadline != null && deadline <= Date.now());
  // 已发送但结果未知的卡仍可核对原请求，即使原报价已经到期。
  const retry = card.status === "RETRY";
  const actionable = retry || (card.status === "PENDING" && !expired && !stale);
  const status = stale ? "购物袋已更新" : expired ? (card.kind === "order" ? "报价已过期" : "已过期") : retry ? "结果待核对" :
    card.status === "PENDING" ? "待确认" : card.status === "DONE" ? (card.kind === "order" ? "已下单" : "订单已取消") :
    card.status === "REJECTED" ? "已放弃" : "已失效";
  return <details className="confirmation-card chat-action" open={current && actionable}>
    <summary><strong>{card.kind === "order" ? "购物订单确认单" : "取消订单确认单"}</strong>
      <span>{card.kind === "order" ? money(card.payload.totalCents, card.payload.items[0]?.skuId) + " · " : ""}{status}</span></summary>
    {card.kind === "order" ? <>
      {card.payload.items.map(i => <p key={i.skuId}>{i.title} · {i.specification}<br />{money(i.priceCents, i.skuId)} × {i.quantity}</p>)}
      <div className="draft-price">{money(card.payload.totalCents, card.payload.items[0]?.skuId)}<small>合计 · 包邮</small></div>
      <p>收货地址：{card.payload.address}<br />报价截止：{dateTime(card.payload.expiresAt)}</p>
    </> : <p>订单 {card.payload.orderId}<br />取消后释放预占库存。</p>}
    {actionable && <div className="confirmation-buttons">
      <button className="primary" disabled={busy} onClick={() => {
        if (!retry && deadline && deadline <= Date.now()) tick(n => n + 1); else decide(card, true);
      }}>{retry ? "重试并确认结果" : card.kind === "order" ? "确认下单" : "确认取消"}</button>
      <button className="secondary" disabled={busy || retry} onClick={() => decide(card, false)}>暂不操作</button>
    </div>}
  </details>;
}

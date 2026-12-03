import { useEffect, useRef, useState } from "react";
import { BizError } from "../api";
import { shop, money, dateTime, type Product, type Quote, type Order } from "./client";
import type { ShoppingBag } from "./useShoppingBag";
import ProductArt from "./ProductArt";

export type CartItem = { product: Product; quantity: number };
type Submission = { quote: Quote; sent: boolean };

/** 保存原报价。刷新或断网后仍按同一 quoteId 查询或重新提交。 */
export default function Checkout({ userId, bag, done }: {
  userId: string | number; bag: ShoppingBag; done: (order: Order) => void;
}) {
  const {rows: cart, change, card} = bag;
  const storageKey = `shop_checkout_hkd_${userId}`;
  const [legacy, setSubmission] = useState<Submission | null>(() => {
    try { return JSON.parse(localStorage.getItem(storageKey) || "null"); } catch { return null; }
  });
  const submission = legacy || (card && {quote: card.payload, sent: card.status === "RETRY"});
  const [address, setAddress] = useState(submission?.quote.address || "");
  const [busy, setBusy] = useState(false), [error, setError] = useState("");
  const locked = useRef(false);
  // 流中断后可能只在服务端生成了报价；进入结算页时重新读取同一版本。
  useEffect(() => {
    let active = true;
    if (!legacy && cart.length) shop.cartStatus(bag.revision).then(({action}) => {
      if (active && action) bag.accept(action);
    }).catch(e => { if (active) setError(e.message); });
    return () => { active = false; };
  }, [bag.revision]);
  function save(value: Submission | null) {
    if (value) localStorage.setItem(storageKey, JSON.stringify(value)); else localStorage.removeItem(storageKey);
    setSubmission(value);
  }
  async function quote() {
    if (locked.current || submission?.sent) return;
    locked.current = true; setBusy(true); setError("");
    try {
      const snapshot = bag.snapshot();
      if (!snapshot) throw new Error("请先核对购物袋，每单最多 20 种商品。");
      const session = localStorage.getItem(`shop_session_${userId}`);
      if (!session) throw new Error("会话正在加载，请稍后再试。");
      bag.accept(await shop.cartQuote(session, snapshot, address));
    } catch (e) { setError(e instanceof Error ? e.message : "报价暂不可用"); }
    finally { locked.current = false; setBusy(false); }
  }
  async function submit() {
    if (!submission || locked.current) return;
    locked.current = true; setBusy(true); setError("");
    const current = { ...submission, sent: true };
    try {
      if (card && !legacy) {
        const result = await shop.decision(card.id, true, bag.snapshot()?.revision);
        bag.accept(result);
        if (result.status === "DONE" && result.result) done(result.result);
        return;
      }
      save(current);
      // 回执查询有独立额度。查不到时仍使用原报价重发；绝不因限流另开订单。
      const saved = submission.sent ? await shop.receipt(current.quote) : null;
      const order = saved || await shop.place(current.quote); save(null); bag.clear(); done(order);
    }
    catch (e) {
      setError(e instanceof Error ? e.message : "结果待确认");
      // 已明确拒绝可以重新报价；网络/服务异常和身份变化保留原确认单查询结果。
      if (card && !legacy) {
        const latest = await shop.cartStatus(bag.revision).catch(() => null);
        if (latest?.action) bag.accept(latest.action);
      }
      if (legacy && e instanceof BizError && ["QUOTE_EXPIRED", "STOCK_OR_PRICE_CHANGED", "INVALID_REQUEST", "QUOTE_NOT_FOUND"].includes(e.code)) save({ ...current, sent: false });
    } finally { locked.current = false; setBusy(false); }
  }
  async function edit() {
    if (locked.current) return;
    locked.current = true; setBusy(true); setError("");
    try {
      if (card && !legacy) bag.accept(await shop.decision(card.id, false, bag.snapshot()?.revision));
      else save(null);
    } catch (e) { setError(e instanceof Error ? e.message : "修改失败，请重试"); }
    finally { locked.current = false; setBusy(false); }
  }
  return <section className="checkout-view">
    <div className="section-title"><div><span className="kicker">YOUR SELECTION</span><h1>购物袋</h1></div><span>{cart.length} 种好物</span></div>
    {!cart.length && !submission ? <div className="empty-state">购物袋还是空的，先去挑选喜欢的商品吧。</div> : <>
      <div className="cart-items">{cart.map(({ product: p, quantity }) => <article className="cart-row" key={p.skuId}>
        <ProductArt id={p.productId} /><div><h3>{p.title}</h3><p>{p.specification}</p><strong>{money(p.priceCents, p.skuId)}</strong></div>
        <label>数量<input aria-label={`${p.title}数量`} type="number" min="1" max="20" value={quantity} disabled={busy || !!submission} onChange={e => change(p.skuId, Math.min(20, Math.max(1, Number(e.target.value))))} /></label>
        <button className="text-button" disabled={busy || !!submission} onClick={() => change(p.skuId, 0)}>移除</button>
      </article>)}</div>
      {!submission && <div className="checkout-address"><label htmlFor="shipping-address">完整收货地址</label><textarea id="shipping-address" value={address} minLength={5} maxLength={240} placeholder="请填写省市区、街道及门牌号" onChange={e => setAddress(e.target.value)} disabled={busy} /><p className="subtle">核对商品与地址后，生成包含最新价格的确认单。</p><button className="primary" disabled={busy || !cart.length || address.trim().length < 5} onClick={() => void quote()}>{busy ? "正在计算…" : "生成订单确认单"}</button></div>}
      {submission && <div className="checkout-summary">
        <span className="kicker">核对订单</span><h2>把喜欢的好物带回家</h2>
        {submission.quote.items.map(i => <div className="summary-line" key={i.skuId}><span>{i.title} · {i.specification} × {i.quantity}</span><b>{money(i.priceCents * i.quantity, i.skuId)}</b></div>)}
        <p>配送至：{submission.quote.address}</p><div className="summary-line"><span>运费</span><span>包邮</span></div><div className="summary-total"><span>应付合计</span><b>{money(submission.quote.totalCents, submission.quote.items[0]?.skuId)}</b></div>
        <p className="subtle">报价有效至 {dateTime(submission.quote.expiresAt)}。确认下单后再付款。</p>
        {submission.sent && <p className="notice">已保留本次请求。请重试确认结果，系统会返回同一张订单。</p>}
        <div className="button-row"><button className="primary" disabled={busy} onClick={() => void submit()}>{busy ? "正在确认…" : submission.sent ? "重试确认下单结果" : "确认下单"}</button><button className="secondary" disabled={busy || submission.sent} onClick={() => void edit()}>修改商品或地址</button></div>
      </div>}
    </>}
    {error && <p className="inline-error" role="alert">{error}</p>}
  </section>;
}

import { useEffect, useState } from "react";
import { shop, type CartSnapshot, type PendingAction, type Product } from "./client";
import type { CartItem } from "./Checkout";

type Bag = { revision: string; rows: CartItem[] };
type OrderCard = Extract<PendingAction, {kind: "order"}>;

export function useShoppingBag(user: string | number, notify: (text: string) => void) {
  const key = `shop_bag_v2_${user}`;
  const legacyCheckout = () => !!localStorage.getItem(`shop_checkout_hkd_${user}`);
  function read(): Bag {
    const stored = localStorage.getItem(key);
    if (stored) return JSON.parse(stored);
    let rows: CartItem[] = [];
    try { rows = JSON.parse(localStorage.getItem(`shop_cart_hkd_${user}`) || "[]"); } catch { /* 旧缓存损坏时重新选购 */ }
    const bag = {revision: crypto.randomUUID(), rows};
    localStorage.setItem(key, JSON.stringify(bag));
    return bag;
  }
  const [bag, setBag] = useState(read);
  const [known, setKnown] = useState<OrderCard | null>(null);
  const card = known?.payload.cartRevision === bag.revision ? known : null;
  function replace(rows: CartItem[]) {
    const next = {revision: crypto.randomUUID(), rows};
    localStorage.setItem(key, JSON.stringify(next));
    setBag(next);
    setKnown(null);
  }
  function accept(action: PendingAction) {
    if (action.kind !== "order" || action.payload.cartRevision !== read().revision) return;
    if (action.status === "DONE") replace([]);
    else if (action.status === "REJECTED") replace(read().rows);
    else setKnown(action);
  }
  useEffect(() => {
    let listening = true;
    if (bag.rows.length && !legacyCheckout()) {
      shop.cartStatus(bag.revision).then(({action}) => {
        if (listening && action) accept(action);
      }).catch(() => { /* 后续报价仍按同一购物袋版本向服务端核对 */ });
    }
    const sync = (event: StorageEvent) => { if (event.key === key) setBag(read()); };
    window.addEventListener("storage", sync);
    return () => { listening = false; window.removeEventListener("storage", sync); };
  }, [key, bag.revision]);

  function editable() {
    if (card || legacyCheckout()) { notify("请先在购物袋中处理已有确认单。"); return false; }
    if (bag.revision !== read().revision) { setBag(read()); notify("购物袋已更新，请重新核对。"); return false; }
    return true;
  }
  function add(product: Product) {
    if (!editable()) return;
    const row = bag.rows.find(i => i.product.skuId === product.skuId);
    if (!row && bag.rows.length >= 20) { notify("每次最多结算 20 种商品。"); return; }
    if (row && row.quantity >= 20) { notify("同一规格最多购买 20 件。"); return; }
    replace(row ? bag.rows.map(i => i === row ? {...i, quantity: i.quantity + 1} : i) : [...bag.rows, {product, quantity: 1}]);
    notify(`已加入购物袋：${product.title}`);
  }
  function change(sku: string, qty: number) {
    if (!editable() || !Number.isInteger(qty) || qty < 0 || qty > 20) return;
    replace(qty === 0 ? bag.rows.filter(i => i.product.skuId !== sku)
      : bag.rows.map(i => i.product.skuId === sku ? {...i, quantity: qty} : i));
  }
  function snapshot(): CartSnapshot | null {
    const current = read();
    if (legacyCheckout() || current.rows.length > 20) return null;
    return {revision: current.revision, items: current.rows.map(i => ({skuId: i.product.skuId, quantity: i.quantity}))};
  }
  return { rows: bag.rows, revision: bag.revision, card, accept, snapshot, add, change,
    legacy: legacyCheckout(), clear: () => replace([]) };
}
export type ShoppingBag = ReturnType<typeof useShoppingBag>;


import type { ShoppingBag } from "./useShoppingBag";

export default function BagSummary({bag, checkout}: {bag: ShoppingBag; checkout: () => void}) {
  if (!bag.rows.length) return null;
  const count = bag.rows.reduce((n, row) => n + row.quantity, 0);
  return <div className="bag-summary"><details>
    <summary>购物袋 · {count} 件</summary>
    {bag.rows.map(({product, quantity}) => <div className="bag-line" key={product.skuId}>
      <span>{product.title}<small>{product.specification}</small></span>
      <input type="number" aria-label={product.title + "购物袋数量"} min={1} max={20} value={quantity}
        disabled={!!bag.card || bag.legacy} onChange={e => { if (e.target.value) bag.change(product.skuId, Math.max(1, Number(e.target.value))); }} />
      <button disabled={!!bag.card || bag.legacy} onClick={() => bag.change(product.skuId, 0)}>移除</button>
    </div>)}
  </details><button className="bag-checkout" onClick={checkout}>{bag.card || bag.legacy ? "查看确认单" : "去结算"}</button></div>;
}

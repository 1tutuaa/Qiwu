/** 来源快照不含商品图片，使用统一的货号标签。 */
export default function ProductArt({ id }: { id: string }) {
  return <svg viewBox="0 0 320 220" role="img" aria-label="商品货号" className="product-art">
    <rect x="60" y="52" width="200" height="116" rx="14" fill="#e8eee7" stroke="#b2c3b7" />
    <text x="160" y="101" textAnchor="middle" fill="#415b4a" fontSize="20">栖物商城</text>
    <text x="160" y="137" textAnchor="middle" fill="#415b4a" fontSize="15">{id}</text>
  </svg>;
}

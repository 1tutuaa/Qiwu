import { useEffect, useRef, useState } from "react";
import { shop, type Product } from "./client";

/** 条件变化时从第一页开始；旧请求晚到也不能覆盖新的条件，游标用于继续浏览整个集合。 */
export function useCatalog(query: string, category: string, refresh: number) {
  const [products, setProducts] = useState<Product[]>([]);
  const [cursor, setCursor] = useState<string | null>(null);
  const [loading, setLoading] = useState(true), [moreLoading, setMoreLoading] = useState(false), [error, setError] = useState("");
  const generation = useRef(0), moreBusy = useRef(false);
  useEffect(() => {
    const current = ++generation.current;
    setLoading(true); setCursor(null); setMoreLoading(false); moreBusy.current = false;
    const timer = setTimeout(() => void shop.search(query, category).then(page => {
      if (current === generation.current) {setProducts(page.products); setCursor(page.nextCursor); setError("");}
    }).catch(e => {if (current === generation.current) setError(e.message);})
      .finally(() => {if (current === generation.current) setLoading(false);}), 150);
    return () => {++generation.current; clearTimeout(timer);};
  }, [query, category, refresh]);
  async function loadMore() {
    if (!cursor || loading || moreBusy.current) return;
    const current = generation.current; moreBusy.current = true; setMoreLoading(true);
    try {
      const page = await shop.search(query, category, cursor);
      if (current === generation.current) {
        setProducts(old => [...new Map([...old, ...page.products].map(p => [p.skuId, p])).values()]);
        setCursor(page.nextCursor); setError("");
      }
    } catch (e) {if (current === generation.current) setError(e instanceof Error ? e.message : "加载失败，请重试");}
    finally {if (current === generation.current) {moreBusy.current = false; setMoreLoading(false);}}
  }
  return {products, loading, moreLoading, error, cursor, loadMore};
}

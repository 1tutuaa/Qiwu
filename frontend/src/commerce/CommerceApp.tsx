import { useEffect, useState } from "react";
import { api, getUserId, login, logout, register } from "../api";
import Icon from "../components/Icon";
import Assistant from "./Assistant";
import AssistantWindow from "./AssistantWindow";
import Checkout from "./Checkout";
import { useShoppingBag } from "./useShoppingBag";
import Orders from "./Orders";
import FlashSales from "./FlashSales";
import ProductArt from "./ProductArt";
import { useCatalog } from "./useCatalog";
import { shop, money, type Category, type Product } from "./client";
import "./commerce.css";

export default function CommerceApp() {
  const [user, setUser] = useState(getUserId());
  useEffect(() => { const reset = () => setUser(null); window.addEventListener("dash:logout", reset); return () => window.removeEventListener("dash:logout", reset); }, []);
  const [route, setRoute] = useState(location.hash);
  useEffect(() => {
    const sync = () => setRoute(location.hash);
    window.addEventListener("hashchange", sync);
    return () => window.removeEventListener("hashchange", sync);
  }, []);
  const detail = /^#\/products\/([A-Za-z0-9_-]{1,40})$/.exec(route);
  if (detail) return <ProductPage key={detail[1]} sku={detail[1]} loggedIn={user !== null} />;
  return user ? <Storefront key={user} user={user} /> : <Login onLogin={setUser} />;
}

function ProductPage({ sku, loggedIn }: { sku: string; loggedIn: boolean }) {
  const [product, setProduct] = useState<Product | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    let active = true;
    shop.detail(sku).then(item => { if (active) setProduct(item); })
      .catch(e => { if (active) setError(e instanceof Error ? e.message : "商品加载失败"); });
    return () => { active = false; };
  }, [sku]);
  return <main className="login-page">
    <div className="login-visual"><ProductArt id={product?.productId ?? sku} /></div>
    <section className="login-card">
      {error ? <p role="alert">{error}</p> : product ? <>
        <h1>{product.title}</h1><p>{product.specification}</p><p>{product.description}</p>
        <strong>{money(product.priceCents, product.skuId)}</strong>
      </> : <p role="status">正在读取商品…</p>}
      <a href="#/catalog">{loggedIn ? "返回商城" : "登录商城"}</a>
    </section>
  </main>;
}

function Login({ onLogin }: { onLogin: (id: string | number) => void }) {
  const [busy, setBusy] = useState(false), [error, setError] = useState("");
  const [username, setUsername] = useState(""), [password, setPassword] = useState("");
  const [registering, setRegistering] = useState(false);
  async function enter(event: React.FormEvent) {
    event.preventDefault(); setBusy(true); setError("");
    try {
      if (registering) await register(username, password);
      await login(username, password);
      const id = getUserId();
      if (id === null) throw new Error("登录未完成，请重试");
      onLogin(id);
    } catch (e) { setError(e instanceof Error ? e.message : "登录失败"); }
    finally { setBusy(false); }
  }
  return <main className="login-page">
    <div className="login-visual"><span className="brand">栖物 <small>QI WU</small></span>
      <div><span className="kicker">A LITTLE BETTER, EVERY DAY</span><h1>让日常，<br />住进喜欢里。</h1><p>从日常食品到个人护理，<br />挑选实用好物，也为生活留一点从容。</p></div>
      <ProductArt id="香港商品价格目录" /></div>
    <section className="login-card"><span className="kicker">WELCOME HOME</span>
      <h2>{registering ? "创建栖物账号" : "登录栖物"}</h2>
      <p>{registering ? "填写用户名和密码，创建你的账号。" : "登录后管理购物袋和订单。"}</p>
      <form className="account-form" onSubmit={event => void enter(event)}>
        <label>用户名<input name="username" autoComplete="username" value={username} required minLength={3} maxLength={32} pattern="[A-Za-z0-9_]{3,32}" placeholder="3 至 32 位字母、数字或下划线" onChange={e => setUsername(e.target.value)} /></label>
        <label>密码<input name="password" type="password" autoComplete={registering ? "new-password" : "current-password"} value={password} required minLength={registering ? 8 : undefined} placeholder={registering ? "至少 8 位" : "请输入密码"} onChange={e => setPassword(e.target.value)} /></label>
        <button className="primary" type="submit" disabled={busy}>{busy ? "正在处理…" : registering ? "注册并登录" : "登录"}<Icon name="arrow-right" size={16} /></button>
      </form>
      {error && <p className="inline-error" role="alert">{error}</p>}
      <button className="account-switch" type="button" disabled={busy} onClick={() => {setRegistering(!registering);setError("");}}>{registering ? "已有账号？返回登录" : "还没有账号？注册"}</button>
    </section>
  </main>;
}

function Storefront({ user }: { user: string | number }) {
  // 路由也覆盖购物袋：刷新或浏览器后退后，仍能找回尚未完成的报价。
  const readView = () => location.hash === "#/orders" ? "orders" : location.hash === "#/bag" ? "bag" : location.hash === "#/flash" ? "flash" : "catalog";
  const [view, setView] = useState(readView);
  useEffect(() => { const sync = () => setView(readView()); window.addEventListener("hashchange", sync); return () => window.removeEventListener("hashchange", sync); }, []);
  const [category, setCategory] = useState("ALL"), [query, setQuery] = useState("");
  const [refresh, setRefresh] = useState(0), [balance, setBalance] = useState<number | null>(null);
  const {products, loading, moreLoading, error, cursor, loadMore} = useCatalog(query, category, refresh);
  const [notice, setNotice] = useState("");
  const [categories, setCategories] = useState<Category[]>([]);
  useEffect(() => {
    let active = true;
    shop.categories().then(rows => { if (active) setCategories(rows); })
      .catch(() => { if (active) setNotice("商品分类加载失败，可继续查看全部好物。"); });
    return () => { active = false; };
  }, [refresh]);
  const categoryNames = new Map(categories.map(c => [c.code, c.name]));
  const bag = useShoppingBag(user, setNotice);
  const cart = bag.rows;
  useEffect(() => { let active = true; api.wallet().then(w => { if (active) setBalance(w.availableCents); }).catch(() => { if (active) setBalance(null); }); return () => { active = false; }; }, [refresh]);
  useEffect(() => { if (!notice) return; const t = setTimeout(() => setNotice(""), 4000); return () => clearTimeout(t); }, [notice]);
  function navigate(next: string) { setView(next); location.hash = next === "catalog" ? "/" : `/${next}`; }
  function add(product: Product) {
    bag.add(product);
  }
  const count = cart.reduce((sum, i) => sum + i.quantity, 0);
  return <div className="store-shell">
    <header className="store-header"><button className="brand" onClick={() => navigate("catalog")}>栖物 <small>QI WU</small></button><nav aria-label="主导航"><button className={view === "flash" ? "active" : ""} onClick={() => navigate("flash")}>限量活动</button><button className={view === "catalog" ? "active" : ""} onClick={() => navigate("catalog")}>发现好物</button><button className={view === "orders" ? "active" : ""} onClick={() => navigate("orders")}>我的订单</button></nav><div className="header-right"><span className="wallet-label"><Icon name="wallet" size={17} />{balance == null ? "余额暂不可用" : (balance / 100).toFixed(2) + " 演示余额"}</span><button className={`bag-button ${view === "bag" ? "active" : ""}`} onClick={() => navigate("bag")}><Icon name="bag" size={19} />购物袋<span>{count}</span></button><button className="icon-only" aria-label="退出登录" title="退出登录" onClick={logout}><Icon name="logout" size={18} /></button></div></header>
    <div className="store-layout"><main className="store-main">
      {notice && <div className="toast" role="status">{notice}</div>}
      {view === "catalog" ? <>
        <section className="hero"><div><span className="kicker">CURATED FOR EVERYDAY LIVING</span><h1>日常好物，<br />刚刚好。</h1><p>按商品分类、商户和港元价格选购。<br />为你的生活，挑一些用得上的喜欢。</p><button className="hero-link" onClick={() => document.getElementById("catalog")?.scrollIntoView({ behavior: "smooth" })}>探索本期精选 <Icon name="arrow-right" size={17} /></button></div><div className="hero-art"><ProductArt id="香港商品价格目录" /><span>香港消委会 · 网上价格一览通</span></div><div className="hero-stamp">GOOD<br />THINGS<br /><i>for you</i></div></section>
        <div className="benefits"><span><Icon name="check" size={15} />按需挑选，实用为先</span><span><Icon name="package" size={15} />全场包邮</span><span><Icon name="spark" size={15} />智能导购，陪你选购</span></div>
        <section id="catalog"><div className="section-title"><div><span className="kicker">THE EVERYDAY EDIT</span><h2>把生活照顾好</h2></div><label className="search"><Icon name="search" size={18} /><input aria-label="搜索商品" placeholder="搜索面包、牛奶、洗发水…" value={query} onChange={e => setQuery(e.target.value)} /></label></div>
          <div className="categories">{[{code: "ALL", name: "全部好物"}, ...categories].map(({code: key, name}) => <button key={key} className={category === key ? "active" : ""} onClick={() => setCategory(key)}>{name}</button>)}</div>
          {error && <p className="inline-error" role="alert">{error}</p>}
          {loading ? <div className="empty-state">正在挑选好物…</div> : !products.length ? <div className="empty-state">没有找到符合条件的商品，试试其他关键词。</div> : <div className="product-grid">{products.map(p => <article className="product-card" key={p.skuId}><div className="product-picture"><ProductArt id={p.productId} /><span>{categoryNames.get(p.category) ?? p.category}</span></div><div className="product-info"><h3><a href={`#/products/${encodeURIComponent(p.skuId)}`}>{p.title}</a></h3><p>{p.specification}</p><div className="product-bottom"><div><strong>{money(p.priceCents, p.skuId)}</strong><small>{(p.available ?? 0) > 0 ? `演示库存 ${p.available} 件` : "暂时售罄"}</small></div><button className="add-button" disabled={(p.available ?? 0) < 1} aria-label={`加入购物袋 ${p.title} ${p.specification}`} onClick={() => add(p)}><Icon name="plus" size={18} /></button></div></div></article>)}</div>}
          {cursor && !loading && <button className="secondary" disabled={moreLoading} onClick={() => void loadMore()}>{moreLoading ? "正在加载…" : "查看更多商品"}</button>}
        </section>
      </> : view === "bag" ? <Checkout userId={user} bag={bag} done={o => { setRefresh(n => n + 1); navigate("orders"); setNotice(`订单 ${o.orderId} 已创建，请完成付款。`); }} /> : view === "flash" ? <FlashSales user={user} done={() => {setRefresh(n=>n+1);navigate("orders");}} /> : <Orders refresh={refresh} changed={() => setRefresh(n => n + 1)} />}
      <footer className="store-footer"><span>栖物 QI WU</span><p>认真挑选，简单生活。</p><small>本地学习演示 · 使用演示余额</small></footer>
    </main><AssistantWindow><Assistant key={user} userId={user} bag={bag} checkout={() => { navigate("bag"); window.dispatchEvent(new Event("shop:checkout")); requestAnimationFrame(() => document.querySelector(".checkout-view")?.scrollIntoView({block: "start"})); }} onAdd={add} onChanged={() => { setRefresh(n => n + 1); navigate("orders"); }} /></AssistantWindow></div>
  </div>;
}


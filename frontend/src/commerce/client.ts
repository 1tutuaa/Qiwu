import { requestAuth, BizError } from "../api";
import { readSSE } from "./sse";

// displayIndex 仅用于导购商品卡，由后端按本轮统一顺序分配；商城目录不带此字段。
export interface Product { productId: string; skuId: string; title: string; category: string; specification: string; description: string; priceCents: number; available: number | null; priceSource?: "catalog"; displayIndex?: number }
export interface ProductPage { products: Product[]; nextCursor: string | null }
export interface Line { productId: string; skuId: string; title: string; specification: string; priceCents: number; quantity: number }
export interface CartSnapshot { revision: string; items: {skuId: string; quantity: number}[] }
export interface Quote { cartRevision?: string; quoteId: string; buyerId: string; address: string; items: Line[]; totalCents: number; expiresAt: number }
export interface Order { orderId: string; buyerId: string; status: string; address: string; items: Line[]; totalCents: number; createdAt: number; expiresAt: number; paidAt?: number; closeReason: string }
export interface Evidence { id: string; title: string; section: string; content: string; versions: string[]; source: string; source_type?: "web"; retrieved_at?: string }
export type PendingAction = { id: string; status: string; expiresAt?: number; result?: Order; text?: string } & (
  { kind: "order"; payload: Quote } | { kind: "cancel"; payload: { orderId: string; preview: { allowed: boolean } } }
);
export interface ChatMessage { id?: string; role: "user" | "assistant"; text: string; products?: Product[]; actions?: PendingAction[]; sources?: Evidence[]; steps?: {tool: string; status: string}[] }
export interface SessionSummary { id: string; title: string; updatedAt: number }
export interface ChatResult { messages: ChatMessage[]; resumable: boolean; text: string; sources: Evidence[]; steps: {tool: string; status: string}[]; pending_actions: PendingAction[] }
export type StreamEvent =
  | { event: "status"; data: { phase: string } }
  | { event: "message_start"; data: { id: string } }
  | { event: "token"; data: { id: string; text: string } }
  | { event: "tool_start" | "tool_end"; data: { id: string; tool: string; status?: string } }
  | { event: "sources"; data: Evidence[] }
  | { event: "products"; data: Product[] }
  | { event: "action"; data: PendingAction };

// Java 的 long 序列化为字符串。只转换金额与毫秒时间，所有 ID 都保留字符串。
function numbers(key: string, value: unknown) {
  if (value != null && ["createdAt", "expiresAt", "paidAt", "updatedAt"].includes(key)
      && typeof value === "string" && !/^\d+$/.test(value)) {
    const time = Date.parse(value);
    if (!Number.isFinite(time)) throw new BizError("INVALID_NUMBER", "时间格式不正确");
    return time;
  }
  if (value != null && ["priceCents", "totalCents", "availableCents", "createdAt", "expiresAt", "paidAt"].includes(key)) {
    const n = Number(value);
    if (!Number.isSafeInteger(n)) throw new BizError("INVALID_NUMBER", "金额或时间格式不正确");
    return n;
  }
  return value;
}
export const money = (cents: number, skuId?: string) => {
  const symbol = skuId && !skuId.startsWith("SKUHK-") && !skuId.startsWith("HK-") ? "¥" : "HK$";
  return symbol + (Number(cents) / 100).toFixed(2);
};
export const dateTime = (millis: number) => new Date(Number(millis)).toLocaleString("zh-CN", {hour12: false});
export interface Category { code: string; name: string }

async function streamRequest(path: string, body: unknown, onEvent: (event: StreamEvent) => void, signal: AbortSignal): Promise<ChatResult> {
  const auth = requestAuth();
  const token = auth.token;
  const response = await fetch(path, {
    method: "POST", signal,
    headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json", Accept: "text/event-stream" },
    body: JSON.stringify(body),
  });
  auth.receive(response);
  if (!response.ok) {
    const error = await response.json().catch(() => ({}));
    throw new BizError(error.code || "HTTP_ERROR", error.message || "请求未完成，请重试");
  }
  if (!response.body || !response.headers.get("Content-Type")?.includes("text/event-stream"))
    throw new BizError("STREAM_UNAVAILABLE", "暂时无法接收回答，请重试");
  let result: ChatResult | undefined;
  await readSSE(response.body, (event, data) => {
    auth.checkIdentity();
    data = JSON.parse(JSON.stringify(data), numbers);
    if (event === "error") {
      const error = data as { code: string; message: string };
      throw new BizError(error.code, error.message);
    }
    if (event === "done") {
      result = data as ChatResult;
      return false;
    }
    if (["status", "message_start", "token", "tool_start", "tool_end", "sources", "products", "action"].includes(event))
      onEvent({ event, data } as StreamEvent);
  });
  if (!result) throw new BizError("STREAM_INTERRUPTED", "连接中断，正在读取已保存的会话状态");
  return result;
}
/** Java 返回 Result 包装，Agent 返回直接 JSON；两条通道都传当前登录令牌。 */
async function request<T>(
  path: string,
  body?: unknown,
  key?: string,
): Promise<T> {
  const auth = requestAuth();
  const token = auth.token;
  let response: Response;
  try {
    response = await fetch(path, {
      method: body === undefined ? "GET" : "POST",
      headers: {
        ...(token ? { Authorization: `Bearer ${token}` } : {}),
        "Content-Type": "application/json",
        ...(key ? { "Idempotency-Key": key } : {}),
      },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch {
    throw new BizError(
      "RESULT_UNKNOWN",
      "连接中断，请保留当前内容重试确认结果",
    );
  }
  auth.receive(response);
  if (response.status === 401) {
    throw new BizError("UNAUTHORIZED", "登录已过期，请重新登录");
  }
  let result;
  try {
    result = JSON.parse(await response.text(), numbers);
  } catch {
    throw new BizError("RESULT_UNKNOWN", "服务暂不可用，请稍后重试");
  }
  if (response.status >= 500) throw new BizError("RESULT_UNKNOWN", "操作结果待确认，请使用当前确认单重试");
  if (!response.ok || (result.code && result.code !== "OK"))
    throw new BizError(
      result.code || "HTTP_ERROR",
      result.message || "请求未完成，请稍后重试",
    );
  return (path.startsWith("/api/") ? result.data : result) as T;
}
export const shop = {
  detail: (sku: string) => request<Product>(`/api/shop/products/${encodeURIComponent(sku)}`),
  flashActivities: () => request<import("./FlashSales").Activity[]>(`/api/shop/flash-sales`),
  flashSubmit: (id: string,address: string,key: string) => request<import("./FlashSales").Ticket>(`/api/shop/flash-sales/${id}/requests`,{address},key),
  flashResult: (id: string) => request<import("./FlashSales").Ticket>(`/api/shop/flash-sales/requests/${id}`),
  categories: () => request<Category[]>("/api/shop/categories"),
  products: (query = "", category = "ALL") => request<Product[]>(`/api/shop/products?${new URLSearchParams({ query, category })}`),
  search: (query = "", category = "ALL", after = "") => request<ProductPage>(`/api/shop/product-search?${new URLSearchParams({ query, category, after, size: "12" })}`),
  receipt: (quote: Quote) => request<Order | null>(`/api/shop/order-requests/${encodeURIComponent(quote.quoteId)}`),
  quote: (items: {skuId: string; quantity: number}[], address: string) => request<Quote>("/api/shop/quotes", { items, address }),
  place: (quote: Quote) => request<Order>("/api/shop/orders", { quoteId: quote.quoteId }),
  orders: () => request<Order[]>("/api/shop/orders"),
  pay: (id: string) => request<Order>(`/api/shop/orders/${id}/pay`, {}),
  refund: (id: string) => request<Order>(`/api/shop/orders/${id}/refund`, {}),
  cancel: (id: string) => request<Order>(`/api/shop/orders/${id}/cancel`, {}),
  timeline: (id: string) => request<{fromStatus: string; toStatus: string; reason: string; createdAt: number}[]>(`/api/shop/orders/${id}/timeline`),
  cartStatus: (revision: string) => request<{action: PendingAction | null}>(`/shop-agent/cart/${revision}`),
  cartQuote: (session_id: string, cart: CartSnapshot, address: string) => request<PendingAction>("/shop-agent/cart/quote", {session_id, cart, address}),
  chatStream: (session: string, message: string, cart: CartSnapshot | null, onEvent: (event: StreamEvent) => void, signal: AbortSignal) =>
    streamRequest("/shop-agent/chat/stream", { session_id: session, message, cart }, onEvent, signal),
  resumeStream: (session: string, onEvent: (event: StreamEvent) => void, signal: AbortSignal) =>
    streamRequest(`/shop-agent/sessions/${session}/resume/stream`, {}, onEvent, signal),
  session: (session: string) => request<ChatResult>(`/shop-agent/sessions/${session}`),
  sessions: () => request<{sessions: SessionSummary[]}>("/shop-agent/sessions"),
  decision: (id: string, approved: boolean, cart_revision?: string) => request<PendingAction>(`/shop-agent/actions/${id}/decision`, { approved, cart_revision }),
};

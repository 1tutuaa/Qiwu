# 栖物商城前端（`frontend/`）

基于 **React + TypeScript + Vite** 构建的商城与流式智能导购界面，通过 Nginx 统一代理 Java 交易后端与 Python Agent 服务。

## 核心页面模块（`src/commerce/`）

| 文件 | 职责 |
|---|---|
| `CommerceApp.tsx` | 登录注册、商品浏览、限量活动入口与购物袋状态管理 |
| `Checkout.tsx` | 收货地址、5 分钟报价核对、与导购共用确认卡、网络未知时按原 `quoteId` 查询回执或安全重试 |
| `Orders.tsx` | 订单列表、余额付款、待付款取消、已付款整单退款与状态轨迹 |
| `Assistant.tsx` | Fetch SSE 流式导购对话、商品卡展示与编号对齐、规则/网页证据来源、确认卡操作与中断恢复 |
| `client.ts` & `sse.ts` | Java/Agent API 封装（自动处理 `X-Renewed-Token` 滑动续签、整数分与字符串 ID）与 SSE 流拆帧 |

## 代理拓扑（[`nginx/nginx.conf`](nginx/nginx.conf)）

```text
Browser → Nginx (:5174)
           ├── 静态页面与构建产物
           ├── /api/**, /ws/**  ──▶ Java 交易后端 (:8080)
           └── /shop-agent/**   ──▶ Python Agent (:8011，关闭 SSE 缓冲)
```

## 本地开发与测试

```bash
npm install
npm run dev      # 开发调试
npm test         # 运行前端测试
npm run build    # 构建生产产物
```

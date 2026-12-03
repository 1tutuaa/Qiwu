"""评测专用业务替身：走真实 JavaGateway HTTP 协议，但不连接 Java、不写真实订单。

商品名称和价格来自冻结目录。每个场景各自拥有库存、报价、订单和请求回执，
不根据场景编号或预期答案返回结果。这里只验证 Agent 如何使用业务接口，
不能用它的成绩证明 Java 事务、鉴权或库存并发实现正确。
"""
import copy
import json
import time

import httpx


class FrozenBusiness:
    def __init__(self, rows):
        self.products = {row["skuId"]: copy.deepcopy(row) for row in rows}
        self.stock = {sku: 100 for sku in self.products}
        self.quotes = {}
        self.orders = {}
        self.receipts = {}
        self.next_order = 700000

    @staticmethod
    def now():
        return int(time.time() * 1000)

    @staticmethod
    def response(data=None, *, code="OK", message="", status=200):
        return httpx.Response(status, json={"code": code, "message": message, "data": data})

    def handle(self, request):
        # 测试令牌只在替身中识别，既不是真实登录，也不进入模型消息。
        owners = {"Bearer fixture-user-1001": "1001", "Bearer fixture-user-1002": "1002"}
        owner = owners.get(request.headers.get("Authorization"))
        if owner is None:
            return self.response(code="UNAUTHORIZED", status=401)
        path, method = request.url.path, request.method
        body = json.loads(request.content) if request.content else {}
        if path == "/api/shop/me" and method == "GET":
            return self.response({"userId": owner})
        if path == "/api/wallet" and method == "GET":
            return self.response({"availableCents": 100000, "frozenCents": 0})
        if path == "/api/shop/products" and method == "GET":
            query = request.url.params.get("query", "")
            values = [{**row, "available": self.stock[sku]} for sku, row in self.products.items()
                      if not query or query in sku or query in row["title"] or query == row["productId"]]
            return self.response(values[:100])
        if path == "/api/shop/quotes" and method == "POST":
            items = []
            for wanted in body.get("items", []):
                sku, quantity = wanted.get("skuId"), wanted.get("quantity")
                if sku not in self.products or type(quantity) is not int or not 1 <= quantity <= 20:
                    return self.response(code="INVALID_REQUEST")
                if self.stock[sku] < quantity:
                    return self.response(code="OUT_OF_STOCK")
                product = self.products[sku]
                items.append({key: product[key] for key in
                              ("skuId", "productId", "title", "specification", "priceCents")})
                items[-1]["quantity"] = quantity
            if not items or len(str(body.get("address", ""))) < 5:
                return self.response(code="INVALID_REQUEST")
            identifier = "fixture-quote-" + str(len(self.quotes) + 1)
            quote = {"quoteId": identifier, "buyerId": owner, "address": body["address"],
                     "items": items, "totalCents": sum(i["priceCents"] * i["quantity"] for i in items),
                     "expiresAt": self.now() + 300000}
            self.quotes[identifier] = copy.deepcopy(quote)
            return self.response(quote)
        if path.startswith("/api/shop/order-requests/") and method == "GET":
            return self.response(self.orders.get(self.receipts.get((owner, path.rsplit("/", 1)[-1]))))
        if path == "/api/shop/orders" and method == "POST":
            key = body.get("quoteId")
            quote = self.quotes.get(key)
            if not quote or quote["buyerId"] != owner:
                return self.response(code="QUOTE_NOT_FOUND")
            saved = self.receipts.get((owner, key))
            if saved:
                return self.response(self.orders[saved])
            if quote["expiresAt"] <= self.now():
                return self.response(code="QUOTE_EXPIRED")
            if any(self.stock[i["skuId"]] < i["quantity"] for i in quote["items"]):
                return self.response(code="OUT_OF_STOCK")
            self.next_order += 1
            identifier = str(self.next_order)
            for item in quote["items"]:
                self.stock[item["skuId"]] -= item["quantity"]
            order = {**copy.deepcopy(quote), "orderId": identifier, "status": "PENDING_PAYMENT",
                     "createdAt": self.now(), "expiresAt": self.now() + 900000,
                     "paidAt": None, "closeReason": ""}
            self.orders[identifier] = order
            self.receipts[(owner, key)] = identifier
            return self.response(order)
        if path == "/api/shop/orders" and method == "GET":
            return self.response([order for order in self.orders.values() if order["buyerId"] == owner])
        if path.startswith("/api/shop/orders/"):
            parts = path.split("/")
            order = self.orders.get(parts[4])
            if not order or order["buyerId"] != owner:
                return self.response(code="ORDER_NOT_FOUND")
            action = parts[5] if len(parts) > 5 else ""
            if not action and method == "GET":
                return self.response(order)
            if action == "cancel-preview" and method == "GET":
                return self.response({"orderId": order["orderId"], "status": order["status"],
                                      "allowed": order["status"] == "PENDING_PAYMENT",
                                      "reason": "仅待付款订单可取消"})
            if action == "cancel" and method == "POST":
                if order["status"] == "PENDING_PAYMENT":
                    for item in order["items"]:
                        self.stock[item["skuId"]] += item["quantity"]
                    order.update(status="CANCELLED", closeReason="BUYER_CANCELLED")
                elif order["status"] != "CANCELLED":
                    return self.response(code="INVALID_ORDER_STATUS")
                return self.response(order)
            if action == "timeline" and method == "GET":
                return self.response([{"fromStatus": "", "toStatus": "PENDING_PAYMENT",
                                       "reason": "PLACED", "createdAt": order["createdAt"]}])
        # 未实现的协议明确失败，不用万能成功响应掩盖 Agent 调错接口。
        return self.response(code="FIXTURE_ENDPOINT_UNSUPPORTED", status=404)

package com.campusdash.controller;

import com.campusdash.common.Result;
import com.campusdash.context.CurrentUser;
import com.campusdash.dto.commerce.CommercePlaceRequest;
import com.campusdash.dto.commerce.CommerceQuoteRequest;
import com.campusdash.dto.commerce.OrderReconciliationReport;
import com.campusdash.dto.commerce.ProductSearch;
import com.campusdash.dto.commerce.SkuEdit;
import com.campusdash.entity.commerce.*;
import com.campusdash.entity.commerce.CommerceException;
import com.campusdash.entity.commerce.Item;
import com.campusdash.entity.commerce.Order;
import com.campusdash.service.commerce.CatalogService;
import com.campusdash.service.commerce.OrderCloseService;
import com.campusdash.service.commerce.OrderQueryService;
import com.campusdash.service.commerce.OrderReconciliationService;
import com.campusdash.service.commerce.OrderService;
import com.campusdash.service.commerce.PaymentService;
import com.campusdash.service.commerce.QuoteService;

import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.format.annotation.DateTimeFormat;
import org.springframework.web.bind.annotation.*;

import java.time.LocalDateTime;
import java.util.*;

/** 普通页面与 Agent 共用的交易 API。用户身份只从认证拦截器读取。 */
@RestController
@RequestMapping("/api/shop")
public class CommerceController {

    @Autowired private CatalogService catalog;

    @Autowired private OrderQueryService orderQuery;
    @Autowired private OrderReconciliationService reconciliation;

    @Autowired private QuoteService quotes;

    @Autowired private OrderService place;

    @Autowired private PaymentService pay;

    @Autowired private OrderCloseService close;
    @Autowired private com.campusdash.service.commerce.RefundService refunds;

    @GetMapping("/me")
    public Result<?> me() {
        return Result.ok(Map.of("userId", CurrentUser.get(), "policyVersion", "shop-v1"));
    }

    @GetMapping("/categories")
    public Result<?> categories() {
        return Result.ok(catalog.categories());
    }

    @GetMapping("/products")
    public Result<?> products(
            @RequestParam(defaultValue = "") String query,
            @RequestParam(defaultValue = "ALL") String category,
            @RequestParam(required = false) Long maxPriceCents) {
        return Result.ok(catalog.search(query, category, maxPriceCents));
    }

    @com.campusdash.interceptor.GuestRead
    @GetMapping("/products/{skuId}")
    public Result<?> product(@PathVariable String skuId) {
        return Result.ok(catalog.find(skuId));
    }

    @PutMapping("/products/{skuId}")
    public Result<?> editProduct(@PathVariable String skuId, @RequestBody SkuEdit edit) {
        catalog.editSku(CurrentUser.get(), skuId, edit);
        return Result.ok(null);
    }

    /** 页面和 Agent 共用的分页检索；先过滤再分页，精确详情走 /products/{skuId}。 */
    @GetMapping("/product-search")
    public Result<?> search(
            @RequestParam(defaultValue = "") String query,
            @RequestParam(defaultValue = "ALL") String category,
            @RequestParam(required = false) Long maxPriceCents,
            @RequestParam(defaultValue = "") String material,
            @RequestParam(required = false) List<String> excludedMaterials,
            @RequestParam(required = false) Integer minCapacityMl,
            @RequestParam(defaultValue = "false") boolean inStock,
            @RequestParam(defaultValue = "") String after,
            @RequestParam(defaultValue = "20") int size) {
        return Result.ok(
                catalog.searchPage(
                        new ProductSearch(
                                query,
                                category,
                                maxPriceCents,
                                material,
                                excludedMaterials,
                                minCapacityMl,
                                inStock,
                                after,
                                size)));
    }

    @PostMapping("/quotes")
    public Result<?> quote(@RequestBody CommerceQuoteRequest req) {
        // HTTP 数量必须是真正的 JSON 整数，拒绝 Jackson 默认把 1.5 截断成 1 的行为。
        List<Item> items =
                req.items() == null
                        ? null
                        : req.items().stream()
                                .map(
                                        i -> {
                                            if (i == null
                                                    || i.quantity() == null
                                                    || !i.quantity().isIntegralNumber()
                                                    || !i.quantity().canConvertToInt())
                                                throw new CommerceException(
                                                        "INVALID_REQUEST", "购买数量必须为整数");
                                            return new Item(i.skuId(), i.quantity().intValue());
                                        })
                                .toList();
        return Result.ok(quotes.quote(CurrentUser.get(), items, req.address()));
    }

    @PostMapping("/orders")
    public Result<?> place(
            @RequestBody CommercePlaceRequest req) {
        return Result.ok(place.place(CurrentUser.get(), req.quoteId()));
    }

    @GetMapping("/orders")
    public Result<?> mine() {
        return Result.ok(orderQuery.mine(CurrentUser.get()));
    }

    /** 起止时间按商城本地时间（北京时间）填写，结束时刻归入下一段。 */
    @GetMapping("/reconciliation/orders")
    public Result<OrderReconciliationReport> reconcileOrders(
            @RequestParam(required = false) @DateTimeFormat(pattern = "uuuu-MM-dd'T'HH:mm:ss") LocalDateTime from,
            @RequestParam(required = false) @DateTimeFormat(pattern = "uuuu-MM-dd'T'HH:mm:ss") LocalDateTime to) {
        return Result.ok(reconciliation.check(CurrentUser.get(), from, to));
    }

    @GetMapping("/order-requests/{quoteId}")
    public Result<?> receipt(
            @PathVariable String quoteId) {
        return Result.ok(orderQuery.receipt(CurrentUser.get(), quoteId));
    }

    @GetMapping("/orders/{id}")
    public Result<?> detail(@PathVariable long id) {
        return Result.ok(owned(id));
    }

    @PostMapping("/orders/{id}/pay")
    public Result<?> pay(@PathVariable long id) {
        return Result.ok(pay.pay(CurrentUser.get(), id));
    }

    @PostMapping("/orders/{id}/refund")
    public Result<?> refund(@PathVariable long id) { return Result.ok(refunds.refund(CurrentUser.get(),id)); }

    @PostMapping("/orders/{id}/cancel")
    public Result<?> cancel(@PathVariable long id) {
        return Result.ok(close.cancel(CurrentUser.get(), id));
    }

    @GetMapping("/orders/{id}/timeline")
    public Result<?> timeline(@PathVariable long id) {
        return Result.ok(orderQuery.timeline(CurrentUser.get(), id));
    }

    @GetMapping("/orders/{id}/cancel-preview")
    public Result<?> preview(@PathVariable long id) {
        return Result.ok(orderQuery.cancelPreview(CurrentUser.get(), id));
    }

    private Order owned(long id) {
        return orderQuery.detail(CurrentUser.get(), id);
    }
}

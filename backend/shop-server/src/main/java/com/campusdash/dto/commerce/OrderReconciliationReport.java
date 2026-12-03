package com.campusdash.dto.commerce;

import java.util.List;

/** 计数的单位都是订单。同一单有多处差异时，合并为一条异常说明。 */
public record OrderReconciliationReport(int checkedOrders, int matchedOrders,
                                        int mismatchedOrders, List<Issue> issues) {
    public record Issue(long orderId, String status, String reason) {}
}

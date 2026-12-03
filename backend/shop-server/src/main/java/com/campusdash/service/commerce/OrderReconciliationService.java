package com.campusdash.service.commerce;

import com.campusdash.dto.commerce.OrderReconciliationReport;
import com.campusdash.dto.commerce.OrderReconciliationReport.Issue;
import com.campusdash.entity.commerce.CommerceException;
import com.campusdash.mapper.commerce.OrderReconciliationMapper;
import com.campusdash.mapper.commerce.OrderReconciliationMapper.Row;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.time.LocalDateTime;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

@Service
public class OrderReconciliationService {
    private static final Logger log = LoggerFactory.getLogger(OrderReconciliationService.class);
    // 和付款、退款使用同一个商户钱包约定：owner_type=MERCHANT，owner_id=-3。
    private static final long MERCHANT_OWNER = -3L;

    @Autowired
    private OrderReconciliationMapper mapper;

    @Value("${shop.reconciliation.user-id:0}")
    private long reviewerId;

    /** 手动检查 [from, to) 创建的所有订单，以读取时的订单状态为准。 */
    @Transactional(readOnly = true)
    public OrderReconciliationReport check(long user, LocalDateTime from, LocalDateTime to) {
        if (reviewerId <= 0 || user != reviewerId) {
            throw new CommerceException("FORBIDDEN", "需要商城对账权限");
        }
        if (from == null || to == null || !from.isBefore(to)) {
            throw new CommerceException("INVALID_REQUEST", "请提供开始和结束时间，结束时间须晚于开始时间");
        }

        var byOrder = groupByOrder(mapper.findByOrderCreationTime(from, to));
        List<Issue> issues = new ArrayList<>();
        for (List<Row> rows : byOrder.values()) {
            Row order = rows.getFirst();
            List<String> differences = checkOrder(order, rows);
            if (!differences.isEmpty()) {
                issues.add(new Issue(order.orderId(), order.status(), String.join("；", differences)));
            }
        }
        return new OrderReconciliationReport(byOrder.size(), byOrder.size() - issues.size(),
                issues.size(), issues);
    }

    /** 夜查只把本批计数和游标交给 Worker，流水明细不跨批保留。 */
    public record Batch(long lastId, int checked, int marked, int mismatched) {}

    @Transactional
    public Batch checkPendingBatch(LocalDateTime before, long afterId, int limit) {
        var byOrder = groupByOrder(mapper.findPendingBatch(before, afterId, limit));
        List<Row> passed = new ArrayList<>();
        long lastId = afterId;
        int mismatched = 0;
        for (List<Row> rows : byOrder.values()) {
            Row order = rows.getFirst();
            lastId = order.orderId(); // 异常订单也推进游标，留给下一轮复查。
            List<String> differences = checkOrder(order, rows);
            if (differences.isEmpty()) {
                passed.add(order);
            } else {
                mismatched++;
                log.warn("订单对账异常 orderId={} version={} status={} 原因={}",
                        lastId, order.version(), order.status(), String.join("；", differences));
            }
        }
        // 读完后可能恰好发生付款或退款。SQL 只标记本次读到的版本，新版本留待再核。
        int marked = passed.isEmpty() ? 0 : mapper.markPassed(passed);
        return new Batch(lastId, byOrder.size(), marked, mismatched);
    }

    private Map<Long, List<Row>> groupByOrder(List<Row> rows) {
        // 保留 SQL 的订单 ID 顺序，最后一组就是下一批的起点。
        Map<Long, List<Row>> result = new LinkedHashMap<>();
        for (Row row : rows) {
            result.computeIfAbsent(row.orderId(), id -> new ArrayList<>()).add(row);
        }
        return result;
    }

    /** 已退款的订单保留原付款流水，再增加方向相反的两条退款流水。 */
    private List<String> checkOrder(Row order, List<Row> rows) {
        List<String> differences = new ArrayList<>();
        List<Row> remaining = new ArrayList<>(rows);
        remaining.removeIf(row -> row.ledgerId() == null); // LEFT JOIN 的空行不算资金流水。

        switch (order.status()) {
            case "PAID", "REFUNDED" -> {
                checkPair(order, remaining, differences, Transfer.PAYMENT);
                if ("REFUNDED".equals(order.status())) {
                    checkPair(order, remaining, differences, Transfer.REFUND);
                }
            }
            case "PENDING_PAYMENT", "CANCELLED" -> { /* 应有零条流水。 */ }
            default -> differences.add("无法核对订单状态 " + order.status());
        }
        // 已核过的流水会从 remaining 移除，剩下的就是多记或业务类型、方向异常的记录。
        for (Row extra : remaining) {
            differences.add("多出流水 %d（%s，%s，%d 分）".formatted(
                    extra.ledgerId(), extra.refType(), extra.direction(), extra.amount()));
        }
        return differences;
    }

    private enum Transfer {
        PAYMENT("付款", "COMMERCE_PAY", "shop-pay:", "DEBIT", "CREDIT"),
        REFUND("退款", "COMMERCE_REFUND", "shop-refund:", "CREDIT", "DEBIT");

        final String label, refType, prefix, buyerDirection, merchantDirection;

        Transfer(String label, String refType, String prefix, String buyerDirection, String merchantDirection) {
            this.label = label;
            this.refType = refType;
            this.prefix = prefix;
            this.buyerDirection = buyerDirection;
            this.merchantDirection = merchantDirection;
        }
    }

    private void checkPair(Row order, List<Row> remaining, List<String> differences, Transfer transfer) {
        checkEntry(order, remaining, differences, transfer, transfer.buyerDirection, "USER", order.buyerId());
        checkEntry(order, remaining, differences, transfer, transfer.merchantDirection, "MERCHANT", MERCHANT_OWNER);
    }

    /** 同一业务的每个方向应恰好有一条流水；多条时逐条核对，以免把其中正确的一条误判为错账。 */
    private void checkEntry(Row order, List<Row> remaining, List<String> differences, Transfer transfer,
                            String direction, String ownerType, long ownerId) {
        String label = transfer.label + ("USER".equals(ownerType) ? "买家" : "商户")
                + ("DEBIT".equals(direction) ? "支出" : "收入");
        int count = 0;
        for (var iterator = remaining.iterator(); iterator.hasNext(); ) {
            Row entry = iterator.next();
            if (transfer.refType.equals(entry.refType()) && direction.equals(entry.direction())) {
                checkFields(entry, order, transfer, label, ownerType, ownerId, differences);
                iterator.remove();
                count++;
            }
        }
        if (count == 0) {
            differences.add("缺少%s流水（应为 %d 分）".formatted(label, order.totalCents()));
        } else if (count > 1) {
            differences.add("%s流水应有 1 条，实际 %d 条".formatted(label, count));
        }
    }

    private void checkFields(Row entry, Row order, Transfer transfer, String label, String ownerType,
                             long ownerId, List<String> differences) {
        if (entry.amount() != order.totalCents()) {
            differences.add("%s应为 %d 分，实际 %d 分".formatted(label, order.totalCents(), entry.amount()));
        }
        String expectedBizNo = transfer.prefix + order.orderId();
        if (!expectedBizNo.equals(entry.bizNo())) {
            differences.add("%s业务号应为 %s，实际 %s".formatted(label, expectedBizNo, entry.bizNo()));
        }
        if (!ownerType.equals(entry.ownerType()) || entry.ownerId() != ownerId || entry.userId() != ownerId) {
            differences.add("%s应属于 %s/%d，实际钱包 %d 的归属为 %s/%s，流水 user_id=%d".formatted(
                    label, ownerType, ownerId, entry.accountId(), entry.ownerType(), entry.ownerId(), entry.userId()));
        }
    }
}

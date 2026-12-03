package com.campusdash.worker;

import com.campusdash.service.commerce.OrderReconciliationService;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;

import java.time.LocalDate;
import java.time.ZoneId;

@Component
public class OrderReconciliationJob {
    private static final Logger log = LoggerFactory.getLogger(OrderReconciliationJob.class);
    private static final String SHOP_ZONE = "Asia/Shanghai";
    private static final int BATCH_SIZE = 500;

    @Autowired private OrderReconciliationService reconciliation;

    @Scheduled(cron = "0 0 1 * * *", zone = SHOP_ZONE)
    public void reconcile() {
        var midnight = LocalDate.now(ZoneId.of(SHOP_ZONE)).atStartOfDay();
        long afterId = 0, checked = 0, marked = 0, mismatched = 0;
        // 每次启动都从头找待核单。旧单迟提交或任务中断，下一轮仍能找到。
        while (true) {
            var batch = reconciliation.checkPendingBatch(midnight, afterId, BATCH_SIZE);
            checked += batch.checked();
            marked += batch.marked();
            mismatched += batch.mismatched();
            if (batch.checked() < BATCH_SIZE) break;
            afterId = batch.lastId();
        }
        log.info("夜间订单对账完成 截止={} 已检查={} 已标记通过={} 异常={} 版本变化或已被标记={}",
                midnight, checked, marked, mismatched, checked - marked - mismatched);
    }
}

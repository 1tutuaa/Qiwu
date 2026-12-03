package com.campusdash.worker;

import com.campusdash.mapper.commerce.OrderMapper;
import com.campusdash.service.commerce.OrderCloseService;

import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;

/** 支付超时兜底。每单独立事务，一单异常不阻断本批其他订单。重复扫描由用例保证幂等。 */
@Component
public class CommerceTimeoutScan {

    @Autowired private OrderMapper orders;

    @Autowired private OrderCloseService close;

    @Scheduled(fixedDelayString = "${shop.timeout-scan-ms:5000}")
    public void scan() {
        for (long id : orders.expired(100)) {
            try {
                close.expire(id);
            } catch (RuntimeException e) {
                LoggerFactory.getLogger(getClass()).error("商城超时关闭失败 orderId={}", id, e);
            }
        }
    }
}

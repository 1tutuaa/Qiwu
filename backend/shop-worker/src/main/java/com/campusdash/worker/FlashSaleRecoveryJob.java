package com.campusdash.worker;

import com.campusdash.service.flash.FlashSaleService;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;

@Component
public class FlashSaleRecoveryJob {
    private final FlashSaleService flash;

    public FlashSaleRecoveryJob(FlashSaleService flash) {
        this.flash = flash;
    }

    @Scheduled(fixedDelayString = "${shop.flash.recovery-scan-ms:10000}")
    public void maintainActivities() {
        flash.maintainActivities();
    }
}

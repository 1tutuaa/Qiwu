package com.campusdash.worker;

import com.campusdash.service.commerce.OrderReconciliationService;
import com.campusdash.service.commerce.OrderReconciliationService.Batch;
import org.junit.jupiter.api.Test;
import org.mockito.ArgumentCaptor;

import java.time.LocalDateTime;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;

class OrderReconciliationJobTest {
    @Test
    void aFullBatchOfMismatchesStillAdvancesAndEachRunStartsFromZero() throws ReflectiveOperationException {
        var service = mock(OrderReconciliationService.class);
        var job = new OrderReconciliationJob();
        var field = OrderReconciliationJob.class.getDeclaredField("reconciliation");
        field.setAccessible(true);
        field.set(job, service);
        when(service.checkPendingBatch(any(), eq(0L), eq(500))).thenReturn(new Batch(730, 500, 0, 500));
        when(service.checkPendingBatch(any(), eq(730L), eq(500))).thenReturn(new Batch(800, 1, 1, 0));

        job.reconcile();
        job.reconcile();

        var cutoff = ArgumentCaptor.forClass(LocalDateTime.class);
        var calls = inOrder(service);
        for (int run = 0; run < 2; run++) {
            calls.verify(service).checkPendingBatch(cutoff.capture(), eq(0L), eq(500));
            var midnight = cutoff.getValue();
            assertEquals(midnight.toLocalDate().atStartOfDay(), midnight);
            calls.verify(service).checkPendingBatch(midnight, 730L, 500);
        }
        verifyNoMoreInteractions(service);
    }
}

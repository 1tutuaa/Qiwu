package com.campusdash.dto.wallet;

import java.time.Instant;

public record WalletQueryLedgerView(
        Instant time,
        String direction,
        long amountCents,
        String refType,
        long refId,
        String bizNo) {}

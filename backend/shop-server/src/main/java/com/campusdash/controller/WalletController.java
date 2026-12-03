package com.campusdash.controller;

import com.campusdash.common.Result;
import com.campusdash.context.CurrentUser;
import com.campusdash.service.query.QueryWalletService;

import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.web.bind.annotation.*;

import java.util.List;
import java.util.Map;

@RestController
@RequestMapping("/api/wallet")
public class WalletController {

    @Autowired private QueryWalletService queryUseCase;

    @GetMapping
    public Result<Map<String, Object>> balance() {
        long userId = CurrentUser.get();
        var b = queryUseCase.balance(userId);
        return Result.ok(
                Map.of("availableCents", b.availableCents(), "frozenCents", b.frozenCents()));
    }

    @GetMapping("/ledger")
    public Result<List<Map<String, Object>>> ledger(
            @RequestParam(defaultValue = "0") int page,
            @RequestParam(defaultValue = "20") int size) {
        long userId = CurrentUser.get();
        return Result.ok(
                queryUseCase.ledger(userId, page, size).stream()
                        .map(
                                v ->
                                        Map.<String, Object>of(
                                                "time",
                                                v.time().toString(),
                                                "direction",
                                                v.direction(),
                                                "amountCents",
                                                v.amountCents(),
                                                "refType",
                                                v.refType(),
                                                "refId",
                                                v.refId(),
                                                "bizNo",
                                                v.bizNo()))
                        .toList());
    }
}

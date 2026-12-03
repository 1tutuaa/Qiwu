package com.campusdash.controller;

import com.campusdash.common.Result;
import com.campusdash.context.CurrentUser;
import com.campusdash.dto.flash.FlashSubmitRequest;
import com.campusdash.dto.flash.FlashPublishRequest;
import com.campusdash.service.flash.FlashSaleService;
import com.campusdash.service.flash.FlashRedisService.Action;

import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.web.bind.annotation.*;

@RestController
@RequestMapping("/api/shop/flash-sales")
public class FlashSaleController {
    @Autowired private FlashSaleService flash;

    @GetMapping
    public Result<?> list() {
        return Result.ok(flash.activities());
    }

    @GetMapping("/{id}/audit")
    public Result<?> audit(@PathVariable long id) {
        return Result.ok(flash.audit(id));
    }

    @GetMapping("/{id}/dead-letters")
    public Result<?> deadLetters(@PathVariable long id, @RequestParam(defaultValue = "0") String cursor,
            @RequestParam(defaultValue = "20") int limit) {
        return Result.ok(flash.failures(CurrentUser.get(), id, true, cursor, limit));
    }

    @GetMapping("/{id}/pending-failures")
    public Result<?> pendingFailures(@PathVariable long id, @RequestParam(defaultValue = "0") String cursor,
            @RequestParam(defaultValue = "20") int limit) {
        return Result.ok(flash.failures(CurrentUser.get(), id, false, cursor, limit));
    }

    @PostMapping("/{id}/dead-letters/{entryId}/{action}")
    public Result<?> review(@PathVariable long id, @PathVariable String entryId, @PathVariable Action action) {
        return Result.ok(java.util.Map.of("queued", flash.review(CurrentUser.get(), id, entryId, action)));
    }

    @PostMapping("/{id}/publish")
    public Result<?> publish(@PathVariable long id, @RequestBody FlashPublishRequest body) {
        return Result.ok(flash.publish(CurrentUser.get(), id, body));
    }

    @PostMapping("/{id}/requests")
    public Result<?> submit(
            @PathVariable long id,
            @RequestHeader("Idempotency-Key") String key,
            @RequestBody FlashSubmitRequest body) {
        return Result.ok(flash.submit(CurrentUser.get(), id, key, body.address()));
    }

    @GetMapping("/requests/{id}")
    public Result<?> result(@PathVariable long id) {
        return Result.ok(flash.result(CurrentUser.get(), id));
    }
}

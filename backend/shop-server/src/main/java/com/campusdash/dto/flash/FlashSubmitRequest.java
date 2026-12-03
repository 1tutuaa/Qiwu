package com.campusdash.dto.flash;

/** 限量活动仅接收地址，价格、SKU 和限购规则全部从服务端活动中读取。 */
public record FlashSubmitRequest(String address) {}

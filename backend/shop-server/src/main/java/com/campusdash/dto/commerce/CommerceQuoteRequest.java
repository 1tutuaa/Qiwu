package com.campusdash.dto.commerce;

import java.util.List;

public record CommerceQuoteRequest(List<CommerceItemRequest> items, String address) {}

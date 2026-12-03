package com.campusdash.dto.commerce;

import com.fasterxml.jackson.databind.JsonNode;

public record CommerceItemRequest(String skuId, JsonNode quantity) {}

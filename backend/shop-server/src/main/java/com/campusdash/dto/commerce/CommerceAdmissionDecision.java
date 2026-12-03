package com.campusdash.dto.commerce;

public record CommerceAdmissionDecision(boolean allowed, boolean unavailable, long retryMillis) {}

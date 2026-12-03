package com.campusdash.entity.commerce;

public record Event(String fromStatus, String toStatus, String reason, long createdAt) {}

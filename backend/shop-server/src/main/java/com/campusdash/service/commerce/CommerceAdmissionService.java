package com.campusdash.service.commerce;

import com.campusdash.dto.commerce.CommerceAdmissionDecision;

/** 只负责请求准入，不参与库存正确性；准入成功不等于交易成功。 */
public interface CommerceAdmissionService {

    CommerceAdmissionDecision checkBuyer(long buyer);
}

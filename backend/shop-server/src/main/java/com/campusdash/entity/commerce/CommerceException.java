package com.campusdash.entity.commerce;

/** 可预期的购物业务拒绝。独立错误码让客户端按分支恢复，而不是解析文案。 */
public class CommerceException extends RuntimeException {
    private final String code;

    public CommerceException(String code, String message) {
        super(message);
        this.code = code;
    }

    public String code() {
        return code;
    }
}

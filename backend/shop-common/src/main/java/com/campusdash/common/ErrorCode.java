package com.campusdash.common;

/** 账号认证、商城请求与钱包操作的通用错误码。 */
public enum ErrorCode {
    OK("成功"),
    REQUEST_CONFLICT("请求标识已绑定其他参数"),
    INVALID_REQUEST("请求参数不合法"),
    DEPENDENCY_UNAVAILABLE("依赖暂不可用，请稍后重试"),
    INSUFFICIENT_BALANCE("余额不足"),
    INVALID_CREDENTIALS("用户名或密码错误"),
    USERNAME_EXISTS("用户名已存在"),
    UNAUTHORIZED("未登录或会话已过期"),
    ACCOUNT_NOT_FOUND("账户不存在"),
    INTERNAL_ERROR("系统内部错误");

    private final String message;
    ErrorCode(String message) { this.message = message; }
    public String message() { return message; }
}

package com.campusdash.service.auth;

import java.util.Optional;

/** 为已验证的账号管理登录凭证；账号与密码校验由 AccountService 负责。 */
public interface AuthService {

    /** 为已验证的 userId 签发 token。同一用户可持有多个 token（多端） */
    String login(long userId);

    /** token -> userId。不存在或已过期返回 empty */
    Optional<Long> resolve(String token);

}

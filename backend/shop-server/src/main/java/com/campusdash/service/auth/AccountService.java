package com.campusdash.service.auth;

import com.campusdash.common.BizException;
import com.campusdash.common.ErrorCode;
import com.campusdash.common.SnowflakeIdGenerator;
import com.campusdash.dto.auth.AccountLoginSession;
import com.campusdash.mapper.auth.UserMapper;
import com.campusdash.mapper.wallet.WalletMapper;
import com.campusdash.entity.wallet.WalletAccount;
import com.campusdash.entity.wallet.AccountType;
import com.campusdash.entity.auth.UserAccount;
import com.campusdash.common.Money;
import com.baomidou.mybatisplus.core.toolkit.Wrappers;

import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.dao.DuplicateKeyException;
import org.springframework.security.crypto.password.PasswordEncoder;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.nio.charset.StandardCharsets;
import java.util.Locale;

/** 账号密码认证：从数据库查用户，校验通过后才签发登录凭证。 */
@Service
public class AccountService {

    @Autowired private UserMapper users;
    @Autowired private WalletMapper wallets;

    @Autowired private PasswordEncoder passwords;

    @Autowired private SnowflakeIdGenerator ids;

    @Autowired private AuthService sessions;

    @Transactional(rollbackFor = Exception.class)
    public long register(String username, String password) {
        String name = normalizeUsername(username);
        validatePassword(password);
        long userId = ids.nextId();
        try {
            users.insert(new UserAccount(userId,name,passwords.encode(password),true));//encode:对密码加密
        } catch (DuplicateKeyException conflict) {
            throw new BizException(ErrorCode.USERNAME_EXISTS);
        }
        wallets.insert(new WalletAccount(ids.nextId(),userId,AccountType.USER,Money.ZERO,Money.ZERO,0));
        return userId;
    }

    public AccountLoginSession login(String username, String password) {
        if (username == null
                || password == null
                || password.isEmpty()
                || password.getBytes(StandardCharsets.UTF_8).length > 72) {
            throw new BizException(ErrorCode.INVALID_CREDENTIALS);
        }
        String name = username.strip().toLowerCase(Locale.ROOT);
        if (!name.matches("[a-z0-9_]{3,32}")) throw new BizException(ErrorCode.INVALID_CREDENTIALS);
        var user =
                java.util.Optional.ofNullable(users.selectOne(Wrappers.<UserAccount>query().eq("username",name)))
                        .orElseThrow(() -> new BizException(ErrorCode.INVALID_CREDENTIALS));
        if (!user.enabled() || !passwords.matches(password, user.passwordHash())) {
            throw new BizException(ErrorCode.INVALID_CREDENTIALS);
        }
        String token = sessions.login(user.id());
        return new AccountLoginSession(user.id(), token);
    }

    private String normalizeUsername(String username) {
        String name = username == null ? "" : username.strip().toLowerCase(Locale.ROOT);
        if (!name.matches("[a-z0-9_]{3,32}"))
            throw new BizException(ErrorCode.INVALID_REQUEST, "用户名须为 3 至 32 位字母、数字或下划线");
        return name;
    }

    private void validatePassword(String password) {
        if (password == null
                || password.length() < 8
                || password.getBytes(StandardCharsets.UTF_8).length > 72) {
            throw new BizException(ErrorCode.INVALID_REQUEST, "密码至少 8 位，UTF-8 长度不超过 72 字节");
        }
    }
}

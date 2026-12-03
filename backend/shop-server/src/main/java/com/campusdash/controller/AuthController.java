package com.campusdash.controller;

import com.campusdash.common.BizException;
import com.campusdash.common.ErrorCode;
import com.campusdash.common.Result;
import com.campusdash.dto.auth.AuthLoginRequest;
import com.campusdash.service.auth.AccountService;

import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.web.bind.annotation.*;

import java.util.LinkedHashMap;
import java.util.Map;

/** 账号注册、登录与退出；登录成功后返回 短期 JWT。 */
@RestController
@RequestMapping("/api/auth")
public class AuthController {

    @Autowired private AccountService accountService;

    @PostMapping("/login")
    public Result<Map<String, Object>> login(@RequestBody AuthLoginRequest req) {
        if (req == null) throw new BizException(ErrorCode.INVALID_CREDENTIALS);
        var session = accountService.login(req.username(), req.password());
        Map<String, Object> data = new LinkedHashMap<>();
        data.put("token", session.token());
        data.put("userId", session.userId());
        return Result.ok(data);
    }

    @PostMapping("/register")
    public Result<Map<String, Object>> register(@RequestBody AuthLoginRequest req) {
        if (req == null) throw new BizException(ErrorCode.INVALID_REQUEST);
        long userId = accountService.register(req.username(), req.password());
        return Result.ok(Map.of("userId", userId));
    }

    @PostMapping("/logout")
    public Result<Void> logout() {
        return Result.ok(null); // 客户端移除凭证，已签发的 JWT 到期失效。
    }
}

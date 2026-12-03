package com.campusdash.controller;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.Mockito.*;

import com.campusdash.common.BizException;
import com.campusdash.dto.auth.AccountLoginSession;
import com.campusdash.dto.auth.AuthLoginRequest;
import com.campusdash.service.auth.AccountService;

import org.junit.jupiter.api.Test;


class AuthControllerTest {

    @Test
    void login_uses_verified_account_identity() {
        var accounts = mock(AccountService.class);
        when(accounts.login("alice", "correct-password"))
                .thenReturn(new AccountLoginSession(123L, "access"));
        var result =
                com.campusdash.support.TestBeans.create(
                                AuthController.class,
                                new String[] {"accountService"}, accounts)
                        .login(new AuthLoginRequest("alice", "correct-password"));
        assertEquals(123L, result.data().get("userId"));
        assertEquals("access", result.data().get("token"));
    }

    @Test
    void missing_request_cannot_issue_token() {
        var accounts = mock(AccountService.class);
        assertThrows(
                BizException.class,
                () ->
                        com.campusdash.support.TestBeans.create(
                                        AuthController.class,
                                        new String[] {"accountService"}, accounts)
                                .login(null));
        verifyNoInteractions(accounts);
    }

    @Test
    void registration_delegates_to_account_service() {
        var accounts = mock(AccountService.class);
        when(accounts.register("alice", "correct-password")).thenReturn(123L);
        assertEquals(
                123L,
                com.campusdash.support.TestBeans.create(
                                AuthController.class,
                                new String[] {"accountService"}, accounts)
                        .register(new AuthLoginRequest("alice", "correct-password"))
                        .data()
                        .get("userId"));
    }

}

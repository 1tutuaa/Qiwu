package com.campusdash.service.auth;
import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.Mockito.*;
import com.campusdash.common.BizException;
import com.campusdash.common.SnowflakeIdGenerator;
import com.campusdash.entity.auth.UserAccount;
import com.campusdash.mapper.auth.UserMapper;
import com.campusdash.mapper.wallet.WalletMapper;
import org.junit.jupiter.api.Test;
import org.springframework.security.crypto.bcrypt.BCryptPasswordEncoder;

class AccountServiceTest {
    final UserMapper users=mock(UserMapper.class);
    final WalletMapper wallets=mock(WalletMapper.class);
    final AuthService sessions=mock(AuthService.class);
    final BCryptPasswordEncoder passwords=new BCryptPasswordEncoder(4);
    final AccountService service=com.campusdash.support.TestBeans.create(AccountService.class,
            new String[]{"users","wallets","passwords","ids","sessions"},users,wallets,passwords,new SnowflakeIdGenerator(22),sessions);

    @Test void correct_password_for_enabled_user_issues_token() {
        var user=new UserAccount(8001,"alice",passwords.encode("correct-password"),true);
        when(users.selectOne(any())).thenReturn(user);
        when(sessions.login(8001)).thenReturn("token");
        assertEquals(8001,service.login(" Alice ","correct-password").userId());
        assertThrows(BizException.class,()->service.login("alice","wrong-password"));
        when(users.selectOne(any())).thenReturn(null);
        assertThrows(BizException.class,()->service.login("unknown","correct-password"));
        verify(sessions,times(1)).login(8001);
    }
    @Test void disabled_user_and_missing_credentials_are_rejected() {
        when(users.selectOne(any())).thenReturn(new UserAccount(8001,"alice",passwords.encode("correct-password"),false));
        assertThrows(BizException.class,()->service.login("alice","correct-password"));
        assertThrows(BizException.class,()->service.login(null,null));
        verifyNoInteractions(sessions,wallets);
    }
    @Test void registration_hashes_password_and_initializes_wallet() {
        long id=service.register("Alice","correct-password");
        verify(users).insert(argThat((UserAccount user)->user.id()==id && user.username().equals("alice")
                && !user.passwordHash().equals("correct-password") && passwords.matches("correct-password",user.passwordHash())));
        verify(wallets).insert(argThat((com.campusdash.entity.wallet.WalletAccount wallet)->wallet.ownerId()==id
                && wallet.available().cents()==0 && wallet.frozen().cents()==0));
    }
    @Test void invalid_registration_does_not_write_database() {
        assertThrows(BizException.class,()->service.register("ab","correct-password"));
        assertThrows(BizException.class,()->service.register("alice","short"));
        assertThrows(BizException.class,()->service.register("alice","密".repeat(25)));
        verifyNoInteractions(users,wallets,sessions);
    }
}

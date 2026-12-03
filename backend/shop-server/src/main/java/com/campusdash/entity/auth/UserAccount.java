package com.campusdash.entity.auth;
import com.baomidou.mybatisplus.annotation.*;

/** 用户凭据只在服务端使用，不作为接口响应返回。 */
@TableName("shop_user")
public record UserAccount(@TableId(type = IdType.INPUT) long id, String username, String passwordHash, boolean enabled) {}

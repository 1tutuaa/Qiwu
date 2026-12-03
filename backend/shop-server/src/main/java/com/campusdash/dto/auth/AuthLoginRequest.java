package com.campusdash.dto.auth;
//专门用来承载数据的类,username(),password()方法自动生成
public record AuthLoginRequest(String username, String password) {}

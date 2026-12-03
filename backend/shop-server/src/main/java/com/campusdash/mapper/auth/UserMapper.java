package com.campusdash.mapper.auth;
import com.baomidou.mybatisplus.core.mapper.BaseMapper;
import com.campusdash.entity.auth.UserAccount;
import org.apache.ibatis.annotations.Mapper;
@Mapper
public interface UserMapper extends BaseMapper<UserAccount> {}

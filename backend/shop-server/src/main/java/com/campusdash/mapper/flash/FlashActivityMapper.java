package com.campusdash.mapper.flash;

import com.baomidou.mybatisplus.core.mapper.BaseMapper;
import com.campusdash.entity.flash.FlashActivity;

import org.apache.ibatis.annotations.Mapper;

@Mapper
public interface FlashActivityMapper extends BaseMapper<FlashActivity> {
    FlashActivity lock(long id);
}

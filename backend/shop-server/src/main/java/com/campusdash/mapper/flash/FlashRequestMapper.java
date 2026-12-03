package com.campusdash.mapper.flash;

import com.baomidou.mybatisplus.core.mapper.BaseMapper;
import com.campusdash.entity.flash.FlashRequest;

import org.apache.ibatis.annotations.Mapper;

@Mapper
public interface FlashRequestMapper extends BaseMapper<FlashRequest> {
    FlashRequest lock(long id);
}

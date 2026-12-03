package com.campusdash.mapper.commerce;
import com.baomidou.mybatisplus.core.mapper.BaseMapper;
import com.baomidou.mybatisplus.core.toolkit.Wrappers;
import com.campusdash.entity.commerce.Order;
import com.campusdash.entity.commerce.Line;
import org.apache.ibatis.annotations.Mapper;
import java.util.*;

@Mapper
public interface OrderMapper extends BaseMapper<Order> {
    /** 一对多关联映射使用 XML；同一订单的状态裁决先取得行锁。 */
    List<Line> lines(long id);
    Optional<Order> lock(long id);
    default Optional<Order> find(long id,long buyer) {
        return Optional.ofNullable(selectOne(Wrappers.<Order>query().eq("id",id).eq("buyer_id",buyer)));
    }
    default List<Order> mine(long buyer) { return selectList(Wrappers.<Order>query().eq("buyer_id",buyer).orderByDesc("id").last("LIMIT 50")); }
    default boolean markPaid(long id) {
        return update(null,Wrappers.<Order>update().eq("id",id).eq("status","PENDING_PAYMENT")
                .apply("expires_at > NOW(3)").set("status","PAID").setSql("paid_at=NOW(3),version=version+1")) == 1;
    }
    default boolean markCancelled(long id,boolean onlyExpired,String reason) {
        var update=Wrappers.<Order>update().eq("id",id).eq("status","PENDING_PAYMENT")
                .set("status","CANCELLED").set("close_reason",reason).setSql("version=version+1");
        if(onlyExpired) update.apply("expires_at <= NOW(3)");
        return update(null,update) == 1;
    }
    default List<Long> expired(int limit) {
        return selectObjs(Wrappers.<Order>query().select("id").eq("status","PENDING_PAYMENT").apply("expires_at <= NOW(3)")
                .orderByAsc("expires_at").last("LIMIT "+Math.min(Math.max(limit,1),1000)))
                .stream().map(value -> ((Number)value).longValue()).toList();
    }
}

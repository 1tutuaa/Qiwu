package com.campusdash.mapper.commerce;
import com.baomidou.mybatisplus.core.mapper.BaseMapper;
import com.baomidou.mybatisplus.core.toolkit.Wrappers;
import com.campusdash.entity.commerce.Quote;
import org.apache.ibatis.annotations.*;
import java.sql.Timestamp;
import java.util.Optional;

@Mapper
public interface CheckoutMapper extends BaseMapper<Quote> {
    @Select("SELECT NOW(3)")
    Timestamp databaseNow();
    default long now() { return databaseNow().getTime(); }
    Optional<Quote> lockQuote(@Param("id") String id,@Param("buyer") long buyer);
    default Optional<Quote> findQuote(long buyer, String quoteId) {
        return Optional.ofNullable(selectOne(Wrappers.<Quote>query()
                .eq("buyer_id", buyer).eq("id", quoteId)));
    }

    default void bindOrder(long buyer, String quoteId, long orderId) {
        int changed = update(null, Wrappers.<Quote>update()
                .eq("id", quoteId).eq("buyer_id", buyer).isNull("order_id")
                .set("order_id", orderId));
        if (changed != 1) throw new IllegalStateException("锁定的报价未能绑定订单");
    }
}

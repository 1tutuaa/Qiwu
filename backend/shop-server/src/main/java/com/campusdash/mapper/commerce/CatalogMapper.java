package com.campusdash.mapper.commerce;
import com.campusdash.dto.commerce.ProductSearch;
import com.baomidou.mybatisplus.core.mapper.BaseMapper;
import com.baomidou.mybatisplus.core.toolkit.Wrappers;
import com.campusdash.entity.commerce.Sku;
import com.campusdash.entity.commerce.Category;
import com.campusdash.entity.commerce.Product;
import com.campusdash.entity.commerce.QuoteLine;
import org.apache.ibatis.annotations.*;
import java.util.*;

/** 商品联表与游标查询使用 XML；库存条件更新在数据库原子执行。 */
@Mapper
public interface CatalogMapper extends BaseMapper<Sku> {
    List<Category> categories();
    List<Product> searchRows(@Param("spec") ProductSearch spec, @Param("limit") int limit);
    default List<Product> search(String query, String category, Long maxPrice) {
        return searchPage(new ProductSearch(query,category,maxPrice,"",List.of(),null,false,"",100)).products();
    }
    default ProductSearch.Page searchPage(ProductSearch spec) {
        List<Product> rows = searchRows(spec, spec.size()+1);
        boolean more = rows.size() > spec.size();
        List<Product> page = List.copyOf(rows.subList(0,Math.min(rows.size(),spec.size())));
        return new ProductSearch.Page(page, more ? page.get(page.size()-1).skuId() : null);
    }
    Optional<Product> find(String skuId);
    int reserveStock(QuoteLine line);
    int updateSku(@Param("id") String id, @Param("price") long price,
                  @Param("specification") String specification, @Param("active") boolean active);
    default int commitStock(String skuId,int quantity) {
        return update(null,Wrappers.<Sku>lambdaUpdate().eq(Sku::getId,skuId).ge(Sku::getReserved,quantity)
                .setDecrBy(Sku::getReserved,quantity).setIncrBy(Sku::getSold,quantity).setIncrBy(Sku::getVersion,1));
    }
    default int releaseStock(String skuId,int quantity) {
        return update(null,Wrappers.<Sku>lambdaUpdate().eq(Sku::getId,skuId).ge(Sku::getReserved,quantity)
                .setDecrBy(Sku::getReserved,quantity).setIncrBy(Sku::getAvailable,quantity).setIncrBy(Sku::getVersion,1));
    }
    default void commit(String skuId, int quantity) { require(commitStock(skuId,quantity)); }
    default void release(String skuId, int quantity) { require(releaseStock(skuId,quantity)); }
    private static void require(int rows) { if (rows != 1) throw new IllegalStateException("库存预占不一致，事务回滚"); }
}

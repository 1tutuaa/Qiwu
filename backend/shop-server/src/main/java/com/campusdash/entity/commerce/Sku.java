package com.campusdash.entity.commerce;

import com.baomidou.mybatisplus.annotation.IdType;
import com.baomidou.mybatisplus.annotation.TableId;
import com.baomidou.mybatisplus.annotation.TableName;

/** 可独立定价和扣库存的商品规格。 */
@TableName("shop_sku")
public class Sku {
    @TableId(type = IdType.INPUT)
    private String id;
    private String productId;
    private String specification;
    private long priceCents;
    private boolean active;
    private String material;
    private Integer capacityMl;
    private int available;
    private int reserved;
    private int sold;
    private long version;

    public String getId() { return id; }
    public void setId(String value) { id = value; }
    public String getProductId() { return productId; }
    public void setProductId(String value) { productId = value; }
    public String getSpecification() { return specification; }
    public void setSpecification(String value) { specification = value; }
    public long getPriceCents() { return priceCents; }
    public void setPriceCents(long value) { priceCents = value; }
    public boolean isActive() { return active; }
    public void setActive(boolean value) { active = value; }
    public String getMaterial() { return material; }
    public void setMaterial(String value) { material = value; }
    public Integer getCapacityMl() { return capacityMl; }
    public void setCapacityMl(Integer value) { capacityMl = value; }
    public int getAvailable() { return available; }
    public void setAvailable(int value) { available = value; }
    public int getReserved() { return reserved; }
    public void setReserved(int value) { reserved = value; }
    public int getSold() { return sold; }
    public void setSold(int value) { sold = value; }
    public long getVersion() { return version; }
    public void setVersion(long value) { version = value; }
}

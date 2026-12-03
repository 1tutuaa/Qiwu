package com.campusdash.entity.commerce;
import com.baomidou.mybatisplus.annotation.*;

@TableName(value="shop_order_item", autoResultMap=true)
public class OrderItemRow {
    private long orderId;
    private String skuId;
    private String productId;
    private String title;
    private String specification;
    private long priceCents;
    private int quantity;
    private String reservationStatus = "HELD";
    public OrderItemRow() {}
    public OrderItemRow(long orderId, String skuId, String productId, String title, String specification, long priceCents, int quantity) {
        this.orderId=orderId;
        this.skuId=skuId;
        this.productId=productId;
        this.title=title;
        this.specification=specification;
        this.priceCents=priceCents;
        this.quantity=quantity;
    }
    public long getOrderId() { return orderId; }
    public void setOrderId(long value) { this.orderId=value; }
    public String getSkuId() { return skuId; }
    public void setSkuId(String value) { this.skuId=value; }
    public String getProductId() { return productId; }
    public void setProductId(String value) { this.productId=value; }
    public String getTitle() { return title; }
    public void setTitle(String value) { this.title=value; }
    public String getSpecification() { return specification; }
    public void setSpecification(String value) { this.specification=value; }
    public long getPriceCents() { return priceCents; }
    public void setPriceCents(long value) { this.priceCents=value; }
    public String getReservationStatus() { return reservationStatus; }
    public void setReservationStatus(String value) { this.reservationStatus = value; }
    public int getQuantity() { return quantity; }
    public void setQuantity(int value) { this.quantity=value; }
}

-- 独立演示 SKU；只补缺失记录，不重置已有库存或活动。
INSERT IGNORE INTO shop_product(id,title,category,description,active)
VALUES('qiwu-flash-demo','限量活动体验商品','DEMO','仅用于学习异步下单与库存划拨',TRUE);
INSERT IGNORE INTO shop_sku(id,product_id,specification,price_cents,active,available)
VALUES('HK-FLASH-DEMO','qiwu-flash-demo','演示规格',1000,TRUE,100);

if redis.call('EXISTS',KEYS[1])==1 then return 0 end
redis.call('HSET',KEYS[1],'stock',ARGV[1],'start',ARGV[2],'end',ARGV[3])
-- 准入 Hash 随活动到期；在途申请和发件箱记录独立保留至消费完成。
redis.call('PEXPIREAT', KEYS[1], ARGV[3])
return 1

-- MySQL 终态确定后发布回执；失败时按申请所有权归还，重复执行安全。
local req = cjson.decode(ARGV[1])
local old = redis.call('GET', KEYS[2])
if old then
    local saved = cjson.decode(old)
    if saved.status == 'SUCCESS' and req.status ~= 'SUCCESS' then return 0 end
end
if req.status == 'FAILED' and redis.call('HGET', KEYS[1], 'b:'..req.buyerId) == req.id then
    redis.call('HDEL', KEYS[1], 'b:'..req.buyerId)
    redis.call('HINCRBY', KEYS[1], 'stock', 1)
end
redis.call('HDEL', KEYS[1], 'p:'..req.id)
redis.call('SET', KEYS[2], ARGV[1], 'EX', ARGV[2])
redis.call('SET', KEYS[3], ARGV[1], 'EX', ARGV[2])
return 1

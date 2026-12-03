-- 分批接管升级前未完成的申请，保留旧消息的轮次及 Broker 接收状态。
local activity = ARGV[1]
local function move(request, entry, action, score)
    if redis.call('ZADD', KEYS[1], 'NX', score, request) == 1 then
        redis.call('HSET', KEYS[2], request, entry..'/'..action)
        if score ~= '+inf' then redis.call('SADD', KEYS[3], activity) end
    end
end
for _, entry in ipairs(redis.call('HRANDFIELD', KEYS[4], 100)) do
    local signature = redis.call('HGET', KEYS[4], entry)
    local request, action = string.match(signature, '^(%d+)/(%a+)$')
    move(request, entry, action, '+inf')
    redis.call('HDEL', KEYS[4], entry)
end
for _, row in ipairs(redis.call('XRANGE', KEYS[5], '-', '+', 'COUNT', 100)) do
    move(row[2][2], row[1], row[2][4] or 'RETRY', 0)
    redis.call('XACK', KEYS[5], 'flash-orders', row[1])
    redis.call('XDEL', KEYS[5], row[1])
end
if redis.call('EXISTS', KEYS[5]) == 1 and redis.call('XLEN', KEYS[5]) == 0 then
    redis.call('DEL', KEYS[5])
    redis.call('SREM', KEYS[6], activity)
end
for _, request in ipairs(redis.call('ZRANGE', KEYS[7], 0, 99)) do
    move(request, request..'-0', 'RETRY', 0)
    redis.call('ZREM', KEYS[7], request)
    redis.call('HDEL', KEYS[8], request)
end
return 1

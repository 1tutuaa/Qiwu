-- 发件箱 ZSet 保留申请号直到消费者完成。+inf 将已交给 MQ 或待人工的申请移出到期扫描。
local op, activity, entry, request, action, detail, lease, baseDelay = unpack(ARGV)
local score = redis.call('ZSCORE', KEYS[1], request)
local round = redis.call('HGET', KEYS[5], request) or request..'-0/RETRY'
-- 旧版消费者的消息可能先于活动迁移抵达，按原消息 ID 原子接管。
if not score then
    local signature = redis.call('HGET', KEYS[6], entry)
    local old = redis.call('XRANGE', KEYS[7], entry, entry)
    local oldQueued = #old > 0 and old[1][2][2] == request and (old[1][2][4] or 'RETRY') == action
    if signature ~= request..'/'..action and not oldQueued then return 0 end
    round = entry..'/'..action
    redis.call('HSET', KEYS[5], request, round)
    redis.call('HDEL', KEYS[6], entry)
    if oldQueued then
        redis.call('XACK', KEYS[7], 'flash-orders', entry)
        redis.call('XDEL', KEYS[7], entry)
    end
    score = 'inf'
    redis.call('ZADD', KEYS[1], '+inf', request)
end
if round ~= entry..'/'..action then return 0 end
if op == 'send-failed' then
    -- 忽略租期已被其他转发者更新，或已被 Broker 确认的迟到异常。
    if redis.call('HGET', KEYS[5], 'lease:'..request) ~= lease then return 0 end
    redis.call('HDEL', KEYS[5], 'lease:'..request)
    local last = redis.call('HGET', KEYS[3], entry)
    local failures = last and cjson.decode(last).failures + 1 or 1
    local failure = cjson.decode(detail)
    failure.failures = failures
    detail = cjson.encode(failure)
    redis.call('HSET', KEYS[3], entry, detail)
    if failures <= 3 then
        local t = redis.call('TIME')
        local now = t[1]*1000 + math.floor(t[2]/1000)
        redis.call('ZADD', KEYS[1], now + tonumber(baseDelay) * 2^(failures - 1), request)
        return 1
    end
    op = 'review'
end
redis.call('HDEL', KEYS[5], 'lease:'..request)
if op == 'done' then
    redis.call('ZREM', KEYS[1], request)
    redis.call('HDEL', KEYS[5], request)
    redis.call('HDEL', KEYS[3], entry)
else
    if op == 'review' then
        local last = redis.call('HGET', KEYS[3], entry)
        if last and cjson.decode(last).category ~= 'BROKER_SEND' then detail = last end
        redis.call('XADD', KEYS[4], '*', 'detail', detail)
        redis.call('PERSIST', KEYS[4])
        redis.call('HSET', KEYS[5], request, 'review/'..entry)
        redis.call('HDEL', KEYS[3], entry)
    elseif op == 'failed' then
        redis.call('HSET', KEYS[3], entry, detail)
    elseif op == 'sent' or op == 'active' then
        local last = redis.call('HGET', KEYS[3], entry)
        if last and cjson.decode(last).category == 'BROKER_SEND' then redis.call('HDEL', KEYS[3], entry) end
    else
        return redis.error_reply('Unknown outbox operation')
    end
    redis.call('ZADD', KEYS[1], '+inf', request)
end
if redis.call('ZCOUNT', KEYS[1], '-inf', '(+inf') == 0 then redis.call('SREM', KEYS[2], activity) end
return 1

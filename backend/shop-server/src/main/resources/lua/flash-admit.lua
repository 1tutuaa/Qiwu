-- 活动、幂等回执、申请详情、本场 ZSet 发件箱、有待处理消息的活动集合。
local function typeok(key, expected)
    local kind = redis.call('TYPE', key).ok
    return kind == 'none' or kind == expected
end
if not typeok(KEYS[1], 'hash') or not typeok(KEYS[2], 'string')
    or not typeok(KEYS[3], 'string') or not typeok(KEYS[4], 'zset') or not typeok(KEYS[5], 'set') then return redis.error_reply('FLASH_KEY_TYPE') end
local req = cjson.decode(ARGV[1]) -- ID 始终按字符串处理
local old = redis.call('GET', KEYS[2])
if old then
    local saved = cjson.decode(old)
    if saved.activityId ~= req.activityId or saved.address ~= req.address then
        return cjson.encode({error='REQUEST_CONFLICT'})
    end
    return old
end
local failure = ''
local stock = tonumber(redis.call('HGET', KEYS[1], 'stock'))
if redis.call('EXISTS', KEYS[1]) == 0 then failure = 'FLASH_NOT_READY'
elseif redis.call('HGET', KEYS[1], 'b:'..req.buyerId) then failure = 'FLASH_BUYER_LIMIT'
else
    local t = redis.call('TIME')
    local now = t[1]*1000 + math.floor(t[2]/1000)
    local starts = tonumber(redis.call('HGET', KEYS[1], 'start'))
    local ends = tonumber(redis.call('HGET', KEYS[1], 'end'))
    if not starts or not ends or not stock then failure = 'FLASH_NOT_READY'
    elseif now < starts or now >= ends then failure = 'ACTIVITY_NOT_OPEN'
    elseif stock <= 0 then failure = 'FLASH_SOLD_OUT'
    else
        req.status = 'QUEUED'
        local payload = cjson.encode(req)
        redis.call('ZADD', KEYS[4], now, req.id)
        redis.call('SADD', KEYS[5], req.activityId)
        redis.call('HINCRBY', KEYS[1], 'stock', -1)
        redis.call('HSET', KEYS[1], 'b:'..req.buyerId, req.id, 'p:'..req.id, '1')
        redis.call('SET', KEYS[2], payload)
        redis.call('SET', KEYS[3], payload)
        return payload
    end
end
-- 尚未受理，没有可查询的申请 ID；客户端保留原幂等键稍后重试。
if failure == 'FLASH_NOT_READY' then return cjson.encode({error=failure}) end
req.status = 'FAILED'
req.failureCode = failure
req.compensated = true -- 拒绝请求没有取得名额
local payload = cjson.encode(req)
redis.call('SET', KEYS[2], payload, 'EX', ARGV[2])
redis.call('SET', KEYS[3], payload, 'EX', ARGV[2])
return payload

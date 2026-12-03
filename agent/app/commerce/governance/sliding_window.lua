-- 一个用户对应一个 ZSET。member 是请求 UUID，score 是 Redis 服务端的毫秒时间。
-- 整段脚本由 Redis 原子执行，避免并发请求同时看到剩余额度并一起通过。
local key = KEYS[1]
local window_ms = tonumber(ARGV[1])
local limit = tonumber(ARGV[2])
local request_id = ARGV[3]

local clock = redis.call('TIME')
local now_ms = tonumber(clock[1]) * 1000 + math.floor(tonumber(clock[2]) / 1000)

-- 窗口采用 (now - window, now]，恰好到期的记录也应移出。
redis.call('ZREMRANGEBYSCORE', key, '-inf', now_ms - window_ms)

-- 同一次脚本请求如果被重放，沿用原来的放行结果，避免重复计数。
if redis.call('ZSCORE', key, request_id) then
    return {1, 0}
end

local count = redis.call('ZCARD', key)
if count >= limit then
    -- 通常取最早的一条。若运行时调低了 limit，需要等足够多的旧记录移出。
    local position = count - limit
    local oldest = redis.call('ZRANGE', key, position, position, 'WITHSCORES')
    local retry_ms = tonumber(oldest[2]) + window_ms - now_ms
    -- 拒绝时不新增记录、不续期，反复点击不会把限流时间往后推。
    return {0, math.max(1, math.ceil(retry_ms / 1000))}
end

redis.call('ZADD', key, now_ms, request_id)
-- 最新一条记录移出窗口后，整份计数即可自然过期。
redis.call('PEXPIRE', key, window_ms)
return {1, 0}

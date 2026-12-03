-- member 是原申请号，score 是最早可转发时刻。领取和延后下次可见时间原子完成。
local t = redis.call('TIME')
local now = t[1]*1000 + math.floor(t[2]/1000)
local due = redis.call('ZRANGEBYSCORE', KEYS[1], '-inf', now, 'LIMIT', 0, 32)
local result = {}
for _, id in ipairs(due) do
    local round = redis.call('HGET', KEYS[2], id) or id..'-0/RETRY'
    local source, action = string.match(round, '^([^/]+)/([^/]+)$')
    redis.call('ZADD', KEYS[1], now + tonumber(ARGV[1]), id)
    redis.call('HSET', KEYS[2], 'lease:'..id, ARGV[2])
    table.insert(result, source)
    table.insert(result, id)
    table.insert(result, action)
end
return result

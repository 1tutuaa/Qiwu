-- 人工待办按原申请号重排；新轮次阻止迟到的旧消息清理此申请。
local items = redis.call('XRANGE', KEYS[1], ARGV[1], ARGV[1], 'COUNT', 1)
if #items == 0 then return 0 end
local detail = cjson.decode(items[1][2][2])
local request = detail.requestId
local prior = string.match(detail.sourceId, '^'..request..'%-(%d+)$')
local nextRound = request..'-'..tostring(tonumber(prior or '0') + 1)
local action = ARGV[3] == 'REJECT' and 'REJECT' or detail.action
redis.call('HSET', KEYS[4], request, nextRound..'/'..action)
redis.call('ZADD', KEYS[2], 0, request)
redis.call('SADD', KEYS[3], ARGV[2])
redis.call('XDEL', KEYS[1], ARGV[1])
return 1

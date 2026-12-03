-- 返回下一页游标，以及交替排列的记录 ID、JSON。0 表示最后一页。
local result = {'0'}
local count = tonumber(ARGV[3])
if ARGV[1] == 'dead' then
    local start = ARGV[2] == '0' and '+' or '('..ARGV[2]
    local rows = redis.call('XREVRANGE', KEYS[1], start, '-', 'COUNT', count + 1)
    for i = 1, math.min(#rows, count) do
        table.insert(result, rows[i][1])
        table.insert(result, rows[i][2][2])
    end
    if #rows > count then result[1] = rows[count][1] end
else
    local page = redis.call('HSCAN', KEYS[2], ARGV[2], 'COUNT', count)
    result[1] = page[1]
    for _, value in ipairs(page[2]) do table.insert(result, value) end
end
return result

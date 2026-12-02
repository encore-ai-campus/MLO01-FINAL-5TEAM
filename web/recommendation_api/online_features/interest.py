"""Merge interest contributions using the requested session ID."""

def merge_interest(left, right):
    if left is None:
        return dict(right)
    latest = max((left, right), key=lambda item: (item['order'][0], int(item['order'][1]), int(item['order'][2])))
    return {**latest, 'views': left['views'] + right['views'], 'carted': left['carted'] or right['carted']}


def split_interest(snapshots, session_id):
    products = {}
    for snapshot in snapshots:
        for product, sessions in snapshot.items():
            totals = products.setdefault(str(product), {'current_session': None, 'previous_sessions': None})
            for owner, item in sessions.items():
                key = 'current_session' if owner == session_id else 'previous_sessions'
                totals[key] = merge_interest(totals[key], item)
    return [{'product_id': product, **{name: ({k: v for k, v in item.items() if k != 'order'} if item else None)
                                     for name, item in splits.items()}}
            for product, splits in products.items()]


PREPARE_INTEREST = """
local day, day_pos, day_notice
if ARGV[16] ~= '' then
    local current_offset = redis.call('HGET', KEYS[10], 'pos:' .. ARGV[5] .. ':' .. ARGV[1])
    if not current_offset or #current_offset < #ARGV[2]
            or (#current_offset == #ARGV[2] and current_offset < ARGV[2]) then
        day = cjson.decode(redis.call('HGET', KEYS[10], 'state') or '{"products":{},"sessions":{}}')
        local s, kind, product = ARGV[13], ARGV[17], ARGV[16]
        local at, at_ms = ARGV[15], tonumber(ARGV[18])
        day.sessions[s] = math.max(at_ms, day.sessions[s] or at_ms)
        local function update(left, right)
            if not left then return right end
            local a, b = left.order, right.order
            local last = left
            if b[1] > a[1] or (b[1] == a[1] and
               (b[2] > a[2] or (b[2] == a[2] and
               (#b[3] > #a[3] or (#b[3] == #a[3] and b[3] > a[3]))))) then last = right end
            return {views=left.views + right.views, carted=left.carted or right.carted,
                    event_type=last.event_type, event_time_utc=last.event_time_utc, order=last.order}
        end
        if kind == 'view' or kind == 'cart' then
            local items = day.products[product]
            local count = 0
            for _ in pairs(day.products) do count = count + 1 end
            if items or count < 500 then
                items = items or {}
                items[s] = update(items[s], {views=kind == 'view' and 1 or 0, carted=kind == 'cart',
                                             event_type=kind, event_time_utc=at,
                                             order={at, tonumber(ARGV[1]), ARGV[2]}})
                day.products[product] = items
            else
                day_notice = 'product_limit'
            end
        end
        local session_count, closed = 0, {}
        for id, last_at in pairs(day.sessions) do
            session_count = session_count + 1
            if last_at < at_ms - 1800000 then table.insert(closed, {id, last_at}) end
        end
        table.sort(closed, function(a,b) return a[2] < b[2] or (a[2] == b[2] and a[1] < b[1]) end)
        for _, entry in ipairs(closed) do
            if session_count <= 16 then break end
            for _, items in pairs(day.products) do
                if items[entry[1]] then
                    items[''] = update(items[''], items[entry[1]])
                    items[entry[1]] = nil
                end
            end
            day.sessions[entry[1]] = nil
            session_count = session_count - 1
        end
        if session_count > 16 then day_notice = 'open_session_limit' end
        day_pos = 'pos:' .. ARGV[5] .. ':' .. ARGV[1]
    end
end
"""

WRITE_INTEREST = """
if day then
    redis.call('HSET', KEYS[10], 'state', cjson.encode(day), 'run_id', ARGV[5], day_pos, ARGV[2])
    redis.call('HINCRBY', KEYS[10], 'revision', 1)
    redis.call('EXPIRE', KEYS[10], ARGV[19])
end
"""

"""Hold a single live model-check visit until the final ML health result."""
import json
import os
import sys

GUARD = 'data06:live:verification_session'

# Keep the original absolute deadlines. A repeated start must not extend the lease.
PROTECT = """
local guard, pointer, key = KEYS[1], KEYS[2], KEYS[3]
local run, target, session, member = ARGV[1], ARGV[2], ARGV[3], ARGV[4]
if redis.call('HGET', pointer, 'session_id') ~= session or
   redis.call('HGET', key, 'run_id') ~= run or
   not redis.call('ZSCORE', KEYS[4], member) then return 0 end
if redis.call('EXISTS', guard) == 1 then
    if redis.call('HGET', guard, 'run') == run and
       redis.call('HGET', guard, 'target') == target and
       redis.call('HGET', guard, 'member') == member then return 1 end
    return 0
end
local clock = redis.call('TIME')
local now = tonumber(clock[1])*1000 + math.floor(tonumber(clock[2])/1000)
local deadline = now + tonumber(ARGV[5])*1000
local keys = {pointer, key, key .. ':actions', key .. ':recent', key .. ':events'}
local original = {}
for _, name in ipairs(keys) do
    local expiry = redis.call('PEXPIRETIME', name)
    if expiry >= 0 and expiry < deadline then original[name] = expiry end
end
redis.call('HSET', guard, 'run', run, 'target', target, 'session', session,
           'member', member, 'deadline', deadline, 'original', cjson.encode(original))
redis.call('PEXPIREAT', guard, deadline)
for name, _ in pairs(original) do redis.call('PEXPIREAT', name, deadline) end
return 1
"""

RELEASE = """
local guard = KEYS[1]
if redis.call('HGET', guard, 'run') ~= ARGV[1] or
   redis.call('HGET', guard, 'target') ~= ARGV[2] then return 0 end
local session = redis.call('HGET', guard, 'session')
local deadline = tonumber(redis.call('HGET', guard, 'deadline'))
local original = cjson.decode(redis.call('HGET', guard, 'original'))
local pointer = 'rec:feat:current_session:' .. cjson.decode(redis.call('HGET', guard, 'member'))[2]
local key = 'rec:feat:session:' .. session
local same = redis.call('HGET', key, 'run_id') == ARGV[1]
local current = redis.call('HGET', pointer, 'session_id') == session
for name, old in pairs(original) do
    if ((name == pointer and current) or (name ~= pointer and same)) and
       redis.call('PEXPIRETIME', name) == deadline then
        redis.call('PEXPIREAT', name, old)
    end
end
return redis.call('DEL', guard)
"""


def protect(client, run, browser, target, seconds):
    if not all(isinstance(s, str) and s.strip() for s in (run, browser, target)):
        raise ValueError('Missing verification identity')
    if type(seconds) is not int or not 1 <= seconds <= 7 * 86400:
        raise ValueError('Expected a bounded wall-clock lease of at most seven days')
    pointer = 'rec:feat:current_session:' + browser
    session = client.hget(pointer, 'session_id')
    if not session:
        raise ValueError('No current session')
    member = json.dumps([session, browser], separators=(',', ':'))
    keys = [GUARD, pointer, 'rec:feat:session:' + session, f'data06:{run}:session_gc']
    if not client.eval(PROTECT, len(keys), *keys, run, target, session, member, seconds):
        raise ValueError('Visit missing, changed, or another check already holds the lease')


def release(client, run, target):
    return bool(client.eval(RELEASE, 1, GUARD, run, target))


def completed(line, target):
    prefix = 'ML_SERVICE_CHECK '
    if not line.startswith(prefix):
        return False
    try:
        result = json.loads(line[len(prefix):])
    except ValueError:
        return False
    return (isinstance(result, dict) and result.get('run_id') == target
            and result.get('stage') == 'post_switch_recommendation'
            and result.get('status') == 'pass' and result.get('is_fallback') is False
            and type(result.get('returned')) is int and 1 <= result['returned'] <= 10
            and bool(result.get('request_id')))


def terminal(line, target):
    """Only the orchestrator may signal terminal failure after all retries."""
    prefix = 'FINAL_SWITCH_TERMINAL '
    if not line.startswith(prefix):
        return False
    try:
        result = json.loads(line[len(prefix):])
    except ValueError:
        return False
    return (isinstance(result, dict) and result.get('run_id') == target
            and result.get('stage') == 'post_switch_recommendation'
            and result.get('status') in ('failed', 'cancelled') and result.get('final') is True)


def watch(client, run, target, lines):
    for line in lines:
        if completed(line, target) or terminal(line, target):
            return release(client, run, target)
    return False


def main():
    from redis_connection import connect_redis

    run = os.environ['LIVE_RUN_ID']
    target = os.environ['FINAL_TRAINING_RUN_ID']
    with connect_redis(db=1) as client:
        protect(client, run, os.environ['VERIFY_BROWSER_ID'], target, int(os.environ['VERIFY_TTL_SECONDS']))
        print('Verification session protected', flush=True)
        if not watch(client, run, target, sys.stdin):
            raise SystemExit('No matching release. Check lease and reconnect the final health log.')
        print('Verification session released', flush=True)


if __name__ == '__main__':
    main()

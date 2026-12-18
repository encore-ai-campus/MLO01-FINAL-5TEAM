"""Persist a CD candidate only while its deployment has made no changes."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / 'dispatcher'))
import success
import discord_approval

PENDING = 'pending-cd.json'
TICKET = 'pending-ticket.json'
TTL = 24 * 60 * 60
SETTINGS = ('CD_STREAM_ENABLED', 'CD_SPARK_PROFILE', 'CD_STREAM_RUN_ID', 'CD_RECOVERY_PAIRS',
            'CD_TUNNEL_WINDOW', 'CD_DISCORD_APPROVAL_ENABLED', 'CD_DISCORD_GUILD_ID',
            'CD_DISCORD_CHANNEL_ID', 'CD_DISCORD_APPROVER_IDS', 'CD_DISCORD_PRIMARY_APPROVER_ID')
APPROVAL_TTL = 6 * 60 * 60


def read(path):
    return json.loads(path.read_bytes())


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def settings():
    return digest({name: os.getenv(name) for name in SETTINGS})


def revision():
    sha = subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip()
    if not success.COMMIT.fullmatch(sha):
        raise ValueError('Invalid CD checkout SHA')
    return sha


def dev():
    result = subprocess.check_output(['git', 'ls-remote', '--exit-code', 'origin', 'refs/heads/dev'],
                                     text=True, timeout=30, env=dict(os.environ, GIT_TERMINAL_PROMPT='0')).split()
    if len(result) != 2 or result[1] != 'refs/heads/dev' or not success.COMMIT.fullmatch(result[0]):
        raise ValueError('Cannot confirm dev head')
    return result[0]


def atomic_write(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        temp = Path(handle.name)
        try:
            handle.write(json.dumps(data, sort_keys=True, indent=2).encode())
            handle.flush()
            os.fsync(handle.fileno())
            handle.close()
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)


def validate(record):
    candidate = record['candidate']
    if (record['schema'] != 1 or not success.COMMIT.fullmatch(candidate['commit'])
            or type(candidate['schema']) is not int or candidate['schema'] != 1
            or not {'schema', 'commit', 'images', 'manifests'} <= candidate.keys()
            or set(candidate) - {'schema', 'commit', 'images', 'manifests', 'base', 'checks'}):
        raise ValueError('Invalid automatic CD candidate')
    if (type(record['source_build']) is not int or record['source_build'] <= 0
            or type(record['created']) is not int or type(record['attempts']) is not int or record['attempts'] < 0):
        raise ValueError('Invalid pending record')
    if record['candidate_hash'] != digest(candidate) or json.loads(record['candidate_text']) != candidate:
        raise ValueError('Pending candidate changed')
    return candidate


def expired(record, now):
    return not 0 <= now - record['created'] < TTL


def take(root, out, now):
    path = root / PENDING
    if not path.exists():
        return False
    record = read(path)
    candidate = validate(record)
    if expired(record, now) or record['settings'] != settings() or candidate['commit'] != dev():
        path.unlink()
        print('Pending CD candidate expired or no longer matches dev or CD settings.')
        return False
    if revision() != candidate['commit']:
        raise ValueError('Scheduled checkout has not caught up with dev')
    # Jenkins serializes the job. Once taken, only a verified no-write WAIT can requeue it.
    (out / 'candidate.json').write_bytes(record['candidate_text'].encode())
    atomic_write(out / TICKET, record)
    path.unlink()
    return True


def prepare(root, out, now, source_build):
    candidate_text = (out / 'candidate.json').read_bytes().decode()
    candidate = json.loads(candidate_text)
    plan = read(out / 'plan.json')
    if candidate['commit'] != plan['commit'] or candidate['commit'] != revision():
        raise ValueError('Candidate, plan and checkout must match')
    if source_build is None:
        verify(out, now)
        return
    if candidate['commit'] != dev():
        raise ValueError('A newer dev commit is already available')
    record = dict(schema=1, candidate=candidate, candidate_text=candidate_text,
                  candidate_hash=digest(candidate), plan_hash=digest(plan), settings=settings(),
                  source_build=source_build, created=now, attempts=0)
    validate(record)
    path = root / PENDING
    if path.exists():
        previous = read(path)
        validate(previous)
        if previous['source_build'] > source_build:
            raise ValueError('A newer CI build already has a pending candidate')
        if all(record[key] == previous[key] for key in ('settings', 'candidate_hash', 'plan_hash')):
            if not expired(previous, now):
                record.update(created=previous['created'], attempts=previous['attempts'])
        path.unlink()
    atomic_write(out / TICKET, record)


def verify(out, now):
    record = read(out / TICKET)
    validate(record)
    if (expired(record, now) or record['settings'] != settings()
            or record['candidate_text'].encode() != (out / 'candidate.json').read_bytes()
            or record['plan_hash'] != digest(read(out / 'plan.json'))
            or record['candidate']['commit'] != revision() or record['candidate']['commit'] != dev()):
        raise ValueError('Candidate, plan, current dev or CD settings changed')
    return record


def restore_approval(out, now):
    record = verify(out, now)
    approved = record.get('approval')
    if approved is None:
        return False
    _, binding = discord_approval.load_request(out)
    if (approved['decision'] != 'approve' or
            any(approved[key] != value for key, value in binding.items())):
        raise ValueError('Saved Discord decision does not match this release')
    timestamp = datetime.fromisoformat(approved['time'])
    if timestamp.tzinfo is None:
        raise ValueError('Approval time zone missing')
    age = now - timestamp.timestamp()
    if age >= APPROVAL_TTL:
        return False
    if timestamp > datetime.now(timezone.utc):
        raise ValueError('Approval time is in the future')
    # The original verified decision stays bound to the candidate and plan bytes.
    active = dict(approved, approved_build=approved.get('approved_build', approved['build']),
                  build=os.environ['BUILD_NUMBER'])
    atomic_write(out / 'discord-approval.json', active)
    discord_approval.verify(out)
    return True


def save(root, out, now):
    rows = [json.loads(line) for line in (out / 'deployment.jsonl').read_bytes().splitlines()]
    if (not rows or rows[-1]['event'] != 'deferred'
            or any(row['event'] in ('started', 'staging-suspended', 'verified', 'verified-suspended', 'failed',
                                    'error', 'restored', 'manual-recovery', 'lock-retained') for row in rows)):
        raise ValueError('Only a deployment waiting before changes can be saved')
    record = verify(out, now)
    if rows[0]['event'] != 'candidate' or rows[0]['revision'] != record['candidate']['commit']:
        raise ValueError('Wait audit belongs to a different candidate')
    if os.getenv('CD_DISCORD_APPROVAL_ENABLED') == 'true':
        discord_approval.verify(out)
        record['approval'] = read(out / 'discord-approval.json')
    path = root / PENDING
    if path.exists():
        raise ValueError('Another candidate is already pending')
    record['attempts'] += 1
    record['last_checked'] = now
    record['last_reason'] = rows[-1]['reason']
    atomic_write(path, record)
    print('Pending CD candidate saved for the next scheduled check.')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=('take', 'prepare', 'verify', 'save', 'approval'))
    args = parser.parse_args()
    if os.getenv('CD_RECHECK_ENABLED') != 'true' or os.getenv('CD_APPLY_ENABLED') != 'true':
        raise ValueError('Scheduled CD recheck is disabled')
    success.require_mount()
    now = int(time.time())
    if args.action == 'take':
        return 0 if take(success.ROOT, success.OUT, now) else 3
    if args.action == 'prepare':
        origin = os.getenv('CD_PENDING_SOURCE_BUILD')
        prepare(success.ROOT, success.OUT, now, int(origin) if origin else None)
    elif args.action == 'verify':
        verify(success.OUT, now)
    elif args.action == 'approval':
        return 0 if restore_approval(success.OUT, now) else 3
    else:
        save(success.ROOT, success.OUT, now)
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (KeyError, ValueError, TypeError, OSError, subprocess.SubprocessError) as exc:
        sys.exit('Pending CD failed: ' + (str(exc) if type(exc) is ValueError else type(exc).__name__))

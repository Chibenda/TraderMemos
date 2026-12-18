"""Automatic enrollment of newly registered, authorized USD live accounts."""
import json
import os
import time
import uuid
import urllib.request
from pathlib import Path
from sync import save, NoRedirect

API = 'http://127.0.0.1:3000/api/v1/accounts'
DAY = 86400000


def account_id(a):
    return int(a['ctidTraderAccountId'])


def suffix(a):
    return str(a.get('traderLogin', ''))[-4:]


def live_account(accounts, mapping):
    matches = [a for a in accounts if a.get('isLive') is True
               and account_id(a) == int(mapping['source'])]
    if len(matches) != 1 or suffix(matches[0]) != mapping['suffix']:
        raise RuntimeError('Missing or changed broker account: ' + mapping['suffix'])
    return matches[0]


def enable(mapping, initial, now):
    if 'discovery' in mapping:
        raise RuntimeError('Automatic discovery already configured')
    known = {int(m['source']) for m in mapping['mappings']}
    excluded = {account_id(a) for a in initial if account_id(a) not in known}
    excluded.update(account_id(a) for a in initial if suffix(a) == '1930')
    if not known or known & excluded:
        raise RuntimeError('Invalid existing mapping or exclusion')
    mapping['discovery'] = dict(enabled_at=now, excluded_sources=sorted(excluded))


def candidates(mapping, accounts):
    policy = mapping.get('discovery')
    if not policy:
        return []
    known = {int(m['source']) for m in mapping['mappings']}
    excluded = set(policy['excluded_sources'])
    result = []
    seen = set()
    for a in accounts:
        source = account_id(a)
        if source in seen:
            raise RuntimeError('Duplicate broker account ID')
        seen.add(source)
        if source in known or source in excluded or suffix(a) == '1930':
            continue
        if a.get('isLive') is True and suffix(a).isdigit() and len(suffix(a)) == 4:
            result.append(a)
    return result


def journal(token, method='GET', payload=None):
    request = urllib.request.Request(API,
        data=json.dumps(payload).encode() if payload is not None else None,
        headers={'Authorization': 'Bearer '+token, 'Content-Type': 'application/json'},
        method=method)
    client = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    with client.open(request, timeout=20) as response:
        return json.load(response)


def validate_created(account, pending, mapping):
    if (account.get('name') != pending['name'] or account.get('base_currency') != 'USD'
        or account.get('broker') != pending['broker'] or account.get('account_type') != 'margin'):
        raise RuntimeError('New journal metadata mismatch')
    target = str(uuid.UUID(account['id']))
    if target in {m['target'] for m in mapping['mappings']}:
        raise RuntimeError('New journal already mapped')
    return target


def publish(root, mapping):
    # Only journal UUIDs, never access tokens or broker identifiers.
    path = root / 'replay'
    path.mkdir(mode=0o755, exist_ok=True)
    path.chmod(0o755)
    temp = path / 'accounts.tmp'
    with temp.open('w') as f:
        json.dump([m['target'] for m in mapping['mappings']], f)
        f.flush()
        os.fsync(f.fileno())
    temp.chmod(0o644)
    temp.replace(path / 'accounts.json')


def enroll(mapping, a, trader, currency, now, write, config_path):
    policy = mapping['discovery']
    sid = account_id(a)
    ending = suffix(a)
    if currency != 'USD':
        print('Discovery deferred', ending, 'non-USD account', flush=True)
        return None
    registered = int(trader.get('registrationTimestamp') or 0)
    if not policy['enabled_at'] <= registered <= now:
        print('Discovery deferred', ending, 'not newly registered or missing registration date', flush=True)
        return None
    if int(trader['ctidTraderAccountId']) != sid:
        raise RuntimeError('Wrong broker trader metadata')
    broker = str(trader.get('brokerName') or 'cTrader').strip()[:80] or 'cTrader'
    broker = ''.join(c for c in broker if c.isprintable()) or 'cTrader'
    if not write:
        print('Would automatically enroll', ending, broker, flush=True)
        return None
    pending_all = mapping.setdefault('pending_enrollments', {})
    key = str(sid)
    if key in pending_all:
        pending = pending_all[key]
        matches = [x for x in journal(mapping['token']) if x.get('name') == pending['name']]
        if len(matches) != 1:
            print('Enrollment requires reconciliation', ending, flush=True)
            return None
        created = matches[0]
    else:
        # Unique persisted marker makes a lost POST response reconcilable.
        name = f'{broker} cTrader • {ending} [{uuid.uuid4().hex[:12]}]'
        pending = dict(name=name, broker=broker, start=registered, suffix=ending)
        if any(x.get('name') == name for x in journal(mapping['token'])):
            raise RuntimeError('Unexpected journal name collision')
        pending_all[key] = pending
        save(config_path, mapping)
        created = journal(mapping['token'], 'POST', dict(
            name=name, broker=broker, account_type='margin',
            base_currency='USD', starting_balance=0))
    if pending['suffix'] != ending or pending['start'] != registered:
        raise RuntimeError('Pending broker metadata changed')
    target = validate_created(created, pending, mapping)
    new = dict(suffix=ending, source=sid, target=target, start=registered)
    mapping['mappings'].append(new)
    del pending_all[key]
    save(config_path, mapping)
    publish(config_path.parent, mapping)
    print('Automatically enrolled account ending', ending, flush=True)
    return new

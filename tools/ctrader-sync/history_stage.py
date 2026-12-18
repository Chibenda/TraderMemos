"""Build and verify replacement journals; never modify the originals."""
import collections
import datetime as dt
from decimal import Decimal
import fcntl
import hashlib
import json
import os
import secrets
import sys
import urllib.request
import urllib.error
from cash_preview import ROOT, stamp, get
from history_rebuild import TARGETS, cents
from sync import NoRedirect, save

API = 'http://127.0.0.1:3000/api/v1/'
MANIFEST = ROOT / 'rebuild-stage.json'


def require(ok, msg):
    if not ok:
        raise RuntimeError(msg)


def call(token, method, path, data=None, content_type='application/json'):
    req = urllib.request.Request(API+path, data=data, method=method,
            headers={'Authorization':'Bearer '+token, 'Content-Type':content_type})
    client = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    with client.open(req, timeout=120) as response:
        raw = response.read()
        return json.loads(raw) if raw else None


def millis(s):
    return round(dt.datetime.fromisoformat(s.replace('Z','+00:00')).timestamp()*1000)


def scoped(token, path, target):
    rows = get(token, path+'?account_id='+target)
    require(isinstance(rows,list) and all(r['account_id']==target for r in rows),
            'Unexpected account scope')
    return rows


def cash_payload(a):
    rows = []
    for c in a['cash']:
        d = Decimal(c['amount'])
        require(c['kind'] in ('deposit','withdrawal') and
                (d > 0 if c['kind']=='deposit' else d < 0), 'Unexpected cash type or sign')
        rows.append(dict(type=c['kind'], amount=float(d), currency='USD',
                         occurred_at=stamp(c['timestamp']), note='cTrader cash '+c['id']))
    require(len({r['note'] for r in rows}) == len(rows), 'Duplicate cash identifier')
    return rows


def expected_key(t):
    fills = t['trade']['fills']
    first = min(fills, key=lambda f: millis(f['executed_at']))
    direction = 'long' if first['side']=='buy' else 'short'
    qty = sum((Decimal(str(f['quantity'])) for f in fills if f['side']==first['side']), Decimal(0))
    return (t['trade']['symbol'], direction, millis(first['executed_at']),
            t['last'], qty.quantize(Decimal('0.00000001')), cents(t['broker_net']))


def actual_key(t):
    require(t['status']=='closed' and t['instrument_type']=='forex'
            and t['pnl_currency']=='USD' and t['net_pnl'] is not None
            and t['closed_at'] and abs(t['qty_remaining']) < 1e-8, 'Unexpected journal trade')
    return (t['symbol'],t['direction'],millis(t['opened_at']),millis(t['closed_at']),
            Decimal(str(t['qty_opened'])).quantize(Decimal('0.00000001')),cents(t['net_pnl']))


def cash_key(c):
    return (c['note'],c['type'],Decimal(str(c['amount'])),
            c['currency'],millis(c['occurred_at']))


def verify(token, a, target, name):
    x = get(token,'accounts/'+target)
    require(x['id']==target and x['name']==name and x['base_currency']=='USD'
            and x['starting_balance']==0, 'Replacement journal metadata mismatch')
    trades = scoped(token,'trades',target)
    cash = scoped(token,'cash-transactions',target)
    require(collections.Counter(map(expected_key,a['trades'])) ==
            collections.Counter(map(actual_key,trades)), 'Imported position details differ from broker')
    require(collections.Counter(map(cash_key,cash_payload(a))) ==
            collections.Counter(map(cash_key,cash)), 'Imported cash entries differ from broker')
    net = sum((cents(t['net_pnl']) for t in trades),Decimal(0))
    total = cents(net+sum((Decimal(str(c['amount'])) for c in cash),Decimal(0)))
    require(total==cents(a['broker_balance']), 'Imported journal balance differs from broker')
    print(name, '| trades',len(trades),'| cash entries',len(cash),'| net P&L',net,
          '| reconstructed balance',total,'| MATCH',flush=True)


def upload(token, a, target):
    payload = dict(cash_transactions=cash_payload(a),account=dict(starting_balance=0))
    if a['trades']:
        payload['trades']=[t['trade'] for t in a['trades']]
    boundary=secrets.token_hex(20)
    data=(f'--{boundary}\r\nContent-Disposition: form-data; name="account_id"\r\n\r\n{target}\r\n'
          f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="ctrader-lifetime.json"\r\n'
          'Content-Type: application/json\r\n\r\n'+json.dumps(payload)+f'\r\n--{boundary}--\r\n').encode()
    result=call(token,'POST','imports/commit',data,'multipart/form-data; boundary='+boundary)
    require(result['account_id']==target and not result['errors'] and result['skipped']==0
            and result['inserted']==sum(len(t['trade']['fills']) for t in a['trades'])
            and result['cash_inserted']==len(a['cash']), 'Import counts differ from audited source')


def main():
    raw=(ROOT/'rebuild-history.json').read_bytes()
    audit=json.loads(raw)
    mapping=json.loads((ROOT/'mapping.json').read_text())
    require(audit['ready'] is True and len(audit['accounts'])==2
            and {a['suffix'] for a in audit['accounts']}==set(TARGETS), 'Complete matched audit required')
    token=mapping['token']
    require(not MANIFEST.exists(), 'Stage manifest already exists; inspect before retrying')
    old_accounts=[]
    for a in audit['accounts']:
        matches=[m for m in mapping['mappings'] if m['suffix']==a['suffix']]
        require(len(matches)==1 and matches[0]['source']==a['source'] and matches[0]['target']==a['target']
                and a['ready'] is True, 'Existing mapping does not match audit')
        old=get(token,'accounts/'+a['target'])
        require(old['id']==a['target'] and old['name']==TARGETS[a['suffix']]
                and old['base_currency']=='USD', 'Original journal metadata mismatch')
        old_accounts.append(old)
    manifest=dict(audit_sha256=hashlib.sha256(raw).hexdigest(),ready=False,accounts=[])
    save(MANIFEST,manifest)
    for a,old in zip(audit['accounts'],old_accounts):
        name=old['name']+' [history rebuild '+str(audit['generated_at'])+']'
        require(not any(x['name']==name for x in get(token,'accounts')), 'Temporary journal already exists')
        entry=dict(source=a['source'],old=a['target'],name=old['name'],stage_name=name,suffix=a['suffix'])
        manifest['accounts'].append(entry)
        save(MANIFEST,manifest)
        acc=call(token,'POST','accounts',json.dumps(dict(name=name,broker=old['broker'],
                    account_type=old['account_type'],base_currency='USD',starting_balance=0)).encode())
        target=acc['id']
        require(target!=a['target'] and acc['name']==name and acc['user_id']==old['user_id'],
                'Unexpected replacement journal')
        entry['new']=target
        save(MANIFEST,manifest)
        upload(token,a,target)
        verify(token,a,target,name)
        entry['verified']=True
        save(MANIFEST,manifest)
    manifest['ready']=True
    save(MANIFEST,manifest)
    print('STAGING VERIFIED. Original journals and AutoSync mapping unchanged.',flush=True)


if __name__=='__main__':
    os.umask(0o077)
    try:
        with (ROOT/'runner.lock').open('a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            main()
    except Exception as e:
        sys.exit('TraderMemos HTTP status '+str(e.code) if isinstance(e,urllib.error.HTTPError)
                 else str(e) if isinstance(e,RuntimeError) else 'Staging stopped: '+type(e).__name__)

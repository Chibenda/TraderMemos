"""Read-only broker cash polling; idempotent journal writes by broker cash ID."""
import datetime as dt
from decimal import Decimal
import json
import urllib.request
from cash_preview import ROOT, DAY, TYPES, stamp, cash_rows, amount, get
from sync import NoRedirect, save

PREFIX='cTrader cash '


def key(row):
    return PREFIX+str(row['balanceHistoryId'])


def utc_ms(value):
    return round(dt.datetime.fromisoformat(value.replace('Z','+00:00')).timestamp()*1000)


def payload(row,trader,target):
    kind=TYPES.get(row['operationType'])
    delta=amount(row,trader)
    if kind not in ('deposit','withdrawal') or not (delta>0 if kind=='deposit' else delta<0):
        raise RuntimeError('Unsupported broker cash operation; review')
    return dict(account_id=target,type=kind,amount=float(delta),currency='USD',
                occurred_at=stamp(row['changeBalanceTimestamp']),note=key(row))


def verify(actual,expected):
    if (any(actual[k]!=expected[k] for k in ('account_id','type','currency','note'))
        or Decimal(str(actual['amount']))!=Decimal(str(expected['amount']))
        or utc_ms(actual['occurred_at'])!=utc_ms(expected['occurred_at'])
        or actual.get('trade_id') is not None):
        raise RuntimeError('Existing broker cash entry differs; review')


def post(token,data):
    req=urllib.request.Request('http://127.0.0.1:3000/api/v1/cash-transactions',
          data=json.dumps(data).encode(),method='POST',
          headers={'Authorization':'Bearer '+token,'Content-Type':'application/json'})
    client=urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect())
    with client.open(req,timeout=20) as response:
        return json.load(response)


def sync_cash(ws,account,m,trader,end,write,token):
    target=m['target']
    path=ROOT/f'cash-{account}-{target}.json'
    state=json.loads(path.read_text()) if path.exists() else dict(cursor=m['start'])
    if not m['start']<=state['cursor']:
        raise RuntimeError('Invalid cash sync cursor')
    start=max(m['start'],state['cursor']-DAY)
    if end<=start:
        return
    existing={}
    for row in get(token,'cash-transactions?account_id='+target):
        note=row['note']
        if (row['account_id']!=target or not note.startswith(PREFIX)
            or not note[len(PREFIX):].isdigit() or note in existing):
            raise RuntimeError('Cash ledger includes manual or duplicate entries; review')
        existing[note]=row
    pending=state.get('pending')
    if pending:
        if pending['note'] not in existing:
            raise RuntimeError('Unconfirmed cash write; reconcile before retrying')
        verify(existing[pending['note']],pending)
        if write:
            del state['pending']
            save(path,state)
    planned=[payload(row,trader,target) for row in cash_rows(ws,account,start,end)]
    # Check every returned operation before writing any new one.
    for row in planned:
        if row['note'] in existing:
            verify(existing[row['note']],row)
    count=0
    for row in planned:
        if row['note'] in existing:
            continue
        if write:
            state['pending']=row
            save(path,state)
            result=post(token,row)
            verify(result,row)
            del state['pending']
            save(path,state)
        print('Imported cash' if write else 'Would import cash',m['suffix'],row['type'],
              row['amount'],flush=True)
        count+=1
    if write:
        state['cursor']=max(end,state['cursor'])
        save(path,state)
    print('Account ending',m['suffix'],'new cash transactions',count,flush=True)

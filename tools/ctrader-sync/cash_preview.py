"""Read-only cash-flow audit for existing authorized journal mappings."""
import collections
import datetime as dt
from decimal import Decimal
import fcntl
import json
import os
from pathlib import Path
import sys
import time
import urllib.parse
import urllib.request
import websocket
from discover import request
from preview import read
from enrollment import account_id, live_account
from sync import save, NoRedirect

ROOT=Path('/state')
DAY=86400000
TYPES={0:'deposit',1:'withdrawal','BALANCE_DEPOSIT':'deposit','BALANCE_WITHDRAW':'withdrawal'}


def stamp(ms):
    return dt.datetime.fromtimestamp(int(ms)/1000,dt.timezone.utc).isoformat()


def cash_rows(ws,account,start,end):
    seen={}
    while start<end:
        right=min(end,start+7*DAY)
        page=read(ws,account,2143,fromTimestamp=start,toTimestamp=right)
        if page.get('hasMore'):
            raise RuntimeError('Cash history truncated')
        for row in page.get('depositWithdraw',[]):
            ident=int(row['balanceHistoryId'])
            timestamp=int(row['changeBalanceTimestamp'])
            if not start<=timestamp<=right:
                raise RuntimeError('Out-of-range cash flow')
            if ident in seen and seen[ident]!=row:
                raise RuntimeError('Cash flow changed during retrieval')
            seen[ident]=row
        start=right
    return sorted(seen.values(),key=lambda x:(int(x['changeBalanceTimestamp']),int(x['balanceHistoryId'])))


def amount(row, trader):
    digits=row.get('moneyDigits',trader.get('moneyDigits'))
    if digits is None or not 0<=int(digits)<=12:
        raise RuntimeError('Cash flow money precision missing or invalid')
    return Decimal(int(row['delta'])).scaleb(-int(digits))


def get(token,path):
    client=urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect())
    req=urllib.request.Request('http://127.0.0.1:3000/api/v1/'+path,
                                headers={'Authorization':'Bearer '+token})
    with client.open(req,timeout=15) as response:
        return json.load(response)


def main():
    cfg=json.loads((ROOT/'initial.json').read_text())
    mapping=json.loads((ROOT/'mapping.json').read_text())
    ws=websocket.create_connection('wss://live.ctraderapi.com:5036',timeout=15)
    try:
        request(ws,2100,{'clientId':cfg['clientId'],'clientSecret':cfg['clientSecret']})
        if time.time()+600>=cfg.get('expires',0):
            fresh=request(ws,2173,{'refreshToken':cfg['refreshToken']})
            cfg.update(accessToken=fresh['accessToken'],refreshToken=fresh['refreshToken'],
                       expires=time.time()+int(fresh['expiresIn']))
            save(ROOT/'initial.json',cfg)
        token={'accessToken':cfg['accessToken']}
        info=request(ws,2149,token)
        if info.get('permissionScope') not in (0,'SCOPE_VIEW'):
            raise RuntimeError('View-only permission required')
        end=int(time.time()*1000)-60000
        for m in mapping['mappings']:
            account=account_id(live_account(info['ctidTraderAccount'],m))
            request(ws,2102,dict(ctidTraderAccountId=account,**token))
            trader=read(ws,account,2121)['trader']
            assets=read(ws,account,2112)['asset']
            if not any(int(a['assetId'])==int(trader['depositAssetId']) and a['name']=='USD' for a in assets):
                raise RuntimeError('USD account required')
            reg=int(trader.get('registrationTimestamp') or 0)
            start=max(reg,end-365*DAY)
            a=get(mapping['token'],'accounts/'+m['target'])
            if a['id']!=m['target'] or a['base_currency']!='USD':
                raise RuntimeError('Wrong journal')
            rows=get(mapping['token'],'cash-transactions?'+urllib.parse.urlencode({'account_id':m['target']}))
            if any(x['account_id']!=m['target'] for x in rows):
                raise RuntimeError('Wrong cash ledger')
            print('\n===',a['name'],'(ending',m['suffix']+') ===',flush=True)
            print('Broker cash range:',stamp(start),'through',stamp(end),flush=True)
            special=collections.Counter()
            deposits=withdrawals=Decimal(0)
            for row in cash_rows(ws,account,start,end):
                kind=TYPES.get(row['operationType'])
                if not kind:
                    special[str(row['operationType'])]+=1
                    continue
                delta=amount(row,trader)
                print('Broker:',stamp(row['changeBalanceTimestamp']),kind,'delta',str(delta),flush=True)
                if kind=='deposit': deposits+=abs(delta)
                else: withdrawals+=abs(delta)
            print('Broker totals: deposits',deposits,'withdrawals',withdrawals,flush=True)
            print('Other broker balance operation counts:',dict(special),flush=True)
            print('Journal starting balance:',a['starting_balance'],flush=True)
            for row in rows:
                print('Journal:',row['occurred_at'],row['type'],row['amount'],row['currency'],
                      '(opening balance)' if row.get('note')=='Opening balance' else '',flush=True)
            print('Journal cash entries:',len(rows),flush=True)
        print('\nCash audit complete. No journal writes.',flush=True)
    finally:
        ws.close()


if __name__=='__main__':
    os.umask(0o077)
    try:
        with (ROOT/'runner.lock').open('a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            main()
    except Exception as e:
        sys.exit(str(e) if isinstance(e,RuntimeError) else 'Cash audit stopped: '+type(e).__name__)

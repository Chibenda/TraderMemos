"""Broker-native historical trendbars. Read-only, no journal writes."""
import datetime as dt
import fcntl
import json
import math
import re
import sys
from pathlib import Path
import websocket
from discover import request
from preview import select, read
from enrollment import live_account, account_id

ROOT = Path('/state')
PERIODS = {'1':(1,1),'2':(2,2),'3':(3,3),'4':(4,4),'5':(5,5),'10':(6,10),
           '15':(7,15),'30':(8,30),'60':(9,60),'240':(10,240),
           '720':(11,720),'D':(12,1440),'W':(13,10080),'M':(14,40320)}


def resolve(symbol, catalogue):
    exact = [x for x in catalogue if x.get('symbolName','').casefold()==symbol.casefold()]
    if len(exact)==1:
        return exact[0]
    normal = lambda s: re.sub(r'[^A-Z0-9]','',s.upper())
    candidates = [x for x in catalogue if normal(x.get('symbolName',''))==normal(symbol)]
    if not candidates:
        candidates = [x for x in catalogue if re.split(r'[._-]', x.get('symbolName','').upper(),maxsplit=1)[0]==symbol.upper()]
    if len(candidates)!=1:
        raise ValueError('Unknown or ambiguous broker symbol: '+symbol)
    return candidates[0]


def decode(raw, digits):
    low=int(raw['low'])
    def price(delta=0):
        return round((low+int(delta))/100000,digits)
    bar=dict(time=int(raw['utcTimestampInMinutes'])*60,open=price(raw.get('deltaOpen',0)),
             high=price(raw.get('deltaHigh',0)),low=price(),close=price(raw.get('deltaClose',0)),
             volume=int(raw['volume']))
    if not (bar['low']<=min(bar['open'],bar['close'])<=max(bar['open'],bar['close'])<=bar['high']
            and bar['volume']>=0 and all(math.isfinite(bar[k]) for k in ('open','high','low','close'))):
        raise ValueError('Invalid broker candle')
    return bar


def bars(ws,account,symbol,interval,start,end,catalogue):
    if interval not in PERIODS or start>=end:
        raise ValueError('Invalid period or window')
    entry=resolve(symbol,catalogue)
    sid=int(entry['symbolId'])
    contract,=read(ws,account,2116,symbolId=[sid])['symbol']
    if int(contract['symbolId'])!=sid:
        raise ValueError('Unexpected contract')
    digits=int(contract['digits'])
    period,minutes=PERIODS[interval]
    width=minutes*60000*300
    result={}
    while start<end:
        right=min(end,start+width)
        while True:
            data=read(ws,account,2137,fromTimestamp=start,toTimestamp=right,
                      period=period,symbolId=sid)
            if 'symbolId' in data and int(data['symbolId'])!=sid:
                raise ValueError('Wrong candle symbol')
            if not data.get('hasMore',False):
                break
            if right-start<=60000:
                raise ValueError('Broker candle window truncated')
            right=(start+right)//2
        for r in data.get('trendbar',[]):
            b=decode(r,digits)
            if b['time']*1000<=end:
                result[b['time']]=b
        start=right
    return entry['symbolName'],[result[k] for k in sorted(result)]


def authenticate(ws,suffix,source=None):
    cfg=json.loads((ROOT/'initial.json').read_text())
    mappings=json.loads((ROOT/'mapping.json').read_text())['mappings']
    mapping,=[m for m in mappings if m['suffix']==suffix and (source is None or int(m['source'])==int(source))]
    request(ws,2100,{'clientId':cfg['clientId'],'clientSecret':cfg['clientSecret']})
    token={'accessToken':cfg['accessToken']}
    info=request(ws,2149,token)
    if info.get('permissionScope') not in (0,'SCOPE_VIEW'):
        raise ValueError('View-only authorization required')
    account=account_id(live_account(info['ctidTraderAccount'],mapping))
    request(ws,2102,dict(ctidTraderAccountId=account,**token))
    return account


def millis(s):
    t=dt.datetime.fromisoformat(s)
    if t.utcoffset()!=dt.timedelta(0):
        raise ValueError('UTC required')
    return int(t.timestamp()*1000)


def probe(suffix,start,end,symbols):
    ws=websocket.create_connection('wss://live.ctraderapi.com:5036',timeout=15)
    try:
        account=authenticate(ws,suffix)
        catalogue=read(ws,account,2114)['symbol']
        print('Account ending',suffix,'| available instruments',len(catalogue))
        for symbol in symbols:
            for interval in ('1','5','15','60','240'):
                try:
                    actual,series=bars(ws,account,symbol,interval,start,end,catalogue)
                    print(actual,interval,'| candles:',len(series),
                          '| first:',series[0] if series else 'none',flush=True)
                except (RuntimeError,ValueError) as exc:
                    print(symbol,interval,'|',str(exc),flush=True)
    finally:
        ws.close()


if __name__=='__main__':
    try:
        with (ROOT/'runner.lock').open('a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            probe(sys.argv[1],millis(sys.argv[2]),millis(sys.argv[3]),sys.argv[4:])
    except Exception as exc:
        sys.exit(str(exc) if isinstance(exc,(ValueError,RuntimeError)) else 'Probe stopped: '+type(exc).__name__)

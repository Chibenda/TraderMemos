"""One shared authorization, explicit account mapping and durable sync state."""
import datetime as dt
import fcntl
import getpass
import hashlib
import json
import os
from pathlib import Path
import sys
import time
import urllib.request
import urllib.error
import uuid
import websocket
from discover import request
from preview import select, read
from validate import collect
from sync import save, upload, NoRedirect
from enrollment import enable, candidates, live_account, enroll, publish, account_id
from cash_sync import sync_cash

ROOT = Path('/state')
CONFIG = ROOT / 'mapping.json'
CREDENTIALS = ROOT / 'initial.json'


def utc_ms(text):
    t = dt.datetime.fromisoformat(text)
    if t.utcoffset() != dt.timedelta(0):
        raise RuntimeError('UTC cutoff required')
    return int(t.timestamp()*1000)


def check_journal(token, mappings):
    client = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    for m in mappings:
        req = urllib.request.Request('http://127.0.0.1:3000/api/v1/accounts/'+m['target'],
                                      headers={'Authorization':'Bearer '+token})
        with client.open(req,timeout=10) as response:
            a = json.load(response)
        if a['id'] != m['target'] or a['base_currency'] != 'USD':
            raise RuntimeError('Journal account mismatch')
        print('Journal verified:',a['name'])


def setup(args):
    if CONFIG.exists():
        raise RuntimeError('Mapping already exists. Refusing overwrite.')
    mappings=[]
    for arg in args:
        suffix, target, cutoff = arg.split('=',2)
        if len(suffix)!=4 or not suffix.isdigit():
            raise RuntimeError('Invalid login ending')
        mappings.append(dict(suffix=suffix,target=str(uuid.UUID(target)),start=utc_ms(cutoff)))
    if not mappings or len({m['target'] for m in mappings})!=len(mappings):
        raise RuntimeError('Unique journal accounts required')
    cfg=json.loads(CREDENTIALS.read_text())
    source=dict(select(cfg['accounts'],[m['suffix'] for m in mappings]))
    for m in mappings:
        m['source']=source[m['suffix']]
    token=getpass.getpass('TraderMemos API access token: ').strip()
    if not token:
        raise RuntimeError('Missing journal token')
    check_journal(token,mappings)
    save(CONFIG,dict(token=token,mappings=mappings))
    print('Mapping saved. No trade data changed.')


def apply_one(ws, account, m, end, write):
    path=ROOT / f"sync-{account}-{m['target']}.json"
    state=json.loads(path.read_text()) if path.exists() else dict(cursor=m['start'],done={})
    if 'pending' in state:
        raise RuntimeError('Unconfirmed earlier import; reconcile before continuing')
    start=max(m['start'],state['cursor']-300000)
    if end<=start:
        return
    count=0
    for pos,trade,last,gross,commission,swap,net,match in collect(ws,account,start,end):
        key=str(pos)
        digest=hashlib.sha256(json.dumps(trade,sort_keys=True).encode()).hexdigest()
        if key in state['done']:
            if state['done'][key]!=digest:
                raise RuntimeError('Previously imported position changed; review')
            continue
        if not match:
            raise RuntimeError('Broker and calculated P&L differ; review')
        if write:
            state['pending']=[key,digest]
            save(path,state)
            upload(trade,m['target'])
            del state['pending']
            state['done'][key]=digest
            save(path,state)
        count+=1
        print('Imported' if write else 'Would import',m['suffix'],trade['symbol'],
              f'net {net:.2f}',flush=True)
    if write:
        state['cursor']=end
        save(path,state)
    print('Account ending',m['suffix'],'new positions',count,flush=True)


def run(write):
    cfg=json.loads(CREDENTIALS.read_text())
    mapping=json.loads(CONFIG.read_text())
    check_journal(mapping['token'],mapping['mappings'])
    os.environ['TM_TOKEN']=mapping['token']
    ws=websocket.create_connection('wss://live.ctraderapi.com:5036',timeout=15)
    try:
        request(ws,2100,{'clientId':cfg['clientId'],'clientSecret':cfg['clientSecret']})
        if time.time()+600>=cfg.get('expires',0):
            fresh=request(ws,2173,{'refreshToken':cfg['refreshToken']})
            cfg.update(accessToken=fresh['accessToken'],refreshToken=fresh['refreshToken'],
                       expires=time.time()+int(fresh['expiresIn']))
            save(CREDENTIALS,cfg)
            print('Token renewed and saved privately',flush=True)
        token={'accessToken':cfg['accessToken']}
        info=request(ws,2149,token)
        if info.get('permissionScope') not in (0,'SCOPE_VIEW'):
            raise RuntimeError('View-only authorization required')
        authorized=info['ctidTraderAccount']
        now=int(time.time()*1000)
        end=now-60000
        if write and mapping.get('discovery'):
            publish(ROOT, mapping)
        for m in list(mapping['mappings']):
            account=account_id(live_account(authorized,m))
            request(ws,2102,dict(ctidTraderAccountId=account,**token))
            trader=read(ws,account,2121)['trader']
            dep=trader['depositAssetId']
            if not any(int(a['assetId'])==int(dep) and a['name']=='USD'
                       for a in read(ws,account,2112)['asset']):
                raise RuntimeError('USD broker account required')
            apply_one(ws,account,m,end,write)
            sync_cash(ws,account,m,trader,end,write,mapping['token'])
        for a in candidates(mapping,authorized):
            account=account_id(a)
            request(ws,2102,dict(ctidTraderAccountId=account,**token))
            trader=read(ws,account,2121)['trader']
            assets=read(ws,account,2112)['asset']
            currency=next((x['name'] for x in assets if int(x['assetId'])==int(trader['depositAssetId'])),None)
            m=enroll(mapping,a,trader,currency,now,write,CONFIG)
            if m:
                apply_one(ws,account,m,end,write)
                sync_cash(ws,account,m,trader,end,write,mapping['token'])
        print('Sync complete' if write else 'Preview complete; no journal writes',flush=True)
    finally:
        ws.close()


if __name__=='__main__':
    os.umask(0o077)
    try:
        with (ROOT/'runner.lock').open('a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            if sys.argv[1]=='setup':
                setup(sys.argv[2:])
            elif sys.argv[1]=='enable-discovery':
                cfg=json.loads(CREDENTIALS.read_text())
                mapping=json.loads(CONFIG.read_text())
                check_journal(mapping['token'],mapping['mappings'])
                enable(mapping,cfg['accounts'],int(time.time()*1000))
                save(CONFIG,mapping)
                publish(ROOT,mapping)
                print('Automatic discovery enabled; existing unmapped accounts excluded. No journal writes.')
            elif sys.argv[1] in ('preview','run'):
                run(sys.argv[1]=='run')
            else:
                raise RuntimeError('Unknown command')
    except Exception as e:
        sys.exit('TraderMemos HTTP status '+str(e.code) if isinstance(e,urllib.error.HTTPError) else str(e) if isinstance(e,RuntimeError) else 'Sync stopped: '+type(e).__name__)

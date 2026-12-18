"""Switch to verified replacement journals, then remove only the originals."""
import hashlib
import json
import fcntl
import os
import sys
import urllib.error
from history_stage import (ROOT, MANIFEST, require, get, call, scoped, verify, millis)
from enrollment import publish
from sync import save

CONFIG = ROOT/'mapping.json'


def load_verified():
    raw=(ROOT/'rebuild-history.json').read_bytes()
    audit=json.loads(raw)
    manifest=json.loads(MANIFEST.read_text())
    mapping=json.loads(CONFIG.read_text())
    require(audit['ready'] is True and manifest['ready'] is True
            and manifest['audit_sha256']==hashlib.sha256(raw).hexdigest(), 'Audit and stage mismatch')
    require(len(audit['accounts'])==len(manifest['accounts'])==2, 'Expected two accounts')
    pairs=[]
    for a in audit['accounts']:
        entries=[e for e in manifest['accounts'] if e['old']==a['target'] and e['source']==a['source']]
        require(len(entries)==1 and entries[0]['verified'] is True, 'Unverified replacement')
        e=entries[0]
        matches=[m for m in mapping['mappings'] if m['source']==a['source'] and m['suffix']==a['suffix']]
        require(len(matches)==1 and matches[0]['target'] in (e['old'],e['new']),
                'Unexpected mapping change')
        require(e['new']!=e['old'] and e['suffix']==a['suffix'], 'Invalid replacement')
        pairs.append((a,e,matches[0]))
    require(len({e[k] for a,e,m in pairs for k in ('new','old')})==4,'Repeated account ID')
    return mapping,pairs


def old_name(e):
    return e['stage_name']+' [original]'


def switch(mapping,pairs):
    token=mapping['token']
    require(all(m['target']==e['old'] for a,e,m in pairs), 'Already switched or inconsistent state')
    accounts={a['id']:a for a in get(token,'accounts')}
    for a,e,m in pairs:
        require(e['old'] in accounts and e['new'] in accounts, 'Missing journal')
        old=accounts[e['old']]
        new=accounts[e['new']]
        require(old['name'] in (e['name'],old_name(e)) and
                new['name'] in (e['stage_name'],e['name']) and
                old['user_id']==new['user_id'] and old['base_currency']=='USD',
                'Wrong journal metadata')
        verify(token,a,e['new'],new['name'])
        for t in scoped(token,'trades',e['old']):
            require(t['closed_at'] and millis(t['closed_at'])<=a['end'],
                    'Original has open or newer trades; refresh audit before switching')
        for c in scoped(token,'cash-transactions',e['old']):
            require(millis(c['occurred_at'])<=a['end'], 'Original has newer cash; review before switching')
        source_state=ROOT/f"sync-{a['source']}-{e['old']}.json"
        done={t['position']:hashlib.sha256(json.dumps(t['trade'],sort_keys=True).encode()).hexdigest()
              for t in a['trades']}
        require(len(done)==len(a['trades']), 'Repeated broker position')
        if source_state.exists():
            state=json.loads(source_state.read_text())
            require('pending' not in state and all(done.get(k)==v for k,v in state['done'].items()),
                    'Original sync has unconfirmed or different positions; review')
        for path,state in (
            (ROOT/f"sync-{a['source']}-{e['new']}.json",dict(cursor=a['end'],done=done)),
            (ROOT/f"cash-{a['source']}-{e['new']}.json",dict(cursor=a['end']))):
            if path.exists():
                require(json.loads(path.read_text())==state,'Replacement state already exists and differs')
            else:
                save(path,state)
    # All validation and state initialization precede account changes.
    for a,e,m in pairs:
        for target,name in ((e['old'],old_name(e)),(e['new'],e['name'])):
            out=call(token,'PUT','accounts/'+target,json.dumps(dict(name=name)).encode())
            require(out['id']==target and out['name']==name,'Journal rename failed')
        m['target']=e['new']
        m['start']=a['registration']
    save(CONFIG,mapping)
    publish(ROOT,mapping)
    for a,e,m in pairs:
        verify(token,a,e['new'],e['name'])
    print('CUTOVER VERIFIED. Original journals retained under temporary names.',flush=True)


def cleanup(mapping,pairs):
    token=mapping['token']
    require(all(m['target']==e['new'] and m['start']==a['registration'] for a,e,m in pairs),
            'Cutover not complete')
    targets=[m['target'] for m in mapping['mappings']]
    require(len(set(targets))==len(targets),'Repeated mapping')
    # Reconcile the dynamic replay allowlist before deleting anything.
    publish(ROOT,mapping)
    accounts={a['id']:a for a in get(token,'accounts')}
    for a,e,m in pairs:
        verify(token,a,e['new'],e['name'])
        require(e['old'] not in targets,'Refusing to delete mapped journal')
        if e['old'] in accounts:
            require(accounts[e['old']]['name']==old_name(e) and
                    accounts[e['old']]['user_id']==accounts[e['new']]['user_id'],
                    'Unexpected original journal')
    for a,e,m in pairs:
        if e['old'] in accounts:
            call(token,'DELETE','accounts/'+e['old'])
            print('Removed original',e['name'],flush=True)
    remaining={a['id'] for a in get(token,'accounts')}
    require(all(e['new'] in remaining and e['old'] not in remaining for a,e,m in pairs),
            'Account cleanup incomplete')
    print('CLEANUP VERIFIED. Both rebuilt journals are active.',flush=True)


if __name__=='__main__':
    os.umask(0o077)
    try:
        with (ROOT/'runner.lock').open('a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            mapping,pairs=load_verified()
            if sys.argv[1]=='switch':
                switch(mapping,pairs)
            elif sys.argv[1]=='cleanup':
                cleanup(mapping,pairs)
            else:
                raise RuntimeError('Unknown operation')
    except Exception as e:
        sys.exit('TraderMemos HTTP status '+str(e.code) if isinstance(e,urllib.error.HTTPError)
                 else str(e) if isinstance(e,RuntimeError) else 'Cutover stopped: '+type(e).__name__)

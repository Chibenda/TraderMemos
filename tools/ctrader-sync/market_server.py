"""Private Docker-network candle endpoint. Does not place orders or write journal data."""
import datetime as dt
import json
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import websocket
from candles import ROOT, PERIODS, authenticate, bars, millis
from preview import read

SERIAL=threading.Lock()

class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args):
        pass

    def reply(self,code,obj):
        body=json.dumps(obj,separators=(',',':')).encode()
        self.send_response(code)
        self.send_header('Content-Type','application/json')
        self.send_header('Content-Length',str(len(body)))
        self.send_header('Cache-Control','no-store')
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        u=urllib.parse.urlsplit(self.path)
        if u.path=='/health':
            self.reply(200,{'status':'ok'})
            return
        if u.path!='/bars':
            self.reply(404,{'error':'not found'})
            return
        try:
            q=urllib.parse.parse_qs(u.query)
            sym=q['symbol'][0].strip()
            interval=q['interval'][0]
            start=millis(q['from'][0])
            end=millis(q['to'][0])
            if not sym or len(sym)>100 or interval not in PERIODS or not 0<=start<end:
                raise ValueError('Invalid request')
            if end-start>PERIODS[interval][1]*60000*10000:
                raise ValueError('Window exceeds candle limit')
            mappings=json.loads((ROOT/'mapping.json').read_text())['mappings']
            target=q.get('account_id',[''])[0]
            match=[m for m in mappings if m['target']==target] if target else mappings[:1]
            if len(match)!=1:
                self.reply(404,{'error':'unmapped account'})
                return
        except (KeyError,IndexError,ValueError):
            self.reply(400,{'error':'invalid candle request'})
            return
        if not SERIAL.acquire(timeout=2):
            self.reply(503,{'error':'market service busy'})
            return
        ws=None
        try:
            ws=websocket.create_connection('wss://live.ctraderapi.com:5036',timeout=10)
            account=authenticate(ws,match[0]['suffix'],match[0]['source'])
            catalogue=read(ws,account,2114)['symbol']
            try:
                actual,series=bars(ws,account,sym,interval,start,end,catalogue)
            except ValueError as e:
                if str(e).startswith('Unknown or ambiguous broker symbol'):
                    self.reply(404,{'error':'unavailable broker symbol'})
                    return
                raise
            self.reply(200,{'symbol':actual,'source':'ctrader','bars':series})
        except Exception as e:
            print('Candle request failed:',type(e).__name__,flush=True)
            self.reply(502,{'error':'broker candle request failed'})
        finally:
            if ws:
                ws.close()
            SERIAL.release()

if __name__=='__main__':
    print('Private cTrader candle server ready',flush=True)
    ThreadingHTTPServer(('0.0.0.0',8765),Handler).serve_forever()

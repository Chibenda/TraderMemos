"""Discover authorized cTrader accounts without writing to TraderMemos."""
import getpass
import json
import os
from pathlib import Path
import secrets
import time
import websocket


def request(ws, kind, payload):
    ident = secrets.token_hex(12)
    ws.send(json.dumps({"clientMsgId": ident, "payloadType": kind, "payload": payload}))
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        response = json.loads(ws.recv())
        if response.get("payloadType") in (50, 2142):
            code = response.get("payload", {}).get("errorCode", "UNKNOWN")
            raise RuntimeError("Broker rejected request " + str(kind) + " (" + str(code) + ")")
        if response.get("clientMsgId") == ident:
            if response.get("payloadType") != kind + 1:
                raise RuntimeError("Unexpected response")
            return response.get("payload", {})
    raise TimeoutError("Broker response timed out")


def main():
    os.umask(0o077)
    path = Path("/state/initial.json")
    if path.exists():
        raise RuntimeError("Credentials already staged; refusing to overwrite them.")
    client_id = getpass.getpass("cTrader client ID: ").strip()
    secret = getpass.getpass("cTrader client secret: ").strip()
    token = getpass.getpass("cTrader access token: ").strip()
    refresh = getpass.getpass("cTrader refresh token: ").strip()
    if not all((client_id, secret, token, refresh)):
        raise RuntimeError("Missing credential")
    ws = websocket.create_connection("wss://live.ctraderapi.com:5036", timeout=15)
    try:
        request(ws, 2100, {"clientId": client_id, "clientSecret": secret})
        result = request(ws, 2149, {"accessToken": token})
        if result.get("permissionScope") not in (0, "SCOPE_VIEW"):
            raise RuntimeError("View-only permissions were not confirmed.")
        accounts = result.get("ctidTraderAccount", [])
        if not accounts:
            raise RuntimeError("No authorized accounts returned.")
        for i, a in enumerate(accounts, 1):
            print("Account", i, "|", "Live" if a.get("isLive") else "Demo",
                  "| broker:", a.get("brokerTitle", "Unknown"),
                  "| login ending:", str(a.get("traderLogin", ""))[-4:])
        data = dict(clientId=client_id, clientSecret=secret, accessToken=token,
                    refreshToken=refresh, accounts=accounts)
        with path.open("x") as f:
            json.dump(data, f)
        print("Connection verified. Credentials saved privately on VPS.")
        print("No journal data changed.")
    finally:
        ws.close()


if __name__ == "__main__":
    try:
        main()
    except RuntimeError as error:
        raise SystemExit(str(error))
    except Exception as error:
        raise SystemExit("Connection failed: " + type(error).__name__)

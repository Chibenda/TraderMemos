# VPS cTrader worker — experimental

Linux systemd service, independent of desktop platforms. No trading requests.
Leave disabled until Spotware approves the app and a demo round trip passes.
No changes to TraderMemos itself. Uses its existing multipart JSON import on
127.0.0.1:8080. Verify that binding belongs to your journal before giving it a token.

## Staging on the VPS

Copy only this directory to /opt/ctrader-sync. Use Python 3.11+ with venv.
As administrator, from that directory:

    python3 -m venv venv
    venv/bin/pip install websocket-client==1.8.0
    venv/bin/python -m unittest -v
    install -m 644 ctrader-sync.service ctrader-sync.timer /etc/systemd/system/
    systemctl daemon-reload

Create /etc/ctrader-sync.env owned by root, mode 0600. Example keys:

    MODE=demo
    CT_ACCOUNT=replace_with_ctidTraderAccountId
    CLIENT_ID=replace
    CLIENT_SECRET=replace
    START_UTC=2026-12-17T00:00:00+00:00
    TM_ACCOUNT=replace_with_empty_USD_test_account_id
    WRITE=no

After approval use the cTrader Open API Playground with accounts (view only)
scope for initial testing. Supply the application credentials locally and
create /var/lib/ctrader-sync/tokens.json inside the service state directory
after the first service run creates it. Set ownership to match the directory,
mode 0600. Use a private editor. Initial JSON with a fresh refresh token:

    {"expires":0,"refreshToken":"replace_locally"}

Refresh rotates this token even in preview. Never paste secrets into GitHub,
chat, logs or command arguments. Use separate state and tokens per deployment.
Run systemctl start ctrader-sync.service and inspect journalctl -u ctrader-sync.service.
Preview sends nothing to TraderMemos. Verify the source account and UTC cutoff.
For a controlled test add TM_TOKEN to the env file (a dedicated expiring
TraderMemos PAT with full journal access), set WRITE=yes and start once
against an empty test account. Compare prices, times, lots, commission, swap,
net result, then run again to check duplicates. Only after validation enable
with systemctl enable --now ctrader-sync.timer. Stop with systemctl disable
--now ctrader-sync.timer and systemctl stop ctrader-sync.service.

## Limits and recovery

One USD account, exact XAUUSD, XAGUSD, EURUSD and GBPUSD symbols. Closed
positions only, including partial exits once flat. Start is a close-time
cutoff. Select it after the last manual close or use a new account. No
automatic reconciliation with CSV history. Unsupported contracts, reversals,
identical fills, extra conversion fees and truncated position history stop
the run for review. Verify broker-specific commission signs and swap handling.
A five-minute overlap covers short delays. Older late corrections require
manual review. Preserve state across restarts. For pending uploads stop the
timer and compare all fills with the journal. Back up state. If all landed,
move the pending pair into done as position key and digest value and remove
pending. If none landed remove pending only. Resolve partial imports manually.
No real broker authorization or live journal writes have been tested.

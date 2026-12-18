package marketdata

import (
	"context"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"testing"
	"time"
)

func TestCTraderProviderBrokerRouting(t *testing.T) {
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter,r *http.Request) {
		if r.URL.Path != "/bars" || r.URL.Query().Get("account_id") != "pepperstone" ||
			r.URL.Query().Get("symbol") != "AUDUSD.raw" || r.URL.Query().Get("interval") != "240" {
			t.Errorf("unexpected request: %s", r.URL.String())
		}
		w.Header().Set("Content-Type","application/json")
		w.Write([]byte(`{"source":"ctrader","bars":[{"time":1700000000,"open":0.65,"high":0.66,"low":0.64,"close":0.655,"volume":123}]}`))
	}))
	defer server.Close()
	p := NewCTraderProvider(server.URL,"icmarkets,pepperstone")
	req := Request{AccountID:"pepperstone",Symbol:"AUDUSD.raw",Interval:"240",From:time.Unix(1700000000,0),To:time.Unix(1700014400,0)}
	bars,err := p.FetchBars(context.Background(),req)
	if err != nil || len(bars)!=1 || bars[0].Close!=0.655 {
		t.Fatalf("bars=%+v err=%v",bars,err)
	}
	if p.NameFor(Request{AccountID:"other"})!="yahoo" || p.NameFor(Request{})!="ctrader" || p.NameFor(req)!="ctrader" {
		t.Fatal("incorrect provider routing")
	}
}
func TestCTraderProviderRejectsWrongSource(t *testing.T) {
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter,r *http.Request) {
		w.Write([]byte(`{"source":"yahoo","bars":[]}`))
	}))
	defer server.Close()
	p:=NewCTraderProvider(server.URL,"")
	if _,err:=p.FetchBars(context.Background(),Request{Symbol:"XAUUSD",Interval:"1"}); err==nil { t.Fatal("unexpected source accepted") }
}

func TestCTraderProviderDynamicAccounts(t *testing.T) {
    path := filepath.Join(t.TempDir(), "accounts.json")
    t.Setenv("TM_CTRADER_DYNAMIC_ACCOUNTS_FILE",path)
    p:=NewCTraderProvider("","existing")
    req:=Request{AccountID:"new"}
    if p.NameFor(req)!="yahoo" { t.Fatal("missing list granted route") }
    if err:=os.WriteFile(path,[]byte(`["new"]`),0644); err!=nil { t.Fatal(err) }
    if p.NameFor(req)!="ctrader" || p.NameFor(Request{AccountID:"other"})!="yahoo" { t.Fatal("incorrect dynamic routing") }
    if err:=os.WriteFile(path,[]byte("not json"),0644); err!=nil { t.Fatal(err) }
    if p.NameFor(req)!="yahoo" || p.NameFor(Request{AccountID:"existing"})!="ctrader" { t.Fatal("unsafe fallback") }
}

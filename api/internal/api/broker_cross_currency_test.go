package api_test

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"testing"

	"github.com/stretchr/testify/require"
)

func TestBrokerCrossCurrencyImport(t *testing.T) {
	s := testServer(t)
	tok := registerAndLogin(t, s, "broker-fx@x.com")
	acc := accountID(t, s, tok)
	body := `{"trades":[{"symbol":"AUDNZD","instrument_type":"forex","fills":[
		{"symbol":"AUDNZD","side":"buy","quantity":0.02,"price":1.14837,"multiplier":100000,"instrument_type":"forex","commission":0.06,"executed_at":"2026-12-21T10:00:00Z"},
		{"symbol":"AUDNZD","side":"sell","quantity":0.01,"price":1.14937,"multiplier":100000,"instrument_type":"forex","commission":0.03,"fees":0.01,"executed_at":"2026-12-21T10:30:00Z","details":{"broker_gross_pnl":"0.57","broker_fx_rate":"0.57","broker_pnl_currency":"USD"}},
		{"symbol":"AUDNZD","side":"sell","quantity":0.01,"price":1.15037,"multiplier":100000,"instrument_type":"forex","commission":0.03,"fees":0.02,"executed_at":"2026-12-21T11:00:00Z","details":{"broker_gross_pnl":"1.16","broker_fx_rate":"0.58","broker_pnl_currency":"USD"}}
	]}]}`
	for i := 0; i < 2; i++ {
		rec := httptest.NewRecorder()
		s.Echo.ServeHTTP(rec, multipartFileReq(t, "/api/v1/imports/commit", tok, "fx.json", body,
			map[string]string{"account_id":acc}))
		require.Equal(t, http.StatusOK, rec.Code, rec.Body.String())
		var result struct { Inserted int; Skipped int }
		require.NoError(t, json.Unmarshal(rec.Body.Bytes(), &result))
		if i == 0 { require.Equal(t,3,result.Inserted) } else { require.Equal(t,0,result.Inserted); require.Equal(t,3,result.Skipped) }
		rec = do(s,http.MethodGet,"/api/v1/trades?account_id="+acc+"&status=closed","",tok)
		require.Equal(t,http.StatusOK,rec.Code)
		var rows []map[string]any
		require.NoError(t,json.Unmarshal(rec.Body.Bytes(),&rows))
		require.Len(t,rows,1)
		require.InDelta(t,1.73,rows[0]["gross_pnl"],0.000001)
		require.InDelta(t,0.15,rows[0]["fees_total"],0.000001)
		require.InDelta(t,1.58,rows[0]["net_pnl"],0.000001)
		require.InDelta(t,0.02,rows[0]["qty_opened"],0.000001)
		require.InDelta(t,1.14837,rows[0]["avg_entry_price"],0.000001)
	}
}

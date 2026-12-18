package marketdata

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"strings"
	"time"
)

// CTraderProvider uses a private market service. A trade's journal account
// determines its broker; general charts use the configured default broker.
type CTraderProvider struct {
	base string
	accounts map[string]bool
	dynamicFile string
	client *http.Client
	yahoo Provider
}

func NewCTraderProvider(base, accounts string) *CTraderProvider {
	p := &CTraderProvider{base: strings.TrimRight(base, "/"), accounts: map[string]bool{}, dynamicFile: os.Getenv("TM_CTRADER_DYNAMIC_ACCOUNTS_FILE"), yahoo: NewYahooProvider(),
		client: &http.Client{Timeout: 35*time.Second, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}}
	for _, id := range strings.Split(accounts, ",") {
		if id = strings.TrimSpace(id); id != "" { p.accounts[id] = true }
	}
	return p
}

func (p *CTraderProvider) Name() string { return "ctrader" }

func (p *CTraderProvider) NameFor(req Request) string {
	if req.AccountID != "" && !p.accounts[req.AccountID] {
        // The worker atomically publishes a UUID-only allowlist; missing or
        // malformed files never grant routing to an unmapped account.
        if p.dynamicFile != "" {
            if raw, err := os.ReadFile(p.dynamicFile); err == nil && len(raw) <= 65536 {
                var ids []string
                if json.Unmarshal(raw, &ids) == nil {
                    for _, id := range ids {
                        if id == req.AccountID { return p.Name() }
                    }
                }
            }
        }
        return p.yahoo.Name()
    }
	return p.Name()
}

func (p *CTraderProvider) FetchBars(ctx context.Context, req Request) ([]Bar,error) {
	if p.NameFor(req) != p.Name() { return p.yahoo.FetchBars(ctx, req) }
	if p.base == "" { return nil, errors.New("cTrader market service URL not configured") }
	q := url.Values{"symbol":{req.Symbol}, "interval":{req.Interval},
		"from":{FormatTimeRFC3339(req.From)}, "to":{FormatTimeRFC3339(req.To)}}
	if req.AccountID != "" { q.Set("account_id",req.AccountID) }
	r, err := http.NewRequestWithContext(ctx,http.MethodGet,p.base+"/bars?"+q.Encode(),nil)
	if err != nil { return nil,err }
	res,err := p.client.Do(r)
	if err != nil { return nil,err }
	defer res.Body.Close()
	if res.StatusCode != http.StatusOK { return nil,fmt.Errorf("cTrader market service returned %d",res.StatusCode) }
	var out struct { Source string `json:"source"`; Bars []Bar `json:"bars"` }
	if err := json.NewDecoder(io.LimitReader(res.Body,8<<20)).Decode(&out); err != nil { return nil,err }
	if out.Source != "ctrader" { return nil,errors.New("unexpected candle source") }
	for i,b := range out.Bars {
		if b.Time <= 0 || b.Low > b.Open || b.Low > b.Close || b.High < b.Open || b.High < b.Close || b.Volume < 0 ||
			(i>0 && out.Bars[i-1].Time >= b.Time) {
			return nil,errors.New("invalid broker candle")
		}
	}
	return out.Bars,nil
}

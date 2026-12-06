package main

import (
	"bufio"
	"bytes"
	"crypto/sha256"
	"crypto/tls"
	"encoding/hex"
	"errors"
	"io"
	"log"
	"net"
	"net/http"
	"net/netip"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	"tailscale.com/feature/buildfeatures"
	"tailscale.com/ipn"
	"tailscale.com/ipn/ipnstate"
	"tailscale.com/tailcfg"
	"tailscale.com/types/views"
)

const (
	anthropic  = "160.79.104.0/21 153.61.208.0/20"
	fromClaude = "160.79.104.5"
	stranger   = "203.0.113.7"
	token      = "a-cloud-clients-token"
)

// tokensFile holds the hash of `token` as the door keeps it: client name to the SHA-256 of its token, in hex.
func tokensFile(t *testing.T) string {
	sum := sha256.Sum256([]byte(token))
	file := filepath.Join(t.TempDir(), "door-tokens.json")
	if err := os.WriteFile(file, []byte(`{"claude-ai": "`+hex.EncodeToString(sum[:])+`"}`), 0o600); err != nil {
		t.Fatal(err)
	}
	return file
}

type seenRequest struct {
	host   string
	header http.Header
	body   string
}

type fakeDoor struct {
	socket string
	mu     sync.Mutex
	seen   []seenRequest
	hold   chan struct{}
}

// newFakeDoor listens on a unix socket in a short folder: macOS takes 104 bytes for its path.
func newFakeDoor(t *testing.T) *fakeDoor {
	dir, err := os.MkdirTemp("/tmp", "uf")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { os.RemoveAll(dir) })
	d := &fakeDoor{socket: filepath.Join(dir, "door.sock")}
	ln, err := net.Listen("unix", d.socket)
	if err != nil {
		t.Fatal(err)
	}
	server := &http.Server{Handler: http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		body, _ := io.ReadAll(r.Body)
		d.mu.Lock()
		d.seen = append(d.seen, seenRequest{r.Host, r.Header.Clone(), string(body)})
		hold := d.hold
		d.mu.Unlock()
		if hold != nil {
			<-hold
		}
		io.WriteString(w, "the door answered")
	})}
	go server.Serve(ln)
	t.Cleanup(func() { server.Close() })
	return d
}

func (d *fakeDoor) requests() []seenRequest {
	d.mu.Lock()
	defer d.mu.Unlock()
	return d.seen
}

// fromSource hands serve each connection as tsnet's Funnel would, with the given caller's address.
type fromSource struct {
	net.Listener
	source netip.Addr
}

func (l fromSource) Accept() (net.Conn, error) {
	c, err := l.Listener.Accept()
	if err != nil {
		return nil, err
	}
	return &funnelConn{Conn: c, source: l.source, release: func() {}, notes: quietLog()}, nil
}

func quietLog() *limitedLog { return newLimitedLog(log.New(io.Discard, "", 0)) }

func start(t *testing.T, p *proxy, source string) string {
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { ln.Close() })
	go serve(fromSource{ln, netip.MustParseAddr(source)}, p)
	return "http://" + ln.Addr().String()
}

func proxyTo(t *testing.T, door *fakeDoor) *proxy {
	return newProxy(door.socket, tokensFile(t), quietLog())
}

func post(t *testing.T, url string, header http.Header, body string) *http.Response {
	req, err := http.NewRequest(http.MethodPost, url+"/mcp", strings.NewReader(body))
	if err != nil {
		t.Fatal(err)
	}
	req.Header.Set("X-Api-Key", token)
	for name, values := range header {
		req.Header[name] = values
	}
	answer, err := http.DefaultClient.Do(req)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { answer.Body.Close() })
	return answer
}

func TestACallerFromTheNetworksLetInReachesTheDoor(t *testing.T) {
	door := newFakeDoor(t)
	answer := post(t, start(t, proxyTo(t, door), fromClaude), nil, `{"a":1}`)
	if answer.StatusCode != http.StatusOK || len(door.requests()) != 1 || door.requests()[0].body != `{"a":1}` {
		t.Fatalf("got %d, the door saw %v", answer.StatusCode, door.requests())
	}
	if got := door.requests()[0].header.Get("X-Api-Key"); got != token {
		t.Fatalf("the door saw x-api-key %q", got)
	}
}

func TestForgedIdentityAndAddressHeadersNeverReachTheDoor(t *testing.T) {
	door := newFakeDoor(t)
	forged := http.Header{
		"Tailscale-User-Login":     {"owner@example.com"},
		"Tailscale-User-Name":      {"Owner"},
		"Tailscale-Funnel-Request": {"?1"},
		"Tailscale_user-Login":     {"owner@example.com"},
		"X-Forwarded-For":          {fromClaude, "100.64.0.2"},
		"X-Forwarded-Host":         {"mac.example-tailnet.ts.net"},
		"Forwarded":                {"for=100.64.0.2"},
	}
	post(t, start(t, proxyTo(t, door), "160.79.104.9"), forged, "{}")
	seen := door.requests()
	if len(seen) != 1 {
		t.Fatalf("the door saw %d requests", len(seen))
	}
	for name := range seen[0].header {
		if strings.HasPrefix(strings.ToLower(name), "tailscale") || name == "Forwarded" || name == "X-Forwarded-Host" {
			t.Errorf("the door saw %s", name)
		}
	}
	if got := seen[0].header.Values("X-Forwarded-For"); len(got) != 1 || got[0] != "160.79.104.9" {
		t.Errorf("the door saw X-Forwarded-For %q, not the caller's own address", got)
	}
}

func TestTheHostIsPassedAsTheCallerSentIt(t *testing.T) {
	door := newFakeDoor(t)
	req, _ := http.NewRequest(http.MethodPost, start(t, proxyTo(t, door), fromClaude)+"/mcp", nil)
	req.Host = "unreel.example-tailnet.ts.net"
	req.Header.Set("X-Api-Key", token)
	answer, err := http.DefaultClient.Do(req)
	if err != nil {
		t.Fatal(err)
	}
	answer.Body.Close()
	if got := door.requests()[0].host; got != "unreel.example-tailnet.ts.net" {
		t.Fatalf("the door saw host %q", got)
	}
}

func TestOnlyPostToMcpIsPassedOn(t *testing.T) {
	door := newFakeDoor(t)
	url := start(t, proxyTo(t, door), fromClaude)
	got, err := http.Get(url + "/mcp")
	if err != nil {
		t.Fatal(err)
	}
	got.Body.Close()
	other, err := http.Post(url+"/admin", "application/json", strings.NewReader("{}"))
	if err != nil {
		t.Fatal(err)
	}
	other.Body.Close()
	if got.StatusCode != http.StatusMethodNotAllowed || other.StatusCode != http.StatusNotFound || len(door.requests()) != 0 {
		t.Fatalf("GET %d, POST /admin %d, the door saw %d", got.StatusCode, other.StatusCode, len(door.requests()))
	}
}

func TestAnUpgradeIsRefused(t *testing.T) {
	door := newFakeDoor(t)
	answer := post(t, start(t, proxyTo(t, door), fromClaude),
		http.Header{"Upgrade": {"websocket"}, "Connection": {"Upgrade"}}, "")
	if answer.StatusCode != http.StatusBadRequest || len(door.requests()) != 0 {
		t.Fatalf("got %d, the door saw %d", answer.StatusCode, len(door.requests()))
	}
}

func TestABodyOverFourMiBIsRefused(t *testing.T) {
	door := newFakeDoor(t)
	answer := post(t, start(t, proxyTo(t, door), fromClaude), nil, strings.Repeat("a", maxBody+1))
	if answer.StatusCode != http.StatusRequestEntityTooLarge || len(door.requests()) != 0 {
		t.Fatalf("got %d, the door saw %d", answer.StatusCode, len(door.requests()))
	}
}

func TestASlowBodyIsCutOffAtItsDeadline(t *testing.T) {
	door := newFakeDoor(t)
	p := proxyTo(t, door)
	p.bodyWait = 200 * time.Millisecond
	url := start(t, p, fromClaude)
	c, err := net.Dial("tcp", strings.TrimPrefix(url, "http://"))
	if err != nil {
		t.Fatal(err)
	}
	defer c.Close()
	io.WriteString(c, "POST /mcp HTTP/1.1\r\nHost: x\r\nX-Api-Key: "+token+"\r\nContent-Length: 10\r\n\r\n{")
	c.SetReadDeadline(time.Now().Add(5 * time.Second))
	answer, err := http.ReadResponse(bufio.NewReader(c), nil)
	if err != nil {
		t.Fatal(err)
	}
	if answer.StatusCode != http.StatusRequestTimeout || len(door.requests()) != 0 {
		t.Fatalf("got %d, the door saw %d", answer.StatusCode, len(door.requests()))
	}
}

func TestACallBeyondTheDoorsSlotsIsAnswered503(t *testing.T) {
	door := newFakeDoor(t)
	door.mu.Lock()
	door.hold = make(chan struct{})
	door.mu.Unlock()
	p := proxyTo(t, door)
	p.forward = make(chan struct{}, 1)
	url := start(t, p, fromClaude)
	first := make(chan int)
	go func() {
		req, _ := http.NewRequest(http.MethodPost, url+"/mcp", strings.NewReader("{}"))
		req.Header.Set("X-Api-Key", token)
		answer, err := http.DefaultClient.Do(req)
		if err != nil {
			first <- 0
			return
		}
		answer.Body.Close()
		first <- answer.StatusCode
	}()
	for end := time.Now().Add(5 * time.Second); len(door.requests()) == 0; time.Sleep(10 * time.Millisecond) {
		if time.Now().After(end) {
			t.Fatal("the first call never reached the door")
		}
	}
	second := post(t, url, nil, "{}")
	close(door.hold)
	if second.StatusCode != http.StatusServiceUnavailable || <-first != http.StatusOK {
		t.Fatalf("the second call got %d", second.StatusCode)
	}
}

func TestACallWithoutAClientsTokenIsRefusedBeforeItTakesASlotOrTheDoorWakesAndNoKeyIsLogged(t *testing.T) {
	door := newFakeDoor(t)
	var out bytes.Buffer
	p := newProxy(door.socket, tokensFile(t), newLimitedLog(log.New(&out, "", 0)))
	p.forward = make(chan struct{})
	url := start(t, p, fromClaude)
	mistyped := token[:len(token)-1]
	for _, key := range []string{mistyped, "", "another-token"} {
		if answer := post(t, url, http.Header{"X-Api-Key": {key}}, "{}"); answer.StatusCode != http.StatusForbidden {
			t.Errorf("x-api-key %q got %d", key, answer.StatusCode)
		}
	}
	if answer := post(t, url, nil, "{}"); answer.StatusCode != http.StatusServiceUnavailable {
		t.Errorf("the client's token got %d, not the busy answer of a call that waits on a slot", answer.StatusCode)
	}
	if len(door.requests()) != 0 {
		t.Fatalf("the door saw %d", len(door.requests()))
	}
	if !strings.Contains(out.String(), fromClaude) {
		t.Fatalf("logged %q", out.String())
	}
	for _, key := range []string{mistyped, "another-token"} {
		if strings.Contains(out.String(), key) {
			t.Fatalf("logged a key: %q", out.String())
		}
	}
}

func TestACancelledTokenIsRefusedFromTheNextCall(t *testing.T) {
	door := newFakeDoor(t)
	p := proxyTo(t, door)
	url := start(t, p, fromClaude)
	first := post(t, url, nil, "{}").StatusCode
	if err := os.WriteFile(p.tokens, []byte(`{}`), 0o600); err != nil {
		t.Fatal(err)
	}
	if next := post(t, url, nil, "{}").StatusCode; first != http.StatusOK || next != http.StatusForbidden {
		t.Fatalf("got %d, then %d", first, next)
	}
}

func TestNoTokensFileLetsNoOneInAndOneTheNodeCannotReadRefusesEveryone(t *testing.T) {
	door := newFakeDoor(t)
	p := proxyTo(t, door)
	url := start(t, p, fromClaude)
	if err := os.Remove(p.tokens); err != nil {
		t.Fatal(err)
	}
	gone := post(t, url, nil, "{}").StatusCode
	if err := os.WriteFile(p.tokens, []byte(`not json`), 0o600); err != nil {
		t.Fatal(err)
	}
	unread := post(t, url, nil, "{}").StatusCode
	if gone != http.StatusForbidden || unread != http.StatusInternalServerError || len(door.requests()) != 0 {
		t.Fatalf("no file %d, a file it cannot read %d, the door saw %d", gone, unread, len(door.requests()))
	}
}

func TestADoorThatDoesNotAnswerIs502(t *testing.T) {
	p := newProxy("/tmp/no-door-here.sock", tokensFile(t), quietLog())
	answer := post(t, start(t, p, fromClaude), nil, "{}")
	if answer.StatusCode != http.StatusBadGateway {
		t.Fatalf("got %d", answer.StatusCode)
	}
}

func TestOnlyAConnectionThroughFunnelIsKeptWithItsCallersAddress(t *testing.T) {
	plain, other := net.Pipe()
	defer other.Close()
	if _, ok := funnelSource(plain); ok {
		t.Fatal("a plain connection was taken as Funnel's")
	}
	if _, ok := funnelSource(tls.Server(plain, &tls.Config{})); ok {
		t.Fatal("a TLS connection not through Funnel was taken as Funnel's")
	}
	through := &ipn.FunnelConn{Conn: plain, Src: netip.MustParseAddrPort("[::ffff:160.79.104.5]:4444")}
	source, ok := funnelSource(tls.Server(through, &tls.Config{}))
	if !ok || source != netip.MustParseAddr(fromClaude) {
		t.Fatalf("got %v %v", source, ok)
	}
}

type pipes struct{ conns chan net.Conn }

func (p pipes) Accept() (net.Conn, error) {
	c, ok := <-p.conns
	if !ok {
		return nil, net.ErrClosed
	}
	return c, nil
}
func (pipes) Close() error   { return nil }
func (pipes) Addr() net.Addr { return nil }

func TestTheListenerClosesAConnectionNotThroughFunnelAndHoldsItsLimit(t *testing.T) {
	inner := pipes{make(chan net.Conn, 2)}
	plain, plainOther := net.Pipe()
	funneled, funneledOther := net.Pipe()
	defer plainOther.Close()
	defer funneledOther.Close()
	inner.conns <- plain
	inner.conns <- tls.Server(&ipn.FunnelConn{Conn: funneled, Src: netip.MustParseAddrPort("160.79.104.5:1")}, &tls.Config{})
	from, _ := networks(anthropic)
	ln := funnelListener{Listener: inner, from: from, slots: make(chan struct{}, 1), notes: quietLog()}
	kept, err := ln.Accept()
	if err != nil {
		t.Fatal(err)
	}
	if _, err := plainOther.Write([]byte("x")); err == nil {
		t.Fatal("the connection not through Funnel is still open")
	}
	next := make(chan net.Conn)
	go func() {
		c, _ := ln.Accept()
		next <- c
	}()
	inner.conns <- tls.Server(&ipn.FunnelConn{Conn: funneled, Src: netip.MustParseAddrPort("160.79.104.5:2")}, &tls.Config{})
	select {
	case <-next:
		t.Fatal("a second connection was taken past the limit of one")
	case <-time.After(100 * time.Millisecond):
	}
	kept.Close()
	select {
	case <-next:
	case <-time.After(5 * time.Second):
		t.Fatal("closing the first connection did not free its slot")
	}
}

func TestEachKindOfLineIsWrittenOnceAMinuteWithHowManyItLeftOut(t *testing.T) {
	var out bytes.Buffer
	notes := newLimitedLog(log.New(&out, "", 0))
	for range 3 {
		notes.note("from", "refused")
	}
	notes.note("door", "the door did not answer")
	notes.next["from"] = time.Now()
	notes.note("from", "refused")
	want := "refused\nthe door did not answer\nrefused, and 2 more of this kind in the last minute\n"
	if out.String() != want {
		t.Fatalf("wrote %q", out.String())
	}
}

func TestATailscaleSettingInTheEnvironmentIsRefused(t *testing.T) {
	if err := refuseTailscaleEnvironment([]string{"PATH=/usr/bin", "TS_ALLOW_SELF_INGRESS=1"}); err == nil {
		t.Fatal("TS_ALLOW_SELF_INGRESS was taken")
	}
	if err := refuseTailscaleEnvironment([]string{"TSNET_FORCE_LOGIN=1"}); err == nil {
		t.Fatal("TSNET_FORCE_LOGIN was taken")
	}
	if err := refuseTailscaleEnvironment([]string{"PATH=/usr/bin", "HOME=/x"}); err != nil {
		t.Fatal(err)
	}
}

// The same networks test_settings.py refuses in funnel_from: a setting the node cannot read would stop it at each start.
func TestGoRefusesTheNetworksSettingsRefuses(t *testing.T) {
	for _, net := range []string{"160.79.104.5", "160.79.104.0/255.255.248.0", "160.79.104.0/021", "fe80::%en0/64"} {
		if _, err := networks(net); err == nil {
			t.Errorf("%s was taken as a network", net)
		}
	}
}

func TestABadNetworkIsRefused(t *testing.T) {
	if _, err := networks("160.79.104.0/21 nonsense"); err == nil {
		t.Fatal("nonsense was taken as a network")
	}
}

// The node is built without every Tailscale feature it does not use: funnel.py's OMIT, passed as build tags.
func TestTheNodeIsBuiltWithoutWhatItDoesNotUse(t *testing.T) {
	left := map[string]bool{
		"advertiseexitnode": buildfeatures.HasAdvertiseExitNode, "advertiseroutes": buildfeatures.HasAdvertiseRoutes,
		"appconnectors": buildfeatures.HasAppConnectors, "c2n": buildfeatures.HasC2N,
		"capture": buildfeatures.HasCapture, "clientupdate": buildfeatures.HasClientUpdate,
		"debug": buildfeatures.HasDebug, "drive": buildfeatures.HasDrive,
		"identityfederation": buildfeatures.HasIdentityFederation, "logtail": buildfeatures.HasLogTail,
		"netlog": buildfeatures.HasNetLog, "oauthkey": buildfeatures.HasOAuthKey,
		"outboundproxy": buildfeatures.HasOutboundProxy, "portmapper": buildfeatures.HasPortMapper,
		"posture": buildfeatures.HasPosture, "relayserver": buildfeatures.HasRelayServer,
		"ssh": buildfeatures.HasSSH, "syspolicy": buildfeatures.HasSystemPolicy,
		"taildrop": buildfeatures.HasTaildrop, "useexitnode": buildfeatures.HasUseExitNode,
		"wakeonlan": buildfeatures.HasWakeOnLAN, "webbrowser": buildfeatures.HasWebBrowser,
		"webclient": buildfeatures.HasWebClient,
	}
	for name, built := range left {
		if built {
			t.Errorf("%s is built in", name)
		}
	}
	if !buildfeatures.HasServe || !buildfeatures.HasNetstack || !buildfeatures.HasPeerAPIServer || !buildfeatures.HasACME {
		t.Error("Funnel needs serve, netstack, peerapiserver and acme")
	}
}

func TestTheListenerClosesAStrangersConnectionBeforeItHoldsASlot(t *testing.T) {
	inner := pipes{make(chan net.Conn, 2)}
	stranger, strangerOther := net.Pipe()
	claude, claudeOther := net.Pipe()
	defer strangerOther.Close()
	defer claudeOther.Close()
	inner.conns <- tls.Server(&ipn.FunnelConn{Conn: stranger, Src: netip.MustParseAddrPort("203.0.113.9:1")}, &tls.Config{})
	inner.conns <- tls.Server(&ipn.FunnelConn{Conn: claude, Src: netip.MustParseAddrPort("160.79.104.5:2")}, &tls.Config{})
	from, _ := networks(anthropic)
	var out bytes.Buffer
	ln := funnelListener{Listener: inner, from: from, slots: make(chan struct{}, 1), notes: newLimitedLog(log.New(&out, "", 0))}
	kept, err := ln.Accept()
	if err != nil {
		t.Fatal(err)
	}
	defer kept.Close()
	if source := kept.(*funnelConn).source; source != netip.MustParseAddr(fromClaude) {
		t.Fatalf("kept %v, not the caller from Anthropic", source)
	}
	if _, err := strangerOther.Write([]byte("x")); err == nil {
		t.Fatal("the stranger's connection is still open")
	}
	if !strings.Contains(out.String(), "refused callers outside -from, such as 203.0.113.9") {
		t.Fatalf("logged %q", out.String())
	}
}

func TestTheListenerKeepsOnlyACallerFromTheNetworksAndNoNetworksLetsNoOneIn(t *testing.T) {
	cases := []struct {
		from, source string
		kept         bool
	}{
		{anthropic, fromClaude, true},
		{anthropic, stranger, false},
		{"", fromClaude, false},
		{"0.0.0.0/0 ::/0", stranger, true},
	}
	for _, c := range cases {
		inner := pipes{make(chan net.Conn, 1)}
		conn, other := net.Pipe()
		src := netip.AddrPortFrom(netip.MustParseAddr(c.source), 1)
		inner.conns <- tls.Server(&ipn.FunnelConn{Conn: conn, Src: src}, &tls.Config{})
		close(inner.conns)
		from, _ := networks(c.from)
		ln := funnelListener{Listener: inner, from: from, slots: make(chan struct{}, 1), notes: quietLog()}
		got, err := ln.Accept()
		if (err == nil) != c.kept {
			t.Errorf("-from %q, caller %s: kept %v", c.from, c.source, err == nil)
		}
		if got != nil {
			got.Close()
		}
		other.Close()
	}
}

func node(name string, tags []string, caps ...string) *ipnstate.Status {
	capMap := tailcfg.NodeCapMap{}
	for _, c := range caps {
		capMap[tailcfg.NodeCapability(c)] = nil
	}
	self := &ipnstate.PeerStatus{DNSName: name, CapMap: capMap}
	if tags != nil {
		view := views.SliceOf(tags)
		self.Tags = &view
	}
	return &ipnstate.Status{Self: self}
}

func TestTheNodeStopsForAPersonUnlessItHasItsNameTagAndFunnelOn443(t *testing.T) {
	funnel443 := []string{"https", "funnel", "https://tailscale.com/cap/funnel-ports?ports=443"}
	cases := map[string]struct {
		status *ipnstate.Status
		said   string
	}{
		"its name":         {node("unreel.example-tailnet.ts.net.", []string{"tag:unreel"}, funnel443...), ""},
		"name taken":       {node("unreel-1.example-tailnet.ts.net.", []string{"tag:unreel"}, funnel443...), "another device holds unreel"},
		"untagged":         {node("unreel.example-tailnet.ts.net.", nil, funnel443...), "not tagged tag:unreel"},
		"another tag":      {node("unreel.example-tailnet.ts.net.", []string{"tag:other"}, funnel443...), "not tagged tag:unreel"},
		"no funnel":        {node("unreel.example-tailnet.ts.net.", []string{"tag:unreel"}, "https"), "use Funnel on 443"},
		"funnel elsewhere": {node("unreel.example-tailnet.ts.net.", []string{"tag:unreel"}, "https", "funnel", "https://tailscale.com/cap/funnel-ports?ports=8443"), "use Funnel on 443"},
	}
	for label, c := range cases {
		name, err := checkNode(c.status, "unreel", "tag:unreel")
		var person needsPerson
		switch {
		case c.said == "" && (err != nil || name != "unreel.example-tailnet.ts.net"):
			t.Errorf("%s: got %q, %v", label, name, err)
		case c.said != "" && (!errors.As(err, &person) || !strings.Contains(err.Error(), c.said)):
			t.Errorf("%s: got %v, not a stop for a person saying %q", label, err, c.said)
		}
	}
}

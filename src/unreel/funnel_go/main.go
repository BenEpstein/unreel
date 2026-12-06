// Command unreel-funnel is unreel's Funnel node: its own tailnet node, and the door's one entry from the internet.
// It takes HTTPS on port 443 through Tailscale Funnel, lets in only callers from the networks in -from with a cloud
// client's token, and passes `POST /mcp` on to the door's Funnel socket with the caller's address, which tsnet alone
// knows.
package main

import (
	"bytes"
	"context"
	"crypto/sha256"
	"crypto/subtle"
	"crypto/tls"
	"encoding/hex"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"io/fs"
	"log"
	"net"
	"net/http"
	"net/http/httputil"
	"net/netip"
	"os"
	"slices"
	"strings"
	"sync"
	"time"

	"tailscale.com/client/local"
	"tailscale.com/ipn"
	"tailscale.com/ipn/ipnstate"
	"tailscale.com/tsnet"
)

const (
	maxConnections = 64
	maxForwarding  = 16
	maxBody        = 4 << 20
	maxHeader      = 16 << 10
	headerWait     = 10 * time.Second
	bodyWait       = 15 * time.Second
	// The door's `read` waits up to 50 s for a record.
	doorWait  = 70 * time.Second
	idleWait  = 60 * time.Second
	startWait = 60 * time.Second
	logEvery  = time.Minute
)

// needsPerson ends `serve` with exit 0, which launchd's KeepAlive {SuccessfulExit: false} does not restart.
type needsPerson struct{ error }

const usage = "unreel-funnel login|logout|serve -dir <state> -hostname <name> -tag <tag> " +
	"[-door <socket> -tokens <file> -from <networks>]"

func main() {
	if len(os.Args) < 2 {
		log.Fatal(usage)
	}
	mode := os.Args[1]
	flags := flag.NewFlagSet(mode, flag.ExitOnError)
	dir := flags.String("dir", "", "the node's state folder")
	hostname := flags.String("hostname", "", "the node's name in the tailnet")
	tag := flags.String("tag", "", "the tag the node must carry")
	door := flags.String("door", "", "serve: the door's Funnel socket")
	tokens := flags.String("tokens", "", "serve: the door's file of cloud client token hashes")
	from := flags.String("from", "", "serve: the networks let in, split by spaces: none lets no one in")
	if err := flags.Parse(os.Args[2:]); err != nil || flags.NArg() > 0 || *dir == "" || *hostname == "" || *tag == "" {
		log.Fatal(usage)
	}
	if err := refuseTailscaleEnvironment(os.Environ()); err != nil {
		log.Fatalf("unreel-funnel: %v", err)
	}
	ts := &tsnet.Server{Dir: *dir, Hostname: *hostname, AdvertiseTags: []string{*tag}}
	// tsnet prints its sign-in link through UserLogf, which only a person signing in should see.
	ts.UserLogf = func(string, ...any) {}
	var err error
	switch mode {
	case "login":
		ts.UserLogf = log.Printf
		err = signIn(ts, *hostname, *tag)
	case "logout":
		err = signOut(ts)
	case "serve":
		err = serveNode(ts, *hostname, *tag, *door, *tokens, *from)
	default:
		log.Fatal(usage)
	}
	ts.Close()
	if err == nil {
		return
	}
	var person needsPerson
	if errors.As(err, &person) && mode == "serve" {
		log.Printf("unreel-funnel: stopped until a person acts: %v", err)
		return
	}
	log.Printf("unreel-funnel: %v", err)
	os.Exit(1)
}

// signIn signs the node in once, in the foreground, and prints the name the tailnet gave it.
func signIn(ts *tsnet.Server, hostname, tag string) error {
	st, err := ts.Up(context.Background())
	if err != nil {
		return err
	}
	name, err := checkNode(st, hostname, tag)
	if err != nil {
		return err
	}
	fmt.Println(name)
	return nil
}

// signOut signs the node out, which removes a tagged node from the tailnet.
func signOut(ts *tsnet.Server) error {
	lc, err := ts.LocalClient()
	if err != nil {
		return err
	}
	return lc.Logout(context.Background())
}

func serveNode(ts *tsnet.Server, hostname, tag, door, tokens, from string) error {
	if door == "" || tokens == "" {
		return errors.New("-door and -tokens are needed")
	}
	nets, err := networks(from)
	if err != nil {
		return err
	}
	st, err := waitRunning(context.Background(), ts)
	if err != nil {
		return err
	}
	name, err := checkNode(st, hostname, tag)
	if err != nil {
		return err
	}
	ln, err := ts.ListenFunnel("tcp", ":443", tsnet.FunnelOnly())
	if err != nil {
		return err
	}
	notes := newLimitedLog(log.Default())
	log.Printf("unreel-funnel: on at https://%s/mcp, letting in %q", name, from)
	listener := funnelListener{Listener: ln, from: nets, slots: make(chan struct{}, maxConnections), notes: notes}
	return serve(listener, newProxy(door, tokens, notes))
}

// checkNode returns the node's name once the tailnet gave it the name, tag and Funnel access it needs.
func checkNode(st *ipnstate.Status, hostname, tag string) (string, error) {
	name := strings.TrimSuffix(st.Self.DNSName, ".")
	if first, _, _ := strings.Cut(name, "."); first != hostname {
		return "", needsPerson{fmt.Errorf("the tailnet named this node %s, so another device holds %s: remove it at "+
			"https://login.tailscale.com/admin/machines, then run unreel setup --tailscale --no-funnel and --funnel", name, hostname)}
	}
	if st.Self.Tags == nil || !slices.Contains(st.Self.Tags.AsSlice(), tag) {
		return "", needsPerson{fmt.Errorf("this node is not tagged %s: add the tagOwners line unreel setup --tailscale "+
			"--funnel prints to the tailnet policy, then run it again", tag)}
	}
	if err := ipn.CheckFunnelAccess(443, st.Self); err != nil {
		return "", needsPerson{fmt.Errorf("the tailnet policy does not let %s use Funnel on 443: add the nodeAttrs line "+
			"unreel setup --tailscale --funnel prints, then run it again: %w", tag, err)}
	}
	return name, nil
}

// refuseTailscaleEnvironment refuses any TS_ or TSNET_ variable: TS_ALLOW_SELF_INGRESS, for one, lets another tagged
// node of the tailnet hand this node a connection with a Src of its choosing.
func refuseTailscaleEnvironment(environ []string) error {
	for _, pair := range environ {
		if strings.HasPrefix(pair, "TS_") || strings.HasPrefix(pair, "TSNET_") {
			name, _, _ := strings.Cut(pair, "=")
			return fmt.Errorf("refused: %s is set, and the node takes no Tailscale setting from its environment", name)
		}
	}
	return nil
}

// waitRunning starts the node without ever asking for a sign-in: a node the tailnet signed out stops instead.
func waitRunning(ctx context.Context, ts *tsnet.Server) (*ipnstate.Status, error) {
	if err := ts.Start(); err != nil {
		return nil, err
	}
	lc, err := ts.LocalClient()
	if err != nil {
		return nil, err
	}
	return waitFor(ctx, lc, startWait)
}

func waitFor(ctx context.Context, lc *local.Client, limit time.Duration) (*ipnstate.Status, error) {
	end := time.Now().Add(limit)
	for time.Now().Before(end) {
		st, err := lc.StatusWithoutPeers(ctx)
		if err != nil {
			return nil, err
		}
		switch st.BackendState {
		case ipn.Running.String():
			return lc.Status(ctx)
		case ipn.NeedsMachineAuth.String():
			return nil, needsPerson{errors.New("the tailnet waits for an admin to approve this node")}
		case ipn.NeedsLogin.String():
			// tsnet shows NeedsLogin for a moment while it starts; with a sign-in link, the tailnet asks for one.
			if st.AuthURL != "" {
				return nil, needsPerson{errors.New("the node is signed out: run unreel setup --tailscale --funnel")}
			}
		}
		time.Sleep(500 * time.Millisecond)
	}
	return nil, fmt.Errorf("the node did not start in %v", limit)
}

func networks(from string) ([]netip.Prefix, error) {
	var nets []netip.Prefix
	for _, text := range strings.Fields(from) {
		prefix, err := netip.ParsePrefix(text)
		if err != nil {
			return nil, fmt.Errorf("-from: %w", err)
		}
		nets = append(nets, prefix.Masked())
	}
	return nets, nil
}

func serve(ln net.Listener, p *proxy) error {
	server := &http.Server{
		Handler:           p,
		ConnContext:       withSource,
		ReadHeaderTimeout: headerWait,
		WriteTimeout:      doorWait + bodyWait + headerWait,
		IdleTimeout:       idleWait,
		MaxHeaderBytes:    maxHeader,
		ErrorLog:          log.New(p.notes.writer("http"), "", 0),
	}
	return server.Serve(ln)
}

type sourceKey struct{}

// funnelConn is a connection tsnet took through Funnel, with the caller's own address.
type funnelConn struct {
	net.Conn
	source  netip.Addr
	release func()
	once    sync.Once
	notes   *limitedLog
	read    bool
}

// Read notes a connection that fails before its first byte, as one whose TLS failed does: net/http logs a failed
// handshake only on a *tls.Conn, and funnelConn wraps it.
func (c *funnelConn) Read(b []byte) (int, error) {
	n, err := c.Conn.Read(b)
	if err != nil && !c.read && !errors.Is(err, io.EOF) {
		c.notes.note("tls", "a connection failed before its request: "+err.Error())
	}
	c.read = true
	return n, err
}

func (c *funnelConn) Close() error {
	err := c.Conn.Close()
	c.once.Do(c.release)
	return err
}

// funnelListener holds at most cap(slots) connections, and keeps only those tsnet took through Funnel from an
// address in from, so a stranger holds no slot.
type funnelListener struct {
	net.Listener
	from  []netip.Prefix
	slots chan struct{}
	notes *limitedLog
}

func (l funnelListener) Accept() (net.Conn, error) {
	for {
		l.slots <- struct{}{}
		c, err := l.Listener.Accept()
		if err != nil {
			<-l.slots
			return nil, err
		}
		source, ok := funnelSource(c)
		if ok && lets(l.from, source) {
			return &funnelConn{Conn: c, source: source, release: func() { <-l.slots }, notes: l.notes}, nil
		}
		c.Close()
		<-l.slots
		if ok {
			refusedFrom(l.notes, source)
		} else {
			l.notes.note("not-funnel", "closed a connection that did not come through Funnel")
		}
	}
}

// funnelSource reads the caller's address from tsnet's FunnelConn, under the TLS that ListenFunnel adds. Its
// RemoteAddr is the Funnel relay's, never the caller's.
func funnelSource(c net.Conn) (netip.Addr, bool) {
	tlsConn, ok := c.(*tls.Conn)
	if !ok {
		return netip.Addr{}, false
	}
	funneled, ok := tlsConn.NetConn().(*ipn.FunnelConn)
	if !ok || !funneled.Src.IsValid() {
		return netip.Addr{}, false
	}
	return funneled.Src.Addr().Unmap(), true
}

func withSource(ctx context.Context, c net.Conn) context.Context {
	if funneled, ok := c.(*funnelConn); ok {
		return context.WithValue(ctx, sourceKey{}, funneled.source)
	}
	return ctx
}

type proxy struct {
	tokens   string
	forward  chan struct{}
	door     *httputil.ReverseProxy
	bodyWait time.Duration
	notes    *limitedLog
}

func newProxy(socket, tokens string, notes *limitedLog) *proxy {
	p := &proxy{tokens: tokens, forward: make(chan struct{}, maxForwarding), bodyWait: bodyWait, notes: notes}
	p.door = &httputil.ReverseProxy{
		// Rewrite, unlike Director, starts from a request without the caller's X-Forwarded-* and Forwarded.
		Rewrite: func(r *httputil.ProxyRequest) {
			r.Out.URL.Scheme, r.Out.URL.Host, r.Out.URL.Path, r.Out.URL.RawQuery = "http", "door", "/mcp", ""
			r.Out.Host = r.In.Host
			for name := range r.Out.Header {
				if strings.HasPrefix(strings.ToLower(name), "tailscale") {
					r.Out.Header.Del(name)
				}
			}
			r.Out.Header.Set("X-Forwarded-For", r.In.Context().Value(sourceKey{}).(netip.Addr).String())
		},
		Transport: &http.Transport{
			DialContext: func(ctx context.Context, _, _ string) (net.Conn, error) {
				var d net.Dialer
				return d.DialContext(ctx, "unix", socket)
			},
			// The door ends 60 s after its last request, so a kept connection would be dead the next time.
			DisableKeepAlives:      true,
			ResponseHeaderTimeout:  doorWait,
			MaxResponseHeaderBytes: maxHeader,
		},
		ErrorHandler: func(w http.ResponseWriter, _ *http.Request, err error) {
			notes.note("door", "the door did not answer: "+err.Error())
			http.Error(w, "the door did not answer", http.StatusBadGateway)
		},
		ErrorLog: log.New(notes.writer("proxy"), "", 0),
	}
	return p
}

func lets(from []netip.Prefix, source netip.Addr) bool {
	return slices.ContainsFunc(from, func(n netip.Prefix) bool { return n.Contains(source) })
}

func refusedFrom(notes *limitedLog, source netip.Addr) {
	notes.note("from", fmt.Sprintf("refused callers outside -from, such as %s: if Anthropic's addresses changed, "+
		"see https://platform.claude.com/docs/en/api/ip-addresses, unreel settings set funnel_from, then "+
		"unreel setup", source))
}

// ServeHTTP sees only connections funnelListener kept: a caller from -from, its address set by withSource.
func (p *proxy) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	source := r.Context().Value(sourceKey{}).(netip.Addr)
	if r.URL.Path != "/mcp" {
		http.Error(w, "not found", http.StatusNotFound)
		return
	}
	if r.Method != http.MethodPost {
		w.Header().Set("Allow", http.MethodPost)
		http.Error(w, "the door takes POST only", http.StatusMethodNotAllowed)
		return
	}
	if r.Header.Get("Upgrade") != "" {
		http.Error(w, "refused: no upgrade", http.StatusBadRequest)
		return
	}
	// Anthropic's addresses carry every Claude user's calls, so only a token holder may wait on a slot or the door.
	switch known, err := p.knows(r.Header.Get("X-Api-Key")); {
	case err != nil:
		p.notes.note("tokens", "refused every call: could not read the tokens: "+err.Error())
		http.Error(w, "refused", http.StatusInternalServerError)
		return
	case !known:
		p.notes.note("token", fmt.Sprintf("refused callers with no client's x-api-key, such as %s", source))
		http.Error(w, "refused: no client's x-api-key. Through Funnel unreel lets in only a client's token",
			http.StatusForbidden)
		return
	}
	body, status := p.readBody(w, r)
	if status != 0 {
		w.Header().Set("Connection", "close")
		http.Error(w, http.StatusText(status), status)
		return
	}
	select {
	case p.forward <- struct{}{}:
		defer func() { <-p.forward }()
	default:
		http.Error(w, "busy", http.StatusServiceUnavailable)
		return
	}
	r.Body = io.NopCloser(bytes.NewReader(body))
	r.ContentLength = int64(len(body))
	r.TransferEncoding = nil
	p.door.ServeHTTP(w, r)
}

// knows reads the door's token hashes at each call, as the door does, so a cancelled token is refused at once.
func (p *proxy) knows(token string) (bool, error) {
	kept, err := os.ReadFile(p.tokens)
	switch {
	case errors.Is(err, fs.ErrNotExist):
		return false, nil
	case err != nil:
		return false, err
	}
	var hashes map[string]string
	if err := json.Unmarshal(kept, &hashes); err != nil {
		return false, fmt.Errorf("%s: %w", p.tokens, err)
	}
	sum := sha256.Sum256([]byte(token))
	digest := []byte(hex.EncodeToString(sum[:]))
	known := false
	for _, hash := range hashes {
		known = subtle.ConstantTimeCompare([]byte(hash), digest) == 1 || known
	}
	return token != "" && known, nil
}

// readBody reads the whole body, under a deadline, before the request takes one of the door's slots.
func (p *proxy) readBody(w http.ResponseWriter, r *http.Request) ([]byte, int) {
	control := http.NewResponseController(w)
	if err := control.SetReadDeadline(time.Now().Add(p.bodyWait)); err != nil {
		p.notes.note("deadline", "could not set a read deadline: "+err.Error())
		return nil, http.StatusInternalServerError
	}
	body, err := io.ReadAll(http.MaxBytesReader(w, r.Body, maxBody))
	var tooBig *http.MaxBytesError
	switch {
	case errors.As(err, &tooBig):
		return nil, http.StatusRequestEntityTooLarge
	case err != nil:
		return nil, http.StatusRequestTimeout
	}
	if err := control.SetReadDeadline(time.Time{}); err != nil {
		return nil, http.StatusInternalServerError
	}
	return body, 0
}

// limitedLog writes each kind of line at most once a minute, with how many it left out.
type limitedLog struct {
	mu      sync.Mutex
	out     *log.Logger
	next    map[string]time.Time
	skipped map[string]int
}

func newLimitedLog(out *log.Logger) *limitedLog {
	return &limitedLog{out: out, next: map[string]time.Time{}, skipped: map[string]int{}}
}

func (l *limitedLog) note(kind, line string) {
	l.mu.Lock()
	defer l.mu.Unlock()
	now := time.Now()
	if now.Before(l.next[kind]) {
		l.skipped[kind]++
		return
	}
	if n := l.skipped[kind]; n > 0 {
		line = fmt.Sprintf("%s, and %d more of this kind in the last minute", line, n)
	}
	l.skipped[kind] = 0
	l.next[kind] = now.Add(logEvery)
	l.out.Print(line)
}

type kindWriter struct {
	log  *limitedLog
	kind string
}

func (w kindWriter) Write(b []byte) (int, error) {
	w.log.note(w.kind, strings.TrimSpace(string(b)))
	return len(b), nil
}

func (l *limitedLog) writer(kind string) io.Writer { return kindWriter{l, kind} }

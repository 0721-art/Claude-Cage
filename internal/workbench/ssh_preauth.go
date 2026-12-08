package workbench

import (
	"context"
	"strings"
	"sync"
	"time"

	"github.com/Lee-xeo/Claude-Cage/internal/diagnostics"
)

// sshPreauthUnit is the first delay after a management SSH handshake ends
// before authentication. Each further failure doubles it, up to sshPreauthMax.
// OpenSSH's noauth penalty refuses the source once a short minimum accrues,
// and every new unauthenticated connection during that refusal extends it.
var (
	sshPreauthUnit = 2 * time.Second
	sshPreauthMax  = 15 * time.Second
)

// sshPreauthLeader marks the context of the handshake that already holds the
// gate, so preparing its own SSH process does not wait for itself.
type sshPreauthLeader struct{}

// sshPreauthGate lets one management handshake reach sshd at a time, and
// after that handshake ends before authentication, holds the next ones off
// without opening another connection.
type sshPreauthGate struct {
	mu      sync.Mutex
	busy    bool
	streak  int
	until   time.Time
	waiters []chan struct{}
}

func sshPreauthDelay(streak int) time.Duration {
	if streak < 1 {
		return 0
	}
	delay := sshPreauthUnit
	for i := 1; i < streak; i++ {
		if delay > sshPreauthMax/2 {
			return sshPreauthMax
		}
		delay *= 2
	}
	if delay > sshPreauthMax {
		return sshPreauthMax
	}
	return delay
}

func sshPreauthRefusal() error {
	return &browserSSHFailure{
		code:   "browser.ssh.handshake",
		reason: "环境的 SSH 在建立连接时断开",
		next:   browserSSHRetry,
	}
}

// begin starts the single in-flight handshake. The release function reports
// whether that handshake ended before authentication. Concurrent callers wait
// for this attempt; after a pre-auth failure they receive the handshake error
// and do not open a connection of their own.
func (g *sshPreauthGate) begin(ctx context.Context) (context.Context, func(bool), error) {
	for {
		g.mu.Lock()
		if err := ctx.Err(); err != nil {
			g.mu.Unlock()
			return nil, nil, err
		}
		if g.busy {
			ch := make(chan struct{})
			g.waiters = append(g.waiters, ch)
			g.mu.Unlock()
			select {
			case <-ctx.Done():
				return nil, nil, ctx.Err()
			case <-ch:
			}
			continue
		}
		if time.Now().Before(g.until) {
			g.mu.Unlock()
			return nil, nil, sshPreauthRefusal()
		}
		g.busy = true
		g.mu.Unlock()
		var once sync.Once
		release := func(preauth bool) {
			once.Do(func() { g.finish(preauth) })
		}
		return context.WithValue(ctx, sshPreauthLeader{}, struct{}{}), release, nil
	}
}

// wait is how every other management SSH process avoids joining a handshake
// that is already in progress or a backoff that is already in effect.
func (g *sshPreauthGate) wait(ctx context.Context) error {
	if ctx.Value(sshPreauthLeader{}) != nil {
		return nil
	}
	for {
		g.mu.Lock()
		if err := ctx.Err(); err != nil {
			g.mu.Unlock()
			return err
		}
		if g.busy {
			ch := make(chan struct{})
			g.waiters = append(g.waiters, ch)
			g.mu.Unlock()
			select {
			case <-ctx.Done():
				return ctx.Err()
			case <-ch:
			}
			continue
		}
		if time.Now().Before(g.until) {
			g.mu.Unlock()
			return sshPreauthRefusal()
		}
		g.mu.Unlock()
		return nil
	}
}

func (g *sshPreauthGate) finish(preauth bool) {
	g.mu.Lock()
	g.busy = false
	if preauth {
		g.streak++
		g.until = time.Now().Add(sshPreauthDelay(g.streak))
	} else {
		g.streak = 0
		g.until = time.Time{}
	}
	waiters := g.waiters
	g.waiters = nil
	g.mu.Unlock()
	if preauth {
		diagnostics.Log("warn", "browser", "ssh refusal stage=ssh_handshake action=backoff")
	}
	for _, ch := range waiters {
		close(ch)
	}
}

// sshPreauthFailure reports a management SSH process that reached sshd and
// went away before userauth. Bytes from the browser, or OpenSSH's
// authentication line, mean the handshake already finished.
func sshPreauthFailure(stderr string, failure *browserSSHFailure, sawBytes bool) bool {
	if sawBytes || strings.Contains(strings.ToLower(stderr), "authenticated to") {
		return false
	}
	if failure == nil {
		return true
	}
	switch failure.code {
	case "browser.ssh.handshake", "browser.ssh.timeout", "browser.ssh.interrupted", "browser.ssh.failed":
		return true
	default:
		return false
	}
}

// sshRefusalStage distinguishes an SSH handshake or authentication refusal
// from a later controller-token refusal. The strings are fixed and carry
// nothing OpenSSH printed.
func sshRefusalStage(failure *browserSSHFailure) string {
	if failure == nil {
		return ""
	}
	switch failure.code {
	case "browser.ssh.auth":
		return "ssh_auth"
	case "browser.ssh.handshake", "browser.ssh.timeout", "browser.ssh.interrupted", "browser.ssh.failed":
		return "ssh_handshake"
	default:
		return "ssh_other"
	}
}

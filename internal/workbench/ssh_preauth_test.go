package workbench

import (
	"context"
	"strings"
	"testing"
	"time"
)

func TestSSHPreauthDelayCapsAndGrows(t *testing.T) {
	previousUnit, previousMax := sshPreauthUnit, sshPreauthMax
	sshPreauthUnit, sshPreauthMax = 2*time.Second, 15*time.Second
	t.Cleanup(func() { sshPreauthUnit, sshPreauthMax = previousUnit, previousMax })
	if sshPreauthDelay(0) != 0 || sshPreauthDelay(1) != 2*time.Second || sshPreauthDelay(2) != 4*time.Second || sshPreauthDelay(3) != 8*time.Second || sshPreauthDelay(5) != 15*time.Second {
		t.Fatalf("delays = %s %s %s %s %s", sshPreauthDelay(0), sshPreauthDelay(1), sshPreauthDelay(2), sshPreauthDelay(3), sshPreauthDelay(5))
	}
}

func TestSSHPreauthFailureIgnoresAuthenticatedAndAuthRejects(t *testing.T) {
	handshake := &browserSSHFailure{code: "browser.ssh.handshake"}
	if !sshPreauthFailure("kex_exchange_identification: Connection closed", handshake, false) {
		t.Fatal("a handshake close before userauth was ignored")
	}
	if sshPreauthFailure("Authenticated to 192.0.2.1 ([192.0.2.1]:22) using \"publickey\".", handshake, false) {
		t.Fatal("an authenticated session was treated as pre-auth")
	}
	if sshPreauthFailure("", handshake, true) {
		t.Fatal("browser bytes were treated as pre-auth")
	}
	auth := &browserSSHFailure{code: "browser.ssh.auth"}
	if sshPreauthFailure("Permission denied (publickey).", auth, false) {
		t.Fatal("an authentication rejection was treated as a pre-auth disconnect")
	}
	if sshRefusalStage(handshake) != "ssh_handshake" || sshRefusalStage(auth) != "ssh_auth" || sshRefusalStage(nil) != "" {
		t.Fatal("refusal stage was not named")
	}
	if strings.Contains(sshRefusalStage(handshake)+sshRefusalStage(auth), "192.0.2.1") {
		t.Fatal("stage leaked a connection detail")
	}
}

func TestSSHPreauthGateCoalescesThenBacksOff(t *testing.T) {
	previousUnit, previousMax := sshPreauthUnit, sshPreauthMax
	sshPreauthUnit, sshPreauthMax = time.Hour, time.Hour
	t.Cleanup(func() { sshPreauthUnit, sshPreauthMax = previousUnit, previousMax })

	var gate sshPreauthGate
	ctx := context.Background()
	_, release, err := gate.begin(ctx)
	if err != nil || release == nil {
		t.Fatalf("first handshake: %v", err)
	}
	joined := make(chan error, 1)
	go func() {
		_, _, err := gate.begin(ctx)
		joined <- err
	}()
	deadline := time.Now().Add(time.Second)
	for {
		gate.mu.Lock()
		waiting := len(gate.waiters)
		gate.mu.Unlock()
		if waiting == 1 {
			break
		}
		if time.Now().After(deadline) {
			t.Fatal("the second handshake did not wait for the first")
		}
		time.Sleep(time.Millisecond)
	}
	release(true)
	select {
	case err := <-joined:
		var failure *browserSSHFailure
		if err == nil || !errorsAsFailure(err, &failure) || failure.code != "browser.ssh.handshake" {
			t.Fatalf("coalesced handshake = %v", err)
		}
	case <-time.After(time.Second):
		t.Fatal("the waiting handshake was not released")
	}
	if _, _, err := gate.begin(ctx); err == nil {
		t.Fatal("backoff opened another handshake")
	}
	if err := gate.wait(ctx); err == nil {
		t.Fatal("another management SSH was allowed during backoff")
	}
	leader := context.WithValue(ctx, sshPreauthLeader{}, struct{}{})
	if err := gate.wait(leader); err != nil {
		t.Fatalf("the in-flight handshake waited for itself: %v", err)
	}

	gate.mu.Lock()
	gate.until = time.Time{}
	gate.streak = 0
	gate.mu.Unlock()
	_, release, err = gate.begin(ctx)
	if err != nil {
		t.Fatalf("after the backoff: %v", err)
	}
	release(false)
	if _, _, err := gate.begin(ctx); err != nil {
		t.Fatalf("a completed authentication left the gate closed: %v", err)
	}
}

func errorsAsFailure(err error, target **browserSSHFailure) bool {
	failure, ok := err.(*browserSSHFailure)
	if ok {
		*target = failure
	}
	return ok
}

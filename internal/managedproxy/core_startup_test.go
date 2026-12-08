package managedproxy

import (
	"context"
	"errors"
	"fmt"
	"net"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func TestWaitForCoreReadyFailsFastWhenProcessExits(t *testing.T) {
	exited := make(chan struct{})
	close(exited)
	checks := 0
	start := time.Now()
	err := waitForCoreReady(context.Background(), exited, 15*time.Second, func() error {
		checks++
		return errors.New("not ready")
	})
	if !errors.Is(err, errCoreExitedDuringStart) || checks != 0 || time.Since(start) > time.Second {
		t.Fatalf("err=%v checks=%d elapsed=%s", err, checks, time.Since(start))
	}
}

func TestWaitForCoreReadyTimesOutWithLastError(t *testing.T) {
	exited := make(chan struct{})
	start := time.Now()
	err := waitForCoreReady(context.Background(), exited, 200*time.Millisecond, func() error {
		return errors.New("socket missing")
	})
	elapsed := time.Since(start)
	if err == nil || errors.Is(err, errCoreExitedDuringStart) || !strings.Contains(err.Error(), "启动超时") {
		t.Fatal(err)
	}
	if elapsed < 150*time.Millisecond {
		t.Fatalf("timeout returned too early: %s", elapsed)
	}
}

func TestWaitForCoreReadyReturnsWhenReady(t *testing.T) {
	exited := make(chan struct{})
	if err := waitForCoreReady(context.Background(), exited, time.Second, func() error { return nil }); err != nil {
		t.Fatal(err)
	}
	select {
	case <-exited:
		t.Fatal("a ready core closed the process exit channel")
	default:
	}
}

func TestWaitForCoreReadyHonorsContext(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	err := waitForCoreReady(ctx, make(chan struct{}), time.Minute, func() error { return errors.New("not ready") })
	if !errors.Is(err, context.Canceled) {
		t.Fatal(err)
	}
}

func TestStopDarwinServiceWaitsForPortRelease(t *testing.T) {
	profile := t.TempDir()
	held, err := net.Listen("tcp4", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	port := held.Addr().(*net.TCPAddr).Port
	if err := os.MkdirAll(Dir(profile), 0700); err != nil {
		t.Fatal(err)
	}
	config := []byte(fmt.Sprintf("mixed-port: %d\n", port))
	if err := os.WriteFile(filepath.Join(Dir(profile), "config.yaml"), config, 0600); err != nil {
		t.Fatal(err)
	}
	if configuredMixedPort(profile) != port {
		t.Fatalf("configured port = %d, want %d", configuredMixedPort(profile), port)
	}

	err = stopDarwinService(profile, func() error { return errors.New("bootout failed") })
	if err == nil || err.Error() != "未能停止 Cage 专属代理进程" || errors.Is(err, errProxyPortReleasing) {
		t.Fatalf("bootout failure: %v", err)
	}

	done := make(chan error, 1)
	go func() { done <- stopDarwinService(profile, func() error { return nil }) }()
	select {
	case err := <-done:
		t.Fatalf("returned before the port was released: %v", err)
	case <-time.After(120 * time.Millisecond):
	}
	if err := held.Close(); err != nil {
		t.Fatal(err)
	}
	select {
	case err := <-done:
		if err != nil {
			t.Fatal(err)
		}
	case <-time.After(2 * time.Second):
		t.Fatal("port release was not observed")
	}
	if err := stopDarwinService(profile, func() error { return nil }); err != nil {
		t.Fatal(err)
	}
}

func TestWaitForProxyPortReleaseTimesOut(t *testing.T) {
	held, err := net.Listen("tcp4", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer held.Close()
	port := held.Addr().(*net.TCPAddr).Port
	err = waitForProxyPortRelease(port, 80*time.Millisecond)
	if !errors.Is(err, errProxyPortReleasing) {
		t.Fatal(err)
	}
	if err := waitForProxyPortRelease(0, time.Second); err != nil {
		t.Fatal(err)
	}
}

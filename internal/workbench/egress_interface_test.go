package workbench

import (
	"context"
	"encoding/json"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/Lee-xeo/Claude-Cage/internal/cage"
	"github.com/Lee-xeo/Claude-Cage/internal/managedproxy"
)

func TestMissingEgressNICIsRejectedWithoutSwitching(t *testing.T) {
	s := testServer(t)
	if err := os.MkdirAll(filepath.Join(s.profile, "proxy"), 0700); err != nil {
		t.Fatal(err)
	}
	configPath := filepath.Join(s.profile, "proxy", "config.yaml")
	if err := os.WriteFile(configPath, []byte("interface-name: Ethernet\n"), 0600); err != nil {
		t.Fatal(err)
	}
	before, err := os.ReadFile(s.configPath)
	if err != nil {
		t.Fatal(err)
	}
	started := false
	prevStart := startProxyCore
	t.Cleanup(func() { startProxyCore = prevStart })
	startProxyCore = func(context.Context, string, managedproxy.Store) error {
		started = true
		return nil
	}

	old, err := cage.Load(s.configPath)
	if err != nil {
		t.Fatal(err)
	}
	next := settingsView(old, s.preferences)
	next.EgressInterface = "cage-missing-nic"
	cfg, prefs, err := proposedSettings(next, old, s.profile)
	if err != nil {
		t.Fatal(err)
	}
	if err := s.apply(savedProfile{Config: cfg, Preferences: prefs}, false); err == nil || !strings.Contains(err.Error(), "不存在") || !strings.Contains(err.Error(), "不会改用其他网卡") {
		t.Fatalf("missing NIC was accepted: %v", err)
	}
	if started {
		t.Fatal("invalid egress NIC started or rebound the proxy")
	}
	after, err := os.ReadFile(s.configPath)
	if err != nil || string(after) != string(before) {
		t.Fatal("rejected NIC changed the saved configuration")
	}
	saved, err := os.ReadFile(filepath.Join(s.profile, "workbench.json"))
	if err == nil && strings.Contains(string(saved), "cage-missing-nic") {
		t.Fatalf("rejected NIC was stored: %s", saved)
	}
	data, err := os.ReadFile(configPath)
	if err != nil || strings.Contains(string(data), "interface-name:") && !strings.Contains(string(data), "interface-name: Ethernet") {
		t.Fatalf("binding was switched: %s %v", data, err)
	}
}

func TestManualEgressNICIsSavedAndRebindsTheCore(t *testing.T) {
	s := testServer(t)
	old, err := cage.Load(s.configPath)
	if err != nil {
		t.Fatal(err)
	}
	prevRequire, prevValidate, prevStart := requireEgressInterface, validateProxyCore, startProxyCore
	t.Cleanup(func() {
		requireEgressInterface, validateProxyCore, startProxyCore = prevRequire, prevValidate, prevStart
	})
	requireEgressInterface = func(name string) (string, error) {
		if name != "Wi-Fi 2" {
			t.Fatalf("validated %q", name)
		}
		return name, nil
	}
	validateProxyCore = func(context.Context, string, managedproxy.Store) error { return nil }
	rebound := false
	startProxyCore = func(context.Context, string, managedproxy.Store) error {
		rebound = true
		return nil
	}
	next := settingsView(old, s.preferences)
	next.EgressInterface = "Wi-Fi 2"
	cfg, prefs, err := proposedSettings(next, old, s.profile)
	if err != nil || prefs.EgressInterface != "Wi-Fi 2" {
		t.Fatalf("prefs=%q err=%v", prefs.EgressInterface, err)
	}
	if err := s.apply(savedProfile{Config: cfg, Preferences: prefs}, false); err != nil {
		t.Fatal(err)
	}
	if !rebound {
		t.Fatal("saving a manual NIC did not rebind the proxy core")
	}
	if s.preferences.EgressInterface != "Wi-Fi 2" {
		t.Fatalf("memory preference = %q", s.preferences.EgressInterface)
	}
	raw, err := os.ReadFile(filepath.Join(s.profile, "workbench.json"))
	if err != nil || !strings.Contains(string(raw), `"egress_interface": "Wi-Fi 2"`) {
		t.Fatalf("preference not stored: %s %v", raw, err)
	}
}

func TestLegacySettingsClientKeepsEgressNIC(t *testing.T) {
	s := testServer(t)
	s.preferences.EgressInterface = "Wi-Fi 2"
	old, err := cage.Load(s.configPath)
	if err != nil {
		t.Fatal(err)
	}
	body, err := json.Marshal(settingsView(old, Preferences{Keyboard: "mac"}))
	if err != nil {
		t.Fatal(err)
	}
	var legacy map[string]any
	if err := json.Unmarshal(body, &legacy); err != nil {
		t.Fatal(err)
	}
	delete(legacy, "egress_interface")
	body, err = json.Marshal(legacy)
	if err != nil {
		t.Fatal(err)
	}
	w := httptest.NewRecorder()
	r := httptest.NewRequest("POST", "/api/settings", strings.NewReader(string(body)))
	r.Header.Set("Content-Type", "application/json")
	v, ok := s.proposed(w, r)
	if !ok || v.Preferences.EgressInterface != "Wi-Fi 2" {
		t.Fatalf("legacy client erased the NIC: ok=%v nic=%q body=%s", ok, v.Preferences.EgressInterface, w.Body.String())
	}
}

func TestHostInterfaceListRequiresSession(t *testing.T) {
	s := testServer(t)
	if w := request(s, "GET", "/api/host/interfaces", "", "", false); w.Code != 401 {
		t.Fatalf("unauthenticated list: %d", w.Code)
	}
	w := request(s, "GET", "/api/host/interfaces", "", "", true)
	if w.Code != 200 || !strings.Contains(w.Body.String(), `"interfaces"`) {
		t.Fatalf("list status=%d body=%s", w.Code, w.Body.String())
	}
}

func TestInvalidManualNICClosesGateWithoutRebinding(t *testing.T) {
	s, gate := interfaceMonitorServer(t)
	grantTestGate(t, gate)
	before := gate.Status()
	s.preferences.EgressInterface = "cage-missing-nic"
	called := false
	prevPhysical, prevRequire := physicalProxyInterface, requireEgressInterface
	t.Cleanup(func() {
		physicalProxyInterface, requireEgressInterface = prevPhysical, prevRequire
	})
	physicalProxyInterface = func(context.Context) (string, error) {
		called = true
		return "Ethernet", nil
	}
	requireEgressInterface = managedproxy.RequireEgressInterface
	observed := s.observeProxyInterface(context.Background())
	s.op.Lock()
	s.applyProxyInterfaceObservation(observed)
	s.op.Unlock()
	after := gate.Status()
	if called {
		t.Fatal("invalid manual NIC fell back to automatic selection")
	}
	if after.Mode != cage.GateClosed || !strings.Contains(after.Reason, "不存在") || !strings.Contains(after.Reason, "不会改用其他网卡") || s.jobs.snapshot().Running {
		t.Fatalf("gate=%+v job=%+v", after, s.jobs.snapshot())
	}
	if after.Epoch <= before.Epoch {
		t.Fatal("closed gate did not advance")
	}
	data, err := os.ReadFile(filepath.Join(s.profile, "proxy", "config.yaml"))
	if err != nil || !strings.Contains(string(data), "interface-name: en0") {
		t.Fatalf("binding changed: %s %v", data, err)
	}
}

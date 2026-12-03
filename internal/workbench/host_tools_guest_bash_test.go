package workbench

import (
	"encoding/json"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strings"
	"testing"
)

func commandsPluginView(t *testing.T, s *Server) hostPluginView {
	t.Helper()
	view := s.hostToolsView()
	index := slices.IndexFunc(view.Plugins, func(plugin hostPluginView) bool { return plugin.Name == hostCommandsPlugin && plugin.BuiltIn })
	if index < 0 {
		t.Fatalf("no built-in commands plugin in %+v", view.Plugins)
	}
	return view.Plugins[index]
}

// The built-in commands plugin offers one setting, off by default, kept in
// the same settings file as other plugins and surviving a round trip.
func TestCommandsPluginRegistersKeepGuestBashSetting(t *testing.T) {
	s := testServer(t)
	plugin := commandsPluginView(t, s)
	if len(plugin.Settings) != 1 {
		t.Fatalf("settings %+v", plugin.Settings)
	}
	setting := plugin.Settings[0]
	if setting.ID != hostCommandsKeepGuestBash || setting.Type != "boolean" || setting.Default != "false" || setting.Value != "" || setting.Required {
		t.Fatalf("setting %+v", setting)
	}
	if plugin.NeedsSettings || s.hostKeepGuestBash() {
		t.Fatal("keeping the environment's Bash is not off by default")
	}
	for name, values := range map[string]map[string]*string{
		"unknown id": {"other": settingText("true")},
		"not a bool": {hostCommandsKeepGuestBash: settingText("yes")},
	} {
		if err := s.savePluginSettings(hostCommandsPlugin, values, false); err == nil {
			t.Errorf("%s: saved", name)
		}
	}
	on := map[string]*string{hostCommandsKeepGuestBash: settingText("true")}
	off := map[string]*string{hostCommandsKeepGuestBash: settingText("false")}
	for round := range 2 {
		if err := s.savePluginSettings(hostCommandsPlugin, on, false); err != nil {
			t.Fatal(err)
		}
		if !s.hostKeepGuestBash() || commandsPluginView(t, s).Settings[0].Value != "true" {
			t.Fatalf("round %d: not kept on", round)
		}
		saved, err := os.ReadFile(filepath.Join(s.profile, pluginSettingsFile))
		if err != nil || !strings.Contains(string(saved), `"commands"`) || !strings.Contains(string(saved), `"keep_guest_bash": "true"`) && !strings.Contains(string(saved), `"keep_guest_bash":"true"`) {
			t.Fatalf("round %d: saved %s: %v", round, saved, err)
		}
		if err := s.savePluginSettings(hostCommandsPlugin, off, false); err != nil {
			t.Fatal(err)
		}
		if s.hostKeepGuestBash() || commandsPluginView(t, s).Settings[0].Value != "false" {
			t.Fatalf("round %d: not turned off", round)
		}
	}
	// Turning the plugin off and on again keeps the choice.
	if err := s.savePluginSettings(hostCommandsPlugin, on, false); err != nil {
		t.Fatal(err)
	}
	if err := s.setHostPluginOn(hostCommandsPlugin, false); err != nil {
		t.Fatal(err)
	}
	if err := s.setHostPluginOn(hostCommandsPlugin, true); err != nil {
		t.Fatal(err)
	}
	if !s.hostKeepGuestBash() {
		t.Fatal("the choice was lost when the plugin was turned off and on")
	}
	// Clearing returns to the default.
	if err := s.savePluginSettings(hostCommandsPlugin, map[string]*string{hostCommandsKeepGuestBash: nil}, false); err != nil {
		t.Fatal(err)
	}
	if s.hostKeepGuestBash() {
		t.Fatal("a cleared setting is still on")
	}
	if _, found := s.readPluginSettings()[hostCommandsPlugin]; found {
		t.Fatal("an empty record is kept")
	}
}

// The setting only reaches the script while host mode is on.
func TestHostToolsConfigInputCarriesKeepGuestBash(t *testing.T) {
	entry := []byte(`{"type":"http","url":"http://127.0.0.1:18962/"}`)
	for _, test := range []struct {
		hostMode, keep bool
		want           string
	}{
		{false, false, "HOST_MODE = False\nKEEP_GUEST_BASH = False\n"},
		{false, true, "HOST_MODE = False\nKEEP_GUEST_BASH = False\n"},
		{true, false, "HOST_MODE = True\nKEEP_GUEST_BASH = False\n"},
		{true, true, "HOST_MODE = True\nKEEP_GUEST_BASH = True\n"},
	} {
		if input := hostToolsConfigInputMode(entry, test.hostMode, test.keep); !strings.Contains(input, test.want) {
			t.Errorf("host mode %t keep %t: input lacks %q", test.hostMode, test.keep, test.want)
		}
	}
}

func readDeny(t *testing.T, path string) []string {
	t.Helper()
	data, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	var settings struct {
		Permissions struct {
			Deny []string `json:"deny"`
		} `json:"permissions"`
	}
	if err := json.Unmarshal(data, &settings); err != nil {
		t.Fatalf("%s: %v", data, err)
	}
	slices.Sort(settings.Permissions.Deny)
	return settings.Permissions.Deny
}

// The script as the application sends it, run against a temporary home only:
// the settings written follow the switch, and the user's own Bash deny in a
// second account is never taken away.
func TestHostToolsConfigScriptKeepsGuestBashInTemporaryHome(t *testing.T) {
	python, err := exec.LookPath("python3")
	if err != nil {
		t.Skip("python3 is unavailable")
	}
	home := t.TempDir()
	defaults := filepath.Join(home, ".claude", "settings.json")
	account := filepath.Join(home, ".local/share/cage/claude-accounts/work/config", "settings.json")
	for path, text := range map[string]string{
		defaults: `{"permissions":{"deny":["WebFetch"]}}`,
		account:  `{"permissions":{"deny":["Bash"]}}`,
	} {
		if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(path, []byte(text), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	run := func(hostMode, keep bool) {
		t.Helper()
		cmd := exec.Command(python, "-", "computer", "add")
		cmd.Env = append(os.Environ(), "HOME="+home, "USERPROFILE="+home)
		cmd.Stdin = strings.NewReader(hostToolsConfigInputMode([]byte(`{"type":"http","url":"http://127.0.0.1:18962/","headers":{}}`), hostMode, keep))
		if output, err := cmd.CombinedOutput(); err != nil {
			t.Fatalf("%v: %s", err, output)
		}
	}
	for round := range 2 {
		run(true, false)
		if got := readDeny(t, defaults); !slices.Equal(got, []string{"Bash", "WebFetch", "mcp__terminal__run_in_terminal"}) {
			t.Fatalf("round %d host mode: %v", round, got)
		}
		run(true, true)
		if got := readDeny(t, defaults); !slices.Equal(got, []string{"WebFetch", "mcp__terminal__run_in_terminal"}) {
			t.Fatalf("round %d keep guest Bash: %v", round, got)
		}
		if got := readDeny(t, account); !slices.Equal(got, []string{"Bash", "mcp__terminal__run_in_terminal"}) {
			t.Fatalf("round %d: the user's own Bash deny was changed: %v", round, got)
		}
	}
	run(true, false)
	run(false, false)
	if got := readDeny(t, defaults); !slices.Equal(got, []string{"WebFetch"}) {
		t.Fatalf("plugin off: %v", got)
	}
	if got := readDeny(t, account); !slices.Equal(got, []string{"Bash"}) {
		t.Fatalf("plugin off: the user's own Bash deny was changed: %v", got)
	}
}

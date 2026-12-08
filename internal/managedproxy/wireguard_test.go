package managedproxy

import (
	"bytes"
	"encoding/base64"
	"encoding/json"
	"reflect"
	"strconv"
	"strings"
	"testing"

	"go.yaml.in/yaml/v3"
)

const (
	wireGuardExampleKey    = "+v/v/v/v/v/v/v/v/v/v/v/v/v/v/v/v/v/v/v/v/v8="
	wireGuardExamplePublic = "ERERERERERERERERERERERERERERERERERERERERERE="
)

func wireGuardKey(fill byte) string {
	return base64.StdEncoding.EncodeToString(bytes.Repeat([]byte{fill}, 32))
}

func TestWireGuardImportPreservesInlineKeyUDPAndAmneziaOptions(t *testing.T) {
	profile := t.TempDir()
	s, err := Load(profile)
	if err != nil {
		t.Fatal(err)
	}
	const data = `proxies:
 - name: awg-example
   type: wireguard
   server: 203.0.113.10
   port: 51822
   ip: 10.67.0.4
   private-key: "` + wireGuardExampleKey + `"
   public-key: "` + wireGuardExamplePublic + `"
   udp: true
   mtu: 1420
   persistent-keepalive: 25
   allowed-ips: ["0.0.0.0/0"]
   amnezia-wg-option:
     jc: 4
     jmin: 40
     jmax: 70
     s1: 50
     s2: 60
     h1: "1"
     h2: "2"
     h3: "3"
     h4: "4"
 - {name: socks, type: socks5, server: 203.0.113.11, port: 1080, udp: true}
`
	if err := s.Import("awg", "", []byte(data), "awg", 0, ""); err != nil {
		t.Fatal(err)
	}
	if s.Count() != 2 || len(s.Sources[0].Skipped) != 0 {
		t.Fatalf("import skipped a wireguard node: %+v", s.Sources[0].Skipped)
	}
	var wg, socks Node
	for _, n := range s.Sources[0].Nodes {
		switch n.Name {
		case "awg-example":
			wg = n
		case "socks":
			socks = n
		}
	}
	if wg.Type != "wireguard" || wg.Config["private-key"] != wireGuardExampleKey || wg.Config["udp"] != true {
		t.Fatalf("wireguard node was not kept with its inline key and udp: %+v", wg.Config)
	}
	if socks.Type != "socks5" || socks.Config["udp"] != false {
		t.Fatalf("non-wireguard udp was not forced off: %+v", socks.Config)
	}
	wantAmnezia := map[string]any{"jc": 4, "jmin": 40, "jmax": 70, "s1": 50, "s2": 60, "h1": "1", "h2": "2", "h3": "3", "h4": "4"}
	if !reflect.DeepEqual(wg.Config["amnezia-wg-option"], wantAmnezia) {
		t.Fatalf("amnezia-wg-option changed: %#v", wg.Config["amnezia-wg-option"])
	}
	s.Selected = wg.ID
	runtime, err := s.Runtime(profile)
	if err != nil {
		t.Fatal(err)
	}
	var generated struct {
		Proxies []map[string]any `yaml:"proxies"`
	}
	if err := yaml.Unmarshal(runtime, &generated); err != nil {
		t.Fatal(err)
	}
	var got map[string]any
	for _, p := range generated.Proxies {
		if p["type"] == "wireguard" {
			got = p
		}
	}
	if got == nil {
		t.Fatal("runtime dropped the wireguard node")
	}
	if got["udp"] != true || got["private-key"] != wireGuardExampleKey || !reflect.DeepEqual(got["amnezia-wg-option"], wantAmnezia) {
		t.Fatalf("runtime did not pass the wireguard fields to the core: %#v", got)
	}
}

func TestWireGuardUDPStaysOnOnlyForExplicitTrue(t *testing.T) {
	key := wireGuardKey(1)
	data := `proxies:
 - {name: on, type: wireguard, server: 203.0.113.10, port: 51820, ip: 10.0.0.2, private-key: "` + key + `", udp: true}
 - {name: off, type: wireguard, server: 203.0.113.11, port: 51820, ip: 10.0.0.3, private-key: "` + key + `", udp: false}
 - {name: omit, type: wireguard, server: 203.0.113.12, port: 51820, ip: 10.0.0.4, private-key: "` + key + `"}
 - {name: upper, type: wireguard, server: 203.0.113.13, port: 51820, ip: 10.0.0.5, private-key: "` + key + `", UDP: true}
 - {name: http, type: http, server: 203.0.113.14, port: 8080, udp: true}
 - {name: vless, type: vless, server: 203.0.113.15, port: 443, uuid: 00000000-0000-4000-8000-000000000000, udp: true}
`
	s, _ := Load(t.TempDir())
	if err := s.Import("udp", "", []byte(data), "udp", 0, ""); err != nil || s.Count() != 6 {
		t.Fatalf("count=%d err=%v skipped=%+v", s.Count(), err, s.Sources[0].Skipped)
	}
	want := map[string]any{"on": true, "off": false, "omit": false, "upper": true, "http": false, "vless": false}
	for _, n := range s.Sources[0].Nodes {
		if n.Config["udp"] != want[n.Name] || n.Config["UDP"] != nil {
			t.Fatalf("%s udp=%v UDP=%v, want %v", n.Name, n.Config["udp"], n.Config["UDP"], want[n.Name])
		}
	}
}

func TestUnsafeFieldAcceptsInlineWireGuardPrivateKey(t *testing.T) {
	key := wireGuardExampleKey
	leading := wireGuardKey(0xFF)
	if !strings.HasPrefix(leading, "/") {
		t.Fatal("fixture did not produce a key that starts with '/'")
	}
	if unsafeField("private-key", key) || unsafeField("PRIVATE_KEY", key) || unsafeField("private_key", leading) {
		t.Fatal("canonical 32-byte private-key was treated as a file")
	}
	if wireGuardPrivateKeyPathLike(key) || wireGuardPrivateKeyPathLike(leading) {
		t.Fatal("a canonical key was classified as a path")
	}
	short := base64.StdEncoding.EncodeToString(bytes.Repeat([]byte{0}, 31))
	long := base64.StdEncoding.EncodeToString(bytes.Repeat([]byte{0}, 33))
	raw := base64.RawStdEncoding.EncodeToString(bytes.Repeat([]byte{0}, 32))
	url := strings.NewReplacer("+", "-", "/", "_").Replace(key)
	for _, value := range []any{
		"/etc/wireguard/private.key",
		"./private.key",
		"~/wg.key",
		`C:\keys\wg.key`,
		"keys/wg",
		"id_rsa",
		"private.key",
		short,
		long,
		raw,
		url,
		" " + key,
		"",
		map[string]any{"path": "/tmp/k"},
	} {
		if !unsafeField("private-key", value) {
			t.Fatalf("accepted unsafe private-key %#v", value)
		}
	}
	for _, path := range []string{"/etc/wireguard/private.key", "./private.key", "~/wg.key", `C:\keys\wg.key`, "keys/wg", "private.key"} {
		if !wireGuardPrivateKeyPathLike(path) {
			t.Fatalf("not path-like: %s", path)
		}
	}
	if wireGuardPrivateKeyPathLike(short) || wireGuardPrivateKeyPathLike("id_rsa") || wireGuardPrivateKeyPathLike(raw) {
		t.Fatal("wrong-length value was classified as a path")
	}
	if !unsafeField("ca", key) || !unsafeField("certificate", key) || !unsafeField("interface-name", "en0") {
		t.Fatal("non-key file reference was accepted")
	}
}

func TestWireGuardImportRejectsPathAndWrongLengthKeys(t *testing.T) {
	key := wireGuardKey(5)
	short := base64.StdEncoding.EncodeToString(bytes.Repeat([]byte{0}, 16))
	nodes := []struct {
		name, fields, reason string
	}{
		{"path", `private-key: /etc/wireguard/private.key`, "32 字节标准 Base64"},
		{"relative", `private-key: ./private.key`, "32 字节标准 Base64"},
		{"home", `private-key: ~/wg.key`, "32 字节标准 Base64"},
		{"windows", `private-key: 'C:\keys\wg.key'`, "32 字节标准 Base64"},
		{"nested-file", `private-key: {path: /tmp/wg.key}`, "32 字节标准 Base64"},
		{"short", `private-key: "` + short + `"`, "32 字节标准 Base64"},
		{"missing", `public-key: "` + wireGuardExamplePublic + `"`, "32 字节标准 Base64"},
		{"duplicate", `private-key: "` + key + `", PRIVATE_KEY: "` + key + `"`, "重复写法"},
		{"iface", `private-key: "` + key + `", interface-name: wg0`, "本机文件"},
		{"nested", `private-key: "` + key + `", extra: {private-key: /tmp/other.key}`, "本机文件"},
	}
	for _, tc := range nodes {
		t.Run(tc.name, func(t *testing.T) {
			s, _ := Load(t.TempDir())
			data := `proxies:
 - {name: good, type: http, server: 203.0.113.10, port: 8080}
 - {name: bad, type: wireguard, server: 203.0.113.11, port: 51820, ip: 10.0.0.2, ` + tc.fields + `}
`
			if err := s.Import("wg", "", []byte(data), "wg", 0, ""); err != nil || s.Count() != 1 || s.Sources[0].Nodes[0].Name != "good" {
				t.Fatalf("count=%d err=%v", s.Count(), err)
			}
			if len(s.Sources[0].Skipped) != 1 || !strings.Contains(s.Sources[0].Skipped[0].Reason, tc.reason) {
				t.Fatalf("reason=%q, want %q", s.Sources[0].Skipped[0].Reason, tc.reason)
			}
			report, _ := json.Marshal(s.Sources[0].Skipped)
			for _, secret := range []string{key, short, "/etc/wireguard", "/tmp/", `C:\keys`, "wg0"} {
				if strings.Contains(string(report), secret) {
					t.Fatalf("diagnosis leaked %q", secret)
				}
			}
		})
	}
}

func TestInlineWireGuardKeyStaysRejectedOnOtherProtocols(t *testing.T) {
	key := strconv.Quote(wireGuardKey(7))
	for _, node := range []string{
		`proxies: [{name: test, type: http, server: example.com, port: 80, private-key: ` + key + `}]`,
		`proxies: [{name: test, type: vmess, server: example.com, port: 443, uuid: 00000000-0000-4000-8000-000000000000, private-key: ` + key + `}]`,
		`proxies: [{name: test, type: ssh, server: example.com, port: 22, username: root, private-key: ` + key + `}]`,
	} {
		if _, err := Parse([]byte(node), "test"); err == nil {
			t.Fatalf("private-key accepted outside a wireguard node: %s", node)
		}
	}
	s, _ := Load(t.TempDir())
	data := `proxies:
 - {name: spelled, type: wireguard, server: 203.0.113.16, port: 51820, ip: 10.0.0.6, Private_Key: ` + key + `, udp: true}
`
	if err := s.Import("spelled", "", []byte(data), "spelled", 0, ""); err != nil || s.Count() != 1 {
		t.Fatal(err)
	}
	got := s.Sources[0].Nodes[0].Config
	if got["private-key"] != wireGuardKey(7) || got["Private_Key"] != nil || got["udp"] != true {
		t.Fatalf("private-key spelling was not canonicalized: %#v", got)
	}
}

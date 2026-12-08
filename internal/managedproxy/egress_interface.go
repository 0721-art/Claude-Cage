package managedproxy

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net"
	"os"
	"path/filepath"
	"regexp"
	"runtime"
	"sort"
	"strings"
)

// egressInterfacePreferenceFile is the profile preference file. The proxy
// core is started from the workbench and from `cage proxy-start`, so both
// read the same setting instead of keeping a second copy.
const egressInterfacePreferenceFile = "workbench.json"

const maxEgressInterfaceName = 256

var (
	errEgressPreferenceUnreadable = errors.New("无法读取出口网卡设置，外网保持关闭")
	errEgressPreferenceInvalid    = errors.New("出口网卡设置无效，外网保持关闭")
	errEgressNameInvalid          = errors.New("出口网卡名称无效。请从列表中选择，或改回自动")
	errHostNICUnreadable          = errors.New("无法读取主机网卡，外网保持关闭")

	// automaticInterface chooses the uplink when the setting is automatic.
	// Tests replace it; production stays on PhysicalInterface.
	automaticInterface = PhysicalInterface

	// Container plumbing is omitted from the picker. A saved name is still
	// honored, and vEthernet / VPN / Wi-Fi / Ethernet stay selectable.
	pickerNoiseInterface = regexp.MustCompile(`^(?:docker\d*|br-[0-9a-f]+|virbr\d*|veth[0-9a-f]+|cali[0-9a-f]+|flannel.*|cni.*|podman\d*|lxcbr\d*|lxdbr\d*|kube-.*|nodelocaldns|vboxnet\d*)$`)
)

// HostNIC is one host interface the egress setting can offer.
type HostNIC struct {
	Name string `json:"name"`
	Up   bool   `json:"up"`
	IPv4 bool   `json:"ipv4"`
}

type egressNICFailure int

const (
	egressNICOK egressNICFailure = iota
	egressNICMissing
	egressNICDisabled
	egressNICNoIPv4
	egressNICUnusable
)

// NormalizeEgressInterface maps the stored setting to the automatic choice
// or a single interface name. "auto" and an empty value are automatic.
func NormalizeEgressInterface(name string) (string, error) {
	name = strings.TrimSpace(name)
	if name == "" || strings.EqualFold(name, "auto") {
		return "", nil
	}
	if len(name) > maxEgressInterfaceName || name == "." || name == ".." || strings.ContainsAny(name, "/\\\x00\r\n") {
		return "", errEgressNameInvalid
	}
	return name, nil
}

// EgressInterface is the interface the proxy core must bind for profile.
// Automatic selection delegates to PhysicalInterface. A manual name is
// returned only when that interface exists, is up, and has a routable IPv4
// address. A missing, disabled, or IPv4-less choice is an error: this never
// substitutes another interface.
func EgressInterface(ctx context.Context, profile string) (string, error) {
	selected, err := readEgressInterfacePreference(profile)
	if err != nil {
		return "", err
	}
	if selected == "" {
		return automaticInterface(ctx)
	}
	return RequireEgressInterface(selected)
}

// RequireEgressInterface checks a manual choice. It returns the host's own
// interface name. It does not fall back to automatic selection.
func RequireEgressInterface(name string) (string, error) {
	name, err := NormalizeEgressInterface(name)
	if err != nil {
		return "", err
	}
	if name == "" {
		return "", errEgressNameInvalid
	}
	ifaces, err := listNetInterfaces()
	if err != nil {
		return "", errHostNICUnreadable
	}
	iface, found := matchHostInterface(name, ifaces, runtime.GOOS == "windows")
	if !found {
		return "", egressNICError(name, egressNICMissing)
	}
	if kind := classifyHostNIC(iface); kind != egressNICOK {
		return "", egressNICError(iface.Name, kind)
	}
	return iface.Name, nil
}

// ListHostNICs returns host interfaces for the egress picker, in name order.
// Loopback and container plumbing are omitted. selected is included even
// when it would otherwise be hidden, so a saved choice stays visible.
func ListHostNICs(selected string) ([]HostNIC, error) {
	selected, _ = NormalizeEgressInterface(selected)
	ifaces, err := listNetInterfaces()
	if err != nil {
		return nil, errHostNICUnreadable
	}
	seen := map[string]bool{}
	out := []HostNIC{}
	for _, iface := range ifaces {
		if iface.Name == "" || seen[iface.Name] || iface.Flags&net.FlagLoopback != 0 {
			continue
		}
		if pickerNoiseInterface.MatchString(iface.Name) && iface.Name != selected {
			continue
		}
		seen[iface.Name] = true
		out = append(out, HostNIC{
			Name: iface.Name,
			Up:   iface.Flags&net.FlagUp != 0 && iface.Flags&net.FlagRunning != 0,
			IPv4: routableIPv4(iface),
		})
	}
	sort.Slice(out, func(i, j int) bool { return out[i].Name < out[j].Name })
	return out, nil
}

func readEgressInterfacePreference(profile string) (string, error) {
	data, err := os.ReadFile(filepath.Join(profile, egressInterfacePreferenceFile))
	if errors.Is(err, os.ErrNotExist) {
		return "", nil
	}
	if err != nil || len(data) > 1<<20 {
		return "", errEgressPreferenceUnreadable
	}
	var prefs struct {
		EgressInterface string `json:"egress_interface"`
	}
	if json.Unmarshal(data, &prefs) != nil {
		return "", errEgressPreferenceInvalid
	}
	return NormalizeEgressInterface(prefs.EgressInterface)
}

func matchHostInterface(name string, ifaces []net.Interface, foldCase bool) (net.Interface, bool) {
	var folded []net.Interface
	for _, iface := range ifaces {
		if iface.Name == name {
			return iface, true
		}
		if foldCase && strings.EqualFold(iface.Name, name) {
			folded = append(folded, iface)
		}
	}
	if len(folded) == 1 {
		return folded[0], true
	}
	return net.Interface{}, false
}

func classifyHostNIC(iface net.Interface) egressNICFailure {
	if iface.Flags&net.FlagLoopback != 0 {
		return egressNICUnusable
	}
	if iface.Flags&net.FlagUp == 0 || iface.Flags&net.FlagRunning == 0 {
		return egressNICDisabled
	}
	if !routableIPv4(iface) {
		return egressNICNoIPv4
	}
	return egressNICOK
}

func routableIPv4(iface net.Interface) bool {
	addresses, err := netInterfaceAddrs(iface)
	if err != nil {
		return false
	}
	for _, address := range addresses {
		ip, _, err := net.ParseCIDR(address.String())
		if err == nil && ip.To4() != nil && !ip.IsLinkLocalUnicast() && !ip.IsLoopback() && !ip.IsUnspecified() {
			return true
		}
	}
	return false
}

func egressNICError(name string, kind egressNICFailure) error {
	switch kind {
	case egressNICMissing:
		return fmt.Errorf("所选出口网卡（%s）不存在，外网保持关闭。请在设置中重新选择或改回自动；Cage 不会改用其他网卡", name)
	case egressNICDisabled:
		return fmt.Errorf("所选出口网卡（%s）未启用，外网保持关闭。请启用该网卡，或在设置中重新选择或改回自动；Cage 不会改用其他网卡", name)
	case egressNICNoIPv4:
		return fmt.Errorf("所选出口网卡（%s）没有可用的 IPv4 地址，外网保持关闭。请为该网卡配置 IPv4，或在设置中重新选择或改回自动；Cage 不会改用其他网卡", name)
	default:
		return fmt.Errorf("所选出口网卡（%s）不能作为出口，外网保持关闭。请在设置中重新选择或改回自动；Cage 不会改用其他网卡", name)
	}
}

// preflightBindInterface uses the same manual-or-automatic rule as the
// running core. Automatic selection stays on preflightPhysicalInterface so
// tests can substitute a NIC without a host route.
func preflightBindInterface(ctx context.Context, profile string) (string, error) {
	selected, err := readEgressInterfacePreference(profile)
	if err != nil {
		return "", err
	}
	if selected == "" {
		return preflightPhysicalInterface(ctx)
	}
	return RequireEgressInterface(selected)
}

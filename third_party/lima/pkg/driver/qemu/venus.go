// SPDX-License-Identifier: Apache-2.0
package qemu

import (
	"context"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"runtime"
	"strconv"
	"strings"
	"time"

	"github.com/coreos/go-semver/semver"
	"github.com/lima-vm/lima/v2/pkg/limatype"
)

// VenusDisplay is an opt-in Lima display mode implemented with QEMU egl-headless.
const VenusDisplay = "egl-headless-venus"

const venusDevice = "virtio-gpu-gl-pci,blob=on,hostmem=512M,venus=on"

func CheckVenusHost(ctx context.Context, arch limatype.Arch) error {
	if runtime.GOOS != "linux" || runtime.GOARCH != "amd64" || arch != limatype.X8664 {
		return errors.New("Venus requires a native x86-64 Linux QEMU host and guest")
	}
	exe, _, err := Exe(arch)
	if err != nil {
		return err
	}
	_, _, err = checkVenusHost(ctx, exe, arch)
	return err
}

func checkVenusHost(ctx context.Context, exe string, arch limatype.Arch) (node string, guestPAT bool, err error) {
	if runtime.GOOS != "linux" || runtime.GOARCH != "amd64" || arch != limatype.X8664 {
		return "", false, errors.New("Venus requires a native x86-64 Linux QEMU host and guest")
	}
	cpuInfo, err := os.ReadFile("/proc/cpuinfo")
	if err != nil {
		return "", false, err
	}
	guestPAT = strings.Contains(string(cpuInfo), "GenuineIntel")
	release, err := os.ReadFile("/proc/sys/kernel/osrelease")
	if err != nil {
		return "", false, err
	}
	minor := 13
	if guestPAT {
		minor = 16
	}
	if !kernelAtLeast(string(release), 6, minor) {
		return "", false, fmt.Errorf("Venus requires host Linux 6.%d or newer (running %s)", minor, strings.TrimSpace(string(release)))
	}
	for _, device := range []string{"/dev/kvm", "/dev/udmabuf"} {
		if err := checkDeviceAccess(device); err != nil {
			return "", false, fmt.Errorf("Venus needs read/write access to %s: %w", device, err)
		}
	}
	paths, _ := filepath.Glob("/dev/dri/renderD*")
	for _, path := range paths {
		if checkDeviceAccess(path) == nil {
			node = path
			break
		}
	}
	if node == "" {
		return "", false, errors.New("Venus needs an accessible host DRM render node")
	}
	ctx, cancel := context.WithTimeout(ctx, 10*time.Second)
	defer cancel()
	if guestPAT {
		version, err := getQemuVersion(ctx, exe)
		if err != nil || version.LessThan(*semver.New("11.0.0")) {
			return "", false, errors.New("Venus on an Intel CPU requires QEMU 11.0 or newer for honor-guest-pat")
		}
	}
	display, err := qemuHelp(ctx, exe, "-display", "help")
	if err != nil || !strings.Contains(string(display), "\negl-headless\n") {
		return "", false, errors.New("Venus requires QEMU with the egl-headless display module")
	}
	help, err := qemuHelp(ctx, exe, "-device", "virtio-gpu-gl-pci,help")
	if err != nil {
		return "", false, fmt.Errorf("Venus requires QEMU with virtio-gpu-gl-pci: %w", err)
	}
	for _, property := range []string{"venus=", "blob=", "hostmem="} {
		if !strings.Contains(string(help), "  "+property) {
			return "", false, fmt.Errorf("QEMU virtio-gpu-gl-pci lacks %s required by Venus", property)
		}
	}
	return node, guestPAT, nil
}

func kernelAtLeast(release string, major, minor int) bool {
	parts := strings.SplitN(release, ".", 3)
	if len(parts) < 3 {
		return false
	}
	first, err1 := strconv.Atoi(parts[0])
	second, err2 := strconv.Atoi(parts[1])
	return err1 == nil && err2 == nil && (first > major || first == major && second >= minor)
}

func checkDeviceAccess(path string) error {
	info, err := os.Stat(path)
	if err != nil {
		return err
	}
	if info.Mode()&os.ModeCharDevice == 0 {
		return errors.New("expected a character device")
	}
	f, err := os.OpenFile(path, os.O_RDWR, 0)
	if err != nil {
		return err
	}
	return f.Close()
}

func venusMachineArgs(guestPAT bool, memBytes int64) []string {
	accel := "kvm"
	if guestPAT {
		accel += ",honor-guest-pat=on"
	}
	return []string{"-accel", accel, "-machine", "q35,memory-backend=venus-ram",
		"-object", fmt.Sprintf("memory-backend-memfd,id=venus-ram,size=%d,share=on", memBytes)}
}

func venusDisplayArg(renderNode string) string {
	return "egl-headless,rendernode=" + renderNode
}

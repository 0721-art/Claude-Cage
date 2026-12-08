package workbench

import (
	"context"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strconv"
	"sync"
	"time"

	"github.com/Lee-xeo/Claude-Cage/internal/containerenv"
	"github.com/Lee-xeo/Claude-Cage/internal/diagnostics"
	"github.com/Lee-xeo/Claude-Cage/internal/managedproxy"
	"github.com/Lee-xeo/Claude-Cage/internal/usererror"
)

var physicalProxyInterface = managedproxy.PhysicalInterface
var proxyBindingMatches = managedproxy.BindingMatches
var proxyInterfaceAvailable = managedproxy.InterfaceAvailable
var proxyInterfaceCoreRunning = managedproxy.Running

type proxyInterfaceObservation struct {
	name, configuration, jobID string
	bound                      string
	bindingMatches             bool
	bindingErr                 error
	err                        error
	stoppedCoreDeadInterface   bool
	stoppedBoundAvailable      bool
}

// A burst of delay tests shares one binding check. A pass is reused only
// briefly, for the same configuration and core config file, and while the
// bound interface is still up; any rebind discards it.
const (
	proxyBindingCheckTTL     = 3 * time.Second
	proxyBindingCheckTimeout = 30 * time.Second
)

// Automatic rebind after a NIC change used to restart Mihomo every 15s with
// no cap. Each attempt holds the global operation lock for the node check
// (often 10–30s). Failures back off, and the budget stops so a dead node
// cannot keep the workbench busy (#1612).
const (
	proxyRebindBaseDelay   = 15 * time.Second
	proxyRebindMaxDelay    = 5 * time.Minute
	proxyRebindMaxAttempts = 5
)

func proxyRebindDelay(attempt int) time.Duration {
	if attempt < 1 {
		attempt = 1
	}
	delay := proxyRebindBaseDelay
	for i := 1; i < attempt; i++ {
		if delay >= proxyRebindMaxDelay/2 {
			return proxyRebindMaxDelay
		}
		delay *= 2
	}
	if delay > proxyRebindMaxDelay {
		return proxyRebindMaxDelay
	}
	return delay
}

// clearProxyNetworkOutageLocked forgets a resolved uplink outage, including
// its backoff budget. Caller holds s.mu.
func (s *Server) clearProxyNetworkOutageLocked() {
	s.proxyNetworkLost = false
	s.proxyNetworkRetry = time.Time{}
	s.proxyNetworkAttempts = 0
	s.proxyNetworkName = ""
}

// noteProxyRebindScheduled arms one automatic rebind. Caller holds s.mu.
// A new outage, or a different physical interface, starts a fresh budget.
// The base delay only stops the monitor from queueing a second job before
// this one is marked running; a failure replaces it with the backoff delay.
// The wait itself is outside the job, so s.op is not held between attempts.
func (s *Server) noteProxyRebindScheduled(name string) {
	if !s.proxyNetworkLost || (name != "" && name != s.proxyNetworkName) {
		s.proxyNetworkAttempts = 0
		s.proxyNetworkName = name
	}
	s.proxyNetworkLost = true
	s.proxyNetworkRetry = time.Now().Add(proxyRebindBaseDelay)
}

type proxyBindingCheck struct {
	mu         sync.Mutex
	call       *proxyBindingCall
	generation uint64
	key, bound string
	passed     time.Time
}

type proxyBindingCall struct {
	done chan struct{}
	err  error
}

// Reading the host route can block inside the operating system and does not
// need to serialize with projects, terminals or environment operations.
func (s *Server) observeProxyInterface(ctx context.Context) proxyInterfaceObservation {
	job := s.jobs.snapshot()
	if job.Running {
		return proxyInterfaceObservation{}
	}
	// While a local VM is stopped no guest traffic uses the proxy, and the
	// start path checks and rebinds the interface itself; skip reading the host
	// route (three processes per tick on macOS) as long as the bound interface
	// still exists and holds an IPv4 address. Only when the bound interface has
	// vanished/dropped while the proxy core is running do we probe the new
	// uplink so the core self-heals instead of staying offline (#781). A
	// container's state query would itself run engine commands, so containers
	// keep observing.
	container := containerenv.Configured(s.profile)
	if !container && !s.vmRunning() {
		cfg, err := loadConfig(s.configPath)
		if err != nil {
			return proxyInterfaceObservation{}
		}
		configPath := filepath.Join(managedproxy.Dir(s.profile), "config.yaml")
		bound, bindingErr := managedproxy.BoundInterface(configPath)
		if bindingErr != nil || bound == "" {
			return proxyInterfaceObservation{}
		}
		if s.proxyStore.Applied(s.profile, cfg.ProxyURL, cfg.ProxyRevision) != nil {
			return proxyInterfaceObservation{}
		}
		if proxyInterfaceAvailable(bound) {
			s.mu.Lock()
			pending := s.proxyNetworkLost && s.proxyInterfaceLost
			s.mu.Unlock()
			if !pending {
				return proxyInterfaceObservation{}
			}
			return proxyInterfaceObservation{configuration: cfg.Fingerprint(), jobID: job.ID, bound: bound, stoppedBoundAvailable: true}
		}
		p, err := s.proxyStore.Load(s.profile)
		if err != nil {
			return proxyInterfaceObservation{}
		}
		checkCtx, cancel := context.WithTimeout(ctx, 2*time.Second)
		running := proxyInterfaceCoreRunning(checkCtx, s.profile, p)
		cancel()
		if !running {
			return proxyInterfaceObservation{}
		}
		observed := proxyInterfaceObservation{
			configuration:            cfg.Fingerprint(),
			jobID:                    job.ID,
			bound:                    bound,
			stoppedCoreDeadInterface: true,
		}
		observed.name, observed.err = physicalProxyInterface(ctx)
		if observed.err == nil && observed.bound == observed.name {
			observed.bindingMatches = proxyBindingMatches(configPath, observed.name)
		}
		return observed
	}
	cfg, err := loadConfig(s.configPath)
	if err != nil {
		return proxyInterfaceObservation{}
	}
	observed := proxyInterfaceObservation{configuration: cfg.Fingerprint(), jobID: job.ID}
	configPath := filepath.Join(managedproxy.Dir(s.profile), "config.yaml")
	observed.bound, observed.bindingErr = managedproxy.BoundInterface(configPath)
	if errors.Is(observed.bindingErr, managedproxy.ErrLocalProxyNode) {
		return observed
	}
	if s.proxyStore.Applied(s.profile, cfg.ProxyURL, cfg.ProxyRevision) != nil {
		return proxyInterfaceObservation{}
	}
	if container && observed.bindingErr == nil && observed.bound != "" && !proxyInterfaceAvailable(observed.bound) && !s.vmRunning() {
		if p, loadErr := s.proxyStore.Load(s.profile); loadErr == nil {
			checkCtx, cancel := context.WithTimeout(ctx, 2*time.Second)
			running := proxyInterfaceCoreRunning(checkCtx, s.profile, p)
			cancel()
			observed.stoppedCoreDeadInterface = running
		}
	}
	observed.name, observed.err = physicalProxyInterface(ctx)
	if observed.err == nil && observed.bindingErr == nil && observed.bound == observed.name {
		observed.bindingMatches = proxyBindingMatches(configPath, observed.name)
	}
	return observed
}

// The lifecycle lock covers effects such as revocation and recovery admission.
// Discard observations made before a configuration change or a lifecycle job.
func (s *Server) applyProxyInterfaceObservation(observed proxyInterfaceObservation) {
	job := s.jobs.snapshot()
	if observed.configuration == "" || job.Running || job.ID != observed.jobID {
		return
	}
	cfg, err := loadConfig(s.configPath)
	if err != nil || cfg.Fingerprint() != observed.configuration {
		return
	}
	if errors.Is(observed.bindingErr, managedproxy.ErrLocalProxyNode) {
		if err := s.retireLocalProxyCore(); err != nil {
			diagnostics.Log("error", "proxy", "停止旧代理核心失败："+err.Error())
		}
		return
	}
	if s.proxyStore.Applied(s.profile, cfg.ProxyURL, cfg.ProxyRevision) != nil {
		return
	}
	if observed.stoppedBoundAvailable {
		if !s.vmRunning() {
			s.mu.Lock()
			if s.proxyNetworkLost && s.proxyInterfaceLost {
				s.clearProxyNetworkOutageLocked()
				if s.proxyInterfaceError != "" && s.safety.monitorError == s.proxyInterfaceError {
					s.safety.monitorError = ""
				}
				s.proxyInterfaceLost, s.proxyInterfaceError = false, ""
			}
			s.mu.Unlock()
		}
		return
	}
	if observed.err != nil {
		reason := observed.err.Error()
		s.invalidateProxyBindingCheck()
		_ = s.closeProxyGate(reason)
		s.mu.Lock()
		s.safety.monitorError = reason
		s.proxyNetworkLost = true
		// Only this missing-uplink outage is resolved by the bound interface
		// returning while the VM is stopped.
		s.proxyInterfaceLost, s.proxyInterfaceError = true, reason
		s.mu.Unlock()
		return
	}
	s.mu.Lock()
	lost := s.proxyNetworkLost
	retry := s.proxyNetworkRetry
	attempts := s.proxyNetworkAttempts
	lastName := s.proxyNetworkName
	s.mu.Unlock()
	if observed.bindingErr != nil && !(lost && os.IsNotExist(observed.bindingErr)) || (observed.bindingMatches && !lost) {
		return
	}
	if lost && attempts >= proxyRebindMaxAttempts && (observed.name == "" || observed.name == lastName) {
		return
	}
	if lost && attempts < proxyRebindMaxAttempts && time.Now().Before(retry) {
		return
	}
	if !s.vmRunning() {
		if !observed.stoppedCoreDeadInterface {
			return
		}
		s.invalidateProxyBindingCheck()
		s.mu.Lock()
		s.noteProxyRebindScheduled(observed.name)
		s.proxyInterfaceLost = true
		s.mu.Unlock()
		diagnostics.Log("warn", "proxy", "代理核心绑定的出口网卡已失效，正在自动重新绑定")
		_, _ = s.submitJob("proxy-network", s.rebindProxyInterface)
		return
	}
	// Revoke the previous report before the asynchronous recovery can start.
	reason := "物理网卡已变化，正在重新绑定代理并检查出口"
	if observed.bound == observed.name && !lost {
		reason = "代理节点路由接口已变化，正在重新绑定代理并检查出口"
	}
	s.invalidateProxyBindingCheck()
	if err := s.closeProxyGate(reason); err != nil {
		return
	}
	s.mu.Lock()
	s.noteProxyRebindScheduled(observed.name)
	s.proxyInterfaceLost, s.proxyInterfaceError = false, ""
	s.mu.Unlock()
	_, _ = s.submitJob("proxy-network", s.rebindProxyInterface)
}

func (s *Server) checkProxyInterfaceBinding(ctx context.Context) error {
	_, err := s.checkProxyInterfaceBindingName(ctx)
	return err
}

func (s *Server) checkProxyInterfaceBindingName(ctx context.Context) (string, error) {
	configPath := filepath.Join(managedproxy.Dir(s.profile), "config.yaml")
	bound, err := managedproxy.BoundInterface(configPath)
	if err != nil {
		return "", err
	}
	current, err := physicalProxyInterface(ctx)
	if err != nil {
		return "", err
	}
	if !proxyBindingMatches(configPath, current) {
		return "", &managedproxy.StaleInterfaceError{Bound: bound, Current: current}
	}
	return bound, nil
}

func (s *Server) invalidateProxyBindingCheck() {
	c := &s.proxyBindingCheck
	c.mu.Lock()
	c.generation++
	c.key, c.bound, c.passed = "", "", time.Time{}
	c.mu.Unlock()
}

func (s *Server) proxyBindingCheckKey() string {
	cfg, err := loadConfig(s.configPath)
	if err != nil {
		return ""
	}
	info, err := os.Stat(filepath.Join(managedproxy.Dir(s.profile), "config.yaml"))
	if err != nil {
		return ""
	}
	return cfg.Fingerprint() + "|" + strconv.FormatInt(info.ModTime().UnixNano(), 10) + "|" + strconv.FormatInt(info.Size(), 10)
}

// ensureProxyInterfaceBeforeUse verifies that an active, running proxy core is
// still bound to the host's current physical uplink before an explicit probe or
// latency test. Concurrent callers share one check. It runs detached from the
// request, so a cancelled request cannot abort a rebind that stopped the core.
func (s *Server) ensureProxyInterfaceBeforeUse(ctx context.Context) error {
	c := &s.proxyBindingCheck
	key := s.proxyBindingCheckKey()
	c.mu.Lock()
	if key != "" && key == c.key && time.Since(c.passed) < proxyBindingCheckTTL && proxyInterfaceAvailable(c.bound) {
		c.mu.Unlock()
		return nil
	}
	call := c.call
	if call == nil {
		activity, done, err := s.beginActivity(context.Background())
		if err != nil {
			c.mu.Unlock()
			return err
		}
		call = &proxyBindingCall{done: make(chan struct{})}
		c.call = call
		generation := c.generation
		go func() {
			defer done()
			checkCtx, cancel := context.WithTimeout(activity, proxyBindingCheckTimeout)
			bound, err := s.verifyProxyInterfaceBeforeUse(checkCtx)
			cancel()
			after := s.proxyBindingCheckKey()
			c.mu.Lock()
			defer c.mu.Unlock()
			call.err, c.call = err, nil
			if err == nil && bound != "" && after == key && generation == c.generation {
				c.key, c.bound, c.passed = key, bound, time.Now()
			}
			close(call.done)
		}()
	}
	c.mu.Unlock()
	select {
	case <-call.done:
		return call.err
	case <-ctx.Done():
		return ctx.Err()
	}
}

// verifyProxyInterfaceBeforeUse returns the bound interface only when it
// confirmed an unchanged binding of a running core. When no VM is running and
// no lifecycle job holds s.op, a stale binding is automatically rebound so the
// core recovers without manual restart.
func (s *Server) verifyProxyInterfaceBeforeUse(ctx context.Context) (string, error) {
	cfg, err := loadConfig(s.configPath)
	if err != nil {
		return "", nil
	}
	if s.proxyStore.Applied(s.profile, cfg.ProxyURL, cfg.ProxyRevision) != nil {
		return "", nil
	}
	configPath := filepath.Join(managedproxy.Dir(s.profile), "config.yaml")
	if _, err := os.Stat(configPath); err != nil {
		return "", nil
	}
	p, err := s.proxyStore.Load(s.profile)
	if err != nil {
		return "", nil
	}
	checkCtx, cancel := context.WithTimeout(ctx, 2*time.Second)
	running := proxyInterfaceCoreRunning(checkCtx, s.profile, p)
	cancel()
	if !running {
		return "", nil
	}
	bound, err := s.checkProxyInterfaceBindingName(ctx)
	if err == nil {
		return bound, nil
	}
	var stale *managedproxy.StaleInterfaceError
	if !errors.As(err, &stale) {
		return "", err
	}
	if s.vmRunning() || !s.op.TryLock() {
		return "", err
	}
	defer s.op.Unlock()
	if s.vmRunning() {
		return "", err
	}
	if _, recheckErr := s.checkProxyInterfaceBindingName(ctx); recheckErr == nil {
		return "", nil
	}
	cfg, cfgErr := loadConfig(s.configPath)
	if cfgErr != nil {
		return "", err
	}
	if s.proxyStore.Applied(s.profile, cfg.ProxyURL, cfg.ProxyRevision) != nil {
		return "", err
	}
	p, loadErr := s.proxyStore.Load(s.profile)
	if loadErr != nil {
		return "", err
	}
	diagnostics.Log("warn", "proxy", "检测到代理核心出口网卡已变化，正在自动重新绑定")
	s.invalidateProxyBindingCheck()
	if startErr := startProxyCore(ctx, s.profile, p); startErr != nil {
		return "", startErr
	}
	s.mu.Lock()
	s.clearProxyNetworkOutageLocked()
	s.safety.monitorError = ""
	s.proxyInterfaceLost, s.proxyInterfaceError = false, ""
	s.mu.Unlock()
	return "", nil
}

func (s *Server) rebindProxyInterface() (returned error) {
	s.invalidateProxyBindingCheck()
	defer func() {
		s.invalidateProxyBindingCheck()
		s.mu.Lock()
		defer s.mu.Unlock()
		s.proxyInterfaceLost, s.proxyInterfaceError = false, ""
		if returned == nil {
			s.clearProxyNetworkOutageLocked()
			s.safety.monitorError = ""
			return
		}
		// Keep the outage pending even if the restored uplink has the same
		// interface name. Only a complete rebind/check resolves the outage.
		s.proxyNetworkLost = true
		if errors.Is(returned, context.Canceled) {
			if s.proxyNetworkAttempts < proxyRebindMaxAttempts {
				s.proxyNetworkRetry = time.Now().Add(proxyRebindDelay(s.proxyNetworkAttempts + 1))
			}
			return
		}
		s.proxyNetworkAttempts++
		next := "连接恢复后会自动重试，也可手动重新检测。"
		if s.proxyNetworkAttempts >= proxyRebindMaxAttempts {
			s.proxyNetworkRetry = time.Time{}
			next = "自动重试已停止，请手动重新检测或切换节点。"
			diagnostics.Log("warn", "proxy", fmt.Sprintf("代理网卡重绑已连续失败 %d 次，停止自动重启", s.proxyNetworkAttempts))
		} else {
			delay := proxyRebindDelay(s.proxyNetworkAttempts)
			s.proxyNetworkRetry = time.Now().Add(delay)
			diagnostics.Log("warn", "proxy", fmt.Sprintf("代理网卡重绑第 %d 次失败，%s 后重试", s.proxyNetworkAttempts, delay))
		}
		shown := diagnostics.Redact(usererror.Display("恢复代理连接", returned, next).Error())
		if s.proxyNetworkAttempts >= proxyRebindMaxAttempts && shown == diagnostics.Redact(returned.Error()) {
			shown += "；" + next
		}
		s.safety.monitorError = shown
	}()
	s.setMessage("正在识别物理网卡并重新绑定代理…")
	cfg, err := loadConfig(s.configPath)
	if err != nil {
		return err
	}
	p, err := managedproxy.Applied(s.profile, cfg.ProxyURL, cfg.ProxyRevision)
	if err != nil {
		return err
	}
	return s.applyProxy(p, cfg, nil, false)
}

package keyboard

import (
	"fmt"
	"time"

	"github.com/mechrevo/control-center/keyboardd/internal/ripple"
	"github.com/mechrevo/control-center/keyboardd/usb"
)

var IdleTimeoutOptions = []int{
	10, 15, 20, 30, 45, 60, 120, 300, 600, 1200, 1800, 3600, 7200, 10800, 0,
}

type IdleTimerStatus struct {
	ConfiguredSeconds int    `json:"configured_seconds"`
	Enabled           bool   `json:"enabled"`
	InputMonitoring   bool   `json:"input_monitoring"`
	InputDeviceCount  int    `json:"input_device_count"`
	InputScope        string `json:"input_scope"`
	Sleeping          bool   `json:"sleeping"`
	RestoreMode       string `json:"restore_mode,omitempty"`
	OffReadback       string `json:"off_readback,omitempty"`
	OffAuthority      string `json:"off_readback_authority,omitempty"`
	StateAuthority    string `json:"state_authority"`
	Implementation    string `json:"implementation_state"`
	LastActivityUTC   string `json:"last_activity_utc,omitempty"`
	LastTransitionUTC string `json:"last_transition_utc,omitempty"`
	LastError         string `json:"last_error,omitempty"`
}

type runtimeSnapshot struct {
	mode         string
	firmware     usb.Effect
	customRipple *CustomRippleParams
	offReadback  usb.Effect
}

func (c *Controller) captureRuntimeSnapshotLocked(
	purpose string,
) (*runtimeSnapshot, Hardware, error) {
	hardware, err := c.hardwareLocked()
	if err != nil {
		return nil, nil, fmt.Errorf("keyboard hardware unavailable: %w", err)
	}
	snapshot := &runtimeSnapshot{}
	if c.renderer != nil {
		actual, readError := hardware.GetEffect()
		if readError != nil {
			return nil, nil, fmt.Errorf(
				"HID user-mode read-back before %s failed: %w",
				purpose, readError,
			)
		}
		c.observeRendererEffectLocked(actual, time.Now())
		if c.renderer == nil {
			return nil, nil, fmt.Errorf("keyboard renderer paused before %s: %s", purpose, c.lastError)
		}
		config := c.renderer.Config()
		snapshot.mode = "custom"
		snapshot.customRipple = &config
		expected := usb.Effect{0x33, 0, byte(config.Brightness), 0, 0, 0}
		if actual != expected {
			return nil, nil, fmt.Errorf(
				"HID user-mode read-back before %s mismatch: got %v, expected %v",
				purpose, actual, expected,
			)
		}
		return snapshot, hardware, nil
	}
	effect, readError := hardware.GetEffect()
	if readError != nil {
		return nil, nil, fmt.Errorf(
			"HID effect read-back before %s failed: %w", purpose, readError,
		)
	}
	// A user marker without a renderer cannot restore software frames. Full
	// commands may replace it; rollback must not replay unvalidated raw bytes.
	if effect[0] == 0x33 {
		snapshot.mode = "unrestorable-user-mode"
		return snapshot, hardware, nil
	}
	snapshot.mode = "firmware"
	snapshot.firmware = effect
	return snapshot, hardware, nil
}

func (snapshot *runtimeSnapshot) activeEffect() usb.Effect {
	if snapshot != nil && snapshot.mode == "custom" && snapshot.customRipple != nil {
		return usb.Effect{
			0x33, 0, byte(snapshot.customRipple.Brightness), 0, 0, 0,
		}
	}
	if snapshot == nil {
		return usb.Effect{}
	}
	return snapshot.firmware
}

func (c *Controller) rollbackIdleTransitionLocked(
	snapshot *runtimeSnapshot,
	operationError error,
) error {
	restoreError := c.restoreRuntimeSnapshotLocked(snapshot)
	if restoreError == nil {
		return operationError
	}
	return fmt.Errorf(
		"%w; restore pre-idle keyboard state failed: %v",
		operationError, restoreError,
	)
}

func validIdleTimeout(seconds int) bool {
	for _, option := range IdleTimeoutOptions {
		if seconds == option {
			return true
		}
	}
	return false
}

func (c *Controller) idleStatusLocked() IdleTimerStatus {
	restoreMode := ""
	if c.idleSnapshot != nil {
		restoreMode = c.idleSnapshot.mode
	}
	status := IdleTimerStatus{
		ConfiguredSeconds: c.idleTimeoutSeconds,
		Enabled:           c.idleTimeoutSeconds > 0,
		InputMonitoring:   c.idleInputDeviceCount > 0,
		InputDeviceCount:  c.idleInputDeviceCount,
		InputScope:        "builtin-keyboard",
		Sleeping:          c.idleSleeping,
		RestoreMode:       restoreMode,
		StateAuthority:    "user-daemon-monotonic-evdev-activity",
		Implementation:    "implemented-unvalidated",
		LastError:         c.idleLastError,
	}
	if c.idleSleeping && c.idleSnapshot != nil {
		status.OffReadback = fmt.Sprintf(
			"%02x %02x %02x %02x %02x %02x",
			c.idleSnapshot.offReadback[0], c.idleSnapshot.offReadback[1],
			c.idleSnapshot.offReadback[2], c.idleSnapshot.offReadback[3],
			c.idleSnapshot.offReadback[4], c.idleSnapshot.offReadback[5],
		)
		status.OffAuthority = "hid-get-effect-0x88-off-marker"
	}
	if !c.idleLastActivity.IsZero() {
		status.LastActivityUTC = c.idleLastActivity.UTC().Format(time.RFC3339Nano)
	}
	if !c.idleLastTransition.IsZero() {
		status.LastTransitionUTC = c.idleLastTransition.UTC().Format(time.RFC3339Nano)
	}
	return status
}

func (c *Controller) SetInputMonitoring(deviceCount int) {
	if deviceCount < 0 {
		deviceCount = 0
	}
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.closed {
		return
	}
	c.idleInputDeviceCount = deviceCount
	if deviceCount == 0 {
		c.stopIdleTimerLocked()
		if c.idleSleeping {
			if err := c.wakeFromIdleLocked(); err != nil {
				c.idleLastError = "input monitor disappeared and restore failed: " + err.Error()
			}
		}
		return
	}
	if c.idleLastActivity.IsZero() {
		c.idleLastActivity = time.Now()
	}
	c.armIdleTimerLocked()
}

func (c *Controller) ObserveActivity(physicalKey string) {
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.closed {
		return
	}
	c.idleLastActivity = time.Now()
	if c.idleSleeping {
		if err := c.wakeFromIdleLocked(); err != nil {
			c.idleLastError = "activity restore failed: " + err.Error()
			return
		}
	}
	if c.modeEffect.Active {
		if physicalKey != "" && c.renderer != nil {
			c.renderer.Press(physicalKey)
		}
		return
	}
	if err := c.recoverOnActivityLocked(time.Now()); err != nil {
		c.idleLastError = "activity recovery failed: " + err.Error()
		c.armIdleTimerLocked()
		return
	}
	c.idleLastError = ""
	c.armIdleTimerLocked()
	if physicalKey != "" && c.renderer != nil {
		c.renderer.Press(physicalKey)
	}
}

func (c *Controller) SetIdleTimer(seconds int) (Status, error) {
	if !validIdleTimeout(seconds) {
		return Status{}, fmt.Errorf("idle timeout must be one of %v seconds", IdleTimeoutOptions)
	}
	c.mu.Lock()
	defer c.mu.Unlock()
	if err := c.finishModeEffectLocked(); err != nil {
		return Status{}, err
	}
	if c.closed {
		return Status{}, fmt.Errorf("keyboard controller is closed")
	}
	c.stopIdleTimerLocked()
	if c.idleSleeping {
		if err := c.wakeFromIdleLocked(); err != nil {
			return Status{}, markCommandOutcomeUnknown(fmt.Errorf(
				"restore keyboard before changing idle timeout: %w", err,
			))
		}
	}
	snapshot, _, err := c.captureRuntimeSnapshotLocked("idle timer change")
	if err != nil {
		c.armIdleTimerLocked()
		return Status{}, err
	}
	candidate := storedConfig{
		SchemaVersion:      SchemaVersion,
		Mode:               snapshot.mode,
		IdleTimeoutSeconds: seconds,
	}
	switch snapshot.mode {
	case "firmware":
		params, decodeError := firmwareParamsFromEffect(snapshot.firmware)
		if decodeError != nil {
			c.armIdleTimerLocked()
			return Status{}, decodeError
		}
		candidate.Firmware = &params
	case "custom":
		if snapshot.customRipple == nil {
			c.armIdleTimerLocked()
			return Status{}, fmt.Errorf("custom ripple idle timer snapshot is incomplete")
		}
		config := *snapshot.customRipple
		candidate.CustomRipple = &config
	default:
		c.armIdleTimerLocked()
		return Status{}, fmt.Errorf(
			"unknown idle timer snapshot mode %q", snapshot.mode,
		)
	}
	previousConfig := c.activeConfig
	previousTimeout := c.idleTimeoutSeconds
	previousActivity := c.idleLastActivity
	previousIdleError := c.idleLastError
	restorePrevious := func() {
		c.activeConfig = previousConfig
		c.idleTimeoutSeconds = previousTimeout
		c.idleLastActivity = previousActivity
		c.idleLastError = previousIdleError
		c.armIdleTimerLocked()
	}
	c.activeConfig = candidate
	c.idleTimeoutSeconds = seconds
	c.idleLastActivity = time.Now()
	c.idleLastError = ""
	status, err := c.verifiedCommandStatusLocked(
		snapshot.activeEffect(), snapshot.mode,
	)
	if err != nil {
		restorePrevious()
		return Status{}, err
	}
	if err := c.saveLocked(candidate); err != nil {
		restorePrevious()
		return Status{}, fmt.Errorf("persist idle timeout: %w", err)
	}
	c.armIdleTimerLocked()
	return status, nil
}

func (c *Controller) beginUserCommandLocked() error {
	if err := c.finishModeEffectLocked(); err != nil {
		return err
	}
	if c.closed {
		return fmt.Errorf("keyboard controller is closed")
	}
	c.stopIdleTimerLocked()
	if c.idleSleeping {
		if err := c.wakeFromIdleLocked(); err != nil {
			return markCommandOutcomeUnknown(fmt.Errorf(
				"restore keyboard from idle: %w", err,
			))
		}
	}
	c.idleLastActivity = time.Now()
	return nil
}

func (c *Controller) stopIdleTimerLocked() {
	c.idleGeneration++
	if c.idleTimer != nil {
		c.idleTimer.Stop()
		c.idleTimer = nil
	}
}

func (c *Controller) armIdleTimerLocked() {
	c.stopIdleTimerLocked()
	if c.idleTimeoutSeconds <= 0 || c.idleInputDeviceCount <= 0 || c.idleSleeping {
		return
	}
	generation := c.idleGeneration
	duration := time.Duration(c.idleTimeoutSeconds) * time.Second
	c.idleTimer = time.AfterFunc(duration, func() {
		c.mu.Lock()
		defer c.mu.Unlock()
		if c.idleGeneration != generation || c.idleSleeping ||
			c.idleInputDeviceCount <= 0 || c.idleTimeoutSeconds <= 0 {
			return
		}
		c.idleTimer = nil
		if err := c.enterIdleLocked(); err != nil {
			c.idleLastError = "idle transition failed: " + err.Error()
			c.armIdleTimerLocked()
		}
	})
}

func (c *Controller) enterIdleLocked() error {
	if err := c.finishModeEffectLocked(); err != nil {
		return err
	}
	snapshot, hardware, err := c.captureRuntimeSnapshotLocked("idle")
	if err != nil {
		return err
	}
	if snapshot.mode == "unrestorable-user-mode" || snapshot.activeEffect()[2] > usb.MaxBrightness {
		return fmt.Errorf("cannot restore current keyboard state after idle")
	}
	if snapshot.mode == "custom" {
		snapshot.offReadback = snapshot.activeEffect()
		// Real hardware preserves user mode and brightness after control=0x01,
		// while byte 1 becomes the authoritative 0xf0 off marker.
		snapshot.offReadback[1] = 0xf0
		c.stopRendererLocked()
	} else {
		// Firmware-mode off semantics remain the already validated all-zero
		// read-back; do not generalize the custom 0xf0 marker without evidence.
		snapshot.offReadback = usb.Effect{}
	}
	if err := hardware.TurnOff(); err != nil {
		return c.rollbackIdleTransitionLocked(
			snapshot, fmt.Errorf("HID TurnOff failed: %w", err),
		)
	}
	actual, err := hardware.GetEffect()
	if err != nil {
		return c.rollbackIdleTransitionLocked(
			snapshot, fmt.Errorf("HID off read-back failed: %w", err),
		)
	}
	if actual != snapshot.offReadback {
		return c.rollbackIdleTransitionLocked(
			snapshot,
			fmt.Errorf(
				"HID off read-back mismatch: got %v, expected %v",
				actual, snapshot.offReadback,
			),
		)
	}
	// The EC may have dimmed the keyboard before the first key. Verify the
	// off marker against the live level, then wake to the pre-edge target.
	if target := c.activeSnapshotLocked(); target != nil &&
		c.powerBrightnessDrop(snapshot.activeEffect(), target.activeEffect(), time.Now()) {
		target.offReadback = snapshot.offReadback
		snapshot = target
		c.recoveryPowerStep = false
	}
	c.idleSnapshot = snapshot
	c.idleSleeping = true
	c.idleLastTransition = time.Now()
	c.idleLastError = ""
	c.clearRecoveryLocked(false)
	return nil
}

func (c *Controller) idleSleepingStatusLocked(hardware Hardware, actual usb.Effect) Status {
	snapshot := c.idleSnapshot
	if snapshot == nil || actual != snapshot.offReadback {
		c.idleLastError = fmt.Sprintf(
			"idle HID 0x88 read-back mismatch: got %v", actual,
		)
		status := unavailableStatus(c.idleLastError)
		status.IdleTimer = c.idleStatusLocked()
		return status
	}
	firmware := "unknown"
	if value, fwError := hardware.GetFWVersion(); fwError == nil {
		firmware = value
	}
	c.idleLastError = ""
	status := Status{
		SchemaVersion: SchemaVersion, Owner: "mechrevo-control-center-keyboardd",
		Available: true, Connected: true, Writable: true,
		StateAuthority:    "hid-get-effect-0x88-off-marker",
		HIDEffectReadback: true, FWVersion: firmware, Mode: snapshot.mode,
		IdleTimer:   c.idleStatusLocked(),
		ObservedUTC: time.Now().UTC().Format(time.RFC3339Nano),
	}
	switch snapshot.mode {
	case "custom":
		if snapshot.customRipple == nil {
			c.idleLastError = "custom ripple idle snapshot is incomplete"
			blocked := unavailableStatus(c.idleLastError)
			blocked.IdleTimer = c.idleStatusLocked()
			return blocked
		}
		config := *snapshot.customRipple
		status.Effect = &EffectStatus{
			Name: "ripple", ID: 0x33, Brightness: config.Brightness,
			Color: "software-palette", Direction: "none",
		}
		status.CustomRipple = &config
	case "firmware":
		status.Effect = decodeEffect(snapshot.firmware)
	default:
		c.idleLastError = fmt.Sprintf("unknown idle snapshot mode %q", snapshot.mode)
		blocked := unavailableStatus(c.idleLastError)
		blocked.IdleTimer = c.idleStatusLocked()
		return blocked
	}
	c.lastError = ""
	return status
}

func (c *Controller) wakeFromIdleLocked() error {
	if !c.idleSleeping || c.idleSnapshot == nil {
		c.idleSleeping = false
		c.idleSnapshot = nil
		return nil
	}
	if err := c.restoreRuntimeSnapshotLocked(c.idleSnapshot); err != nil {
		return err
	}
	c.idleSleeping = false
	c.idleSnapshot = nil
	c.idleLastTransition = time.Now()
	c.idleLastError = ""
	c.clearRecoveryLocked(false)
	return nil
}

func (c *Controller) restoreRuntimeSnapshotLocked(snapshot *runtimeSnapshot) error {
	if snapshot == nil {
		return fmt.Errorf("runtime restore snapshot is unavailable")
	}
	c.stopRendererLocked()
	hardware, err := c.hardwareLocked()
	if err != nil {
		return fmt.Errorf("keyboard hardware unavailable: %w", err)
	}
	switch snapshot.mode {
	case "firmware":
		expected := snapshot.firmware
		if err := usb.ValidateBrightness(int(expected[2])); err != nil {
			return err
		}
		expected[5] = 0
		if err := hardware.SetEffect(
			0x02, expected[0], expected[1], expected[2], expected[3], expected[4], false,
		); err != nil {
			c.disconnectLocked()
			return fmt.Errorf("HID firmware restore failed: %w", err)
		}
		actual, readError := hardware.GetEffect()
		if readError != nil {
			c.disconnectLocked()
			return fmt.Errorf("HID firmware restore read-back failed: %w", readError)
		}
		if actual != expected {
			return fmt.Errorf("HID firmware restore mismatch: got %v, expected %v", actual, expected)
		}
	case "custom":
		if snapshot.customRipple == nil || c.layout == nil {
			return fmt.Errorf("custom ripple restore state is incomplete")
		}
		config := *snapshot.customRipple
		renderer, rendererError := ripple.New(hardware, c.layout, config)
		if rendererError != nil {
			return rendererError
		}
		if rendererError = renderer.Start(); rendererError != nil {
			c.disconnectLocked()
			return fmt.Errorf("custom ripple restore failed: %w", rendererError)
		}
		c.renderer = renderer
		actual, readError := hardware.GetEffect()
		expected := usb.Effect{0x33, 0, byte(config.Brightness), 0, 0, 0}
		if readError != nil || actual != expected {
			c.stopRendererLocked()
			if readError != nil {
				return fmt.Errorf("custom ripple restore read-back failed: %w", readError)
			}
			return fmt.Errorf("custom ripple restore mismatch: got %v, expected %v", actual, expected)
		}
	default:
		return fmt.Errorf("unknown runtime restore mode %q", snapshot.mode)
	}
	return nil
}

func firmwareParamsFromEffect(effect usb.Effect) (FirmwareParams, error) {
	name, ok := canonicalEffectNames[effect[0]]
	if !ok {
		return FirmwareParams{}, fmt.Errorf("cannot persist unknown firmware effect 0x%02x", effect[0])
	}
	direction := effect[4] & 0x0f
	return FirmwareParams{
		Name:       name,
		Speed:      int(effect[1]),
		Brightness: int(effect[2]),
		Color:      reverseLookup(ColorIDs, effect[3], "unknown"),
		Direction:  reverseLookup(DirectionIDs, direction, "unknown"),
		Reactive:   effect[4]&0x10 != 0,
	}, nil
}

func (c *Controller) saveActiveLocked() error {
	c.activeConfig.SchemaVersion = SchemaVersion
	c.activeConfig.IdleTimeoutSeconds = c.idleTimeoutSeconds
	return c.saveLocked(c.activeConfig)
}

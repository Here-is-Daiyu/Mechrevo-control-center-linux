package keyboard

import (
	"fmt"
	"log"
	"time"

	"github.com/mechrevo/control-center/keyboardd/usb"
)

// Recovery never writes from a status query or a power notification. Only the
// existing built-in keyboard activity path may replay a verified runtime state.
type RecoveryStatus struct {
	Pending          bool   `json:"pending"`
	Cause            string `json:"cause,omitempty"`
	Attempts         uint64 `json:"attempts"`
	LastError        string `json:"last_error,omitempty"`
	LastRecoveredUTC string `json:"last_recovered_utc,omitempty"`
}

const recoveryRetryInterval = time.Second

// MRO57 can recall an EC brightness step on AC/DC changes. A hardware Fn
// change can look identical, so protect only one nonzero drop per edge.
func (c *Controller) powerBrightnessDrop(actual, target usb.Effect, now time.Time) bool {
	if !now.Before(c.recoveryPowerUntil) || actual[2] >= target[2] {
		return false
	}
	if actual[2] != 0 && (!c.recoveryPowerStep || (actual[2] != 40 && actual[2] != 80)) {
		return false
	}
	actual[2] = target[2]
	return actual == target
}

// Hardware brightness keys may change the user-mode brightness byte without
// changing its protocol. Adopt that read-back in memory; Status never writes.
func (c *Controller) observeRendererEffectLocked(actual usb.Effect, now time.Time) {
	if c.renderer == nil {
		return
	}
	config := c.renderer.Config()
	expected := usb.Effect{0x33, 0, byte(config.Brightness), 0, 0, 0}
	rendererError := c.renderer.LastError()
	if actual == expected && rendererError == "" {
		return
	}
	if rendererError == "" && actual[0] == 0x33 && actual[1] == 0 &&
		actual[2] <= usb.MaxBrightness && actual[3] == 0 && actual[4] == 0 && actual[5] == 0 {
		config.Brightness = int(actual[2])
		c.renderer.SetBrightness(config.Brightness)
		// Report the observed level and keep explicit adjustments usable.
		// Only the last verified target survives until built-in activity.
		if c.powerBrightnessDrop(actual, expected, now) {
			c.markRecoveryLocked("power-brightness-drop")
			return
		}
		if c.activeConfig.Mode == "custom" {
			c.activeConfig.CustomRipple = &config
		}
		return
	}
	c.markRecoveryLocked("hid-state-changed")
	c.lastError = fmt.Sprintf("HID user-mode read-back mismatch: got %v, expected %v", actual, expected)
	if rendererError != "" {
		c.markRecoveryLocked("renderer-error")
		c.lastError = "software ripple renderer failed: " + rendererError
	}
	log.Printf("keyboard lighting paused: %s", c.lastError)
	c.stopRendererLocked()
}

func (c *Controller) markRecoveryLocked(cause string) {
	if c.activeConfig.Mode == "" {
		return
	}
	c.recovery.Pending = true
	c.recovery.Cause = cause
	if cause == "renderer-error" || cause == "hid-read-error" || cause == "usb-disconnected" {
		c.recoveryReopen = true
		c.recoveryForce = true
	}
}

func (c *Controller) clearRecoveryLocked(recovered bool) {
	c.recovery.Pending = false
	c.recovery.LastError = ""
	c.recoveryLastAttempt = time.Time{}
	c.recoveryReopen = false
	c.recoveryForce = false
	if recovered {
		c.recovery.LastRecoveredUTC = time.Now().UTC().Format(time.RFC3339Nano)
		log.Printf("keyboard lighting recovered after %s", c.recovery.Cause)
	}
}

func (c *Controller) ObservePowerTransition() {
	c.mu.Lock()
	defer c.mu.Unlock()
	if !c.closed {
		c.markRecoveryLocked("power-source-change")
		c.recoveryForce = true
		// Some firmware resets the lighting a few seconds after the AC edge.
		// During this window, check only on built-in activity, at most once/s.
		c.recoveryPowerUntil = time.Now().Add(30 * time.Second)
		c.recoveryPowerStep = true
	}
}

func (c *Controller) activeSnapshotLocked() *runtimeSnapshot {
	config := c.activeConfig
	if config.Mode == "custom" && config.CustomRipple != nil {
		params := *config.CustomRipple
		return &runtimeSnapshot{mode: "custom", customRipple: &params}
	}
	if config.Mode == "firmware" && config.Firmware != nil {
		params := *config.Firmware
		_, id, color, direction, err := validateFirmware(params)
		if err == nil {
			return &runtimeSnapshot{mode: "firmware", firmware: usb.Effect{
				id, byte(params.Speed), byte(params.Brightness), color, direction, 0,
			}}
		}
	}
	return nil
}

func (c *Controller) recoveryFailedLocked(err error) error {
	if c.recovery.LastError != err.Error() {
		log.Printf("keyboard lighting recovery deferred: %v", err)
	}
	c.recovery.LastError = err.Error()
	return err
}

func (c *Controller) recoverOnActivityLocked(now time.Time) error {
	if c.renderer != nil && c.renderer.LastError() != "" {
		c.markRecoveryLocked("renderer-error")
		// libusb can retain a handle after NO_DEVICE. Close it before reopening.
		c.disconnectLocked()
	}
	if c.hardware != nil && !c.hardware.IsConnected() {
		c.markRecoveryLocked("usb-disconnected")
	}
	// USB access can arrive after the LED node at login. Seed the bridge on
	// the next built-in activity without polling an absent keyboard on a timer.
	if !c.recovery.Pending && c.backlight != nil && c.backlight.last < 0 &&
		now.Sub(c.recoveryLastProbe) >= recoveryRetryInterval {
		c.recoveryLastProbe = now
		c.publishStatusLocked(c.statusLocked())
	}
	// Detect brightness keys even with no GUI polling. Bound HID reads to once
	// per second on built-in activity, with no timer or external-input writes.
	if !c.recovery.Pending && c.renderer != nil &&
		(c.recoveryLastProbe.IsZero() || now.Sub(c.recoveryLastProbe) >= recoveryRetryInterval) {
		c.recoveryLastProbe = now
		actual, err := c.hardware.GetEffect()
		if err != nil {
			c.markRecoveryLocked("hid-read-error")
			c.disconnectLocked()
		} else {
			c.observeRendererEffectLocked(actual, now)
			if c.renderer != nil {
				c.publishLevelLocked(int(actual[2]))
			}
		}
	}
	if !c.recovery.Pending && now.Before(c.recoveryPowerUntil) &&
		(c.recoveryLastProbe.IsZero() || now.Sub(c.recoveryLastProbe) >= recoveryRetryInterval) {
		c.markRecoveryLocked("power-source-settling")
	}
	if !c.recovery.Pending {
		return nil
	}
	if !c.recoveryLastAttempt.IsZero() && now.Sub(c.recoveryLastAttempt) < recoveryRetryInterval {
		return fmt.Errorf("recovery waiting for retry: %s", c.recovery.LastError)
	}
	c.recoveryLastAttempt = now
	c.recoveryLastProbe = now
	c.recovery.Attempts++
	snapshot := c.activeSnapshotLocked()
	if snapshot == nil {
		c.clearRecoveryLocked(false)
		return nil
	}
	if c.recoveryReopen {
		c.disconnectLocked()
		c.recoveryReopen = false
	}
	hardware, err := c.hardwareLocked()
	if err != nil {
		return c.recoveryFailedLocked(err)
	}
	actual, err := hardware.GetEffect()
	if err != nil {
		c.disconnectLocked()
		return c.recoveryFailedLocked(fmt.Errorf("recovery HID read-back: %w", err))
	}
	if snapshot.activeEffect()[2] == 0 {
		c.clearRecoveryLocked(false)
		return nil
	}
	// A different live firmware effect is an external choice, not a reset to off.
	// Adopt it in memory without rewriting the user's persisted configuration.
	drop := c.powerBrightnessDrop(actual, snapshot.activeEffect(), now)
	if actual[0] != 0 && actual[0] != 0x33 && actual != snapshot.activeEffect() && !drop {
		c.stopRendererLocked()
		params, decodeError := firmwareParamsFromEffect(actual)
		c.activeConfig = storedConfig{IdleTimeoutSeconds: c.idleTimeoutSeconds}
		if decodeError == nil {
			c.activeConfig.Mode, c.activeConfig.Firmware = "firmware", &params
			c.publishLevelLocked(params.Brightness)
		}
		c.clearRecoveryLocked(false)
		return nil
	}
	if snapshot.mode == "firmware" && actual == snapshot.activeEffect() {
		c.clearRecoveryLocked(false)
		c.publishLevelLocked(int(actual[2]))
		return nil
	}
	if snapshot.mode == "firmware" && actual[0] == 0x33 {
		c.activeConfig = storedConfig{IdleTimeoutSeconds: c.idleTimeoutSeconds}
		c.clearRecoveryLocked(false)
		return nil
	}
	knownUserMarker := actual[0] == 0x33 && (actual[1] == 0 || actual[1] == 0xf0) &&
		actual[2] <= usb.MaxBrightness && actual[3] == 0 && actual[4] == 0 && actual[5] == 0
	if (actual[0] == 0 && actual != (usb.Effect{})) || (actual[0] == 0x33 && !knownUserMarker) {
		c.stopRendererLocked()
		return c.recoveryFailedLocked(fmt.Errorf("unrecognized recovery read-back: %v", actual))
	}
	if snapshot.mode == "custom" && actual == snapshot.activeEffect() &&
		c.renderer != nil && !c.recoveryForce {
		c.renderer.SetBrightness(int(actual[2]))
		c.publishLevelLocked(int(actual[2]))
		c.clearRecoveryLocked(false)
		return nil
	}
	if snapshot.mode == "custom" && knownUserMarker && actual[1] == 0 && !drop {
		snapshot.customRipple.Brightness = int(actual[2])
	}
	// A verified software brightness of zero must never be raised by recovery.
	if snapshot.activeEffect()[2] == 0 {
		c.activeConfig.CustomRipple = snapshot.customRipple
		if c.renderer != nil {
			c.renderer.SetBrightness(0)
		}
		c.clearRecoveryLocked(false)
		return nil
	}
	if err := c.restoreRuntimeSnapshotLocked(snapshot); err != nil {
		return c.recoveryFailedLocked(err)
	}
	if drop {
		c.recoveryPowerStep = false
		log.Printf("keyboard power transition: restored brightness %d -> %d", actual[2], snapshot.activeEffect()[2])
	}
	if snapshot.mode == "custom" {
		c.activeConfig.CustomRipple = snapshot.customRipple
	}
	c.clearRecoveryLocked(true)
	c.publishLevelLocked(int(snapshot.activeEffect()[2]))
	return nil
}

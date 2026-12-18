package keyboard

import (
	"fmt"
	"time"

	"github.com/mechrevo/control-center/keyboardd/internal/ripple"
	"github.com/mechrevo/control-center/keyboardd/usb"
)

type ModeEffectStatus struct {
	Active    bool   `json:"active"`
	Mode      string `json:"mode,omitempty"`
	LastError string `json:"last_error,omitempty"`
}

var modeColors = map[string][3]byte{
	"office": {40, 255, 120}, "balanced": {40, 140, 255}, "turbo": {255, 40, 65},
}

// PlayModeEffect is a named, RAM-only animation. The opt-in and physical-edge
// selection belong to the session observer; no raw HID or EC input is accepted.
func (c *Controller) PlayModeEffect(mode string) (Status, error) {
	return c.PlayModeEffectStyle(mode, "diamond")
}

func (c *Controller) PlayModeEffectStyle(mode, style string) (Status, error) {
	if style == "" {
		style = "diamond"
	}
	if style != "diamond" && style != "circle" && style != "legacy" {
		return Status{}, fmt.Errorf("unknown mode effect style")
	}
	color, ok := modeColors[mode]
	if !ok {
		return Status{}, fmt.Errorf("unknown performance mode")
	}
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.closed {
		return Status{}, fmt.Errorf("keyboard controller is closed")
	}
	if c.idleSleeping {
		return c.statusLocked(), nil
	}
	if err := c.finishModeEffectLocked(); err != nil {
		return Status{}, err
	}
	snapshot, hardware, err := c.captureRuntimeSnapshotLocked("mode effect")
	if err != nil {
		return Status{}, err
	}
	if snapshot.activeEffect()[2] == 0 {
		return c.statusLocked(), nil
	}
	if c.renderer == nil {
		if snapshot.activeEffect()[2] > 50 {
			return Status{}, fmt.Errorf("apply a full ripple effect to use high brightness")
		}
		engine, err := ripple.New(hardware, c.layout, ripple.Config{Speed: .05, Brightness: int(snapshot.activeEffect()[2])})
		if err != nil {
			return Status{}, err
		}
		if err := engine.Start(); err != nil {
			engine.Stop()
			return Status{}, c.rollbackCommandLocked(snapshot, err)
		}
		c.renderer, c.modeEffectSnapshot = engine, snapshot
		c.modeEffectMarker = usb.Effect{0x33, 0, snapshot.activeEffect()[2], 0, 0, 0}
	}
	c.modeEffect = ModeEffectStatus{Active: true, Mode: mode}
	c.renderer.ModePulse(color, style)
	c.scheduleEffectRestoreLocked(1600 * time.Millisecond)
	return c.statusLocked(), nil
}

func (c *Controller) scheduleEffectRestoreLocked(duration time.Duration) {
	generation := c.modeEffectGeneration
	c.modeEffectTimer = time.AfterFunc(duration, func() {
		c.mu.Lock()
		defer c.mu.Unlock()
		if !c.closed && generation == c.modeEffectGeneration {
			if err := c.finishModeEffectLocked(); err != nil {
				c.modeEffect.LastError = err.Error()
			}
		}
	})
}

func (c *Controller) finishModeEffectLocked() error {
	c.modeEffectGeneration++
	if c.modeEffectTimer != nil {
		c.modeEffectTimer.Stop()
		c.modeEffectTimer = nil
	}
	snapshot := c.modeEffectSnapshot
	c.modeEffect.Active = false
	if snapshot == nil {
		if c.renderer != nil {
			c.renderer.CancelModePulse()
		}
		return nil
	}
	// Both the software pulse and a temporary firmware preview yield to
	// external changes, including the hardware brightness keys.
	hardware, err := c.hardwareLocked()
	if err != nil {
		c.markRecoveryLocked("mode-effect-restore")
		return err
	}
	actual, err := hardware.GetEffect()
	if err != nil {
		c.markRecoveryLocked("hid-read-error")
		c.disconnectLocked()
		return err
	}
	if actual != c.modeEffectMarker {
		c.stopRendererLocked()
		c.modeEffectSnapshot = nil
		c.modeEffect.LastError = ""
		return nil
	}
	if err := c.restoreRuntimeSnapshotLocked(snapshot); err != nil {
		c.markRecoveryLocked("mode-effect-restore")
		return err
	}
	c.modeEffectSnapshot = nil
	c.modeEffect.LastError = ""
	return nil
}

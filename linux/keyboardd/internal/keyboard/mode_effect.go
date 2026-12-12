package keyboard

import (
	"fmt"
	"time"

	"github.com/mechrevo/control-center/keyboardd/internal/ripple"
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
	}
	c.modeEffect = ModeEffectStatus{Active: true, Mode: mode}
	c.renderer.ModePulse(color, style)
	generation := c.modeEffectGeneration
	c.modeEffectTimer = time.AfterFunc(1600*time.Millisecond, func() {
		c.mu.Lock()
		defer c.mu.Unlock()
		if !c.closed && generation == c.modeEffectGeneration {
			if err := c.finishModeEffectLocked(); err != nil {
				c.modeEffect.LastError = err.Error()
			}
		}
	})
	return c.statusLocked(), nil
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
	// Restore only while the device still carries this animation's user marker.
	// An external choice wins; do not overwrite it with a saved firmware effect.
	hardware, err := c.hardwareLocked()
	if err != nil {
		c.markRecoveryLocked("mode-effect-restore")
		return err
	}
	actual, err := hardware.GetEffect()
	expected := snapshot.activeEffect()
	expected[0] = 0x33
	expected[1] = 0
	expected[3] = 0
	expected[4] = 0
	expected[5] = 0
	if err != nil {
		c.markRecoveryLocked("hid-read-error")
		c.disconnectLocked()
		return err
	}
	if actual != expected {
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

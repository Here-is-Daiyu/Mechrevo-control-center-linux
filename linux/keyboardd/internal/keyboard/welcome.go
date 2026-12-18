package keyboard

import (
	"encoding/hex"
	"errors"
	"fmt"
	"log"
	"slices"
	"time"

	"github.com/mechrevo/control-center/keyboardd/usb"
)

// Values are the documented firmware levels. Pointers distinguish an omitted
// field from a deliberate request for zero brightness.
type WelcomeParams struct {
	Name       string   `json:"name"`
	Speed      *int     `json:"speed"`
	Brightness *int     `json:"brightness"`
	Direction  string   `json:"direction"`
	Colors     []string `json:"colors"`
}

func (p WelcomeParams) encode() (usb.WelcomeEffect, error) {
	id, ok := EffectIDs[p.Name]
	direction, known := DirectionIDs[p.Direction]
	if !ok || !known || p.Speed == nil || p.Brightness == nil ||
		!slices.Contains([]int{10, 7, 5, 3, 1}, *p.Speed) ||
		!slices.Contains([]int{0, 8, 22, 36, 50}, *p.Brightness) || len(p.Colors) > 7 {
		return usb.WelcomeEffect{}, fmt.Errorf("invalid welcome effect, direction, level or slot count")
	}
	w := usb.WelcomeEffect{Effect: id, Speed: byte(*p.Speed), Brightness: byte(*p.Brightness), Direction: direction}
	for _, color := range p.Colors {
		rgb, err := hex.DecodeString(color)
		if err != nil || len(rgb) != 3 {
			return usb.WelcomeEffect{}, fmt.Errorf("welcome colors require six RGB hex digits")
		}
		w.Colors = append(w.Colors, [3]byte(rgb))
	}
	return w, nil
}

func (c *Controller) SetWelcomeEffect(params WelcomeParams) (Status, error) {
	return c.welcomeEffect(params, false)
}

// PreviewWelcomeEffect only selects a temporary daily firmware effect. The
// owner has no palette readback, so even a volatile slot write would
// make exact restoration impossible.
func (c *Controller) PreviewWelcomeEffect(params WelcomeParams) (Status, error) {
	if len(params.Colors) != 0 {
		return Status{}, fmt.Errorf("welcome preview uses existing colors only")
	}
	return c.welcomeEffect(params, true)
}

func (c *Controller) welcomeEffect(params WelcomeParams, preview bool) (Status, error) {
	w, err := params.encode()
	if err != nil {
		return Status{}, err
	}
	c.mu.Lock()
	defer c.mu.Unlock()
	if preview && (c.idleSleeping || w.Brightness == 0) {
		return Status{}, fmt.Errorf("welcome preview requires an awake keyboard and nonzero brightness")
	}
	hw, err := c.hardwareLocked()
	if err != nil {
		return Status{}, err
	}
	if !hw.SupportsWelcome() {
		return Status{}, fmt.Errorf("welcome HID requires an MRO57 ITE8291 048d:600b")
	}
	if err := c.beginUserCommandLocked(); err != nil {
		return Status{}, err
	}
	defer c.armIdleTimerLocked()
	snapshot, hw, err := c.captureRuntimeSnapshotLocked("welcome effect")
	if err != nil {
		return Status{}, err
	}
	expected := snapshot.activeEffect()
	switch snapshot.mode {
	case "firmware":
		daily, err := firmwareParamsFromEffect(expected)
		if err != nil {
			return Status{}, err
		}
		_, _, _, direction, err := validateFirmware(daily)
		if err != nil || direction != expected[4] || expected[5] > 1 {
			return Status{}, fmt.Errorf("cannot restore current HID effect % x", expected)
		}
	case "custom":
		if expected[2] > 50 && !snapshot.rippleHighConfirmed {
			return Status{}, fmt.Errorf("reapply ripple brightness before using welcome effects")
		}
	default:
		return Status{}, fmt.Errorf("select a daily keyboard effect before programming welcome")
	}
	if preview {
		if expected[2] == 0 {
			return Status{}, fmt.Errorf("turn on the keyboard before previewing welcome")
		}
		c.stopRendererLocked()
		marker := usb.Effect{w.Effect, w.Speed, w.Brightness, 1, w.Direction, 0}
		if err := hw.SetEffect(2, w.Effect, w.Speed, w.Brightness, 1, w.Direction, false); err != nil {
			return Status{}, c.rollbackCommandLocked(snapshot, err)
		}
		status, err := c.verifiedCommandStatusLocked(marker, "firmware")
		if err != nil {
			return Status{}, c.rollbackCommandLocked(snapshot, err)
		}
		c.modeEffectSnapshot, c.modeEffectMarker = snapshot, marker
		c.modeEffect = ModeEffectStatus{Active: true, Mode: "welcome-preview"}
		c.scheduleEffectRestoreLocked(3 * time.Second)
		status.ModeEffect = c.modeEffect
		return status, nil
	}
	log.Printf("welcome target %+v, daily %s HID % x", w, snapshot.mode, expected)
	c.stopRendererLocked()
	writeErr := hw.WriteWelcome(w)
	restoreErr := c.restoreRuntimeSnapshotLocked(snapshot)
	if restoreErr != nil {
		restoreErr = fmt.Errorf("restoring daily keyboard effect: %w", restoreErr)
	}
	if err := errors.Join(writeErr, restoreErr); err != nil {
		return Status{}, markCommandOutcomeUnknown(err)
	}
	expected[5] = 0 // Restoring the daily effect uses a volatile write.
	status, err := c.verifiedCommandStatusLocked(expected, snapshot.mode)
	if err != nil {
		return Status{}, markCommandOutcomeUnknown(err)
	}
	log.Printf("welcome reports sent, restored daily %s HID % x", snapshot.mode, expected)
	status.WelcomeSent = true
	return status, nil
}

package keyboard

import (
	"errors"
	"os"
	"path/filepath"
	"testing"
	"time"

	"github.com/mechrevo/control-center/keyboardd/internal/keymap"
	"github.com/mechrevo/control-center/keyboardd/usb"
)

func recoveryController(t *testing.T, opener Opener) *Controller {
	t.Helper()
	c := NewController(opener, filepath.Join(t.TempDir(), "keyboard.json"))
	c.ConfigureLayout(&keymap.Layout{ByName: map[string]keymap.KeyInfo{
		"A": {LED: [2]int{0, 0}, Phys: [4]float64{0, 0, 10, 10}},
	}})
	if _, err := c.SetCustomRipple(CustomRippleParams{
		Speed: 0.05, Brightness: 33, Color: [3]byte{56, 189, 248},
	}); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { c.Close() })
	return c
}

func TestPowerResetRequiresBuiltinActivityAndRestoresCustomFrame(t *testing.T) {
	for _, off := range []usb.Effect{{}, {0x33, 0xf0, 33, 0, 0, 0}, {0x33, 0, 0, 0, 0, 0}} {
		h := &fakeHardware{connected: true}
		c := recoveryController(t, func() (Hardware, error) { return h, nil })
		before, _ := os.ReadFile(c.configPath)
		frames := h.FrameCalls()
		h.effect = off // AC firmware reset, without a USB disconnect.
		c.ObservePowerTransition()
		status := c.Status() // Read-only, even though it discards the dead renderer.
		if !status.Recovery.Pending || h.FrameCalls() != frames || h.effect != off {
			t.Fatal("power notification/status wrote to HID")
		}
		c.ObserveActivity("A")
		status = c.Status()
		if status.Mode != "custom" || status.Recovery.Pending || status.Recovery.LastError != "" ||
			h.effect != (usb.Effect{0x33, 0, 33, 0, 0, 0}) || h.FrameCalls() <= frames {
			t.Fatalf("recovered status/effect = %+v/%v", status, h.effect)
		}
		after, _ := os.ReadFile(c.configPath)
		if string(before) != string(after) || h.lastSave {
			t.Fatal("recovery modified persisted state or device flash")
		}
	}
}

func TestRendererFailureReopensUSBWithoutGUIOrPowerNotification(t *testing.T) {
	original := &fakeHardware{connected: true}
	replacement := &fakeHardware{connected: true}
	opens := 0
	c := recoveryController(t, func() (Hardware, error) {
		opens++
		if opens == 1 {
			return original, nil
		}
		return replacement, nil
	})
	original.mu.Lock()
	original.frameFailures = 1
	original.mu.Unlock()
	c.ObserveActivity("A")
	deadline := time.Now().Add(time.Second)
	for c.renderer.LastError() == "" && time.Now().Before(deadline) {
		time.Sleep(time.Millisecond)
	}
	if c.renderer.LastError() == "" {
		t.Fatal("fixture renderer did not fail")
	}
	c.ObserveActivity("A")
	if opens != 2 || c.Status().Mode != "custom" || replacement.FrameCalls() == 0 {
		t.Fatalf("failed renderer did not recover: opens=%d", opens)
	}
}

func TestPowerRecoveryRetriesAreBoundedAndRemainPending(t *testing.T) {
	original := &fakeHardware{connected: true}
	replacement := &fakeHardware{connected: true}
	opens := 0
	c := recoveryController(t, func() (Hardware, error) {
		opens++
		if opens == 1 {
			return original, nil
		}
		if opens == 2 {
			return nil, errors.New("fixture USB temporarily unavailable")
		}
		return replacement, nil
	})
	original.connected = false
	c.ObservePowerTransition()
	c.ObserveActivity("A")
	for i := 0; i < 20; i++ {
		c.ObserveActivity("A")
	}
	if opens != 2 || !c.recovery.Pending || c.recovery.LastError == "" {
		t.Fatalf("unbounded retry/lost failure: %d/%+v", opens, c.recovery)
	}
	c.mu.Lock()
	err := c.recoverOnActivityLocked(c.recoveryLastAttempt.Add(recoveryRetryInterval))
	c.mu.Unlock()
	if err != nil || opens != 3 || c.recovery.Pending || c.Status().Mode != "custom" {
		t.Fatalf("retry failed: %v/%+v", err, c.recovery)
	}
}

func TestPowerRecoveryPreservesOffAndExternalEffect(t *testing.T) {
	for _, level := range []int{0, 33} {
		h := &fakeHardware{connected: true}
		c := recoveryController(t, func() (Hardware, error) { return h, nil })
		if level == 0 {
			if _, err := c.SetBrightness(0); err != nil {
				t.Fatal(err)
			}
			h.effect = usb.Effect{}
		} else {
			h.effect = usb.Effect{0x03, 4, 25, 5, 2, 0}
		}
		want := h.effect
		frames, writes := h.FrameCalls(), h.setEffectCalls
		c.ObservePowerTransition()
		c.ObserveActivity("")
		if h.effect != want || h.FrameCalls() != frames || h.setEffectCalls != writes {
			t.Fatal("recovery overrode off/external effect")
		}
	}
}

func TestRecoveryAdoptsHardwareBrightnessOutsidePowerSettling(t *testing.T) {
	for _, level := range []byte{0, 12} {
		h := &fakeHardware{connected: true}
		c := recoveryController(t, func() (Hardware, error) { return h, nil })
		h.effect[2] = level
		frames, writes := h.FrameCalls(), h.setEffectCalls
		c.ObserveActivity("")
		if c.activeConfig.CustomRipple.Brightness != int(level) || h.effect[2] != level ||
			c.renderer == nil || h.FrameCalls() != frames || h.setEffectCalls != writes {
			t.Fatal("hardware brightness was overwritten")
		}
	}
}

func TestStatusAdoptsBrightnessWithoutStoppingRendererOrSaving(t *testing.T) {
	h := &fakeHardware{connected: true}
	c := recoveryController(t, func() (Hardware, error) { return h, nil })
	before, _ := os.ReadFile(c.configPath)
	renderer := c.renderer
	frames := h.FrameCalls()
	for _, level := range []byte{12, 0, 51, 79, 81, 100, 25} {
		h.effect[2] = level
		status := c.Status()
		if status.Mode != "custom" || c.renderer != renderer || status.Effect.Brightness != int(level) ||
			status.Recovery.Pending || h.FrameCalls() != frames {
			t.Fatalf("hardware brightness lost live renderer: %+v", status)
		}
	}
	after, _ := os.ReadFile(c.configPath)
	if string(before) != string(after) {
		t.Fatal("read-only status persisted a hardware brightness change")
	}
}

func TestUnknownBrightnessRemainsVisibleAndFullEffectCanReplaceIt(t *testing.T) {
	for _, target := range []string{"firmware", "custom"} {
		t.Run(target, func(t *testing.T) {
			h := &fakeHardware{connected: true}
			c := recoveryController(t, func() (Hardware, error) { return h, nil })
			h.effect[2] = 101
			frames := h.FrameCalls()
			for i := 0; i < 3; i++ {
				status := c.Status()
				if status.Mode != "custom-paused" || !status.Connected || !status.Writable ||
					!status.HIDEffectReadback || !status.Recovery.Pending || status.LastError == "" ||
					status.Effect.Brightness != 101 || h.FrameCalls() != frames {
					t.Fatalf("lost anomalous read-back: %+v", status)
				}
			}
			c.ObserveActivity("")
			if h.effect[2] != 101 || h.FrameCalls() != frames || !c.recovery.Pending {
				t.Fatal("recovery guessed a brightness for an unknown marker")
			}
			var status Status
			var err error
			if target == "firmware" {
				status, err = c.SetFirmwareEffect(FirmwareParams{Name: "wave", Speed: 4, Brightness: 25, Color: "blue", Direction: "left"})
			} else {
				status, err = c.SetCustomRipple(*c.activeConfig.CustomRipple)
			}
			if err != nil || status.Mode != target || status.Recovery.Pending || status.LastError != "" || h.effect[2] != byte(status.Effect.Brightness) {
				t.Fatalf("explicit full effect could not recover: %+v / %v", status, err)
			}
		})
	}
}

func TestFnBrightnessTraceKeepsRendererAndNeverRewritesOrPersistsHardwareLevels(t *testing.T) {
	h := &fakeHardware{connected: true}
	c := recoveryController(t, func() (Hardware, error) { return h, nil })
	before, _ := os.ReadFile(c.configPath)
	renderer := c.renderer
	frames, enables, writes := h.FrameCalls(), h.userModeCalls, h.brightnessCalls
	for _, level := range []byte{25, 0, 40, 0, 40, 80, 40, 0, 40, 80, 40} {
		h.effect[2] = level
		status := c.Status()
		c.ObserveActivity("")
		if status.Mode != "custom" || status.Effect.Brightness != int(level) || c.renderer != renderer ||
			status.Recovery.Pending || status.LastError != "" || h.effect[2] != level ||
			h.FrameCalls() != frames || h.userModeCalls != enables || h.brightnessCalls != writes {
			t.Fatalf("Fn level %d lost renderer or rewrote hardware: %+v", level, status)
		}
	}
	after, _ := os.ReadFile(c.configPath)
	if string(before) != string(after) {
		t.Fatal("hardware levels changed the saved configuration")
	}
}

func TestExplicitHighRippleRequiresVerifiedApplyBeforeRecoveryCanReplay(t *testing.T) {
	h := &fakeHardware{connected: true}
	c := recoveryController(t, func() (Hardware, error) { return h, nil })
	before, err := os.ReadFile(c.configPath)
	if err != nil {
		t.Fatal(err)
	}
	params := *c.activeConfig.CustomRipple
	baseline := h.effect[2]
	params.Brightness = 80
	// A failed frame start must restore the old effect and leave the old intent on disk.
	h.frameFailures = 1
	if _, err := c.SetCustomRipple(params); err == nil || h.effect[2] != baseline {
		t.Fatalf("failed high ripple did not restore previous brightness: %v (%v)", h.effect, err)
	}
	if after, err := os.ReadFile(c.configPath); err != nil || string(after) != string(before) {
		t.Fatalf("failed high ripple changed saved configuration: %v", err)
	}
	if status, err := c.SetCustomRipple(params); err != nil || status.Effect == nil || status.Effect.Brightness != 80 || status.LastError != "" {
		t.Fatalf("explicit high ripple was not confirmed and saved: %+v (%v)", status, err)
	}
	c.ObservePowerTransition()
	h.effect = usb.Effect{}
	c.ObserveActivity("")
	if status := c.Status(); status.Mode != "custom" || status.Effect.Brightness != 80 || status.Recovery.Pending {
		t.Fatalf("confirmed high ripple not recovered after loss of marker: %+v", status)
	}
}

func TestBrightnessCommandsPersistAndRestoreFullRange(t *testing.T) {
	c, h := modeController(t)
	for _, level := range []int{-1, 101, 256} {
		if _, err := c.SetBrightness(level); err == nil || h.brightnessCalls != 0 {
			t.Fatalf("invalid brightness %d reached hardware", level)
		}
	}
	if _, err := c.SetFirmwareEffect(FirmwareParams{Name: "wave", Speed: 4, Brightness: 100, Color: "blue", Direction: "left"}); err != nil || h.effect[2] != 100 {
		t.Fatalf("firmware brightness: %v, %v", h.effect, err)
	}
	for _, mode := range []string{"firmware", "custom"} {
		if mode == "custom" {
			if _, err := c.SetCustomRipple(CustomRippleParams{Speed: .05, Brightness: 79}); err != nil || h.effect[2] != 79 {
				t.Fatalf("ripple brightness: %v, %v", h.effect, err)
			}
		}
		for _, level := range []int{0, 51, 80, 99, 100} {
			status, err := c.SetBrightness(level)
			if err != nil || status.Mode != mode || status.Effect.Brightness != level || int(h.effect[2]) != level || status.LastError != "" {
				t.Fatalf("%s level %d: %+v, %v", mode, level, status, err)
			}
		}
		if _, err := c.SetIdleTimer(10); err != nil {
			t.Fatal(err)
		}
		enterIdleNow(t, c)
		c.ObserveActivity("")
		if h.effect[2] != 100 {
			t.Fatalf("%s idle restored %v", mode, h.effect)
		}
		if err := c.Restore(); err != nil || c.Status().Mode != mode || h.effect[2] != 100 {
			t.Fatalf("%s restore: %v, %v", mode, h.effect, err)
		}
	}
}

func TestOrphanUserModeNeverReplayedByRollbackOrBrightnessCommand(t *testing.T) {
	h := &fakeHardware{connected: true, effect: usb.Effect{0x33, 0, 80, 0, 0, 0}}
	c := NewController(func() (Hardware, error) { return h, nil }, "")
	defer c.Close()
	if _, err := c.SetBrightness(25); err == nil || h.brightnessCalls != 0 {
		t.Fatal("orphan user mode accepted a partial brightness command")
	}
	h.setFailures = 1
	_, err := c.SetFirmwareEffect(FirmwareParams{Name: "wave", Speed: 4, Brightness: 25, Color: "blue", Direction: "left"})
	if err == nil || !IsCommandOutcomeUnknown(err) || h.setEffectCalls != 1 || h.effect[2] != 80 {
		t.Fatal("failed replacement replayed the unvalidated orphan marker")
	}
}

func TestDelayedPowerBrightnessZeroRetainsVerifiedBrightness(t *testing.T) {
	h := &fakeHardware{connected: true}
	c := recoveryController(t, func() (Hardware, error) { return h, nil })
	c.ObservePowerTransition()
	c.ObserveActivity("")
	for i := 0; i < 3; i++ {
		h.effect = usb.Effect{0x33, 0, 0, 0, 0, 0}
		// Status may observe the reset first, but must retain the active target.
		c.Status()
		c.mu.Lock()
		err := c.recoverOnActivityLocked(c.recoveryLastProbe.Add(recoveryRetryInterval))
		c.mu.Unlock()
		if err != nil || c.Status().Mode != "custom" || c.activeConfig.CustomRipple.Brightness != 33 ||
			h.effect[2] != 33 {
			t.Fatalf("power brightness reset was adopted: %v / %v", err, h.effect)
		}
	}
}

func TestExplicitOffDuringPowerSettlingRemainsOff(t *testing.T) {
	h := &fakeHardware{connected: true}
	c := recoveryController(t, func() (Hardware, error) { return h, nil })
	c.ObservePowerTransition()
	if _, err := c.SetBrightness(0); err != nil {
		t.Fatal(err)
	}
	frames := h.FrameCalls()
	c.ObserveActivity("")
	if h.effect[2] != 0 || c.activeConfig.CustomRipple.Brightness != 0 || h.FrameCalls() != frames {
		t.Fatal("explicit off was undone by power recovery")
	}
}

func TestPowerStepRecoversOnceUnlessExplicitlyAdjusted(t *testing.T) {
	for _, mode := range []string{"custom", "firmware"} {
		h := &fakeHardware{connected: true}
		c := recoveryController(t, func() (Hardware, error) { return h, nil })
		if mode == "firmware" {
			if _, err := c.SetFirmwareEffect(FirmwareParams{
				Name: "wave", Speed: 4, Brightness: 84, Color: "blue", Direction: "left",
			}); err != nil {
				t.Fatal(err)
			}
		} else if _, err := c.SetBrightness(84); err != nil {
			t.Fatal(err)
		}
		want := h.effect
		c.ObservePowerTransition()
		h.effect[2] = 40
		if c.Status().Effect.Brightness != 40 || h.effect[2] != 40 {
			t.Fatal("status changed or hid the observed EC step")
		}
		c.ObserveActivity("")
		if h.effect != want || h.lastSave {
			t.Fatalf("%s power recovery: %v", mode, h.effect)
		}
		h.effect[2] = 40
		c.Status()
		c.ObserveActivity("")
		if h.effect[2] != 40 {
			t.Fatal("repeated step was overridden")
		}
		c.ObservePowerTransition()
		h.effect[2] = 0
		c.Status()
		if _, err := c.SetBrightness(40); err != nil {
			t.Fatal(err)
		}
		c.ObserveActivity("")
		if h.effect[2] != 40 {
			t.Fatal("explicit adjustment lost")
		}
	}
}

func TestNonzeroHardwareBrightnessDuringPowerSettlingIsAdopted(t *testing.T) {
	h := &fakeHardware{connected: true}
	c := recoveryController(t, func() (Hardware, error) { return h, nil })
	h.effect[2] = 12
	c.ObservePowerTransition()
	c.ObserveActivity("")
	if h.effect[2] != 12 || c.activeConfig.CustomRipple.Brightness != 12 {
		t.Fatal("nonzero hardware brightness was replaced by power baseline")
	}
}

func TestPowerStepBeforeIdlePreservesWakeTarget(t *testing.T) {
	h := &fakeHardware{connected: true}
	c := recoveryController(t, func() (Hardware, error) { return h, nil })
	if _, err := c.SetBrightness(84); err != nil {
		t.Fatal(err)
	}
	c.ObservePowerTransition()
	h.effect[2] = 40
	enterIdleNow(t, c)
	if !c.Status().IdleTimer.Sleeping || h.effect[1] != 0xf0 || h.effect[2] != 40 {
		t.Fatal("idle off marker must match the live EC step")
	}
	c.ObserveActivity("")
	if h.effect[2] != 84 || c.recovery.Pending {
		t.Fatal("idle lost the verified target")
	}
}

func TestPowerDuringIdleStaysDarkUntilActivityAndRestoresOnce(t *testing.T) {
	h := &fakeHardware{connected: true}
	c := recoveryController(t, func() (Hardware, error) { return h, nil })
	enterIdleNow(t, c)
	c.ObservePowerTransition()
	frames := h.FrameCalls()
	if !c.Status().IdleTimer.Sleeping || h.FrameCalls() != frames {
		t.Fatal("power edge woke idle lighting")
	}
	c.ObserveActivity("")
	if c.recovery.Pending || c.Status().Mode != "custom" || h.FrameCalls() != frames+1 {
		t.Fatal("idle/power wake replayed twice or failed")
	}
}

func TestFirmwarePowerResetRestoresWithoutSave(t *testing.T) {
	h := &fakeHardware{connected: true}
	c := NewController(func() (Hardware, error) { return h, nil }, "")
	defer c.Close()
	if _, err := c.SetFirmwareEffect(FirmwareParams{
		Name: "wave", Speed: 4, Brightness: 25, Color: "blue", Direction: "left",
	}); err != nil {
		t.Fatal(err)
	}
	want := h.effect
	h.effect = usb.Effect{}
	c.ObservePowerTransition()
	c.ObserveActivity("")
	if h.effect != want || h.lastSave || c.recovery.Pending {
		t.Fatal("firmware recovery failed")
	}
}

func TestDelayedPowerResetIsCheckedOnlyOnActivityWithoutHealthyRewrites(t *testing.T) {
	h := &fakeHardware{connected: true}
	c := recoveryController(t, func() (Hardware, error) { return h, nil })
	c.ObservePowerTransition()
	c.ObserveActivity("")
	frames := h.FrameCalls()
	c.mu.Lock()
	now := c.recoveryLastProbe.Add(recoveryRetryInterval)
	err := c.recoverOnActivityLocked(now)
	c.mu.Unlock()
	if err != nil || h.FrameCalls() != frames {
		t.Fatal("healthy power-settling check rewrote HID")
	}
	h.effect = usb.Effect{} // Firmware reset after the first key already recovered.
	c.mu.Lock()
	err = c.recoverOnActivityLocked(now.Add(recoveryRetryInterval))
	c.mu.Unlock()
	if err != nil || c.Status().Mode != "custom" || h.FrameCalls() != frames+1 {
		t.Fatal("delayed power reset did not recover")
	}
}

func TestPowerRecoveryRejectsUnknownMarkerWithoutWrites(t *testing.T) {
	h := &fakeHardware{connected: true}
	c := recoveryController(t, func() (Hardware, error) { return h, nil })
	h.effect = usb.Effect{0x33, 0x90, 33, 0, 0, 0}
	c.ObservePowerTransition()
	frames := h.FrameCalls()
	c.ObserveActivity("")
	if !c.recovery.Pending || c.recovery.LastError == "" || h.FrameCalls() != frames {
		t.Fatal("unknown marker was overwritten or reported successful")
	}
}

func TestReadFailureFromStatusRemainsRecoverableOnActivity(t *testing.T) {
	base := &fakeHardware{connected: true}
	original := &failNthReadHardware{fakeHardware: base, failAt: -1}
	replacement := &fakeHardware{connected: true}
	opens := 0
	c := recoveryController(t, func() (Hardware, error) {
		opens++
		if opens == 1 {
			return original, nil
		}
		return replacement, nil
	})
	original.failAt = original.reads + 1
	if status := c.Status(); status.Connected || !status.Recovery.Pending {
		t.Fatal("status did not retain recovery intent after HID failure")
	}
	c.ObserveActivity("A")
	if opens != 2 || c.Status().Mode != "custom" {
		t.Fatal("status failure prevented later activity recovery")
	}
}

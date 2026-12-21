package keyboard

import (
	"os"
	"path/filepath"
	"reflect"
	"testing"
	"time"

	"github.com/mechrevo/control-center/keyboardd/internal/keymap"
	"github.com/mechrevo/control-center/keyboardd/usb"
)

func modeController(t *testing.T) (*Controller, *fakeHardware) {
	t.Helper()
	h := &fakeHardware{connected: true, effect: usb.Effect{3, 4, 25, 5, 2, 0}}
	c := NewController(func() (Hardware, error) { return h, nil }, filepath.Join(t.TempDir(), "keyboard.json"))
	c.ConfigureLayout(&keymap.Layout{ByName: map[string]keymap.KeyInfo{
		"ROTATE": {LED: [2]int{5, 13}, Phys: [4]float64{100, 0, 10, 10}},
		"A":      {LED: [2]int{0, 0}, Phys: [4]float64{0, 30, 10, 10}},
	}})
	t.Cleanup(func() { _ = c.Close() })
	return c, h
}

func finishMode(t *testing.T, c *Controller) {
	t.Helper()
	c.mu.Lock()
	defer c.mu.Unlock()
	if err := c.finishModeEffectLocked(); err != nil {
		t.Fatal(err)
	}
}

func TestModeEffectTimerRestoresFirmwareWithoutSaving(t *testing.T) {
	c, h := modeController(t)
	h.effect[2] = 100
	want := h.effect
	status, err := c.PlayModeEffect("balanced")
	if err != nil || !status.ModeEffect.Active || h.effect != (usb.Effect{0x33, 0, 100, 0, 0, 0}) {
		t.Fatalf("start: %+v, %v", status, err)
	}
	deadline := time.Now().Add(3 * time.Second)
	for c.Status().ModeEffect.Active && time.Now().Before(deadline) {
		time.Sleep(10 * time.Millisecond)
	}
	if c.Status().ModeEffect.Active || h.effect != want || h.lastSave {
		t.Fatal("mode effect did not restore the previous firmware effect in RAM")
	}
	if _, err := os.Stat(c.configPath); !os.IsNotExist(err) {
		t.Fatal("transient effect saved configuration")
	}
}

func TestModeEffectReusesRippleAndPreservesPalette(t *testing.T) {
	c, h := modeController(t)
	if _, err := c.SetCustomRipple(CustomRippleParams{Speed: .05, Brightness: 33,
		Color: [3]byte{1, 2, 3}, Colors: [][3]byte{{1, 2, 3}, {4, 5, 6}}}); err != nil {
		t.Fatal(err)
	}
	before, _ := os.ReadFile(c.configPath)
	renderer, config := c.renderer, c.renderer.Config()
	if _, err := c.PlayModeEffect("office"); err != nil {
		t.Fatal(err)
	}
	c.ObserveActivity("ROTATE")
	finishMode(t, c)
	after, _ := os.ReadFile(c.configPath)
	if c.renderer != renderer || !reflect.DeepEqual(c.renderer.Config(), config) || string(before) != string(after) || h.lastSave {
		t.Fatal("overlay replaced the active ripple or its saved palette")
	}
}

func TestModeEffectOffIdleAndInvalidModesDoNotWrite(t *testing.T) {
	for _, scenario := range []string{"off", "idle", "invalid"} {
		t.Run(scenario, func(t *testing.T) {
			c, h := modeController(t)
			mode := "turbo"
			switch scenario {
			case "off":
				h.effect[2] = 0
			case "idle":
				enterIdleNow(t, c)
			case "invalid":
				mode = "raw"
			}
			effect, frames, writes := h.effect, h.FrameCalls(), h.setEffectCalls
			status, err := c.PlayModeEffect(mode)
			if (scenario == "invalid") != (err != nil) {
				t.Fatalf("error: %v", err)
			}
			if status.ModeEffect.Active || h.effect != effect || h.FrameCalls() != frames || h.setEffectCalls != writes {
				t.Fatal("effect woke a dark keyboard or accepted an unknown mode")
			}
		})
	}
}

func TestModeEffectExplicitChangeAndExternalChoiceWin(t *testing.T) {
	for _, external := range []bool{false, true} {
		c, h := modeController(t)
		if _, err := c.PlayModeEffect("turbo"); err != nil {
			t.Fatal(err)
		}
		if external {
			h.effect = usb.Effect{1, 2, 12, 1, 1, 0}
			want, writes := h.effect, h.setEffectCalls
			finishMode(t, c)
			if h.effect != want || h.setEffectCalls != writes {
				t.Fatal("overrode an external choice")
			}
		} else {
			if _, err := c.SetBrightness(0); err != nil {
				t.Fatal(err)
			}
			finishMode(t, c) // A delayed callback cannot revive the old effect.
			if h.effect[2] != 0 || c.modeEffect.Active {
				t.Fatal("explicit off was undone")
			}
		}
	}
}

func TestModeEffectRestoreFailureRetainsSnapshotForRetry(t *testing.T) {
	c, h := modeController(t)
	want := h.effect
	if _, err := c.PlayModeEffect("office"); err != nil {
		t.Fatal(err)
	}
	h.setFailures = 1
	c.mu.Lock()
	err := c.finishModeEffectLocked()
	retained := c.modeEffectSnapshot != nil
	c.mu.Unlock()
	if err == nil || !retained {
		t.Fatal("restore failure was hidden or snapshot discarded")
	}
	finishMode(t, c)
	if h.effect != want || c.modeEffectSnapshot != nil {
		t.Fatal("retry failed to restore firmware")
	}
}

func TestModeEffectIdleDuringAnimationRestoresOriginalOnWake(t *testing.T) {
	c, h := modeController(t)
	want := h.effect
	if _, err := c.PlayModeEffect("office"); err != nil {
		t.Fatal(err)
	}
	enterIdleNow(t, c)
	c.ObserveActivity("A")
	if h.effect != want || c.modeEffect.Active {
		t.Fatal("idle captured the transient animation")
	}
}

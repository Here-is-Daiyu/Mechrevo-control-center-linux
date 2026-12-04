package keyboard

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/mechrevo/control-center/keyboardd/internal/keymap"
	"github.com/mechrevo/control-center/keyboardd/usb"
)

func enterIdleNow(t *testing.T, controller *Controller) {
	t.Helper()
	controller.mu.Lock()
	controller.stopIdleTimerLocked()
	err := controller.enterIdleLocked()
	controller.mu.Unlock()
	if err != nil {
		t.Fatal(err)
	}
}

func TestFirmwareIdleTimerTurnsOffAndActivityRestoresWithoutSaving(t *testing.T) {
	hardware := &fakeHardware{
		connected: true,
		effect:    usb.Effect{0x03, 4, 25, 5, 2, 0},
	}
	controller := NewController(func() (Hardware, error) { return hardware, nil }, "")
	controller.SetInputMonitoring(2)
	if _, err := controller.SetIdleTimer(10); err != nil {
		t.Fatal(err)
	}
	enterIdleNow(t, controller)
	status := controller.Status()
	if !status.IdleTimer.Sleeping || status.IdleTimer.RestoreMode != "firmware" {
		t.Fatalf("sleep status = %+v", status.IdleTimer)
	}
	if hardware.turnOffCalls != 1 || hardware.effect != (usb.Effect{}) {
		t.Fatalf("off calls/effect = %d/%v", hardware.turnOffCalls, hardware.effect)
	}
	controller.ObserveActivity("")
	status = controller.Status()
	if status.IdleTimer.Sleeping || hardware.effect != (usb.Effect{0x03, 4, 25, 5, 2, 0}) {
		t.Fatalf("wake status/effect = %+v/%v", status.IdleTimer, hardware.effect)
	}
	if hardware.lastSave {
		t.Fatal("idle restore unexpectedly requested persistent HID save")
	}
	controller.Close()
}

func TestCustomRippleIdleTimerRestoresRendererAndPress(t *testing.T) {
	hardware := &fakeHardware{connected: true}
	controller := NewController(func() (Hardware, error) { return hardware, nil }, "")
	controller.ConfigureLayout(&keymap.Layout{ByName: map[string]keymap.KeyInfo{
		"A": {LED: [2]int{0, 0}, Phys: [4]float64{0, 0, 10, 10}},
	}})
	controller.SetInputMonitoring(1)
	_, err := controller.SetCustomRipple(CustomRippleParams{
		Speed: 0.05, Brightness: 25, Color: [3]byte{56, 189, 248},
		Decay: 0.92, Length: 12,
	})
	if err != nil {
		t.Fatal(err)
	}
	if _, err = controller.SetIdleTimer(10); err != nil {
		t.Fatal(err)
	}
	enterIdleNow(t, controller)
	status := controller.Status()
	if controller.renderer != nil || !status.IdleTimer.Sleeping {
		t.Fatal("custom renderer was not stopped for idle")
	}
	if hardware.effect != (usb.Effect{0x33, 0xf0, 25, 0, 0, 0}) {
		t.Fatalf("custom idle off marker = %v", hardware.effect)
	}
	if status.Mode != "custom" || status.Effect == nil || status.Effect.Name != "ripple" ||
		status.StateAuthority != "hid-get-effect-0x88-off-marker" ||
		status.IdleTimer.OffReadback != "33 f0 19 00 00 00" {
		t.Fatalf("custom idle status = %+v", status)
	}
	controller.ObserveActivity("A")
	time.Sleep(80 * time.Millisecond)
	status = controller.Status()
	if status.IdleTimer.Sleeping || status.Mode != "custom" || controller.renderer == nil {
		t.Fatalf("custom wake status = %+v", status)
	}
	if hardware.FrameCalls() == 0 {
		t.Fatal("wake key did not reach the restored ripple renderer")
	}
	controller.Close()
}

func TestIdleTimerRejectsInventedSecondsBeforePersistence(t *testing.T) {
	path := filepath.Join(t.TempDir(), "keyboard.json")
	hardware := &fakeHardware{connected: true, effect: usb.Effect{0x03, 4, 25, 5, 2, 0}}
	controller := NewController(func() (Hardware, error) { return hardware, nil }, path)
	if _, err := controller.SetIdleTimer(11); err == nil {
		t.Fatal("invented 11-second timeout was accepted")
	}
	if _, err := os.Stat(path); !os.IsNotExist(err) {
		t.Fatalf("invalid timeout persisted state: %v", err)
	}
	if hardware.turnOffCalls != 0 || hardware.setEffectCalls != 0 {
		t.Fatal("invalid timeout reached HID")
	}
}

func TestIdleTimerPersistenceFailureKeepsPreviousRuntimeState(t *testing.T) {
	root := t.TempDir()
	blockedParent := filepath.Join(root, "not-a-directory")
	if err := os.WriteFile(blockedParent, []byte("fixture"), 0o600); err != nil {
		t.Fatal(err)
	}
	hardware := &fakeHardware{
		connected: true, effect: usb.Effect{0x03, 4, 25, 5, 2, 0},
	}
	controller := NewController(func() (Hardware, error) { return hardware, nil }, "")
	controller.SetInputMonitoring(1)
	if _, err := controller.SetIdleTimer(10); err != nil {
		t.Fatal(err)
	}
	controller.configPath = filepath.Join(blockedParent, "keyboard.json")
	if _, err := controller.SetIdleTimer(20); err == nil ||
		!strings.Contains(err.Error(), "persist idle timeout") {
		t.Fatalf("persistence error = %v", err)
	}
	status := controller.Status().IdleTimer
	if status.ConfiguredSeconds != 10 {
		t.Fatalf("failed persistence published timeout %d, want 10", status.ConfiguredSeconds)
	}
	controller.mu.Lock()
	activeTimeout := controller.activeConfig.IdleTimeoutSeconds
	timerArmed := controller.idleTimer != nil
	controller.mu.Unlock()
	if activeTimeout != 10 || !timerArmed {
		t.Fatalf(
			"failed persistence left active timeout/timer = %d/%v, want 10/true",
			activeTimeout, timerArmed,
		)
	}
	controller.Close()
}

func TestIdleTimerPreparationFailureRearmsPreviousTimer(t *testing.T) {
	hardware := &fakeHardware{
		connected: true, effect: usb.Effect{0x03, 4, 25, 5, 2, 0},
	}
	controller := NewController(func() (Hardware, error) { return hardware, nil }, "")
	controller.SetInputMonitoring(1)
	if _, err := controller.SetIdleTimer(10); err != nil {
		t.Fatal(err)
	}
	controller.mu.Lock()
	controller.activeConfig = storedConfig{}
	hardware.effect = usb.Effect{0xff, 4, 25, 5, 2, 0}
	controller.mu.Unlock()
	if _, err := controller.SetIdleTimer(20); err == nil ||
		!strings.Contains(err.Error(), "cannot persist unknown firmware effect") {
		t.Fatalf("preparation error = %v", err)
	}
	controller.mu.Lock()
	activeTimeout := controller.idleTimeoutSeconds
	timerArmed := controller.idleTimer != nil
	controller.mu.Unlock()
	if activeTimeout != 10 || !timerArmed {
		t.Fatalf(
			"preparation failure left active timeout/timer = %d/%v, want 10/true",
			activeTimeout, timerArmed,
		)
	}
	controller.Close()
}

func TestIdleTimerFinalStatusFailureDoesNotCommitCandidate(t *testing.T) {
	path := filepath.Join(t.TempDir(), "keyboard.json")
	hardware := &failNthReadHardware{
		fakeHardware: &fakeHardware{
			connected: true, effect: usb.Effect{0x03, 4, 25, 5, 2, 0},
		},
		failAt: 2,
	}
	controller := NewController(func() (Hardware, error) {
		hardware.connected = true
		return hardware, nil
	}, path)
	controller.SetInputMonitoring(1)
	if _, err := controller.SetIdleTimer(10); err == nil ||
		!strings.Contains(err.Error(), "authoritative command status unavailable") {
		t.Fatalf("final status error = %v", err)
	}
	if _, err := os.Stat(path); !os.IsNotExist(err) {
		t.Fatalf("failed final status persisted candidate config: %v", err)
	}
	status := controller.Status().IdleTimer
	if status.ConfiguredSeconds != 0 {
		t.Fatalf("failed final status published timeout %d, want 0", status.ConfiguredSeconds)
	}
	controller.mu.Lock()
	activeTimeout := controller.activeConfig.IdleTimeoutSeconds
	timerArmed := controller.idleTimer != nil
	controller.mu.Unlock()
	if activeTimeout != 0 || timerArmed {
		t.Fatalf(
			"failed final status left active timeout/timer = %d/%v, want 0/false",
			activeTimeout, timerArmed,
		)
	}
	controller.Close()

	driftingHardware := &driftNthReadHardware{
		fakeHardware: &fakeHardware{
			connected: true, effect: usb.Effect{0x03, 4, 25, 5, 2, 0},
		},
		driftAt: 2,
		drift:   usb.Effect{0x01, 1, 10, 1, 1, 0},
	}
	driftPath := filepath.Join(t.TempDir(), "keyboard.json")
	driftingController := NewController(
		func() (Hardware, error) { return driftingHardware, nil },
		driftPath,
	)
	driftingController.SetInputMonitoring(1)
	if _, err := driftingController.SetIdleTimer(10); err == nil ||
		!strings.Contains(err.Error(), "authoritative command status mismatch") {
		t.Fatalf("idle final status drift error = %v", err)
	}
	if driftingHardware.reads != 2 || driftingHardware.setEffectCalls != 0 {
		t.Fatalf(
			"idle drift read/write calls = %d/%d, want 2/0",
			driftingHardware.reads, driftingHardware.setEffectCalls,
		)
	}
	if driftingHardware.effect != driftingHardware.drift {
		t.Fatalf(
			"idle drift was overwritten: got %v, want %v",
			driftingHardware.effect, driftingHardware.drift,
		)
	}
	if _, err := os.Stat(driftPath); !os.IsNotExist(err) {
		t.Fatalf("idle final status drift persisted candidate config: %v", err)
	}
	driftingController.mu.Lock()
	activeTimeout = driftingController.idleTimeoutSeconds
	timerArmed = driftingController.idleTimer != nil
	driftingController.mu.Unlock()
	if activeTimeout != 0 || timerArmed {
		t.Fatalf(
			"idle drift left active timeout/timer = %d/%v, want 0/false",
			activeTimeout, timerArmed,
		)
	}
	driftingController.Close()
}

func TestInputMonitorLossAndDaemonCloseCannotLeaveKeyboardOff(t *testing.T) {
	for _, action := range []string{"monitor-loss", "daemon-close"} {
		t.Run(action, func(t *testing.T) {
			hardware := &fakeHardware{
				connected: true, effect: usb.Effect{0x0e, 7, 40, 7, 1, 0},
			}
			controller := NewController(func() (Hardware, error) { return hardware, nil }, "")
			controller.SetInputMonitoring(1)
			if _, err := controller.SetIdleTimer(10); err != nil {
				t.Fatal(err)
			}
			enterIdleNow(t, controller)
			if action == "monitor-loss" {
				controller.SetInputMonitoring(0)
				if controller.Status().IdleTimer.Sleeping {
					t.Fatal("monitor loss left the keyboard asleep without a wake source")
				}
			} else {
				if err := controller.Close(); err != nil {
					t.Fatalf("clean daemon close failed: %v", err)
				}
			}
			if hardware.effect != (usb.Effect{0x0e, 7, 40, 7, 1, 0}) {
				t.Fatalf("restored effect = %v", hardware.effect)
			}
			if hardware.lastSave {
				t.Fatal("safety restore used persistent HID save")
			}
		})
	}
}

func TestIdleWakeReopensUSBDeviceAndRestoresSnapshot(t *testing.T) {
	original := &fakeHardware{
		connected: true, effect: usb.Effect{0x03, 4, 25, 5, 2, 0},
	}
	replacement := &fakeHardware{connected: true}
	opens := 0
	controller := NewController(func() (Hardware, error) {
		opens++
		if opens == 1 {
			return original, nil
		}
		return replacement, nil
	}, "")
	controller.SetInputMonitoring(1)
	if _, err := controller.SetIdleTimer(10); err != nil {
		t.Fatal(err)
	}
	enterIdleNow(t, controller)
	original.connected = false
	controller.ObserveActivity("")
	if opens < 2 || replacement.effect != (usb.Effect{0x03, 4, 25, 5, 2, 0}) {
		t.Fatalf("opens/replacement = %d/%v", opens, replacement.effect)
	}
	if controller.Status().IdleTimer.Sleeping {
		t.Fatal("USB reconnect restore remained in sleeping state")
	}
	controller.Close()
}

func TestIdleOffReadbackMismatchRollsBackImmediately(t *testing.T) {
	want := usb.Effect{0x03, 4, 25, 5, 2, 0}
	hardware := &fakeHardware{connected: true, effect: want, turnOffMismatch: true}
	controller := NewController(func() (Hardware, error) { return hardware, nil }, "")
	controller.mu.Lock()
	err := controller.enterIdleLocked()
	controller.mu.Unlock()
	if err == nil || !strings.Contains(err.Error(), "off read-back mismatch") {
		t.Fatalf("mismatch error = %v", err)
	}
	if hardware.effect != want || controller.idleSleeping {
		t.Fatalf("failed idle transition did not roll back: %v", hardware.effect)
	}
	if hardware.lastSave {
		t.Fatal("rollback unexpectedly used persistent HID save")
	}
}

func TestIdleFailureReportsRollbackFailure(t *testing.T) {
	hardware := &fakeHardware{
		connected:       true,
		effect:          usb.Effect{0x03, 4, 25, 5, 2, 0},
		turnOffFailures: 1,
		setFailures:     1,
	}
	controller := NewController(func() (Hardware, error) { return hardware, nil }, "")
	controller.mu.Lock()
	err := controller.enterIdleLocked()
	controller.mu.Unlock()
	if err == nil || !strings.Contains(err.Error(), "HID TurnOff failed") ||
		!strings.Contains(err.Error(), "restore pre-idle keyboard state failed") {
		t.Fatalf("combined idle/rollback error = %v", err)
	}
	if hardware.turnOffCalls != 1 || hardware.setEffectCalls != 1 {
		t.Fatalf(
			"turn-off/restore calls = %d/%d, want 1/1",
			hardware.turnOffCalls, hardware.setEffectCalls,
		)
	}

	commandHardware := &fakeHardware{
		connected: true,
		effect:    usb.Effect{0x03, 4, 25, 5, 2, 0},
	}
	commandController := NewController(
		func() (Hardware, error) { return commandHardware, nil }, "",
	)
	commandController.SetInputMonitoring(1)
	if _, err := commandController.SetIdleTimer(10); err != nil {
		t.Fatal(err)
	}
	enterIdleNow(t, commandController)
	commandHardware.setFailures = 1
	_, err = commandController.SetFirmwareEffect(FirmwareParams{
		Name: "aurora", Speed: 7, Brightness: 40,
		Color: "purple", Direction: "right",
	})
	if err == nil || !strings.Contains(err.Error(), "restore keyboard from idle") ||
		!IsCommandOutcomeUnknown(err) {
		t.Fatalf("idle wake command error = %v", err)
	}

	shutdownHardware := &fakeHardware{
		connected: true,
		effect:    usb.Effect{0x03, 4, 25, 5, 2, 0},
	}
	shutdownController := NewController(
		func() (Hardware, error) { return shutdownHardware, nil }, "",
	)
	shutdownController.SetInputMonitoring(1)
	if _, err := shutdownController.SetIdleTimer(10); err != nil {
		t.Fatal(err)
	}
	enterIdleNow(t, shutdownController)
	shutdownHardware.setFailures = 1
	firstCloseError := shutdownController.Close()
	if firstCloseError == nil ||
		!strings.Contains(firstCloseError.Error(), "daemon shutdown restore failed") {
		t.Fatalf("shutdown restore error = %v", firstCloseError)
	}
	if secondCloseError := shutdownController.Close(); secondCloseError == nil || secondCloseError.Error() != firstCloseError.Error() {
		t.Fatalf(
			"repeated close error = %v, want %v",
			secondCloseError, firstCloseError,
		)
	}
}

func TestIdleTimerPersistsAcrossDaemonRestartWithoutArmingUntilInputExists(t *testing.T) {
	path := filepath.Join(t.TempDir(), "keyboard.json")
	firstHardware := &fakeHardware{
		connected: true, effect: usb.Effect{0x03, 4, 25, 5, 2, 0},
	}
	first := NewController(func() (Hardware, error) { return firstHardware, nil }, path)
	if _, err := first.SetIdleTimer(10); err != nil {
		t.Fatal(err)
	}
	first.Close()
	secondHardware := &fakeHardware{connected: true}
	second := NewController(func() (Hardware, error) { return secondHardware, nil }, path)
	if err := second.Restore(); err != nil {
		t.Fatal(err)
	}
	status := second.Status().IdleTimer
	if status.ConfiguredSeconds != 10 || status.InputMonitoring || status.Sleeping {
		t.Fatalf("restart idle status = %+v", status)
	}
	if secondHardware.effect != (usb.Effect{0x03, 4, 25, 5, 2, 0}) {
		t.Fatalf("restart effect = %v", secondHardware.effect)
	}
	second.Close()
}

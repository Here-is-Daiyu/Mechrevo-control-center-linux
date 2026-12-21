package keyboard

import (
	"errors"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/mechrevo/control-center/keyboardd/internal/keymap"
	"github.com/mechrevo/control-center/keyboardd/usb"
)

type fakeHardware struct {
	mu               sync.Mutex
	effect           usb.Effect
	connected        bool
	readbackMismatch bool
	turnOffMismatch  bool
	turnOffFailures  int
	setFailures      int
	setMismatchCount int
	brightnessMisses int
	frameFailures    int
	setEffectCalls   int
	lastEffectID     byte
	lastSave         bool
	brightnessCalls  int
	turnOffCalls     int
	frameCalls       int
	userModeCalls    int
}

type blockingStatusHardware struct {
	*fakeHardware
	entered chan struct{}
	release chan struct{}
}

type failNthReadHardware struct {
	*fakeHardware
	reads  int
	failAt int
}

type driftNthReadHardware struct {
	*fakeHardware
	reads   int
	driftAt int
	drift   usb.Effect
}

func (f *failNthReadHardware) GetEffect() (usb.Effect, error) {
	f.reads++
	if f.reads == f.failAt {
		return usb.Effect{}, errors.New("fixture final read failed")
	}
	return f.fakeHardware.GetEffect()
}

func (f *driftNthReadHardware) GetEffect() (usb.Effect, error) {
	f.reads++
	if f.reads == f.driftAt {
		f.fakeHardware.effect = f.drift
	}
	return f.fakeHardware.GetEffect()
}

func (f *blockingStatusHardware) GetEffect() (usb.Effect, error) {
	close(f.entered)
	<-f.release
	return f.fakeHardware.GetEffect()
}

func (f *fakeHardware) SupportsWelcome() bool                { return false }
func (f *fakeHardware) WriteWelcome(usb.WelcomeEffect) error { return errors.New("unsupported") }
func (f *fakeHardware) IsConnected() bool                    { return f.connected }
func (f *fakeHardware) GetFWVersion() (string, error)        { return "34.3.0.0", nil }
func (f *fakeHardware) GetEffect() (usb.Effect, error)       { return f.effect, nil }
func (f *fakeHardware) SetEffect(_ byte, effectID, speed, brightness, color, direction byte, save bool) error {
	f.setEffectCalls++
	f.lastEffectID = effectID
	f.lastSave = save
	if f.setFailures > 0 {
		f.setFailures--
		return errors.New("fixture set effect failed")
	}
	if f.setMismatchCount > 0 {
		f.setMismatchCount--
		return nil
	}
	if !f.readbackMismatch {
		f.effect = usb.Effect{effectID, speed, brightness, color, direction, 0}
	}
	return nil
}

func TestOriginalFirmwareEffectIDsAndAliasesStayNonPersistent(t *testing.T) {
	tests := []struct {
		name     string
		wantName string
		wantID   byte
	}{
		{name: "single", wantName: "single", wantID: 0x01},
		{name: "reactive", wantName: "reactive", wantID: 0x04},
		{name: "random", wantName: "reactive", wantID: 0x04},
		{name: "spark", wantName: "spark", wantID: 0x11},
		{name: "fireworks", wantName: "spark", wantID: 0x11},
		{name: "gaming", wantName: "gaming", wantID: 0x15},
	}
	for _, test := range tests {
		t.Run(test.name, func(t *testing.T) {
			hardware := &fakeHardware{connected: true}
			controller := NewController(func() (Hardware, error) { return hardware, nil }, "")
			status, err := controller.SetFirmwareEffect(FirmwareParams{
				Name: test.name, Speed: 5, Brightness: 25,
				Color: "blue", Direction: "none",
			})
			if err != nil {
				t.Fatal(err)
			}
			if hardware.lastEffectID != test.wantID || hardware.lastSave {
				t.Fatalf("write id/save = 0x%02x/%v, want 0x%02x/false",
					hardware.lastEffectID, hardware.lastSave, test.wantID)
			}
			if status.Effect == nil || status.Effect.Name != test.wantName || status.Effect.ID != int(test.wantID) {
				t.Fatalf("status = %+v", status.Effect)
			}
		})
	}
}
func (f *fakeHardware) SetBrightness(level byte) error {
	f.brightnessCalls++
	if f.brightnessMisses > 0 {
		f.brightnessMisses--
		return nil
	}
	if !f.readbackMismatch {
		f.effect[2] = level
	}
	return nil
}
func (f *fakeHardware) TurnOff() error {
	f.turnOffCalls++
	if f.turnOffFailures > 0 {
		f.turnOffFailures--
		return errors.New("fixture turn off failed")
	}
	if !f.readbackMismatch && !f.turnOffMismatch {
		if f.effect[0] == 0x33 {
			f.effect[1] = 0xf0
		} else {
			f.effect = usb.Effect{}
		}
	}
	return nil
}
func (f *fakeHardware) EnableUserMode(brightness byte) error {
	f.userModeCalls++
	f.effect = usb.Effect{0x33, 0, brightness, 0, 0, 0}
	return nil
}
func (f *fakeHardware) CommitFrame(_ usb.Frame, _ usb.CommitOptions) error {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.frameCalls++
	if f.frameFailures > 0 {
		f.frameFailures--
		return errors.New("fixture frame commit failed")
	}
	return nil
}
func (f *fakeHardware) FrameCalls() int {
	f.mu.Lock()
	defer f.mu.Unlock()
	return f.frameCalls
}
func (f *fakeHardware) Close() { f.connected = false }

func TestStatusUsesAuthoritativeHIDReadback(t *testing.T) {
	hardware := &fakeHardware{
		connected: true,
		effect:    usb.Effect{0x03, 4, 25, 5, 0x12, 0},
	}
	controller := NewController(func() (Hardware, error) { return hardware, nil }, "")
	status := controller.Status()
	if !status.Connected || !status.HIDEffectReadback || !status.Writable {
		t.Fatalf("unexpected status: %+v", status)
	}
	if status.StateAuthority != "hid-get-effect-0x88" {
		t.Fatalf("authority = %q", status.StateAuthority)
	}
	if status.Effect == nil || status.Effect.Name != "wave" || status.Effect.Brightness != 25 {
		t.Fatalf("effect = %+v", status.Effect)
	}
	if !status.Effect.Reactive || status.Effect.Direction != "left" {
		t.Fatalf("direction decode = %+v", status.Effect)
	}
}

func TestClosedControllerCannotReopenHardware(t *testing.T) {
	opens := 0
	controller := NewController(func() (Hardware, error) {
		opens++
		return &fakeHardware{connected: true}, nil
	}, "")
	controller.Close()
	controller.Close()
	controller.SetInputMonitoring(1)
	controller.ObserveActivity("A")

	status := controller.Status()
	if status.Connected || !strings.Contains(status.LastError, "controller is closed") {
		t.Fatalf("closed status = %+v", status)
	}
	_, err := controller.SetFirmwareEffect(FirmwareParams{
		Name: "wave", Speed: 4, Brightness: 25,
		Color: "blue", Direction: "left",
	})
	if err == nil || !strings.Contains(err.Error(), "controller is closed") {
		t.Fatalf("post-close command error = %v", err)
	}
	if _, err = controller.SetIdleTimer(10); err == nil {
		t.Fatal("post-close idle timer was accepted")
	}
	if opens != 0 {
		t.Fatalf("closed controller reopened hardware %d times", opens)
	}
}

func TestCloseWaitsForInFlightStatusAndThenPreventsReopen(t *testing.T) {
	hardware := &blockingStatusHardware{
		fakeHardware: &fakeHardware{
			connected: true,
			effect:    usb.Effect{0x03, 4, 25, 5, 0x02, 0},
		},
		entered: make(chan struct{}),
		release: make(chan struct{}),
	}
	opens := 0
	controller := NewController(func() (Hardware, error) {
		opens++
		return hardware, nil
	}, "")
	statusDone := make(chan Status, 1)
	go func() { statusDone <- controller.Status() }()
	select {
	case <-hardware.entered:
	case <-time.After(time.Second):
		t.Fatal("status did not reach HID read-back")
	}

	closed := make(chan struct{})
	go func() {
		controller.Close()
		close(closed)
	}()
	select {
	case <-closed:
		t.Fatal("controller closed before the in-flight status completed")
	case <-time.After(25 * time.Millisecond):
	}
	close(hardware.release)
	select {
	case status := <-statusDone:
		if !status.Connected {
			t.Fatalf("in-flight status = %+v", status)
		}
	case <-time.After(time.Second):
		t.Fatal("in-flight status did not complete")
	}
	select {
	case <-closed:
	case <-time.After(time.Second):
		t.Fatal("controller close did not complete")
	}

	status := controller.Status()
	if status.Connected || !strings.Contains(status.LastError, "controller is closed") {
		t.Fatalf("post-close status = %+v", status)
	}
	if opens != 1 {
		t.Fatalf("hardware opened %d times, want 1", opens)
	}
}

func TestSetFirmwareEffectValidatesAndPersistsAfterReadback(t *testing.T) {
	hardware := &fakeHardware{connected: true}
	path := filepath.Join(t.TempDir(), "keyboard.json")
	controller := NewController(func() (Hardware, error) { return hardware, nil }, path)
	defer controller.Close()
	params := FirmwareParams{
		Name: "aurora", Speed: 7, Brightness: 40,
		Color: "purple", Direction: "right", Reactive: true,
	}
	status, err := controller.SetFirmwareEffect(params)
	if err != nil {
		t.Fatal(err)
	}
	if hardware.setEffectCalls != 1 || status.Effect == nil || status.Effect.Name != "aurora" {
		t.Fatalf("write/status mismatch: calls=%d status=%+v", hardware.setEffectCalls, status)
	}
	controller.SetInputMonitoring(1)
	if _, err := controller.SetIdleTimer(10); err != nil {
		t.Fatal(err)
	}
	beforeRestore, err := os.Stat(path)
	if err != nil {
		t.Fatal(err)
	}
	restoredHardware := &fakeHardware{connected: true}
	restored := NewController(func() (Hardware, error) { return restoredHardware, nil }, path)
	defer restored.Close()
	restored.SetInputMonitoring(1)
	if err := restored.Restore(); err != nil {
		t.Fatal(err)
	}
	afterRestore, err := os.Stat(path)
	if err != nil {
		t.Fatal(err)
	}
	if !os.SameFile(beforeRestore, afterRestore) {
		t.Fatal("restore unnecessarily replaced its source config file")
	}
	if restoredHardware.setEffectCalls != 1 || restoredHardware.effect != hardware.effect {
		t.Fatalf("restored effect = %v, want %v", restoredHardware.effect, hardware.effect)
	}
	restored.mu.Lock()
	restoredTimeout := restored.idleTimeoutSeconds
	restoredActive := restored.activeConfig
	restoredTimerArmed := restored.idleTimer != nil
	restored.mu.Unlock()
	if restoredTimeout != 10 ||
		restoredActive.IdleTimeoutSeconds != 10 ||
		restoredActive.Firmware == nil ||
		restoredActive.Firmware.Name != "aurora" ||
		!restoredTimerArmed {
		t.Fatalf(
			"successful restore state = timeout %d, active %+v, timer %v",
			restoredTimeout, restoredActive, restoredTimerArmed,
		)
	}

	invalidPath := filepath.Join(t.TempDir(), "keyboard.json")
	invalidHardware := &fakeHardware{
		connected: true,
		effect:    usb.Effect{0x03, 4, 25, 5, 2, 0},
	}
	invalidController := NewController(
		func() (Hardware, error) { return invalidHardware, nil },
		invalidPath,
	)
	defer invalidController.Close()
	invalidController.SetInputMonitoring(1)
	if _, err := invalidController.SetFirmwareEffect(FirmwareParams{
		Name: "wave", Speed: 4, Brightness: 25,
		Color: "blue", Direction: "left",
	}); err != nil {
		t.Fatal(err)
	}
	if _, err := invalidController.SetIdleTimer(10); err != nil {
		t.Fatal(err)
	}
	invalidConfigs := []struct {
		body string
		want string
	}{
		{
			body: `{"schema_version":1,"mode":"invented","idle_timeout_seconds":20}`,
			want: `unsupported keyboard mode "invented"`,
		},
		{
			body: `{"schema_version":1,"mode":"firmware","firmware":{"name":"wave","speed":4,"brightness":101,"color":"blue","direction":"left","reactive":false},"idle_timeout_seconds":20}`,
			want: "brightness must be between 0 and 100",
		},
	}
	for _, invalid := range invalidConfigs {
		invalidController.mu.Lock()
		previousTimer := invalidController.idleTimer
		previousGeneration := invalidController.idleGeneration
		previousActivity := invalidController.idleLastActivity
		invalidController.mu.Unlock()
		previousWrites := invalidHardware.setEffectCalls
		if err := os.WriteFile(invalidPath, []byte(invalid.body), 0o600); err != nil {
			t.Fatal(err)
		}
		err := invalidController.Restore()
		if err == nil || !strings.Contains(err.Error(), invalid.want) {
			t.Fatalf("invalid restore error = %v, want %q", err, invalid.want)
		}
		invalidController.mu.Lock()
		unchanged := invalidController.idleTimeoutSeconds == 10 &&
			invalidController.activeConfig.IdleTimeoutSeconds == 10 &&
			invalidController.activeConfig.Firmware != nil &&
			invalidController.activeConfig.Firmware.Name == "wave" &&
			invalidController.idleTimer == previousTimer &&
			invalidController.idleGeneration == previousGeneration &&
			invalidController.idleLastActivity == previousActivity
		invalidController.mu.Unlock()
		if !unchanged || invalidHardware.setEffectCalls != previousWrites {
			t.Fatalf(
				"invalid restore changed runtime/writes: unchanged=%v writes=%d/%d",
				unchanged, invalidHardware.setEffectCalls, previousWrites,
			)
		}
	}

	failurePath := filepath.Join(t.TempDir(), "keyboard.json")
	failureHardware := &fakeHardware{
		connected: true,
		effect:    usb.Effect{0x03, 4, 25, 5, 2, 0},
	}
	failureController := NewController(
		func() (Hardware, error) { return failureHardware, nil },
		failurePath,
	)
	defer failureController.Close()
	failureController.SetInputMonitoring(1)
	if _, err := failureController.SetFirmwareEffect(FirmwareParams{
		Name: "wave", Speed: 4, Brightness: 25,
		Color: "blue", Direction: "left",
	}); err != nil {
		t.Fatal(err)
	}
	if _, err := failureController.SetIdleTimer(10); err != nil {
		t.Fatal(err)
	}
	failureConfig := `{"schema_version":1,"mode":"firmware","firmware":{"name":"aurora","speed":7,"brightness":40,"color":"purple","direction":"right","reactive":false},"idle_timeout_seconds":20}`
	if err := os.WriteFile(failurePath, []byte(failureConfig), 0o600); err != nil {
		t.Fatal(err)
	}
	previousWrites := failureHardware.setEffectCalls
	failureHardware.setFailures = 1
	if err := failureController.Restore(); err == nil ||
		!strings.Contains(err.Error(), "HID SetEffect failed") {
		t.Fatalf("failed restore error = %v", err)
	}
	if failureHardware.effect != (usb.Effect{0x03, 4, 25, 5, 2, 0}) ||
		failureHardware.setEffectCalls != previousWrites+2 {
		t.Fatalf(
			"failed restore effect/writes = %v/%d, want wave/%d",
			failureHardware.effect, failureHardware.setEffectCalls, previousWrites+2,
		)
	}
	failureController.mu.Lock()
	failureTimeout := failureController.idleTimeoutSeconds
	failureActive := failureController.activeConfig
	failureTimerArmed := failureController.idleTimer != nil
	failureController.mu.Unlock()
	if failureTimeout != 10 ||
		failureActive.IdleTimeoutSeconds != 10 ||
		failureActive.Firmware == nil ||
		failureActive.Firmware.Name != "wave" ||
		!failureTimerArmed {
		t.Fatalf(
			"failed restore state = timeout %d, active %+v, timer %v",
			failureTimeout,
			failureActive,
			failureTimerArmed,
		)
	}

	sleepPath := filepath.Join(t.TempDir(), "keyboard.json")
	sleepHardware := &fakeHardware{
		connected: true,
		effect:    usb.Effect{0x03, 4, 25, 5, 2, 0},
	}
	sleepController := NewController(
		func() (Hardware, error) { return sleepHardware, nil },
		sleepPath,
	)
	defer sleepController.Close()
	sleepController.SetInputMonitoring(1)
	if _, err := sleepController.SetFirmwareEffect(FirmwareParams{
		Name: "wave", Speed: 4, Brightness: 25,
		Color: "blue", Direction: "left",
	}); err != nil {
		t.Fatal(err)
	}
	if _, err := sleepController.SetIdleTimer(10); err != nil {
		t.Fatal(err)
	}
	enterIdleNow(t, sleepController)
	if err := os.WriteFile(sleepPath, []byte(failureConfig), 0o600); err != nil {
		t.Fatal(err)
	}
	previousWrites = sleepHardware.setEffectCalls
	if err := sleepController.Restore(); err == nil ||
		!strings.Contains(err.Error(), "idle sleep is active") {
		t.Fatalf("sleeping restore error = %v", err)
	}
	sleepController.mu.Lock()
	stillSleeping := sleepController.idleSleeping &&
		sleepController.idleSnapshot != nil &&
		sleepController.idleTimeoutSeconds == 10 &&
		sleepController.activeConfig.IdleTimeoutSeconds == 10
	sleepController.mu.Unlock()
	if !stillSleeping || sleepHardware.setEffectCalls != previousWrites {
		t.Fatalf(
			"sleeping restore changed state/writes: sleeping=%v writes=%d/%d",
			stillSleeping, sleepHardware.setEffectCalls, previousWrites,
		)
	}
}

func TestCommandRejectsUnavailableFinalAuthoritativeStatus(t *testing.T) {
	hardware := &failNthReadHardware{
		fakeHardware: &fakeHardware{connected: true},
		failAt:       3,
	}
	opens := 0
	configPath := filepath.Join(t.TempDir(), "keyboard.json")
	controller := NewController(func() (Hardware, error) {
		opens++
		hardware.connected = true
		return hardware, nil
	}, configPath)
	_, err := controller.SetFirmwareEffect(FirmwareParams{
		Name: "wave", Speed: 5, Brightness: 25,
		Color: "blue", Direction: "left",
	})
	if err == nil || !strings.Contains(err.Error(), "authoritative command status unavailable") {
		t.Fatalf("final read-back error = %v", err)
	}
	if hardware.setEffectCalls != 2 || hardware.reads != 4 || opens != 2 {
		t.Fatalf(
			"write/read/open calls = %d/%d/%d, want 2/4/2",
			hardware.setEffectCalls, hardware.reads, opens,
		)
	}
	if hardware.effect != (usb.Effect{}) {
		t.Fatalf("failed final status left target effect active: %v", hardware.effect)
	}
	if _, statError := os.Stat(configPath); !errors.Is(statError, os.ErrNotExist) {
		t.Fatalf("failed final status persisted target config: %v", statError)
	}

	driftingHardware := &driftNthReadHardware{
		fakeHardware: &fakeHardware{connected: true},
		driftAt:      3,
		drift:        usb.Effect{0x01, 1, 10, 1, 1, 0},
	}
	driftPath := filepath.Join(t.TempDir(), "keyboard.json")
	driftingController := NewController(
		func() (Hardware, error) { return driftingHardware, nil },
		driftPath,
	)
	_, err = driftingController.SetFirmwareEffect(FirmwareParams{
		Name: "wave", Speed: 5, Brightness: 25,
		Color: "blue", Direction: "left",
	})
	if err == nil || !strings.Contains(err.Error(), "authoritative command status mismatch") {
		t.Fatalf("final read-back drift error = %v", err)
	}
	if driftingHardware.setEffectCalls != 2 || driftingHardware.reads != 4 {
		t.Fatalf(
			"drift write/read calls = %d/%d, want 2/4",
			driftingHardware.setEffectCalls, driftingHardware.reads,
		)
	}
	if driftingHardware.effect != (usb.Effect{}) {
		t.Fatalf("final read-back drift left target effect active: %v", driftingHardware.effect)
	}
	if _, statError := os.Stat(driftPath); !errors.Is(statError, os.ErrNotExist) {
		t.Fatalf("final read-back drift persisted target config: %v", statError)
	}
}

func TestFirmwareReadbackMismatchRestoresPreviousFirmwareState(t *testing.T) {
	before := usb.Effect{0x03, 4, 25, 5, 2, 0}
	hardware := &fakeHardware{
		connected: true, effect: before, setMismatchCount: 1,
	}
	controller := NewController(func() (Hardware, error) { return hardware, nil }, "")
	_, err := controller.SetFirmwareEffect(FirmwareParams{
		Name: "aurora", Speed: 7, Brightness: 40,
		Color: "purple", Direction: "right",
	})
	if err == nil || !strings.Contains(err.Error(), "read-back mismatch") {
		t.Fatalf("firmware mismatch error = %v", err)
	}
	if hardware.effect != before || hardware.setEffectCalls != 2 {
		t.Fatalf(
			"restored effect/calls = %v/%d, want %v/2",
			hardware.effect, hardware.setEffectCalls, before,
		)
	}
	status := controller.Status()
	if status.Mode != "firmware" || status.Effect == nil || status.Effect.Name != "wave" {
		t.Fatalf("restored firmware status = %+v", status)
	}
}

func TestFirmwareFailureRestoresPreviousCustomRenderer(t *testing.T) {
	hardware := &fakeHardware{connected: true}
	controller := NewController(func() (Hardware, error) { return hardware, nil }, "")
	controller.ConfigureLayout(&keymap.Layout{ByName: map[string]keymap.KeyInfo{
		"A": {LED: [2]int{0, 0}, Phys: [4]float64{0, 0, 10, 10}},
	}})
	custom := CustomRippleParams{
		Speed: 0.05, Brightness: 25, Color: [3]byte{56, 189, 248},
		Decay: 0.92, Length: 12,
	}
	if _, err := controller.SetCustomRipple(custom); err != nil {
		t.Fatal(err)
	}
	hardware.setMismatchCount = 1
	_, err := controller.SetFirmwareEffect(FirmwareParams{
		Name: "wave", Speed: 5, Brightness: 30,
		Color: "blue", Direction: "left",
	})
	if err == nil || !strings.Contains(err.Error(), "read-back mismatch") {
		t.Fatalf("firmware mismatch error = %v", err)
	}
	status := controller.Status()
	if status.Mode != "custom" || status.CustomRipple == nil ||
		status.CustomRipple.Brightness != custom.Brightness || controller.renderer == nil {
		t.Fatalf("restored custom status = %+v", status)
	}
	controller.Close()
}

func TestCustomStartFailureRestoresPreviousFirmwareState(t *testing.T) {
	before := usb.Effect{0x03, 4, 25, 5, 2, 0}
	hardware := &fakeHardware{
		connected: true, effect: before, frameFailures: 1,
	}
	controller := NewController(func() (Hardware, error) { return hardware, nil }, "")
	controller.ConfigureLayout(&keymap.Layout{ByName: map[string]keymap.KeyInfo{
		"A": {LED: [2]int{0, 0}, Phys: [4]float64{0, 0, 10, 10}},
	}})
	_, err := controller.SetCustomRipple(CustomRippleParams{
		Speed: 0.05, Brightness: 25, Color: [3]byte{56, 189, 248},
		Decay: 0.92, Length: 12,
	})
	if err == nil || !strings.Contains(err.Error(), "frame commit failed") {
		t.Fatalf("custom start error = %v", err)
	}
	if hardware.effect != before || hardware.setEffectCalls != 1 || controller.renderer != nil {
		t.Fatalf(
			"restored effect/calls/renderer = %v/%d/%v",
			hardware.effect, hardware.setEffectCalls, controller.renderer,
		)
	}
}

func TestBrightnessMismatchRestoresPreviousEffect(t *testing.T) {
	before := usb.Effect{0x0e, 7, 80, 7, 1, 0}
	hardware := &fakeHardware{
		connected: true, effect: before, brightnessMisses: 1,
	}
	controller := NewController(func() (Hardware, error) { return hardware, nil }, "")
	_, err := controller.SetBrightness(100)
	if err == nil || !strings.Contains(err.Error(), "read-back mismatch") {
		t.Fatalf("brightness mismatch error = %v", err)
	}
	if IsCommandOutcomeUnknown(err) {
		t.Fatalf("successful rollback was marked as unknown: %v", err)
	}
	if hardware.effect != before || hardware.brightnessCalls != 1 ||
		hardware.setEffectCalls != 1 {
		t.Fatalf(
			"restored effect/brightness/effect calls = %v/%d/%d",
			hardware.effect, hardware.brightnessCalls, hardware.setEffectCalls,
		)
	}
}

func TestRollbackFailureIsReportedWithOriginalCommandError(t *testing.T) {
	before := usb.Effect{0x03, 4, 25, 5, 2, 0}
	hardware := &fakeHardware{
		connected: true, effect: before, setFailures: 2,
	}
	controller := NewController(func() (Hardware, error) { return hardware, nil }, "")
	_, err := controller.SetFirmwareEffect(FirmwareParams{
		Name: "aurora", Speed: 7, Brightness: 40,
		Color: "purple", Direction: "right",
	})
	if err == nil || !strings.Contains(err.Error(), "HID SetEffect failed") ||
		!strings.Contains(err.Error(), "restore previous keyboard state failed") {
		t.Fatalf("combined command/rollback error = %v", err)
	}
	if !IsCommandOutcomeUnknown(err) {
		t.Fatalf("rollback failure was not marked as unknown: %v", err)
	}
	if hardware.setEffectCalls != 2 {
		t.Fatalf("set effect calls = %d, want target + rollback", hardware.setEffectCalls)
	}
	if !strings.Contains(controller.lastError, "restore previous keyboard state failed") {
		t.Fatalf("controller last error = %q", controller.lastError)
	}
}

func TestPersistenceFailureRemainsVisibleInSuccessfulStatus(t *testing.T) {
	root := t.TempDir()
	blockedParent := filepath.Join(root, "not-a-directory")
	if err := os.WriteFile(blockedParent, []byte("fixture"), 0o600); err != nil {
		t.Fatal(err)
	}
	hardware := &fakeHardware{connected: true}
	controller := NewController(
		func() (Hardware, error) { return hardware, nil },
		filepath.Join(blockedParent, "keyboard.json"),
	)
	status, err := controller.SetFirmwareEffect(FirmwareParams{
		Name: "wave", Speed: 5, Brightness: 25,
		Color: "blue", Direction: "left",
	})
	if err != nil {
		t.Fatal(err)
	}
	if !status.Connected || !status.HIDEffectReadback ||
		!strings.Contains(status.LastError, "config persistence failed") {
		t.Fatalf("successful status did not retain persistence failure: %+v", status)
	}
	if !strings.Contains(controller.lastError, "config persistence failed") {
		t.Fatalf("controller last error = %q", controller.lastError)
	}
}

func TestWritesRejectInvalidInputAndReadbackMismatch(t *testing.T) {
	hardware := &fakeHardware{connected: true, readbackMismatch: true}
	controller := NewController(func() (Hardware, error) { return hardware, nil }, "")
	_, err := controller.SetFirmwareEffect(FirmwareParams{
		Name: "wave", Speed: 11, Brightness: 25,
		Color: "blue", Direction: "left",
	})
	if err == nil || hardware.setEffectCalls != 0 {
		t.Fatalf("invalid speed was not rejected before write: %v", err)
	}
	_, err = controller.SetFirmwareEffect(FirmwareParams{
		Name: "wave", Speed: 5, Brightness: 25,
		Color: "blue", Direction: "left",
	})
	if err == nil {
		t.Fatal("expected effect readback mismatch")
	}
	_, err = controller.SetBrightness(30)
	if err == nil {
		t.Fatal("expected brightness readback mismatch")
	}
}

func TestUnavailableHardwareIsStructured(t *testing.T) {
	controller := NewController(func() (Hardware, error) {
		return nil, errors.New("fixture device absent")
	}, "")
	status := controller.Status()
	if !status.Available || status.Connected || status.HIDEffectReadback {
		t.Fatalf("unexpected unavailable status: %+v", status)
	}
	if status.LastError != "fixture device absent" {
		t.Fatalf("last error = %q", status.LastError)
	}
}

func TestLegacyCustomRippleMigratesWithoutFirmwareFallback(t *testing.T) {
	hardware := &fakeHardware{connected: true}
	statePath := filepath.Join(t.TempDir(), "state", "keyboard.json")
	legacyPath := filepath.Join(t.TempDir(), "config.json")
	legacy := `{
  "active_mode":"custom",
  "custom":{
    "type":"ripple","speed":0.05,"brightness":25,
    "color":[56,189,248],"colors":[[56,189,248],[34,197,94]],
    "decay":0.92,"length":12
  },
  "firmware":{"name":"wave","speed":5,"brightness":25,"color":"blue","direction":"right","reactive":false}
}`
	if err := os.WriteFile(legacyPath, []byte(legacy), 0o600); err != nil {
		t.Fatal(err)
	}
	controller := NewController(func() (Hardware, error) { return hardware, nil }, statePath)
	controller.ConfigureLayout(&keymap.Layout{ByName: map[string]keymap.KeyInfo{
		"A": {LED: [2]int{0, 0}, Phys: [4]float64{0, 0, 10, 10}},
		"B": {LED: [2]int{0, 1}, Phys: [4]float64{12, 0, 10, 10}},
	}})
	defer controller.Close()
	if err := controller.RestoreWithLegacy(legacyPath); err != nil {
		t.Fatal(err)
	}
	status := controller.Status()
	if status.Mode != "custom" || status.Effect == nil || status.Effect.Name != "ripple" {
		t.Fatalf("migrated status = %+v", status)
	}
	if status.StateAuthority != "software-ripple+hid-user-mode-0x88" {
		t.Fatalf("authority = %q", status.StateAuthority)
	}
	if hardware.setEffectCalls != 0 {
		t.Fatalf("legacy migration unexpectedly restored firmware effect")
	}
	controller.PressPhysicalKey("A")
	time.Sleep(80 * time.Millisecond)
	if hardware.FrameCalls() < 2 {
		t.Fatalf("ripple did not commit a key frame: calls=%d", hardware.FrameCalls())
	}
	body, err := os.ReadFile(statePath)
	if err != nil {
		t.Fatal(err)
	}
	if string(body) == "" || !containsAll(string(body), `"mode": "custom"`, `"custom_ripple"`) {
		t.Fatalf("migrated config = %s", body)
	}
}

func TestLegacyFirmwareMigratesWithAuthoritativeReadback(t *testing.T) {
	hardware := &fakeHardware{connected: true}
	statePath := filepath.Join(t.TempDir(), "state", "keyboard.json")
	legacyPath := filepath.Join(t.TempDir(), "config.json")
	legacy := `{
  "active_mode":"firmware",
  "firmware":{"name":"aurora","speed":7,"brightness":40,"color":"purple","direction":"left","reactive":true}
}`
	if err := os.WriteFile(legacyPath, []byte(legacy), 0o600); err != nil {
		t.Fatal(err)
	}
	controller := NewController(func() (Hardware, error) { return hardware, nil }, statePath)
	defer controller.Close()
	if err := controller.RestoreWithLegacy(legacyPath); err != nil {
		t.Fatal(err)
	}
	if hardware.setEffectCalls != 1 {
		t.Fatalf("firmware write calls = %d, want 1", hardware.setEffectCalls)
	}
	status := controller.Status()
	if status.Mode != "firmware" || status.Effect == nil || status.Effect.Name != "aurora" {
		t.Fatalf("migrated firmware status = %+v", status)
	}
	body, err := os.ReadFile(statePath)
	if err != nil {
		t.Fatal(err)
	}
	if !containsAll(string(body), `"mode": "firmware"`, `"name": "aurora"`) {
		t.Fatalf("migrated config = %s", body)
	}

	readOnlyDirectory := filepath.Join(t.TempDir(), "read-only")
	if err := os.Mkdir(readOnlyDirectory, 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.Chmod(readOnlyDirectory, 0o500); err != nil {
		t.Fatal(err)
	}
	defer os.Chmod(readOnlyDirectory, 0o700)
	partialHardware := &fakeHardware{connected: true}
	partial := NewController(
		func() (Hardware, error) { return partialHardware, nil },
		filepath.Join(readOnlyDirectory, "keyboard.json"),
	)
	defer partial.Close()
	err = partial.RestoreWithLegacy(legacyPath)
	if err == nil ||
		!strings.Contains(err.Error(), "migration persistence is incomplete") ||
		!strings.Contains(err.Error(), "config persistence failed") {
		t.Fatalf("legacy partial migration error = %v", err)
	}
	if partialHardware.setEffectCalls != 1 ||
		partialHardware.effect != (usb.Effect{0x0e, 7, 40, 7, 0x12, 0}) {
		t.Fatalf(
			"partial migration hardware result = calls %d, effect %v",
			partialHardware.setEffectCalls, partialHardware.effect,
		)
	}
}

func TestUnsupportedLegacyCustomModeDoesNotFallbackOrPersist(t *testing.T) {
	hardware := &fakeHardware{connected: true}
	statePath := filepath.Join(t.TempDir(), "state", "keyboard.json")
	legacyPath := filepath.Join(t.TempDir(), "config.json")
	legacy := `{
  "active_mode":"custom",
  "custom":{"type":"heatmap","speed":0.05,"brightness":25},
  "firmware":{"name":"wave","speed":5,"brightness":25,"color":"blue","direction":"right","reactive":false}
}`
	if err := os.WriteFile(legacyPath, []byte(legacy), 0o600); err != nil {
		t.Fatal(err)
	}
	controller := NewController(func() (Hardware, error) { return hardware, nil }, statePath)
	err := controller.RestoreWithLegacy(legacyPath)
	if err == nil || !strings.Contains(err.Error(), `legacy custom effect "heatmap" is not supported`) {
		t.Fatalf("unsupported legacy error = %v", err)
	}
	if hardware.setEffectCalls != 0 || hardware.FrameCalls() != 0 {
		t.Fatalf("unsupported mode reached hardware: effect=%d frame=%d", hardware.setEffectCalls, hardware.FrameCalls())
	}
	if _, statError := os.Stat(statePath); !errors.Is(statError, os.ErrNotExist) {
		t.Fatalf("unsupported mode persisted state: %v", statError)
	}
}

func containsAll(value string, fragments ...string) bool {
	for _, fragment := range fragments {
		if !strings.Contains(value, fragment) {
			return false
		}
	}
	return true
}

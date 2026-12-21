package input

import (
	"bytes"
	"context"
	"encoding/binary"
	"fmt"
	"os"
	"path/filepath"
	"sync/atomic"
	"testing"
	"time"

	"github.com/mechrevo/control-center/keyboardd/internal/keymap"
)

func TestDecodeAcceptsKeyboardPressesAndRepeatsOnly(t *testing.T) {
	var encoded bytes.Buffer
	for _, event := range []inputEvent{
		{Type: eventKey, Code: 30, Value: 1},
		{Type: eventKey, Code: 193, Value: 1},
		{Type: eventKey, Code: 464, Value: 1},
		{Type: eventKey, Code: 30, Value: 2},
		{Type: eventKey, Code: 30, Value: 0},
		{Type: eventKey, Code: 254, Value: 1}, // unmapped keyboard key still wakes
		{Type: eventKey, Code: 999, Value: 1},
		{Type: eventKey, Code: 0, Value: 1},
		{Type: eventKey, Code: 0x110, Value: 1}, // BTN_LEFT
		{Type: eventKey, Code: 0x14a, Value: 1}, // BTN_TOUCH
		{Type: 0x02, Code: 0, Value: 5},         // mouse motion
		{Type: 0x03, Code: 0, Value: 20},        // touchpad motion
		{Type: 0, Code: 30, Value: 1},
	} {
		if err := binary.Write(&encoded, binary.LittleEndian, event); err != nil {
			t.Fatal(err)
		}
	}
	output := make(chan Activity, 8)
	decode(bytes.NewReader(encoded.Bytes()), output)
	for _, expected := range []string{"A", "COPILOT", "FN"} {
		select {
		case activity := <-output:
			if activity.PhysicalKey != expected {
				t.Fatalf("name = %q, want %q", activity.PhysicalKey, expected)
			}
		default:
			t.Fatalf("key-down event %q was not emitted", expected)
		}
	}
	for index := 0; index < 2; index++ {
		select {
		case activity := <-output:
			if activity.PhysicalKey != "" {
				t.Fatalf("non-press activity unexpectedly named %q", activity.PhysicalKey)
			}
		default:
			t.Fatalf("activity event %d was not emitted", index)
		}
	}
	select {
	case extra := <-output:
		t.Fatalf("unexpected extra event %+v", extra)
	default:
	}
}

func TestDeviceSelectionRejectsOtherSourcesAndDeduplicatesAliases(t *testing.T) {
	resolve := func(path string) (string, error) {
		switch path {
		case "builtin-alias", "/dev/input/event3":
			return "/dev/input/event3", nil
		case "builtin-renumbered":
			return "/dev/input/event22", nil
		default:
			return "", fmt.Errorf("not the built-in keyboard")
		}
	}
	paths := selectKeyboardDevices([]string{
		"usb-keyboard", "mouse", "touchpad", "virtual-keyboard", "wmi-hotkeys",
		" builtin-alias ", "/dev/input/event3", "builtin-renumbered", "missing",
	}, resolve)
	if len(paths) != 2 || paths[0] != "/dev/input/event22" || paths[1] != "/dev/input/event3" {
		t.Fatalf("selected paths = %v", paths)
	}
}

func TestBuiltInIdentityRequiresPhysicalPathAndI8042Bus(t *testing.T) {
	for _, test := range []struct {
		name, path, bus string
		want            bool
	}{
		{"builtin", "devices/platform/i8042/serio0/input/input3/event3", "0011\n", true},
		{"renumbered", "devices/platform/i8042/serio0/input/input30/event22", "0011", true},
		{"usb", "devices/pci0000:00/usb1/input/input3/event3", "0003", false},
		{"virtual-spoof", "devices/virtual/input/input3/event3", "0011", false},
		{"ps2-mouse", "devices/platform/i8042/serio1/input/input3/event3", "0011", false},
		{"wrong-bus", "devices/platform/i8042/serio0/input/input3/event3", "0003", false},
		{"missing-bus", "devices/platform/i8042/serio0/input/input3/event3", "", false},
		{"non-event", "devices/platform/i8042/serio0/input/input3/mouse0", "0011", false},
	} {
		t.Run(test.name, func(t *testing.T) {
			root := t.TempDir()
			device := filepath.Join(root, test.path)
			if err := os.MkdirAll(device, 0o700); err != nil {
				t.Fatal(err)
			}
			id := filepath.Join(device, "..", "id")
			if err := os.MkdirAll(id, 0o700); err != nil {
				t.Fatal(err)
			}
			if test.bus != "" {
				if err := os.WriteFile(filepath.Join(id, "bustype"), []byte(test.bus), 0o600); err != nil {
					t.Fatal(err)
				}
			}
			links := filepath.Join(root, "dev/char")
			if err := os.MkdirAll(links, 0o700); err != nil {
				t.Fatal(err)
			}
			if err := os.Symlink(device, filepath.Join(links, "13:67")); err != nil {
				t.Fatal(err)
			}
			if got := builtInKeyboardIdentity(root, 13, 67); got != test.want {
				t.Fatalf("identity = %v, want %v", got, test.want)
			}
			if builtInKeyboardIdentity(root, 13, 68) {
				t.Fatal("missing device accepted")
			}
		})
	}
}

func TestOverridesNeverExpandToGlobalInputDevices(t *testing.T) {
	for _, variable := range []string{"MECHREVO_INPUT_DEVICES", "MECHREVO_KEYBOARD_INPUT"} {
		t.Run(variable, func(t *testing.T) {
			t.Setenv("MECHREVO_INPUT_DEVICES", "")
			t.Setenv("MECHREVO_KEYBOARD_INPUT", "")
			t.Setenv(variable, "/dev/null")
			if paths := activityDevices(); len(paths) != 0 {
				t.Fatalf("invalid override fell back to other devices: %v", paths)
			}
		})
	}
}

func TestOpenedDescriptorIsCheckedBeforeReading(t *testing.T) {
	path := filepath.Join(t.TempDir(), "replacement-event")
	var encoded bytes.Buffer
	if err := binary.Write(&encoded, binary.LittleEndian, inputEvent{Type: eventKey, Code: 30, Value: 1}); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, encoded.Bytes(), 0o600); err != nil {
		t.Fatal(err)
	}
	output := make(chan Activity, 1)
	readDevice(context.Background(), path, output)
	if len(output) != 0 {
		t.Fatal("read events before confirming descriptor identity")
	}
}

func TestEveryPhysicalKeyHasAnEvdevMapping(t *testing.T) {
	layout, err := keymap.Load("../../assets/keymap_phys.json")
	if err != nil {
		t.Fatal(err)
	}
	mapped := make(map[string]bool, len(keyNames))
	for _, name := range keyNames {
		mapped[name] = true
	}
	for _, name := range oemKeyNames {
		mapped[name] = true
	}
	for name := range layout.ByName {
		if !mapped[name] {
			t.Errorf("physical key %q has no evdev mapping", name)
		}
	}
}

func TestOEMMacroAcceptsOnlyDedicatedMacroPress(t *testing.T) {
	var encoded bytes.Buffer
	for _, event := range []inputEvent{
		{Type: eventKey, Code: 189, Value: 1},
		{Type: eventKey, Code: 183, Value: 1},
		{Type: eventKey, Code: 656, Value: 1},
		{Type: eventKey, Code: 656, Value: 2},
		{Type: eventKey, Code: 656, Value: 0},
		{Type: eventKey, Code: 30, Value: 1},
		{Type: eventKey, Code: 0x231, Value: 1},
	} {
		if err := binary.Write(&encoded, binary.LittleEndian, event); err != nil {
			t.Fatal(err)
		}
	}
	out := make(chan Activity, 8)
	decodeKind(bytes.NewReader(encoded.Bytes()), out, "oem-macro")
	if len(out) != 3 {
		t.Fatal("unexpected OEM input accepted")
	}
	close(out)
	for activity := range out {
		if activity.PhysicalKey != "ROTATE" {
			t.Fatal(activity)
		}
	}
	if keyNames[189] != "" || keyNames[183] != "" || keyNames[656] != "" || keyNames[190] != "" {
		t.Fatal("ordinary macro key became a ripple source")
	}
	layout, err := keymap.Load("../../assets/keymap_phys.json")
	if err != nil {
		t.Fatal(err)
	}
	if layout.ByName["ROTATE"].LED != ([2]int{5, 13}) {
		t.Fatal("macro origin moved from between F12 and PrtSc")
	}
}

func TestOEMMacroIdentityRejectsSpoofedAndExternalDevices(t *testing.T) {
	for _, variant := range []string{"valid", "virtual", "usb", "name", "phys", "bus", "driver"} {
		t.Run(variant, func(t *testing.T) {
			root := t.TempDir()
			parent := filepath.Join(root, "devices/platform/ABBC0F72:00")
			if variant == "virtual" || variant == "usb" {
				parent = filepath.Join(root, "devices", variant, "spoof")
			}
			event := filepath.Join(parent, "input/input42/event42")
			if err := os.MkdirAll(event, 0700); err != nil {
				t.Fatal(err)
			}
			device := filepath.Dir(event)
			if err := os.MkdirAll(filepath.Join(device, "id"), 0700); err != nil {
				t.Fatal(err)
			}
			fields := map[string]string{"name": "Mechrevo Screen Rotation Hotkey", "phys": "wmi/ABBC0F72/D2", "id/bustype": "0019"}
			if variant == "name" {
				fields["name"] = "Other keyboard"
			}
			if variant == "phys" {
				fields["phys"] = "usb/001"
			}
			if variant == "bus" {
				fields["id/bustype"] = "0003"
			}
			for name, value := range fields {
				if err := os.WriteFile(filepath.Join(device, name), []byte(value), 0600); err != nil {
					t.Fatal(err)
				}
			}
			driver := filepath.Join(root, "bus/platform/drivers/mechrevo-canglong16x-screen-flip")
			if variant == "driver" {
				driver = filepath.Join(root, "bus/platform/drivers/other")
			}
			if err := os.MkdirAll(driver, 0700); err != nil {
				t.Fatal(err)
			}
			if err := os.Symlink(driver, filepath.Join(parent, "driver")); err != nil {
				t.Fatal(err)
			}
			if err := os.MkdirAll(filepath.Join(root, "dev/char"), 0700); err != nil {
				t.Fatal(err)
			}
			if err := os.Symlink(event, filepath.Join(root, "dev/char/13:106")); err != nil {
				t.Fatal(err)
			}
			if got := oemMacroIdentity(root, 13, 106); got != (variant == "valid") {
				t.Fatalf("accepted=%v", got)
			}
		})
	}
}

func waitStatus(t *testing.T, statuses <-chan Status, count int) Status {
	t.Helper()
	select {
	case status := <-statuses:
		if status.DeviceCount != count {
			t.Fatalf("device count = %d, want %d", status.DeviceCount, count)
		}
		return status
	case <-time.After(time.Second):
		t.Fatalf("timed out waiting for device count %d", count)
		return Status{}
	}
}

func waitSignal(t *testing.T, signal <-chan struct{}, description string) {
	t.Helper()
	select {
	case <-signal:
	case <-time.After(time.Second):
		t.Fatalf("timed out waiting for %s", description)
	}
}

func TestLateReaderExitCannotDeleteReplacementForSamePath(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	output := make(chan Activity, 1)
	statuses := make(chan Status, 8)
	rescans := make(chan time.Time)
	done := make(chan struct{})
	scans := [][]string{{"/dev/test-event"}, {}, {"/dev/test-event"}, {"/dev/test-event"}}
	var scanIndex atomic.Int32
	oldCancelled := make(chan struct{})
	releaseOld := make(chan struct{})
	newStarted := make(chan struct{})
	var starts atomic.Int32

	scan := func() []string {
		index := int(scanIndex.Add(1)) - 1
		if index >= len(scans) {
			return scans[len(scans)-1]
		}
		return scans[index]
	}
	read := func(readerContext context.Context, _ string, _ chan<- Activity) {
		switch starts.Add(1) {
		case 1:
			<-readerContext.Done()
			close(oldCancelled)
			<-releaseOld
		case 2:
			close(newStarted)
			<-readerContext.Done()
		default:
			t.Error("late exit caused an unexpected replacement reader")
			<-readerContext.Done()
		}
	}
	go func() {
		monitorDevices(ctx, output, statuses, rescans, scan, read)
		close(done)
	}()

	waitStatus(t, statuses, 1)
	rescans <- time.Now()
	waitStatus(t, statuses, 0)
	waitSignal(t, oldCancelled, "old reader cancellation")
	rescans <- time.Now()
	waitStatus(t, statuses, 1)
	waitSignal(t, newStarted, "replacement reader start")
	close(releaseOld)
	time.Sleep(25 * time.Millisecond)
	rescans <- time.Now()
	time.Sleep(25 * time.Millisecond)
	select {
	case status := <-statuses:
		t.Fatalf("late reader exit published stale status: %+v", status)
	default:
	}
	if starts.Load() != 2 {
		t.Fatalf("reader starts = %d, want 2", starts.Load())
	}
	cancel()
	select {
	case <-done:
	case <-time.After(time.Second):
		t.Fatal("monitor did not stop")
	}
}

func TestMonitorDoneWaitsForEveryReaderToDrain(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	output := make(chan Activity, 1)
	statuses := make(chan Status, 1)
	rescans := make(chan time.Time)
	readerStarted := make(chan struct{})
	releaseReader := make(chan struct{})
	done := make(chan struct{})
	go func() {
		monitorDevices(
			ctx,
			output,
			statuses,
			rescans,
			func() []string { return []string{"/dev/test-event"} },
			func(readerContext context.Context, _ string, _ chan<- Activity) {
				close(readerStarted)
				<-readerContext.Done()
				<-releaseReader
			},
		)
		close(done)
	}()

	waitStatus(t, statuses, 1)
	waitSignal(t, readerStarted, "reader start")
	cancel()
	select {
	case <-done:
		t.Fatal("monitor stopped before its reader drained")
	case <-time.After(25 * time.Millisecond):
	}
	close(releaseReader)
	select {
	case <-done:
	case <-time.After(time.Second):
		t.Fatal("monitor did not stop after its reader drained")
	}
}

func TestDroppedDeviceStatusIsRetriedOnNextReconcile(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	output := make(chan Activity, 1)
	statuses := make(chan Status, 1)
	statuses <- Status{DeviceCount: 99}
	rescans := make(chan time.Time)
	scanCalls := make(chan int)
	releaseScan := make(chan struct{})
	var scanCount atomic.Int32
	done := make(chan struct{})
	go func() {
		monitorDevices(
			ctx,
			output,
			statuses,
			rescans,
			func() []string {
				count := int(scanCount.Add(1))
				scanCalls <- count
				<-releaseScan
				return []string{"/dev/test-event"}
			},
			func(readerContext context.Context, _ string, _ chan<- Activity) {
				<-readerContext.Done()
			},
		)
		close(done)
	}()

	if call := <-scanCalls; call != 1 {
		t.Fatalf("initial scan call = %d, want 1", call)
	}
	releaseScan <- struct{}{}
	rescans <- time.Now()
	if call := <-scanCalls; call != 2 {
		t.Fatalf("retry scan call = %d, want 2", call)
	}
	waitStatus(t, statuses, 99)
	releaseScan <- struct{}{}
	waitStatus(t, statuses, 1)
	cancel()
	select {
	case <-done:
	case <-time.After(time.Second):
		t.Fatal("monitor did not stop")
	}
}

func TestFirmwareChordsAndOrdinaryModifiers(t *testing.T) {
	var encoded bytes.Buffer
	for _, code := range []uint16{464, 125, 25, 464, 29, 125, 194, 125, 42, 193, 42, 125, 30, 54} {
		for _, event := range []inputEvent{{Type: eventKey, Code: code, Value: 1}, {}} {
			if err := binary.Write(&encoded, binary.LittleEndian, event); err != nil {
				t.Fatal(err)
			}
		}
	}
	for _, value := range []int32{0, 1} {
		if err := binary.Write(&encoded, binary.LittleEndian, inputEvent{Type: eventKey, Code: 464, Value: value}); err != nil {
			t.Fatal(err)
		}
	}
	out := make(chan Activity, 16)
	decode(&encoded, out)
	close(out)
	var keys []string
	for activity := range out {
		keys = append(keys, activity.PhysicalKey)
	}
	if fmt.Sprint(keys) != "[FN F3 F5 COPILOT LEFTSHIFT LEFTMETA A RIGHTSHIFT FN]" {
		t.Fatalf("unexpected ripple origins %v", keys)
	}
}

func TestTranslatedScansArePairedWithEdgesOnOneDevice(t *testing.T) {
	var encoded bytes.Buffer
	add := func(event inputEvent) {
		t.Helper()
		if err := binary.Write(&encoded, binary.LittleEndian, event); err != nil {
			t.Fatal(err)
		}
	}
	key := func(scan int32, code uint16, value int32, us int64) {
		add(inputEvent{Type: eventMisc, Code: scanCode, Value: scan})
		add(inputEvent{Type: eventKey, Code: code, Value: value, Microseconds: us})
		add(inputEvent{})
	}
	key(0x1e, 48, 1, 0) // physical A, remapped to KEY_B
	key(0x1e, 48, 2, 1)
	key(0x1e, 48, 0, 2)
	key(0x9c, 28, 1, 3) // keypad Enter
	key(0xf8, 464, 1, 10)
	key(0xdb, 125, 1, 100)
	key(0x19, 25, 1, 3100)
	key(0xdb, 125, 1, 4100)
	key(0x19, 25, 1, 50000) // queued together, actually too far apart
	key(0xdb, 125, 1, 51000)
	key(0xdb, 125, 0, 52000)
	key(0x19, 25, 1, 53000)
	key(0xdb, 125, 1, 54000)
	add(inputEvent{Type: eventSync, Code: syncDropped})
	add(inputEvent{Type: eventKey, Code: 25, Value: 1})
	add(inputEvent{})
	add(inputEvent{Type: eventMisc, Code: scanCode, Value: 0xdb})
	add(inputEvent{}) // an orphan scan cannot remap the next frame
	add(inputEvent{Type: eventKey, Code: 48, Value: 1})
	key(0xa0, 113, 1, 60000)
	key(0xae, 114, 1, 70000)
	key(0xb0, 115, 1, 80000)
	key(0xdb, 125, 1, 90000)
	key(0x2a, 42, 1, 92000)
	key(0x6e, 193, 1, 94000)
	key(0xdb, 125, 1, 100000)
	key(0x1d, 29, 1, 102000)
	key(0x76, 194, 1, 105000)
	key(0x1d, 29, 1, 110000) // No second Meta press when already held.
	key(0x76, 194, 1, 112000)
	key(0x2a, 42, 1, 120000)
	key(0x6e, 193, 1, 122000)
	out := make(chan Activity, 32)
	decode(&encoded, out)
	close(out)
	var keys []string
	for activity := range out {
		keys = append(keys, activity.PhysicalKey)
	}
	if fmt.Sprint(keys) != "[A  KPENTER FN F3 LEFTMETA P LEFTMETA P B F8 F9 F10 COPILOT F5 F5 COPILOT]" {
		t.Fatalf("unexpected ripple origins %q", keys)
	}
}

func TestSuperPNeedsFnOrMultimediaPriority(t *testing.T) {
	for _, multimedia := range []bool{false, true} {
		var keys []string
		chord := keyboardChord{
			emit:            func(key string) { keys = append(keys, key) },
			multimediaFirst: func() bool { return multimedia },
		}
		chord.press("LEFTMETA", false, 0)
		chord.press("P", false, 3000)
		want := "[LEFTMETA P]"
		if multimedia {
			want = "[F3]"
		}
		if fmt.Sprint(keys) != want {
			t.Fatalf("multimedia=%v: %v", multimedia, keys)
		}
	}
}

func TestDedicatedRadioAndScanOnlyLightHints(t *testing.T) {
	var encoded bytes.Buffer
	for _, event := range []inputEvent{
		{Type: eventKey, Code: 247, Value: 1},
		{Type: eventKey, Code: 247, Value: 0},
		{Type: eventMisc, Code: scanCode, Value: 0xa5},
		{Type: eventMisc, Code: scanCode, Value: 0xb1},
		{Type: eventMisc, Code: scanCode, Value: 0xb2},
		{Type: eventMisc, Code: scanCode, Value: 0x87},
		{Type: eventMisc, Code: scanCode, Value: 0x86},
		{Type: eventMisc, Code: scanCode, Value: 0xc7},
	} {
		if err := binary.Write(&encoded, binary.LittleEndian, event); err != nil {
			t.Fatal(err)
		}
	}
	out := make(chan Activity, 8)
	decodeKind(&encoded, out, "oem-macro")
	for _, code := range []uint16{64, 65} {
		if err := binary.Write(&encoded, binary.LittleEndian, inputEvent{Type: eventKey, Code: code, Value: 1}); err != nil {
			t.Fatal(err)
		}
	}
	decode(&encoded, out)
	close(out)
	var keys []string
	var directions []int
	for activity := range out {
		keys = append(keys, activity.PhysicalKey)
		directions = append(directions, activity.BrightnessDirection)
	}
	if fmt.Sprint(keys) != "[F4 F2 F6 F7 F11 F12 F6 F7]" || fmt.Sprint(directions) != "[0 0 -1 1 0 0 0 0]" {
		t.Fatalf("unexpected D2 origins %v, steps %v", keys, directions)
	}
}

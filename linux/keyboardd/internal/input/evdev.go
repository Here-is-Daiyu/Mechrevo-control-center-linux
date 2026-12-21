package input

import (
	"context"
	"encoding/binary"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"log"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"sync"
	"syscall"
	"time"
)

const (
	eventSync       = 0x00
	eventKey        = 0x01
	eventMisc       = 0x04
	scanCode        = 0x04
	syncDropped     = 0x03
	defaultKeyboard = "/dev/input/by-path/platform-i8042-serio-0-event-kbd"
	rescanInterval  = 2 * time.Second
)

// Activity represents a built-in keyboard press or repeat. PhysicalKey is
// populated only for a known key-down event, so repeats reset the idle timer
// without creating extra software ripple origins.
type Activity struct {
	PhysicalKey string
	// Only AP-owned D2 events request a change. F6/F7 key names also
	// occur on the AT keyboard and are only ripple origins there.
	BrightnessDirection int
}

// Status describes the live evdev monitor. Paths are canonical event-device
// paths, which prevents by-id and by-path aliases from being counted twice.
type Status struct {
	DeviceCount int
	Paths       []string
}

type inputEvent struct {
	Seconds      int64
	Microseconds int64
	Type         uint16
	Code         uint16
	Value        int32
}

var keyNames = map[uint16]string{
	1: "ESC", 2: "1", 3: "2", 4: "3", 5: "4", 6: "5", 7: "6", 8: "7", 9: "8",
	10: "9", 11: "0", 12: "MINUS", 13: "EQUAL", 14: "BACKSPACE", 15: "TAB",
	16: "Q", 17: "W", 18: "E", 19: "R", 20: "T", 21: "Y", 22: "U", 23: "I",
	24: "O", 25: "P", 26: "LEFTBRACE", 27: "RIGHTBRACE", 28: "ENTER",
	29: "LEFTCTRL", 30: "A", 31: "S", 32: "D", 33: "F", 34: "G", 35: "H",
	36: "J", 37: "K", 38: "L", 39: "SEMICOLON", 40: "APOSTROPHE", 41: "GRAVE",
	42: "LEFTSHIFT", 43: "BACKSLASH", 44: "Z", 45: "X", 46: "C", 47: "V",
	48: "B", 49: "N", 50: "M", 51: "COMMA", 52: "DOT", 53: "SLASH",
	54: "RIGHTSHIFT", 55: "KPASTERISK", 56: "LEFTALT", 57: "SPACE",
	58: "CAPSLOCK", 59: "F1", 60: "F2", 61: "F3", 62: "F4", 63: "F5", 64: "F6",
	65: "F7", 66: "F8", 67: "F9", 68: "F10", 69: "NUMLOCK", 70: "SCROLLLOCK",
	71: "KP7", 72: "KP8", 73: "KP9", 74: "KPMINUS", 75: "KP4", 76: "KP5",
	77: "KP6", 78: "KPPLUS", 79: "KP1", 80: "KP2", 81: "KP3", 82: "KP0",
	83: "KPDOT", 87: "F11", 88: "F12", 96: "KPENTER", 97: "RIGHTCTRL",
	98: "KPSLASH", 99: "SYSRQ", 100: "RIGHTALT", 102: "HOME", 103: "UP",
	104: "PAGEUP", 105: "LEFT", 106: "RIGHT", 107: "END", 108: "DOWN",
	109: "PAGEDOWN", 110: "INSERT", 111: "DELETE", 125: "LEFTMETA",
	126: "RIGHTMETA", 127: "COMPOSE", 193: "COPILOT", 194: "F24", 464: "FN",
	113: "F8", 114: "F9", 115: "F10", // mute, volume down/up
	224: "F11", 225: "F12", 229: "F6", 230: "F7",
}

// The translated AT keyboard reports the set-1 position before the Linux
// keycode mapping. E0 is folded into bit 7. Never use this on a USB keyboard.
var translatedScans = map[int32]uint16{
	0x6e: 193, 0x76: 194, 0x9c: 96, 0x9d: 97, 0xa0: 113, 0xae: 114, 0xb0: 115,
	0xb5: 98, 0xb7: 99, 0xb8: 100, 0xc7: 102, 0xc8: 103, 0xc9: 104, 0xcb: 105,
	0xcd: 106, 0xcf: 107, 0xd0: 108, 0xd1: 109, 0xd2: 110, 0xd3: 111,
	0xdb: 125, 0xdc: 126, 0xdd: 127, 0xf8: 464,
}

func physicalCode(scan int32, fallback uint16) uint16 {
	if (scan >= 1 && scan <= 0x53) || scan == 0x57 || scan == 0x58 {
		return uint16(scan)
	}
	if code := translatedScans[scan]; code != 0 {
		return code
	}
	return fallback
}

// Only the driver's dedicated BUS_HOST device can supply these events.
var oemKeyNames = map[uint16]string{183: "ROTATE", 189: "ROTATE", 190: "ROTATE", 656: "ROTATE", 247: "F4"}
var oemLightScans = map[int32]string{
	0xa5: "F2", 0xb1: "F6", 0xb2: "F7", // D2 notifications
	0x87: "F11", 0x86: "F12", // ACPI internal panel
}

func Start(
	ctx context.Context,
	output chan<- Activity,
	statuses chan<- Status,
) <-chan struct{} {
	done := make(chan struct{})
	go func() {
		monitor(ctx, output, statuses)
		close(done)
	}()
	return done
}

type readerExit struct {
	path       string
	generation uint64
}

func monitor(ctx context.Context, output chan<- Activity, statuses chan<- Status) {
	ticker := time.NewTicker(rescanInterval)
	defer ticker.Stop()
	monitorDevices(ctx, output, statuses, ticker.C, activityDevices, readDevice)
}

type deviceScanner func() []string
type deviceReader func(context.Context, string, chan<- Activity)

func monitorDevices(
	ctx context.Context,
	output chan<- Activity,
	statuses chan<- Status,
	rescans <-chan time.Time,
	scan deviceScanner,
	read deviceReader,
) {
	type reader struct {
		cancel     context.CancelFunc
		generation uint64
	}
	readers := make(map[string]reader)
	exits := make(chan readerExit, 16)
	var readerGroup sync.WaitGroup
	var nextGeneration uint64
	lastSignature := ""
	publishedSignature := false

	publish := func() {
		paths := make([]string, 0, len(readers))
		for path := range readers {
			paths = append(paths, path)
		}
		sort.Strings(paths)
		signature := strings.Join(paths, "\x00")
		if publishedSignature && signature == lastSignature {
			return
		}
		status := Status{DeviceCount: len(paths), Paths: paths}
		select {
		case statuses <- status:
			lastSignature = signature
			publishedSignature = true
			if len(paths) == 0 {
				log.Printf("evdev built-in keyboard activity monitor unavailable")
			}
		default:
		}
	}

	reconcile := func() {
		wanted := make(map[string]bool)
		for _, path := range scan() {
			wanted[path] = true
			if _, exists := readers[path]; exists {
				continue
			}
			readerContext, cancel := context.WithCancel(ctx)
			nextGeneration++
			generation := nextGeneration
			readers[path] = reader{
				cancel: cancel, generation: generation,
			}
			readerGroup.Add(1)
			go func(path string, generation uint64) {
				defer readerGroup.Done()
				read(readerContext, path, output)
				select {
				case exits <- readerExit{
					path: path, generation: generation,
				}:
				case <-ctx.Done():
				}
			}(path, generation)
		}
		for path, active := range readers {
			if !wanted[path] {
				active.cancel()
				delete(readers, path)
			}
		}
		publish()
	}

	reconcile()
	for {
		select {
		case <-ctx.Done():
			for _, active := range readers {
				active.cancel()
			}
			readerGroup.Wait()
			return
		case exited := <-exits:
			active, exists := readers[exited.path]
			if exists && active.generation == exited.generation {
				delete(readers, exited.path)
				publish()
			}
		case <-rescans:
			reconcile()
		}
	}
}

func readDevice(ctx context.Context, path string, output chan<- Activity) {
	file, err := os.Open(path)
	if err != nil {
		log.Printf("evdev open %s failed: %v", path, err)
		return
	}
	var once sync.Once
	closeFile := func() { once.Do(func() { _ = file.Close() }) }
	defer closeFile()
	// Recheck the opened descriptor: event numbers or symlink targets may have
	// changed since discovery. Never read from a replacement external device.
	info, err := file.Stat()
	kind := activityKind(info, "/sys")
	if err != nil || kind == "" {
		log.Printf("evdev rejected non-built-in keyboard %s", path)
		return
	}
	readerDone := make(chan struct{})
	go func() {
		select {
		case <-ctx.Done():
			closeFile()
		case <-readerDone:
		}
	}()
	if kind == "keyboard" {
		name, _ := os.ReadFile(filepath.Join("/sys/class/input", filepath.Base(path), "device/name"))
		if strings.TrimSpace(string(name)) != "AT Translated Set 2 keyboard" {
			kind = "untranslated"
		}
	}
	decodeKind(file, output, kind)
	close(readerDone)
}

func decode(reader io.Reader, output chan<- Activity) {
	decodeKind(reader, output, "keyboard")
}

func decodeKind(reader io.Reader, output chan<- Activity, kind string) {
	send := func(activity Activity) {
		select {
		case output <- activity:
		default:
		}
	}
	emit := func(key string) { send(Activity{PhysicalKey: key}) }
	chord := &keyboardChord{emit: emit, multimediaFirst: multimediaFirst}
	defer chord.finish()
	var scan int32
	var fnDown, dropped bool
	for {
		var event inputEvent
		if err := binary.Read(reader, binary.LittleEndian, &event); err != nil {
			if !errors.Is(err, io.EOF) && !errors.Is(err, fs.ErrClosed) &&
				!strings.Contains(err.Error(), "file already closed") {
				log.Printf("evdev read stopped: %v", err)
			}
			return
		}
		if event.Type == eventSync {
			scan = 0
			if event.Code == syncDropped {
				dropped, fnDown = true, false
				chord.discard()
			} else if event.Code == 0 {
				dropped = false
			}
			continue
		}
		if dropped {
			continue
		}
		if kind == "oem-macro" {
			// RFKill and rotation are normal desktop key presses.
			if event.Type == eventMisc && event.Code == scanCode {
				if key := oemLightScans[event.Value]; key != "" {
					activity := Activity{PhysicalKey: key}
					switch event.Value {
					case 0xb1:
						activity.BrightnessDirection = -1
					case 0xb2:
						activity.BrightnessDirection = 1
					}
					send(activity)
				}
			} else if event.Type == eventKey && event.Value == 1 && oemKeyNames[event.Code] != "" {
				emit(oemKeyNames[event.Code])
			}
			continue
		}
		if kind == "keyboard" && event.Type == eventMisc && event.Code == scanCode {
			scan = event.Value
			continue
		}
		if event.Type != eventKey {
			continue
		}
		code := physicalCode(scan, event.Code)
		scan = 0
		// A scan is metadata, never an independent press. Preserve the
		// existing keyboard-only filter even for remapped button events.
		if event.Code == 0 || (event.Code >= 0x100 && keyNames[event.Code] == "") {
			continue
		}
		if code == 464 {
			if event.Value == 1 && fnDown {
				continue
			}
			if event.Value == 0 || event.Value == 1 {
				fnDown = event.Value == 1
			}
		}
		switch event.Value {
		case 0:
			chord.finish() // A released prefix cannot start a later macro.
		case 1:
			chord.press(keyNames[code], fnDown, event.Seconds*1_000_000+event.Microseconds)
		case 2:
			emit("") // Keep the idle timer alive without a new ripple.
		}
	}
}

// Only consult the mode bit for the ambiguous Super+P prefix without Fn.
// Older drivers lack this attribute. Preserve the actual keys in that case.
func multimediaFirst() bool {
	data, err := os.ReadFile("/sys/class/misc/mechrevo-canglong16x/device/fn_key_enabled")
	return err == nil && strings.TrimSpace(string(data)) == "1"
}

// EC 0xb3b3, 0x1c333 and 0xbae7 emit left-side modifiers. The timeout
// bounds display latency, while evdev timestamps also reject stale queued input.
const chordWindow = 30 * time.Millisecond

type keyboardChord struct {
	mu              sync.Mutex
	emit            func(string)
	multimediaFirst func() bool
	pending         []string
	started         int64
	timer           *time.Timer
}

func (c *keyboardChord) flush() {
	if c.timer != nil {
		c.timer.Stop()
		c.timer = nil
	}
	for _, key := range c.pending {
		c.emit(key)
	}
	c.pending = nil
}

func (c *keyboardChord) finish() {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.flush()
}

func (c *keyboardChord) discard() {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.pending = nil
	c.flush()
}

func (c *keyboardChord) press(key string, fnDown bool, stamp int64) {
	c.mu.Lock()
	defer c.mu.Unlock()
	if len(c.pending) != 0 && (stamp < c.started || stamp-c.started > chordWindow.Microseconds()) {
		c.flush()
	}
	meta := key == "LEFTMETA"
	modifier := meta || key == "LEFTSHIFT" || key == "LEFTCTRL"
	if len(c.pending) == 1 {
		firstMeta := c.pending[0] == "LEFTMETA"
		if modifier && firstMeta != meta {
			c.pending = append(c.pending, key)
			return
		}
		if firstMeta && key == "P" && (fnDown || c.multimediaFirst()) {
			c.pending = nil
			key = "F3"
		}
	}
	// F23/F24 have no separate switches here. If a modifier was already
	// held, evdev can omit its make. Keep unrelated pending modifiers.
	if key == "COPILOT" || key == "F24" {
		for _, prefix := range c.pending {
			if prefix == "LEFTMETA" || (key == "COPILOT" && prefix == "LEFTSHIFT") ||
				(key == "F24" && prefix == "LEFTCTRL") {
				continue
			}
			c.emit(prefix)
		}
		c.pending = nil
		if key == "F24" {
			key = "F5"
		}
	}
	c.flush()
	if !modifier {
		c.emit(key)
		return
	}
	c.pending = []string{key}
	c.started = stamp
	var timer *time.Timer
	timer = time.AfterFunc(chordWindow, func() {
		c.mu.Lock()
		defer c.mu.Unlock()
		if c.timer == timer {
			c.flush()
		}
	})
	c.timer = timer
}

func activityDevices() []string {
	candidates := make([]string, 0, 16)
	if override := strings.TrimSpace(os.Getenv("MECHREVO_INPUT_DEVICES")); override != "" {
		candidates = append(candidates, filepath.SplitList(override)...)
	} else if legacy := strings.TrimSpace(os.Getenv("MECHREVO_KEYBOARD_INPUT")); legacy != "" {
		candidates = append(candidates, legacy)
	} else {
		candidates = append(candidates, defaultKeyboard)
		paths, _ := filepath.Glob("/dev/input/event*")
		candidates = append(candidates, paths...)
	}
	// Overrides choose paths, not the trust policy. They cannot turn the
	// monitor back into a global input hook or bypass the physical-device check.
	return selectKeyboardDevices(candidates, resolveKeyboardDevice)
}

func selectKeyboardDevices(candidates []string, resolve func(string) (string, error)) []string {
	seen := make(map[string]bool)
	selected := make([]string, 0, len(candidates))
	for _, candidate := range candidates {
		path, err := resolve(strings.TrimSpace(candidate))
		if err != nil || seen[path] {
			continue
		}
		seen[path] = true
		selected = append(selected, path)
	}
	sort.Strings(selected)
	return selected
}

func resolveKeyboardDevice(candidate string) (string, error) {
	path, err := filepath.EvalSymlinks(candidate)
	if err != nil {
		return "", err
	}
	info, err := os.Stat(path)
	if err != nil {
		return "", err
	}
	if activityKind(info, "/sys") == "" {
		return "", fmt.Errorf("not the built-in i8042 keyboard")
	}
	return path, nil
}

func builtInKeyboard(info os.FileInfo, sysRoot string) bool {
	return activityKind(info, sysRoot) == "keyboard"
}

func activityKind(info os.FileInfo, sysRoot string) string {
	if info == nil || info.Mode()&os.ModeCharDevice == 0 {
		return ""
	}
	stat, ok := info.Sys().(*syscall.Stat_t)
	if !ok {
		return ""
	}
	// Linux major()/minor(), including the high bits of dev_t.
	device := uint64(stat.Rdev)
	major := (device >> 8 & 0xfff) | (device >> 32 & 0xfffff000)
	minor := (device & 0xff) | (device >> 12 & 0xffffff00)
	if builtInKeyboardIdentity(sysRoot, major, minor) {
		return "keyboard"
	}
	if oemMacroIdentity(sysRoot, major, minor) {
		return "oem-macro"
	}
	return ""
}

func oemMacroIdentity(sysRoot string, major, minor uint64) bool {
	path, err := filepath.EvalSymlinks(filepath.Join(sysRoot, "dev", "char", fmt.Sprintf("%d:%d", major, minor)))
	if err != nil {
		return false
	}
	root := filepath.Join(sysRoot, "devices/platform")
	relative, err := filepath.Rel(root, path)
	if err != nil || relative == ".." || strings.HasPrefix(relative, "../") {
		return false
	}
	device := filepath.Dir(path)
	for name, want := range map[string]string{"name": "Mechrevo Screen Rotation Hotkey", "phys": "wmi/ABBC0F72/D2", "id/bustype": "0019"} {
		data, err := os.ReadFile(filepath.Join(device, name))
		if err != nil || strings.TrimSpace(string(data)) != want {
			return false
		}
	}
	for parent := device; parent != root && parent != filepath.Dir(parent); parent = filepath.Dir(parent) {
		driver, err := filepath.EvalSymlinks(filepath.Join(parent, "driver"))
		if err == nil && filepath.Base(driver) == "mechrevo-canglong16x-screen-flip" {
			return true
		}
	}
	return false
}

func builtInKeyboardIdentity(sysRoot string, major, minor uint64) bool {
	path, err := filepath.EvalSymlinks(filepath.Join(sysRoot, "dev", "char", fmt.Sprintf("%d:%d", major, minor)))
	if err != nil {
		return false
	}
	root := filepath.Join(sysRoot, "devices/platform/i8042/serio0/input")
	relative, err := filepath.Rel(root, path)
	if err != nil {
		return false
	}
	parts := strings.Split(relative, string(filepath.Separator))
	if len(parts) != 2 || !numberedName(parts[0], "input") || !numberedName(parts[1], "event") {
		return false
	}
	bus, err := os.ReadFile(filepath.Join(path, "..", "id", "bustype"))
	return err == nil && strings.TrimSpace(string(bus)) == "0011" // BUS_I8042
}

func numberedName(value, prefix string) bool {
	if !strings.HasPrefix(value, prefix) || len(value) == len(prefix) {
		return false
	}
	for _, digit := range value[len(prefix):] {
		if digit < '0' || digit > '9' {
			return false
		}
	}
	return true
}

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
	eventKey        = 0x01
	defaultKeyboard = "/dev/input/by-path/platform-i8042-serio-0-event-kbd"
	rescanInterval  = 2 * time.Second
)

// Activity represents a built-in keyboard press or repeat. PhysicalKey is
// populated only for a known key-down event, so repeats reset the idle timer
// without creating extra software ripple origins.
type Activity struct {
	PhysicalKey string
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
	126: "RIGHTMETA", 127: "COMPOSE", 193: "COPILOT", 464: "FN",
}

// This mapping is accepted only from the driver's dedicated BUS_HOST device.
var oemKeyNames = map[uint16]string{183: "ROTATE", 189: "ROTATE", 190: "ROTATE", 656: "ROTATE"}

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
	decodeKind(file, output, kind)
	close(readerDone)
}

func decode(reader io.Reader, output chan<- Activity) {
	decodeKind(reader, output, "keyboard")
}

func decodeKind(reader io.Reader, output chan<- Activity, kind string) {
	emit := func(key string) {
		select {
		case output <- Activity{PhysicalKey: key}:
		default:
		}
	}
	var fnDown bool
	if kind == "keyboard" {
		chord := &keyboardChord{emit: emit}
		defer chord.finish()
		emit = chord.press
	}
	for {
		var event inputEvent
		if err := binary.Read(reader, binary.LittleEndian, &event); err != nil {
			if !errors.Is(err, io.EOF) && !errors.Is(err, fs.ErrClosed) &&
				!strings.Contains(err.Error(), "file already closed") {
				log.Printf("evdev read stopped: %v", err)
			}
			return
		}
		if kind == "keyboard" && event.Type == eventKey && event.Code == 464 {
			if event.Value == 1 && fnDown {
				continue
			}
			if event.Value == 0 || event.Value == 1 {
				fnDown = event.Value == 1
			}
		}
		// BTN_* starts at 0x100. Fn and other KEY_* events above that
		// boundary are accepted only when they map to the physical keyboard.
		if event.Type != eventKey || event.Code == 0 || (event.Value != 1 && event.Value != 2) ||
			(kind != "oem-macro" && event.Code >= 0x100 && keyNames[event.Code] == "") {
			continue
		}
		activity := Activity{}
		if kind == "oem-macro" {
			// Only a genuine OEM macro press creates a ripple. Never consume or
			// inject display rotation, arbitrary F-keys or external input.
			if oemKeyNames[event.Code] == "" || event.Value != 1 {
				continue
			}
			activity.PhysicalKey = oemKeyNames[event.Code]
		} else {
			if event.Value == 1 {
				activity.PhysicalKey = keyNames[event.Code]
				if event.Code == 194 {
					activity.PhysicalKey = "F24"
				}
			}
		}
		emit(activity.PhysicalKey)
	}
}

// Firmware emits Super+P, Super+Ctrl+F24 and Super+Shift+F23 for F3, F5 and Copilot.
// Hold only the possible prefix on this device, across evdev SYN frames.
const chordWindow = 30 * time.Millisecond

type keyboardChord struct {
	mu      sync.Mutex
	emit    func(string)
	pending []string
	timer   *time.Timer
}

func (c *keyboardChord) flush() {
	for _, key := range c.pending {
		c.emit(key)
	}
	c.pending = nil
	c.timer = nil
}

func (c *keyboardChord) finish() {
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.timer != nil {
		c.timer.Stop()
		c.flush()
	}
}

func (c *keyboardChord) press(key string) {
	c.mu.Lock()
	defer c.mu.Unlock()
	meta := key == "LEFTMETA" || key == "RIGHTMETA"
	modifier := meta || strings.HasSuffix(key, "SHIFT") || strings.HasSuffix(key, "CTRL")
	if len(c.pending) == 1 {
		firstMeta := strings.HasSuffix(c.pending[0], "META")
		if modifier && firstMeta != meta {
			c.pending = append(c.pending, key)
			return
		}
		if firstMeta && key == "P" {
			c.pending = nil
			key = "F3"
		}
	}
	if c.timer != nil {
		c.timer.Stop()
		if len(c.pending) == 2 {
			pair := strings.Join(c.pending, "")
			switch {
			case key == "COPILOT" && strings.Contains(pair, "SHIFT"):
				c.pending = nil
			case key == "F24" && strings.Contains(pair, "CTRL"):
				c.pending = nil
				key = "F5"
			}
		}
		c.flush()
	}
	if !modifier {
		if key == "F24" {
			key = "" // No standalone F24 on the physical layout.
		}
		c.emit(key)
		return
	}
	c.pending = []string{key}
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

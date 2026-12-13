package ripple

import (
	"fmt"
	"math"
	"sort"
	"sync"
	"time"

	"github.com/mechrevo/control-center/keyboardd/internal/keymap"
	"github.com/mechrevo/control-center/keyboardd/usb"
)

const (
	// The internal keyboard produced this exact level while streaming (Fn+F7).
	HighBrightness       = 80
	minimumFrameInterval = 50 * time.Millisecond
	maximumFrameInterval = 80 * time.Millisecond
)

type Hardware interface {
	IsConnected() bool
	GetEffect() (usb.Effect, error)
	EnableUserMode(byte) error
	CommitFrame(usb.Frame, usb.CommitOptions) error
}

type Config struct {
	Speed      float64   `json:"speed"`
	Brightness int       `json:"brightness"`
	Color      [3]byte   `json:"color"`
	Colors     [][3]byte `json:"colors,omitempty"`
	Decay      float64   `json:"decay,omitempty"`
	Length     int       `json:"length,omitempty"`
}

func DefaultConfig() Config {
	return Config{
		Speed: minimumFrameInterval.Seconds(), Brightness: 25,
		Color: [3]byte{56, 189, 248}, Decay: 0.92, Length: 12,
	}
}

func ValidBrightness(level int) bool {
	return (level >= 0 && level <= 50) || level == HighBrightness
}

func Validate(config Config) error {
	if config.Speed <= 0 || config.Speed > 1 {
		return fmt.Errorf("ripple speed must be greater than 0 and at most 1 second")
	}
	if !ValidBrightness(config.Brightness) {
		return fmt.Errorf("ripple brightness must be between 0 and 50 or the high level %d", HighBrightness)
	}
	if config.Decay != 0 && (config.Decay < 0.5 || config.Decay > 0.999) {
		return fmt.Errorf("ripple decay must be between 0.5 and 0.999")
	}
	if config.Length != 0 && (config.Length < 1 || config.Length > 64) {
		return fmt.Errorf("ripple length must be between 1 and 64")
	}
	if len(config.Colors) > 16 {
		return fmt.Errorf("ripple palette contains more than 16 colors")
	}
	return nil
}

type sample struct {
	led    [2]int
	center [2]float64
}

type point struct {
	center [2]float64
	radius float64
	age    float64
	life   float64
	speed  float64
	width  float64
	color  [3]byte
}

type Engine struct {
	mu             sync.Mutex
	lifecycle      sync.Mutex
	startAttempted bool
	running        bool
	stopped        bool
	stopOnce       sync.Once
	hardware       Hardware
	samples        []sample
	byName         map[string]sample
	diagonal       float64
	pitch          float64
	config         Config
	palette        [][3]byte
	colorIndex     int
	points         []point
	presses        chan string
	stop           chan struct{}
	done           chan struct{}
	last           time.Time
	lastError      string
	pulses         chan struct{}
	pulseStyle     string
	layoutCenter   [2]float64
	pulseCenter    [2]float64
	pulseReach     float64
	pulseColor     [3]byte
	pulseStart     time.Time
}

func New(hardware Hardware, layout *keymap.Layout, config Config) (*Engine, error) {
	if hardware == nil || !hardware.IsConnected() {
		return nil, fmt.Errorf("keyboard hardware is unavailable")
	}
	if layout == nil || len(layout.ByName) == 0 {
		return nil, fmt.Errorf("keyboard layout is unavailable")
	}
	if err := Validate(config); err != nil {
		return nil, err
	}
	engine := &Engine{
		hardware: hardware,
		config:   normalize(config),
		byName:   make(map[string]sample, len(layout.ByName)),
		presses:  make(chan string, 128),
		pulses:   make(chan struct{}, 1),
		stop:     make(chan struct{}),
		done:     make(chan struct{}),
	}
	engine.prepareSamples(layout)
	engine.palette = palette(engine.config)
	return engine, nil
}

func normalize(config Config) Config {
	defaults := DefaultConfig()
	config.Speed = frameInterval(config).Seconds()
	if config.Color == [3]byte{} {
		config.Color = defaults.Color
	}
	if config.Decay == 0 {
		config.Decay = defaults.Decay
	}
	if config.Length == 0 {
		config.Length = defaults.Length
	}
	return config
}

func (e *Engine) prepareSamples(layout *keymap.Layout) {
	minX, minY, maxX, maxY := layout.Bounds()
	e.layoutCenter = [2]float64{(minX + maxX) / 2, (minY + maxY) / 2}
	for name, key := range layout.ByName {
		item := sample{
			led: key.LED,
			center: [2]float64{
				key.Phys[0] + key.Phys[2]/2,
				key.Phys[1] + key.Phys[3]/2,
			},
		}
		e.samples = append(e.samples, item)
		e.byName[name] = item
	}
	e.diagonal = math.Hypot(maxX-minX, maxY-minY)
	nearest := make([]float64, 0, len(e.samples))
	for index, left := range e.samples {
		best := math.MaxFloat64
		for other, right := range e.samples {
			if index == other {
				continue
			}
			distance := math.Hypot(
				left.center[0]-right.center[0], left.center[1]-right.center[1],
			)
			if distance > 0 && distance < best {
				best = distance
			}
		}
		if best < math.MaxFloat64 {
			nearest = append(nearest, best)
		}
	}
	sort.Float64s(nearest)
	if len(nearest) > 0 {
		e.pitch = nearest[len(nearest)/2]
	} else {
		e.pitch = 12
	}
}

func palette(config Config) [][3]byte {
	colors := make([][3]byte, 0, len(config.Colors)+1)
	for _, color := range config.Colors {
		if color != [3]byte{} {
			colors = append(colors, color)
		}
	}
	if len(colors) == 0 {
		colors = append(colors,
			config.Color,
			[3]byte{14, 165, 233},
			[3]byte{45, 212, 191},
			[3]byte{34, 197, 94},
			[3]byte{250, 204, 21},
			[3]byte{249, 115, 22},
			[3]byte{239, 68, 68},
			[3]byte{244, 114, 182},
			[3]byte{255, 255, 255},
		)
	}
	return colors
}

func frameInterval(config Config) time.Duration {
	interval := time.Duration(config.Speed * float64(time.Second))
	if interval < minimumFrameInterval {
		return minimumFrameInterval
	}
	if interval > maximumFrameInterval {
		return maximumFrameInterval
	}
	return interval
}

func (e *Engine) Start() error {
	return e.start(false)
}

// StartPreservingUserMode reattaches frames only after an exact user-marker
// read-back. It never writes mode or brightness, including observed Fn level80.
func (e *Engine) StartPreservingUserMode() error {
	return e.start(true)
}

func (e *Engine) start(preserveUserMode bool) error {
	e.lifecycle.Lock()
	defer e.lifecycle.Unlock()
	if e.stopped {
		return fmt.Errorf("ripple engine is stopped")
	}
	if e.startAttempted {
		return fmt.Errorf("ripple engine start was already attempted")
	}
	e.startAttempted = true
	if preserveUserMode {
		if !ValidBrightness(e.config.Brightness) {
			return fmt.Errorf("unrecognized existing user-mode brightness")
		}
	} else {
		if err := Validate(e.config); err != nil {
			return err
		}
		if err := e.hardware.EnableUserMode(byte(e.config.Brightness)); err != nil {
			return fmt.Errorf("enable keyboard user mode: %w", err)
		}
	}
	effect, err := e.hardware.GetEffect()
	if err != nil {
		return fmt.Errorf("read keyboard user mode: %w", err)
	}
	expected := usb.Effect{0x33, 0, byte(e.config.Brightness), 0, 0, 0}
	if effect != expected {
		return fmt.Errorf("keyboard user mode read-back mismatch: got %v, expected %v", effect, expected)
	}
	if err := e.hardware.CommitFrame(usb.Frame{}, usb.CommitOptions{ForceFull: true}); err != nil {
		return fmt.Errorf("clear keyboard user-mode frame: %w", err)
	}
	e.last = time.Now()
	e.running = true
	interval := frameInterval(e.config)
	go e.loop(interval)
	return nil
}

func (e *Engine) Stop() {
	e.lifecycle.Lock()
	e.stopped = true
	running := e.running
	if running {
		e.stopOnce.Do(func() { close(e.stop) })
	}
	e.lifecycle.Unlock()
	if running {
		<-e.done
	}
}

func (e *Engine) Press(name string) {
	select {
	case e.presses <- name:
	default:
	}
}

// ModePulse overlays a temporary performance-mode animation.
// It changes neither the saved effect nor the selected palette or brightness.
func (e *Engine) ModePulse(color [3]byte, style string) {
	e.mu.Lock()
	e.pulseStyle = style
	e.pulseCenter = e.layoutCenter
	if origin, ok := e.byName["ROTATE"]; style == "legacy" && ok {
		e.pulseCenter = origin.center
	}
	e.pulseReach = 0
	for _, key := range e.samples {
		e.pulseReach = math.Max(e.pulseReach, e.pulseDistance(key))
	}
	e.pulseColor, e.pulseStart = color, time.Now()
	e.mu.Unlock()
	select {
	case e.pulses <- struct{}{}:
	default:
	}
}

func (e *Engine) pulseDistance(key sample) float64 {
	dx := key.center[0] - e.pulseCenter[0]
	dy := key.center[1] - e.pulseCenter[1]
	if e.pulseStyle == "diamond" {
		return math.Abs(dx) + math.Abs(dy)
	}
	return math.Hypot(dx, dy)
}

func (e *Engine) CancelModePulse() {
	e.mu.Lock()
	hadPulse := !e.pulseStart.IsZero()
	e.pulseStart = time.Time{}
	e.mu.Unlock()
	if !hadPulse {
		return
	}
	// A queued wake-up carries no animation state, so it cannot resurrect a
	// cancelled pulse. Wake the loop to clear the overlay's last frame as well.
	select {
	case e.pulses <- struct{}{}:
	default:
	}
}

func (e *Engine) Config() Config {
	e.mu.Lock()
	defer e.mu.Unlock()
	return e.config
}

func (e *Engine) SetBrightness(level int) {
	e.mu.Lock()
	defer e.mu.Unlock()
	e.config.Brightness = level
}

func (e *Engine) LastError() string {
	e.mu.Lock()
	defer e.mu.Unlock()
	return e.lastError
}

func (e *Engine) loop(interval time.Duration) {
	defer close(e.done)
	var timer *time.Timer
	var timerChannel <-chan time.Time
	for {
		select {
		case <-e.stop:
			if timer != nil {
				timer.Stop()
			}
			return
		case name := <-e.presses:
			e.addPoint(name)
			if timerChannel == nil {
				timer = time.NewTimer(0)
				timerChannel = timer.C
			}
		case <-e.pulses:
			if timerChannel == nil {
				timer = time.NewTimer(0)
				timerChannel = timer.C
			}
		case <-timerChannel:
			frame, active := e.render(time.Now())
			if err := e.hardware.CommitFrame(frame, usb.CommitOptions{}); err != nil {
				e.mu.Lock()
				e.lastError = err.Error()
				e.mu.Unlock()
				return
			}
			if active {
				timer.Reset(interval)
				timerChannel = timer.C
			} else {
				timerChannel = nil
			}
		}
	}
}

func (e *Engine) addPoint(name string) {
	e.mu.Lock()
	defer e.mu.Unlock()
	key, ok := e.byName[name]
	if !ok {
		return
	}
	color := e.palette[e.colorIndex%len(e.palette)]
	e.colorIndex++
	e.points = append(e.points, point{
		center: key.center,
		life:   1.55,
		speed:  math.Max(80, e.pitch*7.5),
		width:  math.Max(8, e.pitch*0.82),
		color:  color,
	})
}

func (e *Engine) render(now time.Time) (usb.Frame, bool) {
	e.mu.Lock()
	defer e.mu.Unlock()
	delta := now.Sub(e.last).Seconds()
	if delta <= 0 || delta > 0.2 {
		delta = 1.0 / 60.0
	}
	e.last = now
	active := e.points[:0]
	for _, ripple := range e.points {
		ripple.age += delta
		ripple.radius += ripple.speed * delta
		if ripple.age < ripple.life && ripple.radius <= e.diagonal+e.pitch {
			active = append(active, ripple)
		}
	}
	e.points = active
	var frame usb.Frame
	pulseAge := now.Sub(e.pulseStart).Seconds()
	pulseActive := !e.pulseStart.IsZero() && pulseAge >= 0 && pulseAge < 1.5
	for _, key := range e.samples {
		var channels [3]float64
		if pulseActive {
			distance := e.pulseDistance(key)
			speed, width := e.pulseReach/1.2, e.pitch*0.8
			echo := 0.0
			switch e.pulseStyle {
			case "diamond":
				// Keep the two fronts distinct even on compact layouts.
				speed = e.pulseReach / 0.98
				width = math.Min(e.pitch*0.72, math.Max(1, speed*0.11))
				if pulseAge >= 0.26 {
					echo = 0.85 * math.Exp(-math.Pow((distance-(pulseAge-0.26)*speed)/(width*0.76), 2))
				}
			case "legacy":
				echo = 0.45 * math.Exp(-math.Pow((distance-pulseAge*speed+e.pitch*2)/(e.pitch*0.7), 2))
			}
			ring := math.Exp(-math.Pow((distance-pulseAge*speed)/width, 2))
			fade := math.Min(1, (1.5-pulseAge)/0.3)
			for channel := range channels {
				channels[channel] = math.Min(255, (float64(e.pulseColor[channel])*(ring+echo)+90*math.Pow(ring, 4))*fade)
			}
		}
		for _, ripple := range active {
			distance := math.Hypot(
				key.center[0]-ripple.center[0], key.center[1]-ripple.center[1],
			)
			difference := math.Abs(distance - ripple.radius)
			if difference > ripple.width {
				continue
			}
			intensity := (1 - difference/ripple.width) * (1 - ripple.age/ripple.life)
			if ripple.age < 0.18 && distance < e.pitch*0.65 {
				intensity = math.Max(intensity, (1-ripple.age/0.18)*0.9)
			}
			for channel := range channels {
				channels[channel] += float64(ripple.color[channel]) * intensity
			}
		}
		frame[key.led[0]][key.led[1]] = usb.RGB{
			clamp(channels[0]), clamp(channels[1]), clamp(channels[2]),
		}
	}
	return frame, len(active) > 0 || pulseActive
}

func clamp(value float64) byte {
	if value <= 0 {
		return 0
	}
	if value >= 255 {
		return 255
	}
	return byte(value)
}

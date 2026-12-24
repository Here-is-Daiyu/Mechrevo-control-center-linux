package keyboard

import (
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"sync"
	"time"

	"github.com/mechrevo/control-center/keyboardd/internal/keymap"
	"github.com/mechrevo/control-center/keyboardd/internal/ripple"
	"github.com/mechrevo/control-center/keyboardd/usb"
)

const SchemaVersion = 1
const DefaultBrightnessStep = 20

var (
	EffectIDs = map[string]byte{
		"single":    0x01,
		"breathing": 0x02,
		"wave":      0x03,
		"reactive":  0x04,
		"random":    0x04,
		"rainbow":   0x05,
		"ripple":    0x06,
		"marquee":   0x09,
		"raindrop":  0x0A,
		"aurora":    0x0E,
		"spark":     0x11,
		"fireworks": 0x11,
		"gaming":    0x15,
	}
	canonicalEffectNames = map[byte]string{
		0x01: "single",
		0x02: "breathing",
		0x03: "wave",
		0x04: "reactive",
		0x05: "rainbow",
		0x06: "ripple",
		0x09: "marquee",
		0x0A: "raindrop",
		0x0E: "aurora",
		0x11: "spark",
		0x15: "gaming",
	}
	ColorIDs = map[string]byte{
		"none": 0, "red": 1, "orange": 2, "yellow": 3, "green": 4,
		"blue": 5, "teal": 6, "purple": 7, "random": 8,
	}
	DirectionIDs = map[string]byte{
		"none": 0, "right": 1, "left": 2, "up": 3, "down": 4,
	}
)

type Hardware interface {
	SupportsWelcome() bool
	WriteWelcome(usb.WelcomeEffect) error
	IsConnected() bool
	GetFWVersion() (string, error)
	GetEffect() (usb.Effect, error)
	SetEffect(control, effectID, speed, brightness, color, direction byte, save bool) error
	SetBrightness(level byte) error
	TurnOff() error
	EnableUserMode(brightness byte) error
	CommitFrame(frame usb.Frame, options usb.CommitOptions) error
	Close()
}

type Opener func() (Hardware, error)

type FirmwareParams struct {
	Name       string `json:"name"`
	Speed      int    `json:"speed"`
	Brightness int    `json:"brightness"`
	Color      string `json:"color"`
	Direction  string `json:"direction"`
	Reactive   bool   `json:"reactive"`
}

type CustomRippleParams = ripple.Config

type EffectStatus struct {
	Name        string `json:"name"`
	ID          int    `json:"id"`
	Speed       int    `json:"speed"`
	Brightness  int    `json:"brightness"`
	Color       string `json:"color"`
	ColorID     int    `json:"color_id"`
	Direction   string `json:"direction"`
	DirectionID int    `json:"direction_id"`
	Reactive    bool   `json:"reactive"`
	Save        bool   `json:"save"`
}

type Status struct {
	BrightnessStep          int                 `json:"brightness_step"`
	SystemBacklight         bool                `json:"system_backlight"`
	WelcomeSupported        bool                `json:"welcome_supported"`
	WelcomePreviewSupported bool                `json:"welcome_preview_supported"`
	WelcomeSent             bool                `json:"welcome_sent,omitempty"`
	SchemaVersion           int                 `json:"schema_version"`
	Owner                   string              `json:"owner"`
	Available               bool                `json:"available"`
	Connected               bool                `json:"connected"`
	Writable                bool                `json:"writable"`
	StateAuthority          string              `json:"state_authority"`
	HIDEffectReadback       bool                `json:"hid_effect_readback"`
	FWVersion               string              `json:"fw_version"`
	Mode                    string              `json:"mode"`
	Effect                  *EffectStatus       `json:"effect"`
	CustomRipple            *CustomRippleParams `json:"custom_ripple,omitempty"`
	IdleTimer               IdleTimerStatus     `json:"idle_timer"`
	Recovery                RecoveryStatus      `json:"recovery"`
	ModeEffect              ModeEffectStatus    `json:"mode_effect"`
	LastError               string              `json:"last_error,omitempty"`
	ObservedUTC             string              `json:"observed_utc"`
}

type storedConfig struct {
	BrightnessStep     int                 `json:"brightness_step,omitempty"`
	SchemaVersion      int                 `json:"schema_version"`
	Mode               string              `json:"mode,omitempty"`
	Firmware           *FirmwareParams     `json:"firmware,omitempty"`
	CustomRipple       *CustomRippleParams `json:"custom_ripple,omitempty"`
	IdleTimeoutSeconds int                 `json:"idle_timeout_seconds"`
}

type Controller struct {
	mu                   sync.Mutex
	closed               bool
	closeError           error
	opener               Opener
	hardware             Hardware
	configPath           string
	lastError            string
	layout               *keymap.Layout
	renderer             *ripple.Engine
	activeConfig         storedConfig
	brightnessStep       int
	backlight            *backlightSession
	idleTimeoutSeconds   int
	idleInputDeviceCount int
	idleSleeping         bool
	idleSnapshot         *runtimeSnapshot
	idleTimer            *time.Timer
	idleGeneration       uint64
	idleLastActivity     time.Time
	idleLastTransition   time.Time
	idleLastError        string
	recovery             RecoveryStatus
	recoveryLastAttempt  time.Time
	recoveryReopen       bool
	recoveryForce        bool
	recoveryPowerUntil   time.Time
	recoveryPowerStep    bool
	recoveryLastProbe    time.Time
	modeEffect           ModeEffectStatus
	modeEffectSnapshot   *runtimeSnapshot
	modeEffectMarker     usb.Effect
	modeEffectTimer      *time.Timer
	modeEffectGeneration uint64
}

func NewController(opener Opener, configPath string) *Controller {
	return &Controller{opener: opener, configPath: configPath, brightnessStep: DefaultBrightnessStep}
}

func (c *Controller) ConfigureLayout(layout *keymap.Layout) {
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.closed {
		return
	}
	c.layout = layout
}

func DefaultOpener() (Hardware, error) {
	device, err := usb.New()
	if err != nil {
		return nil, err
	}
	return usb.NewActor(device), nil
}

func (c *Controller) Close() error {
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.closed {
		return c.closeError
	}
	c.stopIdleTimerLocked()
	if err := c.finishModeEffectLocked(); err != nil {
		c.closeError = err
	}
	if c.idleSleeping {
		if err := c.wakeFromIdleLocked(); err != nil {
			c.closeError = fmt.Errorf("daemon shutdown restore failed: %w", err)
			c.idleLastError = c.closeError.Error()
		}
	}
	c.disconnectLocked()
	c.closed = true
	return c.closeError
}

func (c *Controller) disconnectLocked() {
	c.stopRendererLocked()
	if c.hardware != nil {
		c.hardware.Close()
		c.hardware = nil
	}
}

func (c *Controller) stopRendererLocked() {
	if c.renderer != nil {
		c.renderer.Stop()
		c.renderer = nil
	}
}

func (c *Controller) hardwareLocked() (Hardware, error) {
	if c.closed {
		return nil, fmt.Errorf("keyboard controller is closed")
	}
	if c.hardware != nil && c.hardware.IsConnected() {
		return c.hardware, nil
	}
	if c.hardware != nil {
		c.markRecoveryLocked("usb-disconnected")
	}
	c.disconnectLocked()
	hardware, err := c.opener()
	if err != nil {
		return nil, err
	}
	c.hardware = hardware
	return hardware, nil
}

func reverseLookup(values map[string]byte, value byte, fallback string) string {
	for name, candidate := range values {
		if candidate == value {
			return name
		}
	}
	return fmt.Sprintf("%s-0x%02x", fallback, value)
}

func decodeEffect(effect usb.Effect) *EffectStatus {
	direction := effect[4] & 0x0F
	return &EffectStatus{
		Name:        canonicalEffectName(effect[0]),
		ID:          int(effect[0]),
		Speed:       int(effect[1]),
		Brightness:  int(effect[2]),
		Color:       reverseLookup(ColorIDs, effect[3], "unknown"),
		ColorID:     int(effect[3]),
		Direction:   reverseLookup(DirectionIDs, direction, "unknown"),
		DirectionID: int(direction),
		Reactive:    effect[4]&0x10 != 0,
		Save:        effect[5] != 0,
	}
}

func canonicalEffectName(effectID byte) string {
	if name, ok := canonicalEffectNames[effectID]; ok {
		return name
	}
	return fmt.Sprintf("unknown-0x%02x", effectID)
}

func unavailableStatus(reason string) Status {
	return Status{
		SchemaVersion:     SchemaVersion,
		Owner:             "mechrevo-control-center-keyboardd",
		Available:         true,
		Connected:         false,
		Writable:          false,
		StateAuthority:    "unavailable",
		HIDEffectReadback: false,
		FWVersion:         "unavailable",
		Mode:              "unavailable",
		LastError:         reason,
		ObservedUTC:       time.Now().UTC().Format(time.RFC3339Nano),
	}
}

func (c *Controller) statusLocked() (result Status) {
	defer func() {
		result.Recovery = c.recovery
		result.ModeEffect = c.modeEffect
		result.BrightnessStep = c.brightnessStep
		result.SystemBacklight = result.Connected && c.backlight != nil && c.backlight.last >= 0
	}()
	hardware, err := c.hardwareLocked()
	if err != nil {
		c.lastError = err.Error()
		status := unavailableStatus(c.lastError)
		status.IdleTimer = c.idleStatusLocked()
		return status
	}
	defer func() {
		result.WelcomeSupported = result.Writable && hardware.SupportsWelcome()
		result.WelcomePreviewSupported = result.WelcomeSupported && !c.idleSleeping &&
			(result.Mode == "firmware" || result.Mode == "custom") &&
			result.Effect != nil && result.Effect.Brightness > 0 &&
			result.Effect.Brightness <= usb.MaxBrightness
	}()
	effect, err := hardware.GetEffect()
	if err != nil {
		c.lastError = fmt.Sprintf("HID 0x88 GetEffect failed: %v", err)
		c.markRecoveryLocked("hid-read-error")
		c.disconnectLocked()
		status := unavailableStatus(c.lastError)
		status.IdleTimer = c.idleStatusLocked()
		return status
	}
	if c.idleSleeping && c.idleSnapshot != nil {
		return c.idleSleepingStatusLocked(hardware, effect)
	}
	c.observeRendererEffectLocked(effect, time.Now())
	if c.renderer != nil {
		config := c.renderer.Config()
		firmware := "unknown"
		if value, fwError := hardware.GetFWVersion(); fwError == nil {
			firmware = value
		}
		c.lastError = ""
		return Status{
			SchemaVersion: SchemaVersion, Owner: "mechrevo-control-center-keyboardd",
			Available: true, Connected: true, Writable: true,
			StateAuthority:    "software-ripple+hid-user-mode-0x88",
			HIDEffectReadback: true, FWVersion: firmware, Mode: "custom",
			Effect: &EffectStatus{
				Name: "ripple", ID: 0x33, Brightness: config.Brightness,
				Color: "software-palette", Direction: "none",
			},
			CustomRipple: &config,
			IdleTimer:    c.idleStatusLocked(),
			ObservedUTC:  time.Now().UTC().Format(time.RFC3339Nano),
		}
	}
	firmware := "unknown"
	if value, fwError := hardware.GetFWVersion(); fwError == nil {
		firmware = value
	}
	mode := "firmware"
	if effect[0] == 0x33 || (effect[0] == 0 && c.recovery.Pending && c.activeConfig.Mode == "custom") {
		mode = "custom-paused"
		if c.lastError == "" {
			c.lastError = "software user mode has no active renderer; reapply a keyboard effect"
		}
	} else {
		c.lastError = ""
	}
	return Status{
		SchemaVersion:     SchemaVersion,
		Owner:             "mechrevo-control-center-keyboardd",
		Available:         true,
		Connected:         true,
		Writable:          true,
		StateAuthority:    "hid-get-effect-0x88",
		HIDEffectReadback: true,
		FWVersion:         firmware,
		Mode:              mode,
		Effect:            decodeEffect(effect),
		IdleTimer:         c.idleStatusLocked(),
		LastError:         c.lastError,
		ObservedUTC:       time.Now().UTC().Format(time.RFC3339Nano),
	}
}

func (c *Controller) Status() Status {
	c.mu.Lock()
	defer c.mu.Unlock()
	status := c.statusLocked()
	c.publishStatusLocked(status)
	return status
}

func (c *Controller) commandStatusLocked() (Status, error) {
	status := c.statusLocked()
	authoritative := status.StateAuthority == "hid-get-effect-0x88" ||
		status.StateAuthority == "software-ripple+hid-user-mode-0x88"
	if !status.Available || !status.Connected || !status.Writable ||
		!status.HIDEffectReadback || !authoritative || status.Effect == nil {
		reason := status.LastError
		if reason == "" {
			reason = "final status did not contain a complete HID effect read-back"
		}
		return Status{}, fmt.Errorf("authoritative command status unavailable: %s", reason)
	}
	return status, nil
}

func (c *Controller) verifiedCommandStatusLocked(
	expected usb.Effect,
	expectedMode string,
) (Status, error) {
	status, err := c.commandStatusLocked()
	if err != nil {
		return Status{}, err
	}
	direction := byte(status.Effect.DirectionID)
	if status.Effect.Reactive {
		direction |= 0x10
	}
	save := byte(0)
	if status.Effect.Save {
		save = 1
	}
	actual := usb.Effect{
		byte(status.Effect.ID),
		byte(status.Effect.Speed),
		byte(status.Effect.Brightness),
		byte(status.Effect.ColorID),
		direction,
		save,
	}
	if status.Mode != expectedMode || actual != expected {
		return Status{}, fmt.Errorf(
			"authoritative command status mismatch: mode/effect got %q/%v, expected %q/%v",
			status.Mode, actual, expectedMode, expected,
		)
	}
	return status, nil
}

func (c *Controller) rollbackCommandLocked(
	snapshot *runtimeSnapshot,
	operationError error,
) error {
	restoreError := c.restoreRuntimeSnapshotLocked(snapshot)
	c.armIdleTimerLocked()
	if restoreError == nil {
		return operationError
	}
	c.lastError = fmt.Sprintf(
		"%v; restore previous keyboard state failed: %v",
		operationError, restoreError,
	)
	return markCommandOutcomeUnknown(fmt.Errorf(
		"%w; restore previous keyboard state failed: %v",
		operationError, restoreError,
	))
}

func (c *Controller) completeCommandLocked(
	status Status,
	config storedConfig,
	persistenceLabel string,
	persistConfig bool,
) Status {
	c.activeConfig = config
	c.recoveryPowerStep = false
	c.clearRecoveryLocked(false)
	status.Recovery = c.recovery
	if persistConfig {
		if err := c.saveActiveLocked(); err != nil {
			message := fmt.Sprintf(
				"%s applied but config persistence failed: %v",
				persistenceLabel, err,
			)
			c.lastError = message
			status.LastError = message
		}
	}
	c.armIdleTimerLocked()
	c.publishStatusLocked(status)
	return status
}

func validateFirmware(params FirmwareParams) (string, byte, byte, byte, error) {
	effect, ok := EffectIDs[params.Name]
	if !ok {
		return "", 0, 0, 0, fmt.Errorf("unknown firmware effect %q", params.Name)
	}
	if params.Speed < 0 || params.Speed > 10 {
		return "", 0, 0, 0, fmt.Errorf("speed must be between 0 and 10")
	}
	if err := usb.ValidateBrightness(params.Brightness); err != nil {
		return "", 0, 0, 0, err
	}
	color, ok := ColorIDs[params.Color]
	if !ok {
		return "", 0, 0, 0, fmt.Errorf("unknown firmware color %q", params.Color)
	}
	direction, ok := DirectionIDs[params.Direction]
	if !ok {
		return "", 0, 0, 0, fmt.Errorf("unknown firmware direction %q", params.Direction)
	}
	if params.Reactive {
		direction |= 0x10
	}
	return canonicalEffectName(effect), effect, color, direction, nil
}

func (c *Controller) SetFirmwareEffect(params FirmwareParams) (Status, error) {
	canonicalName, effectID, colorID, directionID, err := validateFirmware(params)
	if err != nil {
		return Status{}, err
	}
	params.Name = canonicalName
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.setFirmwareEffectLocked(
		params, effectID, colorID, directionID, true,
	)
}

func (c *Controller) setFirmwareEffectLocked(
	params FirmwareParams,
	effectID byte,
	colorID byte,
	directionID byte,
	persistConfig bool,
) (Status, error) {
	if err := c.beginUserCommandLocked(); err != nil {
		return Status{}, err
	}
	snapshot, hardware, err := c.captureRuntimeSnapshotLocked(
		"firmware effect change",
	)
	if err != nil {
		c.armIdleTimerLocked()
		return Status{}, err
	}
	c.stopRendererLocked()
	expected := usb.Effect{
		effectID, byte(params.Speed), byte(params.Brightness),
		colorID, directionID, 0,
	}
	if err := hardware.SetEffect(
		0x02, effectID, byte(params.Speed), byte(params.Brightness),
		colorID, directionID, false,
	); err != nil {
		return Status{}, c.rollbackCommandLocked(
			snapshot, fmt.Errorf("HID SetEffect failed: %w", err),
		)
	}
	actual, err := hardware.GetEffect()
	if err != nil {
		return Status{}, c.rollbackCommandLocked(
			snapshot, fmt.Errorf("HID effect read-back failed: %w", err),
		)
	}
	if actual != expected {
		return Status{}, c.rollbackCommandLocked(
			snapshot,
			fmt.Errorf(
				"HID effect read-back mismatch: got %v, expected %v",
				actual, expected,
			),
		)
	}
	status, err := c.verifiedCommandStatusLocked(expected, "firmware")
	if err != nil {
		return Status{}, c.rollbackCommandLocked(snapshot, err)
	}
	config := storedConfig{
		SchemaVersion: SchemaVersion, Mode: "firmware", Firmware: &params,
		IdleTimeoutSeconds: c.idleTimeoutSeconds,
	}
	return c.completeCommandLocked(
		status, config, "effect", persistConfig,
	), nil
}

func (c *Controller) SetBrightness(level int) (Status, error) {
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.setBrightnessLocked(level, 0)
}

// Only the dedicated AP-owned scan events call this. Resolve the next stop
// from the actual HID snapshot under the same lock as the write.
func (c *Controller) StepBrightness(direction int) (Status, error) {
	if direction != -1 && direction != 1 {
		return Status{}, fmt.Errorf("invalid brightness direction")
	}
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.setBrightnessLocked(0, direction)
}

func (c *Controller) setBrightnessLocked(level, direction int) (Status, error) {
	if err := usb.ValidateBrightness(level); err != nil {
		return Status{}, err
	}
	if err := c.beginUserCommandLocked(); err != nil {
		return Status{}, err
	}
	snapshot, hardware, err := c.captureRuntimeSnapshotLocked(
		"brightness change",
	)
	if err != nil {
		c.armIdleTimerLocked()
		return Status{}, err
	}
	if snapshot.mode == "unrestorable-user-mode" {
		c.armIdleTimerLocked()
		return Status{}, fmt.Errorf("software user mode has no renderer; reapply a full keyboard effect before changing brightness")
	}
	before := snapshot.activeEffect()
	if direction != 0 {
		current, step := int(before[2]), c.brightnessStep
		if err := usb.ValidateBrightness(current); err != nil {
			c.armIdleTimerLocked()
			return Status{}, err
		}
		if direction > 0 {
			level = min(usb.MaxBrightness, (current/step+1)*step)
		} else {
			level = max(0, (current-1)/step*step)
		}
		if level == current {
			c.armIdleTimerLocked()
			status, err := c.verifiedCommandStatusLocked(before, snapshot.mode)
			if err == nil {
				c.publishStatusLocked(status)
			}
			return status, err
		}
	}
	if err := hardware.SetBrightness(byte(level)); err != nil {
		return Status{}, c.rollbackCommandLocked(
			snapshot, fmt.Errorf("HID SetBrightness failed: %w", err),
		)
	}
	after, err := hardware.GetEffect()
	if err != nil {
		return Status{}, c.rollbackCommandLocked(
			snapshot, fmt.Errorf("HID brightness read-back failed: %w", err),
		)
	}
	expected := before
	expected[2] = byte(level)
	if after != expected {
		return Status{}, c.rollbackCommandLocked(
			snapshot,
			fmt.Errorf(
				"HID brightness read-back mismatch: got %v, expected %v",
				after, expected,
			),
		)
	}
	var config storedConfig
	if c.renderer != nil {
		c.renderer.SetBrightness(level)
		rendererConfig := c.renderer.Config()
		config = storedConfig{
			SchemaVersion: SchemaVersion, Mode: "custom", CustomRipple: &rendererConfig,
			IdleTimeoutSeconds: c.idleTimeoutSeconds,
		}
	} else {
		params, decodeError := firmwareParamsFromEffect(after)
		if decodeError != nil {
			return Status{}, c.rollbackCommandLocked(snapshot, decodeError)
		}
		config = storedConfig{
			SchemaVersion: SchemaVersion, Mode: "firmware", Firmware: &params,
			IdleTimeoutSeconds: c.idleTimeoutSeconds,
		}
	}
	status, err := c.verifiedCommandStatusLocked(expected, snapshot.mode)
	if err != nil {
		return Status{}, c.rollbackCommandLocked(snapshot, err)
	}
	return c.completeCommandLocked(status, config, "brightness", true), nil
}

func (c *Controller) SetCustomRipple(params CustomRippleParams) (Status, error) {
	if err := ripple.Validate(params); err != nil {
		return Status{}, err
	}
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.setCustomRippleLocked(params, true)
}

func (c *Controller) setCustomRippleLocked(
	params CustomRippleParams,
	persistConfig bool,
) (Status, error) {
	if err := c.beginUserCommandLocked(); err != nil {
		return Status{}, err
	}
	if c.layout == nil {
		c.armIdleTimerLocked()
		return Status{}, fmt.Errorf("keyboard physical layout is unavailable")
	}
	snapshot, hardware, err := c.captureRuntimeSnapshotLocked(
		"custom ripple change",
	)
	if err != nil {
		c.armIdleTimerLocked()
		return Status{}, err
	}
	c.stopRendererLocked()
	renderer, err := ripple.New(hardware, c.layout, params)
	if err != nil {
		return Status{}, c.rollbackCommandLocked(snapshot, err)
	}
	if err := renderer.Start(); err != nil {
		return Status{}, c.rollbackCommandLocked(
			snapshot, fmt.Errorf("start custom ripple: %w", err),
		)
	}
	c.renderer = renderer
	config := renderer.Config()
	expected := usb.Effect{0x33, 0, byte(config.Brightness), 0, 0, 0}
	status, err := c.verifiedCommandStatusLocked(expected, "custom")
	if err != nil {
		return Status{}, c.rollbackCommandLocked(snapshot, err)
	}
	stored := storedConfig{
		SchemaVersion: SchemaVersion, Mode: "custom", CustomRipple: &config,
		IdleTimeoutSeconds: c.idleTimeoutSeconds,
	}
	return c.completeCommandLocked(
		status, stored, "custom ripple", persistConfig,
	), nil
}

func (c *Controller) PressPhysicalKey(name string) {
	c.ObserveActivity(name)
}

func (c *Controller) saveLocked(config storedConfig) error {
	config.BrightnessStep = c.brightnessStep
	if config.Mode == "custom" && config.CustomRipple != nil {
		if err := ripple.Validate(*config.CustomRipple); err != nil {
			return fmt.Errorf("runtime brightness cannot be persisted: %w", err)
		}
	}
	if config.Mode == "firmware" && config.Firmware != nil {
		if _, _, _, _, err := validateFirmware(*config.Firmware); err != nil {
			return fmt.Errorf("runtime firmware effect cannot be persisted: %w", err)
		}
	}
	if c.configPath == "" {
		return nil
	}
	directory := filepath.Dir(c.configPath)
	if err := os.MkdirAll(directory, 0o700); err != nil {
		return err
	}
	body, err := json.MarshalIndent(config, "", "  ")
	if err != nil {
		return err
	}
	temporary, err := os.CreateTemp(directory, ".keyboard.json.*")
	if err != nil {
		return err
	}
	temporaryName := temporary.Name()
	defer os.Remove(temporaryName)
	if err := temporary.Chmod(0o600); err != nil {
		temporary.Close()
		return err
	}
	if _, err := temporary.Write(append(body, '\n')); err != nil {
		temporary.Close()
		return err
	}
	if err := temporary.Sync(); err != nil {
		temporary.Close()
		return err
	}
	if err := temporary.Close(); err != nil {
		return err
	}
	return os.Rename(temporaryName, c.configPath)
}

// Keep the preference independent of transient effects, idle and recovery.
// Editing only the step must never snapshot or rewrite the current RGB mode.
func (c *Controller) SetBrightnessStep(step int) (Status, error) {
	if step < 1 || step > usb.MaxBrightness {
		return Status{}, fmt.Errorf("brightness step must be between 1 and %d", usb.MaxBrightness)
	}
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.closed {
		return Status{}, fmt.Errorf("keyboard controller is closed")
	}
	config := storedConfig{SchemaVersion: SchemaVersion, Mode: "preferences"}
	if c.configPath != "" {
		body, err := os.ReadFile(c.configPath)
		if err == nil {
			config = storedConfig{}
			if err := json.Unmarshal(body, &config); err != nil || config.SchemaVersion != SchemaVersion {
				return Status{}, fmt.Errorf("cannot update unsupported keyboard config")
			}
		} else if !errors.Is(err, os.ErrNotExist) {
			return Status{}, err
		}
	}
	previous := c.brightnessStep
	c.brightnessStep = step
	if err := c.saveLocked(config); err != nil {
		c.brightnessStep = previous
		return Status{}, fmt.Errorf("persist brightness step: %w", err)
	}
	return c.statusLocked(), nil
}

func (c *Controller) Restore() error {
	if c.configPath == "" {
		return nil
	}
	body, err := os.ReadFile(c.configPath)
	if errors.Is(err, os.ErrNotExist) {
		return nil
	}
	if err != nil {
		return err
	}
	var config storedConfig
	if err := json.Unmarshal(body, &config); err != nil {
		return fmt.Errorf("decode keyboard config: %w", err)
	}
	if config.SchemaVersion != SchemaVersion {
		return fmt.Errorf("unsupported keyboard config schema")
	}
	if !validIdleTimeout(config.IdleTimeoutSeconds) {
		return fmt.Errorf("unsupported idle timeout %d seconds", config.IdleTimeoutSeconds)
	}
	if config.BrightnessStep == 0 {
		config.BrightnessStep = DefaultBrightnessStep
	} else if config.BrightnessStep < 1 || config.BrightnessStep > usb.MaxBrightness {
		return fmt.Errorf("unsupported brightness step %d", config.BrightnessStep)
	}
	var firmwareParams FirmwareParams
	var firmwareEffectID byte
	var firmwareColorID byte
	var firmwareDirectionID byte
	var customParams CustomRippleParams
	switch config.Mode {
	case "preferences":
		// No effect has been saved yet.
	case "", "firmware":
		if config.Firmware == nil {
			return fmt.Errorf("firmware config is missing")
		}
		firmwareParams = *config.Firmware
		canonicalName, effectID, colorID, directionID, validateError :=
			validateFirmware(firmwareParams)
		if validateError != nil {
			return validateError
		}
		firmwareParams.Name = canonicalName
		firmwareEffectID = effectID
		firmwareColorID = colorID
		firmwareDirectionID = directionID
	case "custom":
		if config.CustomRipple == nil {
			return fmt.Errorf("custom ripple config is missing")
		}
		customParams = *config.CustomRipple
		if validateError := ripple.Validate(customParams); validateError != nil {
			return validateError
		}
	default:
		return fmt.Errorf("unsupported keyboard mode %q", config.Mode)
	}

	c.mu.Lock()
	defer c.mu.Unlock()
	if c.closed {
		return fmt.Errorf("keyboard controller is closed")
	}
	if c.idleSleeping {
		return fmt.Errorf("cannot restore keyboard config while idle sleep is active")
	}
	c.brightnessStep = config.BrightnessStep
	if config.Mode == "preferences" {
		return nil
	}
	previousConfig := c.activeConfig
	previousTimeout := c.idleTimeoutSeconds
	previousActivity := c.idleLastActivity
	previousIdleError := c.idleLastError
	c.idleTimeoutSeconds = config.IdleTimeoutSeconds
	var restoreError error
	switch config.Mode {
	case "", "firmware":
		_, restoreError = c.setFirmwareEffectLocked(
			firmwareParams,
			firmwareEffectID,
			firmwareColorID,
			firmwareDirectionID,
			false,
		)
	case "custom":
		_, restoreError = c.setCustomRippleLocked(customParams, false)
	}
	if restoreError != nil {
		c.activeConfig = previousConfig
		c.idleTimeoutSeconds = previousTimeout
		c.idleLastActivity = previousActivity
		c.idleLastError = previousIdleError
		c.armIdleTimerLocked()
		return restoreError
	}
	return nil
}

func (c *Controller) RestoreWithLegacy(legacyPath string) error {
	if _, err := os.Stat(c.configPath); err == nil {
		return c.Restore()
	} else if !errors.Is(err, os.ErrNotExist) {
		return err
	}
	body, err := os.ReadFile(legacyPath)
	if errors.Is(err, os.ErrNotExist) {
		return nil
	}
	if err != nil {
		return err
	}
	var legacy struct {
		ActiveMode string `json:"active_mode"`
		Custom     struct {
			Type string `json:"type"`
			CustomRippleParams
		} `json:"custom"`
		Firmware *FirmwareParams `json:"firmware"`
	}
	if err := json.Unmarshal(body, &legacy); err != nil {
		return fmt.Errorf("decode legacy keyboard config: %w", err)
	}
	var status Status
	switch legacy.ActiveMode {
	case "custom":
		if legacy.Custom.Type != "ripple" {
			return fmt.Errorf("legacy custom effect %q is not supported", legacy.Custom.Type)
		}
		status, err = c.SetCustomRipple(legacy.Custom.CustomRippleParams)
	case "firmware":
		if legacy.Firmware == nil {
			return fmt.Errorf("legacy firmware config is missing")
		}
		status, err = c.SetFirmwareEffect(*legacy.Firmware)
	default:
		return fmt.Errorf("legacy active mode %q is not supported", legacy.ActiveMode)
	}
	if err != nil {
		return err
	}
	if status.LastError != "" {
		return fmt.Errorf(
			"legacy keyboard config applied but migration persistence is incomplete: %s",
			status.LastError,
		)
	}
	return nil
}

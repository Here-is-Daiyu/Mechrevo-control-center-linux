package keyboard

import (
	"errors"
	"testing"

	"github.com/mechrevo/control-center/keyboardd/usb"
)

type welcomeFixture struct {
	*fakeHardware
	writeErr error
	writes   int
}

func (f *welcomeFixture) SupportsWelcome() bool { return true }
func (f *welcomeFixture) WriteWelcome(w usb.WelcomeEffect) error {
	f.writes++
	f.effect = usb.Effect{w.Effect, w.Speed, w.Brightness, 1, w.Direction, 1}
	return f.writeErr
}

func TestWelcomeRestoresDailyAfterWrite(t *testing.T) {
	for _, writeErr := range []error{nil, errors.New("partial transfer")} {
		daily := usb.Effect{2, 5, 91, 2, 0, 0}
		f := &welcomeFixture{fakeHardware: &fakeHardware{connected: true, effect: daily}, writeErr: writeErr}
		c := NewController(func() (Hardware, error) { return f, nil }, "")
		speed, brightness := 5, 100
		params := WelcomeParams{Name: "wave", Speed: &speed, Brightness: &brightness, Direction: "left", Colors: []string{"00FF00"}}
		status, err := c.SetWelcomeEffect(params)
		if f.writes != 1 || f.effect != daily || status.WelcomeSent != (writeErr == nil) ||
			(err != nil) != (writeErr != nil) || IsCommandOutcomeUnknown(err) != (writeErr != nil) {
			t.Fatalf("write %v: status %+v, daily %v, error %v", writeErr, status, f.effect, err)
		}
	}
}

func TestPreviewWelcomeLeavesStorageAndExternalChangesAlone(t *testing.T) {
	daily := usb.Effect{2, 5, 91, 2, 0, 0}
	f := &welcomeFixture{fakeHardware: &fakeHardware{connected: true, effect: daily}}
	c := NewController(func() (Hardware, error) { return f, nil }, "")
	t.Cleanup(func() { _ = c.Close() })
	speed, brightness := 5, 100
	params := WelcomeParams{Name: "wave", Speed: &speed, Brightness: &brightness, Direction: "left", Colors: []string{"00FF00"}}
	if _, err := c.PreviewWelcomeEffect(params); err == nil || f.setEffectCalls != 0 {
		t.Fatal("preview accepted palette writes")
	}
	params.Colors = nil
	for _, external := range []bool{false, true} {
		status, err := c.PreviewWelcomeEffect(params)
		if err != nil || !status.ModeEffect.Active || status.ModeEffect.Mode != "welcome-preview" ||
			status.WelcomeSent || f.lastSave || f.effect != (usb.Effect{3, 5, 100, 1, 2, 0}) {
			t.Fatalf("preview: %+v, %v, %v", status, f.effect, err)
		}
		want := daily
		if external {
			f.effect[2] = 8
			want = f.effect
		}
		finishMode(t, c)
		if f.writes != 0 || f.lastSave || f.effect != want {
			t.Fatalf("after preview: %v, want %v", f.effect, want)
		}
	}
}

func TestPreviewRestoresSoftwareRipple(t *testing.T) {
	c, h := modeController(t)
	f := &welcomeFixture{fakeHardware: h}
	c.opener = func() (Hardware, error) { return f, nil }
	if _, err := c.SetCustomRipple(CustomRippleParams{
		Speed: .05, Brightness: 80, Color: [3]byte{1, 2, 3},
	}); err != nil {
		t.Fatal(err)
	}
	speed, brightness := 5, 0
	if _, err := c.PreviewWelcomeEffect(WelcomeParams{
		Name: "gaming", Speed: &speed, Brightness: &brightness, Direction: "none",
	}); err != nil {
		t.Fatal(err)
	}
	finishMode(t, c)
	status := c.Status()
	if status.Mode != "custom" || status.ModeEffect.Active || status.Effect.Brightness != 80 ||
		c.renderer.Config().Color != ([3]byte{1, 2, 3}) || f.writes != 0 {
		t.Fatalf("ripple not restored after preview: %+v", status)
	}
}

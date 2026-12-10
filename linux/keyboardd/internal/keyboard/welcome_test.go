package keyboard

import (
	"errors"
	"github.com/mechrevo/control-center/keyboardd/usb"
	"testing"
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
		daily := usb.Effect{2, 5, 25, 2, 0, 0}
		f := &welcomeFixture{fakeHardware: &fakeHardware{connected: true, effect: daily}, writeErr: writeErr}
		c := NewController(func() (Hardware, error) { return f, nil }, "")
		speed, brightness := 5, 36
		params := WelcomeParams{Name: "wave", Speed: &speed, Brightness: &brightness, Direction: "left", Colors: []string{"00FF00"}}
		status, err := c.SetWelcomeEffect(params)
		if f.writes != 1 || f.effect != daily || status.WelcomeSent != (writeErr == nil) ||
			(err != nil) != (writeErr != nil) || IsCommandOutcomeUnknown(err) != (writeErr != nil) {
			t.Fatalf("write %v: status %+v, daily %v, error %v", writeErr, status, f.effect, err)
		}
	}
}

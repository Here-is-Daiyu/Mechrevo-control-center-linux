package usb

import (
	"errors"
	"sync"
)

var errActorClosed = errors.New("USB actor is closed")

type actorResult struct {
	value any
	err   error
}

type actorDevice interface {
	SupportsWelcome() bool
	WriteWelcome(WelcomeEffect) error
	IsConnected() bool
	GetFWVersion() (string, error)
	GetEffect() (Effect, error)
	SetEffect(control, effectID, speed, brightness, color, direction byte, save bool) error
	SetBrightness(level byte) error
	TurnOff() error
	EnableUserMode(brightness byte) error
	CommitFrame(frame Frame, options CommitOptions) error
	Close()
}

type actorRequest struct {
	run   func(actorDevice) (any, error)
	reply chan actorResult
	close bool
}

// Actor is the sole runtime owner of Device and serializes every HID report.
type Actor struct {
	requests chan actorRequest
	done     chan struct{}

	// submitMu linearizes request admission with the close marker.
	submitMu sync.Mutex
	closing  bool
}

func NewActor(device *Device) *Actor {
	if device == nil {
		return nil
	}
	return newActor(device)
}

func newActor(device actorDevice) *Actor {
	if device == nil {
		return nil
	}
	actor := &Actor{
		requests: make(chan actorRequest, 32),
		done:     make(chan struct{}),
	}
	go actor.loop(device)
	return actor
}

func (a *Actor) loop(device actorDevice) {
	defer close(a.done)
	for request := range a.requests {
		if request.close {
			device.Close()
			return
		}
		value, err := request.run(device)
		request.reply <- actorResult{value: value, err: err}
	}
}

func (a *Actor) call(run func(actorDevice) (any, error)) (any, error) {
	if a == nil {
		return nil, errActorClosed
	}
	request := actorRequest{run: run, reply: make(chan actorResult, 1)}
	a.submitMu.Lock()
	if a.closing {
		a.submitMu.Unlock()
		return nil, errActorClosed
	}
	a.requests <- request
	a.submitMu.Unlock()
	result := <-request.reply
	return result.value, result.err
}

func (a *Actor) Close() {
	if a == nil {
		return
	}
	a.submitMu.Lock()
	if !a.closing {
		a.closing = true
		a.requests <- actorRequest{close: true}
	}
	a.submitMu.Unlock()
	<-a.done
}

func (a *Actor) IsConnected() bool {
	value, err := a.call(func(device actorDevice) (any, error) {
		return device.IsConnected(), nil
	})
	return err == nil && value.(bool)
}

func (a *Actor) GetFWVersion() (string, error) {
	value, err := a.call(func(device actorDevice) (any, error) {
		return device.GetFWVersion()
	})
	if err != nil {
		return "", err
	}
	return value.(string), nil
}

func (a *Actor) GetEffect() (Effect, error) {
	value, err := a.call(func(device actorDevice) (any, error) {
		return device.GetEffect()
	})
	if err != nil {
		return Effect{}, err
	}
	return value.(Effect), nil
}

func (a *Actor) SetEffect(control, effectID, speed, brightness, color, direction byte, save bool) error {
	_, err := a.call(func(device actorDevice) (any, error) {
		return nil, device.SetEffect(control, effectID, speed, brightness, color, direction, save)
	})
	return err
}

func (a *Actor) SetBrightness(level byte) error {
	_, err := a.call(func(device actorDevice) (any, error) {
		return nil, device.SetBrightness(level)
	})
	return err
}

func (a *Actor) TurnOff() error {
	_, err := a.call(func(device actorDevice) (any, error) {
		return nil, device.TurnOff()
	})
	return err
}

func (a *Actor) EnableUserMode(brightness byte) error {
	_, err := a.call(func(device actorDevice) (any, error) {
		return nil, device.EnableUserMode(brightness)
	})
	return err
}

func (a *Actor) CommitFrame(frame Frame, options CommitOptions) error {
	_, err := a.call(func(device actorDevice) (any, error) {
		return nil, device.CommitFrame(frame, options)
	})
	return err
}

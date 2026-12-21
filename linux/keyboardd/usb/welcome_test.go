package usb

import (
	"errors"
	"reflect"
	"testing"
)

func TestWelcomeReportSequence(t *testing.T) {
	w := WelcomeEffect{Effect: 3, Speed: 5, Brightness: 100, Direction: 1, Colors: [][3]byte{{0, 255, 0}, {1, 2, 3}}}
	want := [][8]byte{{0x14, 0, 1, 0, 255, 0, 0, 1}, {0x14, 0, 2, 1, 2, 3, 0, 1}, {8, 3, 3, 5, 100, 1, 1, 1}, {0x1a, 0, 1, 4, 0, 0, 0, 1}}
	for failAt := 0; failAt <= len(want); failAt++ {
		var got [][8]byte
		err := w.send(func(data []byte) error {
			got = append(got, [8]byte(data))
			if len(got) == failAt {
				return errors.New("short write")
			}
			return nil
		})
		limit := len(want)
		if failAt > 0 {
			limit = failAt
		}
		if (err != nil) != (failAt > 0) || !reflect.DeepEqual(got, want[:limit]) {
			t.Fatalf("failure at %d: %v, %v", failAt, got, err)
		}
	}
}

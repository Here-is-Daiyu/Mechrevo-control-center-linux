package keymap

import (
	"encoding/json"
	"fmt"
	"os"
)

type KeyInfo struct {
	LED  [2]int     `json:"led"`
	Phys [4]float64 `json:"phys"`
}

type fileLayout struct {
	Keymap map[string]KeyInfo `json:"keymap"`
}

type Layout struct {
	ByName map[string]KeyInfo
}

func Load(path string) (*Layout, error) {
	body, err := os.ReadFile(path)
	if err != nil {
		return nil, fmt.Errorf("read keyboard layout: %w", err)
	}
	var decoded fileLayout
	if err := json.Unmarshal(body, &decoded); err != nil {
		return nil, fmt.Errorf("decode keyboard layout: %w", err)
	}
	if len(decoded.Keymap) == 0 {
		return nil, fmt.Errorf("keyboard layout contains no keys")
	}
	for name, key := range decoded.Keymap {
		if key.LED[0] < 0 || key.LED[0] >= 6 || key.LED[1] < 0 || key.LED[1] >= 21 {
			return nil, fmt.Errorf("key %q has invalid LED coordinate %v", name, key.LED)
		}
		if key.Phys[2] <= 0 || key.Phys[3] <= 0 {
			return nil, fmt.Errorf("key %q has invalid physical bounds %v", name, key.Phys)
		}
	}
	return &Layout{ByName: decoded.Keymap}, nil
}

func (l *Layout) Bounds() (minX, minY, maxX, maxY float64) {
	minX, minY = 1e9, 1e9
	for _, key := range l.ByName {
		x, y, width, height := key.Phys[0], key.Phys[1], key.Phys[2], key.Phys[3]
		if x < minX {
			minX = x
		}
		if y < minY {
			minY = y
		}
		if x+width > maxX {
			maxX = x + width
		}
		if y+height > maxY {
			maxY = y + height
		}
	}
	return
}

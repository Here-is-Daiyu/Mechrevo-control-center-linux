package keymap

import (
	"os"
	"path/filepath"
	"testing"
)

func TestLoadValidatesLayoutAndBounds(t *testing.T) {
	path := filepath.Join(t.TempDir(), "layout.json")
	body := `{"keymap":{"A":{"led":[0,0],"phys":[1,2,10,12]},"B":{"led":[5,20],"phys":[15,3,9,10]}}}`
	if err := os.WriteFile(path, []byte(body), 0o600); err != nil {
		t.Fatal(err)
	}
	layout, err := Load(path)
	if err != nil {
		t.Fatal(err)
	}
	minX, minY, maxX, maxY := layout.Bounds()
	if minX != 1 || minY != 2 || maxX != 24 || maxY != 14 {
		t.Fatalf("bounds = %v %v %v %v", minX, minY, maxX, maxY)
	}
}

func TestLoadRejectsOutOfRangeLED(t *testing.T) {
	path := filepath.Join(t.TempDir(), "layout.json")
	if err := os.WriteFile(path, []byte(`{"keymap":{"A":{"led":[6,0],"phys":[0,0,1,1]}}}`), 0o600); err != nil {
		t.Fatal(err)
	}
	if _, err := Load(path); err == nil {
		t.Fatal("invalid LED coordinate was accepted")
	}
}

func TestBundledLayoutHas101UniqueLEDs(t *testing.T) {
	layout, err := Load("../../assets/keymap_phys.json")
	if err != nil {
		t.Fatal(err)
	}
	if len(layout.ByName) != 101 {
		t.Fatalf("key count = %d, want 101", len(layout.ByName))
	}
	used := make(map[[2]int]string, len(layout.ByName))
	for name, key := range layout.ByName {
		if previous, exists := used[key.LED]; exists {
			t.Errorf("keys %q and %q share LED coordinate %v", previous, name, key.LED)
		}
		used[key.LED] = name
	}
}

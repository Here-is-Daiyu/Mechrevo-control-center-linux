"""Debounce read-only input observations using distinct fresh cache samples."""
class InputStateSync:
    def __init__(self):
        self.stable = {}
        self.pending = {}
        self.sample = None
        self.source = None

    def observe(self, values, *, source, generation, fresh):
        if source != self.source:
            self.source = source
            self.sample = None
            self.stable.clear()
            self.pending.clear()
        if not fresh:
            self.pending.clear()
            return []
        if generation == self.sample:
            return []
        self.sample = generation
        changes = []
        for key, value in values.items():
            if type(value) is not bool:
                self.pending.pop(key, None)
                continue
            if key not in self.stable:
                self.stable[key] = value
            elif value == self.stable[key]:
                self.pending.pop(key, None)
            elif self.pending.get(key) == value:
                self.stable[key] = value
                self.pending.pop(key, None)
                changes.append((key, value))
            else:
                self.pending[key] = value
        return changes

package keyboard

import "errors"

// CommandOutcomeUnknownError marks a failed command whose previous hardware
// state could not be restored authoritatively. Callers must not treat the
// returned RPC error as proof that retrying the command is safe.
type CommandOutcomeUnknownError struct {
	Err error
}

func (e *CommandOutcomeUnknownError) Error() string { return e.Err.Error() }

func (e *CommandOutcomeUnknownError) Unwrap() error { return e.Err }

func markCommandOutcomeUnknown(err error) error {
	if err == nil || IsCommandOutcomeUnknown(err) {
		return err
	}
	return &CommandOutcomeUnknownError{Err: err}
}

// IsCommandOutcomeUnknown reports whether an error is unsafe to retry without
// a fresh authoritative reconciliation.
func IsCommandOutcomeUnknown(err error) bool {
	var target *CommandOutcomeUnknownError
	return errors.As(err, &target)
}

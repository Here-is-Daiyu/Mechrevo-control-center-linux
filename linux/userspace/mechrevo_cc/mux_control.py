"""Installed MUX lifecycle. The only mutating entry is the fixed root helper."""
from __future__ import annotations

import datetime as dt
import json
import os
from pathlib import Path
import re
import signal
import stat
import sys
import tempfile
import time

from .mux_evidence import assess, capture, load, save
from .mux_switch import run_mux_switch
from .mux_transaction import Execution, acquire_lock, collect, durable_json, sync_dir

STATE_DIR = Path('/var/lib/mechrevo-control-center-mux')
BOOT_ID = Path('/proc/sys/kernel/random/boot_id')
MODES = ('hybrid', 'dgpu')
TERMINAL = {'verified', 'blocked'}
STATES = TERMINAL | {'running', 'pending-reboot', 'review-required'}
ACTIVE = 'state.json'


def boot_id():
    value = BOOT_ID.read_text().strip()
    if not value:
        raise RuntimeError('boot identity is unavailable')
    return value


def trusted(path, directory=False):
    entry = path.lstat()
    kind = stat.S_ISDIR if directory else stat.S_ISREG
    if not kind(entry.st_mode) or entry.st_uid != 0 or entry.st_mode & 0o022:
        raise RuntimeError('untrusted MUX state path')


def read_state(directory=STATE_DIR):
    try:
        target = directory / ACTIVE
        trusted(directory.parent, directory=True)
        trusted(directory, directory=True)
        trusted(target)
    except FileNotFoundError:
        return {}
    with target.open(encoding='utf-8') as source:
        data = json.loads(source.read(16384))
    if not isinstance(data, dict) or not isinstance(data.get('state'), str) or data['state'] not in STATES or \
            data.get('target') not in MODES or not re.fullmatch(r'case-[0-9TZ-]+', str(data.get('case', ''))) or \
            not isinstance(data.get('boot_id'), str) or not data['boot_id']:
        raise ValueError('invalid MUX state record')
    return data


def publish(directory, data):
    # Only this small summary is readable by the desktop; raw evidence stays 0700.
    fd, name = tempfile.mkstemp(prefix='.state-', dir=directory)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as out:
            json.dump(data, out, ensure_ascii=False)
            out.write('\n')
            os.fchmod(out.fileno(), 0o644)
            out.flush()
            os.fsync(out.fileno())
        os.replace(name, directory / ACTIVE)
        sync_dir(directory)
    finally:
        Path(name).unlink(missing_ok=True)


def mkdir_state(directory):
    for path in (directory.parent, directory):
        path.mkdir(mode=0o755, exist_ok=True)
        trusted(path, directory=True)


def stage(target, directory=STATE_DIR):
    if target not in MODES:
        raise ValueError('select Hybrid or dGPU')
    with acquire_lock():
        mkdir_state(directory)
        old = read_state(directory)
        if old and old['state'] not in TERMINAL:
            return old | {'error': 'An earlier MUX transaction still needs reboot, verification or review.'}
        prepared, raw = collect(target)
        if prepared['blockers']:
            return {'state': 'blocked', 'error': '; '.join(prepared['blockers'])}
        stamp = dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%S-%fZ')
        case = directory / ('case-' + stamp)
        case.mkdir(mode=0o700)
        sync_dir(directory)
        save(case, 'before', prepared['before'], raw)
        durable_json(case, 'preparation.json', prepared)
        active = {'state': 'running', 'target': target, 'case': case.name,
                  'boot_id': prepared['before']['boot_id']}
        # Publish before stopping services or touching hardware. A crash cannot
        # make this attempt silently disappear or allow a second write.
        publish(directory, active)
        execution = Execution(case, prepared, raw, progress=lambda *_args, **_kwargs: None)
        try:
            run_mux_switch(target, execution.perform)
            if not execution.pre_reboot_saved or not execution.committed:
                raise RuntimeError('missing verified pre-reboot checkpoint')
            result = active | {'state': 'pending-reboot'}
        except (Exception, KeyboardInterrupt) as error:
            restore_errors = execution.restore_before_hardware()
            state = 'review-required' if execution.hardware_attempted or restore_errors else 'blocked'
            error_text = [str(error) or 'interrupted', *restore_errors]
            result = active | {'state': state, 'error': '; '.join(error_text)}
        durable_json(case, 'result.json', result | {
            'hardware_write_attempted': execution.hardware_attempted,
            'firmware_committed': execution.committed,
            'pre_reboot_saved': execution.pre_reboot_saved,
            'owned_runtime_masks': execution.owned_masks,
            'reboot_requested': False,
        })
        publish(directory, result)
        return result


def verify_boot(directory=STATE_DIR, *, settle_seconds=45):
    """One boot-time check. Wait for DRM; never send an EFI, selector or PCI write."""
    with acquire_lock():
        active = read_state(directory)
        if not active or active['state'] != 'pending-reboot' or active['boot_id'] == boot_id():
            return active
        case = directory / active['case']
        try:
            trusted(case, directory=True)
            before, before_raw = load(case, 'before')
            before['assessment'] = assess('before', before, before_raw)
            committed, committed_raw = load(case, 'pre-reboot')
            committed['assessment'] = assess('pre-reboot', committed, committed_raw, before, before_raw)
            if committed['assessment']['status'] != 'PASS' or before['boot_id'] != active['boot_id'] or \
                    before['target'] != active['target'] or before['switch_via'] != 'linux':
                raise ValueError('saved MUX transaction does not match the pending state')
            deadline = time.monotonic() + settle_seconds
            while True:
                current, raw = capture(active['target'])
                current['phase'] = 'post-reboot'
                current['assessment'] = assess('post-reboot', current, raw, before, before_raw, committed)
                passed = current['assessment']['status'] == 'PASS'
                if passed or time.monotonic() >= deadline:
                    break
                time.sleep(1)
            save(case, 'post-reboot', current, raw)
            result = active | {'state': 'verified' if passed else 'review-required',
                               'verified_boot_id': current['boot_id']}
            if not passed:
                result['error'] = 'The requested route could not be confirmed after reboot.'
        except (OSError, ValueError, KeyError, AssertionError, RuntimeError) as error:
            result = active | {'state': 'review-required', 'error': str(error)}
        publish(directory, result)
        return result


def main():
    args = sys.argv[1:]
    if os.geteuid() != 0 or not (args == ['verify-boot'] or
            len(args) == 2 and args[0] == 'stage' and args[1] in MODES):
        print('Expected root and stage hybrid|dgpu or verify-boot.', file=sys.stderr)
        return 2

    def interrupted(_signum, _frame):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, interrupted)
    signal.signal(signal.SIGHUP, interrupted)
    try:
        result = verify_boot() if args[0] == 'verify-boot' else stage(args[1])
    except (OSError, ValueError, RuntimeError, KeyError, KeyboardInterrupt) as error:
        result = {'error': str(error) or 'interrupted'}
    if args[0] == 'stage' and result.get('state') != 'pending-reboot' and not result.get('error'):
        result['error'] = 'The transaction did not reach the pending-reboot state.'
    print(json.dumps(result, ensure_ascii=False), flush=True)
    return 2 if result.get('error') else 0

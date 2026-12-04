"""Persistence for the system power-profile mapping; no hardware access."""

import json
import os
import stat
import tempfile
from pathlib import Path

SETTINGS_PATH = Path("/var/lib/mechrevo-control-center/settings/profile-sync.json")
CUSTOM_PROFILES = ("unchanged", "power-saver", "balanced", "performance")


def load_policy(path: Path | None) -> tuple[bool, str, str | None]:
    if path is None:
        return True, "unchanged", None
    try:
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or info.st_mode & 0o077 or info.st_size > 1024):
            raise ValueError("unsafe performance profile policy file")
        policy = json.loads(path.read_text())
        if (not isinstance(policy, dict) or set(policy) != {"enabled", "custom_profile"}
                or type(policy["enabled"]) is not bool or policy["custom_profile"] not in CUSTOM_PROFILES):
            raise ValueError("invalid performance profile policy")
        return policy["enabled"], policy["custom_profile"], None
    except FileNotFoundError:
        return True, "unchanged", None
    except (OSError, ValueError) as error:
        return False, "unchanged", str(error)


def save_policy(path: Path, enabled: bool, custom_profile: str) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, prefix=".profile-sync-", delete=False) as out:
        temporary = Path(out.name)
        try:
            json.dump({"enabled": enabled, "custom_profile": custom_profile}, out)
            out.write("\n")
            out.flush()
            os.fsync(out.fileno())
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)

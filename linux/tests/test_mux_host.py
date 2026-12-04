import errno
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "userspace"))
from mechrevo_cc.mux_host import scan_gpu_users


class MuxHostTests(unittest.TestCase):
    def test_gpu_users_and_unreadable_fds_are_distinguished_from_exiting_processes(self):
        with tempfile.TemporaryDirectory() as directory:
            proc = Path(directory)
            process = proc / "1"
            (process / "fd").mkdir(parents=True)
            (process / "comm").write_text("gpu-client\n")
            (process / "fd/3").symlink_to("/dev/nvidia0")
            users, errors = scan_gpu_users(proc)
            self.assertEqual(users[0]["device_nodes"], ["/dev/nvidia0"])
            self.assertEqual(errors, [])
            with patch("mechrevo_cc.mux_host.os.readlink", side_effect=PermissionError(errno.EACCES, "denied")):
                users, errors = scan_gpu_users(proc)
            self.assertEqual(users, [])
            self.assertTrue(errors)
            with patch("mechrevo_cc.mux_host.os.readlink", side_effect=FileNotFoundError(errno.ENOENT, "exited")):
                users, errors = scan_gpu_users(proc)
            self.assertEqual((users, errors), ([], []))

    def test_missing_process_view_is_not_a_complete_host_scan(self):
        with tempfile.TemporaryDirectory() as directory:
            users, errors = scan_gpu_users(Path(directory))
            self.assertEqual(users, [])
            self.assertTrue(errors)

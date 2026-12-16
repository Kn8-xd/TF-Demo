"""The adb forward (laptop port -> phone port) as one object. `up` reuses a
live forward and recreates a dead one; `down` removes it and verifies."""

from . import adb
from .errors import TFError


class AdbForward:
    def __init__(self, config, port):
        self.config = config
        self.port = port

    def is_live(self):
        local = "tcp:" + str(self.port)
        for local_p, remote_p in adb.forward_list(self.config):
            if local_p == local and remote_p == local:
                return True
        return False

    def ensure(self):
        """Create the forward if missing or stale-mapped. Returns 'reused' or 'created'."""
        if self.is_live():
            return "reused"
        local = "tcp:" + str(self.port)
        for local_p, _remote_p in adb.forward_list(self.config):
            if local_p == local:
                adb.forward_remove(self.config, self.port)
                break
        adb.forward_add(self.config, self.port)
        if not self.is_live():
            raise TFError("TF-ORCH-007", "adb forward for port " + str(self.port) + " did not stick.",
                          "Run: .\\platform-tools\\adb.exe forward --list, then retry.")
        return "created"

    def remove(self):
        if not self.is_live():
            return "absent"
        adb.forward_remove(self.config, self.port)
        if self.is_live():
            raise TFError("TF-ORCH-007", "adb forward for port " + str(self.port) + " would not go away.",
                          "Run: .\\platform-tools\\adb.exe forward --remove tcp:" + str(self.port) + " by hand.")
        return "removed"
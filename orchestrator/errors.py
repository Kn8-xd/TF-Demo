"""Every orchestrator failure carries a TF-ORCH code and a plain-English fix."""

class TFError(Exception):
    def __init__(self, code, message, fix=""):
        self.code = code
        self.message = message
        self.fix = fix
        full = code + ": " + message
        if fix:
            full += " Fix: " + fix
        super().__init__(full)
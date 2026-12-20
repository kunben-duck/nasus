"""Control signals raised at cooperative checkpoints (not model failures)."""


class AgentPause(Exception):
    def __init__(self, status: str, message: str):
        self.status = status
        self.message = message
        super().__init__(message)

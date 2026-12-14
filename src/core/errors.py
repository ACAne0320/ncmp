class TaskError(RuntimeError):
    """Public-safe error. Never include server text, credentials or request URLs."""


class UncertainSubmission(TaskError):
    """The server may have accepted the request. Never submit it again blindly."""

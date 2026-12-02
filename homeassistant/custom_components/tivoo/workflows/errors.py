class WorkflowCommandError(ValueError):
    """Stable workflow boundary error code without dependency exception text."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)

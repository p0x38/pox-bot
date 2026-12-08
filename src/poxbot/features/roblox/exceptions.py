class RobloxAPIError(RuntimeError):
    def __init__(
        self,
        status_code: int,
        message: str,
        *,
        retry_after: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.retry_after = retry_after


class RobloxRateLimitError(RobloxAPIError):
    pass

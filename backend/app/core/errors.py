"""Unified application error hierarchy for consistent HTTP & service error handling."""

from __future__ import annotations


class AppError(Exception):
    def __init__(
        self,
        code: str = "APP_ERROR",
        detail: str = "请求处理失败。",
        status: int = 400,
        headers: dict[str, str] | None = None,
    ):
        self.code = code
        self.detail = detail
        self.status = status
        self.headers = headers
        super().__init__(code)


class InputError(AppError):
    def __init__(
        self,
        code: str = "INVALID_MEDIA",
        detail: str = "视频无效、损坏或不符合支持的格式。",
        status: int = 422,
    ):
        super().__init__(code=code, detail=detail, status=status)


class AuthError(AppError):
    def __init__(self, code: str = "AUTH_REQUIRED", detail: str = "请先登录。", status: int = 401):
        super().__init__(code=code, detail=detail, status=status)


class ForbiddenError(AppError):
    def __init__(self, code: str = "FORBIDDEN", detail: str = "无权执行此操作。", status: int = 403):
        super().__init__(code=code, detail=detail, status=status)


class NotFoundError(AppError):
    def __init__(self, code: str = "NOT_FOUND", detail: str = "资源不存在。", status: int = 404):
        super().__init__(code=code, detail=detail, status=status)


class ConflictError(AppError):
    def __init__(self, code: str = "CONFLICT", detail: str = "当前状态不允许此操作。", status: int = 409):
        super().__init__(code=code, detail=detail, status=status)


class RateLimitError(AppError):
    def __init__(
        self,
        code: str = "RATE_LIMITED",
        detail: str = "请求过于频繁，请稍后重试。",
        retry_after: int | None = None,
    ):
        headers = {"Retry-After": str(max(1, retry_after))} if retry_after else None
        super().__init__(code=code, detail=detail, status=429, headers=headers)

"""跨层共享的业务错误，不依赖 HTTP 或 Java 客户端。"""

class BusinessError(Exception):
    def __init__(self, code, message, *, retry_after=None):
        self.code, self.message = code, message
        self.retry_after = retry_after
        super().__init__(message)

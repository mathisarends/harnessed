from typing import override

from .kernel import PluginDependencyIssue


class HarnessedError(Exception):
    pass


class ConfigError(HarnessedError, ValueError):
    pass


class DeclarationError(HarnessedError, TypeError):
    pass


class RecordError(HarnessedError, ValueError):
    pass


class LifecycleError(HarnessedError, RuntimeError):
    pass


class NotFoundError(HarnessedError, KeyError):
    @override
    def __str__(self) -> str:
        return Exception.__str__(self)


class ExtraNotInstalled(HarnessedError, ImportError):
    pass


class SandboxError(HarnessedError, RuntimeError):
    pass


class CommandTimeout(HarnessedError, TimeoutError):
    def __init__(self, message: str, *, stdout: str = "", stderr: str = "") -> None:
        super().__init__(message)
        self.stdout = stdout
        self.stderr = stderr


class SandboxTimeout(CommandTimeout, SandboxError):
    pass


class NetworkUnavailable(HarnessedError, RuntimeError):
    pass


class ProcessStartError(HarnessedError, OSError):
    pass


class ExecutableError(HarnessedError, RuntimeError):
    pass


class PluginConflict(ConfigError):
    pass


class WorkspaceConflict(PluginConflict):
    pass


class PluginDependencyError(ConfigError):
    def __init__(self, issues: tuple[PluginDependencyIssue, ...]) -> None:
        self.issues = issues
        super().__init__(_plugin_dependency_message(issues))


class PluginDependencyWarning(UserWarning):
    def __init__(self, issues: tuple[PluginDependencyIssue, ...]) -> None:
        self.issues = issues
        super().__init__(_plugin_dependency_message(issues))


def _plugin_dependency_message(issues: tuple[PluginDependencyIssue, ...]) -> str:
    details = "\n".join(_dependency_line(issue) for issue in issues)
    return f"Agent composition is incomplete:\n{details}"


def _dependency_line(issue: PluginDependencyIssue) -> str:
    if issue.missing:
        names = ", ".join(key.__name__ for key in issue.missing)
        return f"  {issue.plugin.name} requires {names}"
    return f"  {issue.plugin.name} is waiting"


class ToolNameConflict(ConfigError):
    pass


class SessionStateError(LifecycleError):
    pass


class SessionClosed(SessionStateError):
    pass


class RunUnavailable(SessionStateError):
    pass


class CommitTimeout(HarnessedError, TimeoutError):
    pass


class SessionFormatError(HarnessedError, ValueError):
    pass


class OutputTokenLimit(HarnessedError, RuntimeError):
    pass


class StreamOverflow(HarnessedError, RuntimeError):
    def __init__(self, capacity: int) -> None:
        self.capacity = capacity
        super().__init__(
            f"Event consumer exceeded its buffer of {capacity} events; "
            "consume events faster or increase the buffer before reconnecting"
        )


class ContextBudgetExceeded(HarnessedError, RuntimeError):
    def __init__(self, input_tokens: int, reserve_tokens: int, limit: int) -> None:
        self.input_tokens = input_tokens
        self.reserve_tokens = reserve_tokens
        self.limit = limit
        super().__init__(
            f"Context budget exceeded: {input_tokens} input + {reserve_tokens} reserved tokens "
            f"> {limit}. Reduce current input/tool schemas, retain fewer turns, or compact earlier."
        )


class OutputValidationError(HarnessedError, ValueError):
    pass


class OutputUnavailable(HarnessedError, RuntimeError):
    pass


class ApprovalUnavailable(HarnessedError, RuntimeError):
    pass


class ProviderError(HarnessedError, RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        body: str | None = None,
        retry_after: float | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.body = body
        self.retry_after = retry_after


class AuthError(ProviderError):
    pass


class RateLimited(ProviderError):
    pass


class ContextLengthExceeded(ProviderError):
    pass


class InvalidRequest(ProviderError):
    pass


class ProviderUnavailable(ProviderError):
    pass


__all__ = [
    "ApprovalUnavailable",
    "AuthError",
    "CommandTimeout",
    "CommitTimeout",
    "ConfigError",
    "ContextBudgetExceeded",
    "ContextLengthExceeded",
    "DeclarationError",
    "ExecutableError",
    "ExtraNotInstalled",
    "HarnessedError",
    "InvalidRequest",
    "LifecycleError",
    "NetworkUnavailable",
    "NotFoundError",
    "OutputTokenLimit",
    "OutputUnavailable",
    "OutputValidationError",
    "PluginConflict",
    "PluginDependencyError",
    "PluginDependencyWarning",
    "ProcessStartError",
    "ProviderError",
    "ProviderUnavailable",
    "RateLimited",
    "RecordError",
    "RunUnavailable",
    "SandboxError",
    "SandboxTimeout",
    "SessionClosed",
    "SessionFormatError",
    "SessionStateError",
    "StreamOverflow",
    "ToolNameConflict",
    "WorkspaceConflict",
]

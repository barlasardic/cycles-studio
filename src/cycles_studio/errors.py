"""Typed failures of the emulator adapter. Messages never quote worker output."""


class StudioError(Exception):
    """Base class. ``code`` is stable for programs, the message is for people."""

    code = "studio_error"


class FirmwareRejected(StudioError):
    """Missing, unreadable or unverified firmware. Nothing was started."""

    code = "firmware_rejected"


class RuntimeUnavailable(StudioError):
    """The P01 runtime or a confinement prerequisite is missing. Blocked."""

    code = "runtime_unavailable"


class InvalidState(StudioError):
    """The request is not valid in the session's current lifecycle state."""

    code = "invalid_state"


class InvalidCommand(StudioError):
    """Unknown operation or malformed request."""

    code = "invalid_command"


class InvalidArgument(InvalidCommand):
    """A known operation with an argument of the wrong type, name or shape."""

    code = "invalid_argument"


class LimitExceeded(InvalidCommand):
    """A request asked for more work or data than one request may."""

    code = "limit_exceeded"


class Unsupported(StudioError):
    """A recognised operation that this milestone does not provide."""

    code = "unsupported"


class ProtocolError(StudioError):
    """The peer broke the protocol: version, framing, schema or correlation."""

    code = "protocol_error"


class ProtocolVersion(ProtocolError):
    code = "protocol_version"


class GuestHalted(StudioError):
    """The emulated CPU stopped. The session can only be stopped."""

    code = "guest_halted"


class BootFailed(StudioError):
    """The guest did not reach a mounted, settled user interface."""

    code = "boot_failed"

    def __init__(self, message, step=None):
        super().__init__(message)
        self.step = step


class Cancelled(StudioError):
    """The caller cancelled the start. The worker was stopped and removed."""

    code = "cancelled"


class WorkerDied(StudioError):
    """The worker process ended or closed its pipe unexpectedly."""

    code = "worker_died"

    def __init__(self, message, exit_code=None):
        super().__init__(message)
        self.exit_code = exit_code


class DeadlineExceeded(StudioError):
    """The worker did not answer in time and was killed."""

    code = "deadline_exceeded"


class WorkerError(StudioError):
    """The worker reported an internal failure. Details stay in its private log."""

    code = "internal"


class IntegrityError(StudioError):
    """The source firmware or its private copy changed during the session."""

    code = "integrity"


class StorageError(StudioError):
    """The private +Drive was busy, invalid or could not be updated."""

    code = "storage"


BY_CODE = {
    "protocol_version": (ProtocolVersion, "the worker rejected the protocol version"),
    "invalid_command": (InvalidCommand, "the worker rejected the command"),
    "invalid_argument": (InvalidArgument, "the worker rejected an argument"),
    "limit_exceeded": (LimitExceeded, "the request exceeds a fixed work limit"),
    "unsupported": (Unsupported, "operation not supported"),
    "invalid_state": (InvalidState, "the worker is not in a state for this operation"),
    "guest_halted": (GuestHalted, "the emulated CPU has halted"),
    "boot_failed": (BootFailed, "the guest did not reach a mounted, settled UI"),
    "cancelled": (Cancelled, "start cancelled"),
    "internal": (WorkerError, "the worker failed internally"),
}

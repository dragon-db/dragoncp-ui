#!/usr/bin/env python3
"""
Where every log line goes: two files and the systemd journal.

`logs/dragoncp_backend.log` is for people, `logs/dragoncp_backend.jsonl` holds the
same lines for programs. What a line looks like, who is speaking and what is hidden
is in `telemetry/`. Rules: `docs/areas/logs-and-records.md`.

Writing a line never waits for a disk: it goes into a queue that one thread empties.
"""

import atexit
import copy
import io
import inspect
import logging
import os
import queue
import re
import sys
import threading
from logging.handlers import QueueHandler, QueueListener, RotatingFileHandler
from pathlib import Path
from typing import Optional

from telemetry.lines import Annotate, JsonFormatter, TextFormatter


PROJECT_ROOT = Path(__file__).resolve().parent
DEFAULT_LOG_FILE_NAME = "dragoncp_backend.log"
DEFAULT_LOG_DIR = PROJECT_ROOT / "logs"

_LOGGING_CONFIGURED = False
_LOG_QUEUE_LISTENER: Optional[QueueListener] = None
_LOG_QUEUE_HANDLER: Optional[QueueHandler] = None
_ORIGINAL_EXCEPTHOOK = sys.excepthook
_ORIGINAL_THREAD_EXCEPTHOOK = threading.excepthook
_ORIGINAL_STDOUT = sys.stdout
_ORIGINAL_STDERR = sys.stderr
_STD_STREAMS_REDIRECTED = False
_ATEXIT_REGISTERED = False

_ANSI_ESCAPE_PATTERN = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_EXTERNAL_PATH_PREFIXES = {"venv", ".venv", "env", ".env", "node_modules"}


class StreamToLogger(io.TextIOBase):
    """File-like stream object that redirects writes to logging."""

    def __init__(self, logger_name: str, level: int):
        super().__init__()
        self._default_logger_name = logger_name
        self._level = level
        self._local = threading.local()

    def _get_local_state(self):
        if not hasattr(self._local, "buffer"):
            self._local.buffer = ""
        if not hasattr(self._local, "logger_name"):
            self._local.logger_name = self._default_logger_name
        return self._local

    def _resolve_caller_logger_name(self):
        frame = inspect.currentframe()
        caller_frame = frame.f_back if frame else None

        while caller_frame is not None:
            filename = caller_frame.f_code.co_filename
            if filename != __file__:
                break
            caller_frame = caller_frame.f_back

        if caller_frame is None:
            return self._default_logger_name

        try:
            caller_path = Path(caller_frame.f_code.co_filename).resolve()
            relative_path = caller_path.relative_to(PROJECT_ROOT)
            if relative_path.parts and relative_path.parts[0] in _EXTERNAL_PATH_PREFIXES:
                return self._default_logger_name
            if relative_path.suffix == ".py":
                module_parts = list(relative_path.with_suffix("").parts)
                if module_parts and module_parts[-1] == "__init__":
                    module_parts = module_parts[:-1]
                if module_parts:
                    return "dragoncp." + ".".join(module_parts)
        except (ValueError, OSError):
            pass

        return self._default_logger_name

    def _infer_log_level(self, message: str) -> int:
        upper_message = message.upper()

        if "CRITICAL" in upper_message:
            return logging.CRITICAL
        if "TRACEBACK" in upper_message or " EXCEPTION" in upper_message or "❌" in message:
            return logging.ERROR
        if "ERROR" in upper_message or "FAILED" in upper_message or "FAILURE" in upper_message:
            return logging.ERROR
        if "WARNING" in upper_message or "WARN" in upper_message or "⚠" in message:
            return logging.WARNING
        if "DEBUG" in upper_message:
            return logging.DEBUG
        return logging.INFO

    def _emit_line(self, logger_name: str, line: str, stacklevel: int) -> None:
        if not line:
            return

        logger = logging.getLogger(logger_name)
        logger.log(self._infer_log_level(line), line, stacklevel=stacklevel)

    def write(self, message):
        if not message:
            return 0

        if isinstance(message, bytes):
            message = message.decode("utf-8", errors="replace")
        elif not isinstance(message, str):
            message = str(message)

        message = _ANSI_ESCAPE_PATTERN.sub("", message)
        state = self._get_local_state()

        if message.strip():
            state.logger_name = self._resolve_caller_logger_name()

        state.buffer += message
        written = len(message)

        while "\n" in state.buffer:
            line, state.buffer = state.buffer.split("\n", 1)
            line = line.rstrip()
            if line:
                self._emit_line(state.logger_name, line, stacklevel=3)

        return written

    def flush(self):
        state = self._get_local_state()
        if state.buffer:
            line = state.buffer.rstrip()
            if line:
                self._emit_line(state.logger_name, line, stacklevel=3)
            state.buffer = ""

    def isatty(self):
        return False


class _Handoff(QueueHandler):
    """Hands the record to the writing thread as it is; `Annotate` prepared it."""

    def prepare(self, record: logging.LogRecord) -> logging.LogRecord:
        return copy.copy(record)


#: Lines that could not be written, for example on a full disk.
_lost_lines = 0


def lost_lines() -> int:
    return _lost_lines


def _count_lost(_record: logging.LogRecord) -> None:
    """
    A line that cannot be written is counted, not reported in the log: standard
    error leads back here, and each report would fail and be reported again.
    """
    global _lost_lines
    _lost_lines += 1


def _parse_bool(value: Optional[str], default: bool = False) -> bool:
    if value is None:
        return default
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _parse_int(value: Optional[str], default: int) -> int:
    if value is None:
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def get_log_file_path() -> Path:
    """Resolve the backend log file path."""
    configured_path = os.environ.get("DRAGONCP_LOG_FILE", "").strip()
    if configured_path:
        candidate = Path(configured_path)
        if not candidate.is_absolute():
            candidate = PROJECT_ROOT / candidate
        return candidate

    return DEFAULT_LOG_DIR / DEFAULT_LOG_FILE_NAME


def get_records_file_path() -> Path:
    """The same lines for programs: beside the readable file, ending in .jsonl."""
    return get_log_file_path().with_suffix('.jsonl')


def _install_exception_hooks() -> None:
    def _handle_uncaught_exception(exc_type, exc_value, exc_traceback):
        if issubclass(exc_type, KeyboardInterrupt):
            _ORIGINAL_EXCEPTHOOK(exc_type, exc_value, exc_traceback)
            return
        logging.getLogger("dragoncp.crash").critical(
            "Unhandled exception",
            exc_info=(exc_type, exc_value, exc_traceback),
        )

    def _handle_thread_exception(args):
        thread_name = args.thread.name if args.thread else "unknown"
        logging.getLogger("dragoncp.crash").critical(
            "Unhandled exception in thread %s",
            thread_name,
            exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
        )

    sys.excepthook = _handle_uncaught_exception
    threading.excepthook = _handle_thread_exception


def _redirect_std_streams() -> None:
    global _STD_STREAMS_REDIRECTED

    if _parse_bool(os.environ.get("DRAGONCP_REDIRECT_STD_STREAMS", "1"), default=True):
        sys.stdout = StreamToLogger("dragoncp.stdout", logging.INFO)
        sys.stderr = StreamToLogger("dragoncp.stderr", logging.ERROR)
        _STD_STREAMS_REDIRECTED = True


def shutdown_logging() -> None:
    """Flush and stop async logging listener."""
    global _LOGGING_CONFIGURED, _LOG_QUEUE_LISTENER, _LOG_QUEUE_HANDLER, _STD_STREAMS_REDIRECTED

    root_logger = logging.getLogger()

    if _LOG_QUEUE_LISTENER is not None:
        listener = _LOG_QUEUE_LISTENER
        _LOG_QUEUE_LISTENER = None

        listener.stop()
        listener_thread = getattr(listener, "_thread", None)
        if listener_thread is not None and listener_thread.is_alive():
            listener_thread.join(timeout=1.0)

    if _LOG_QUEUE_HANDLER is not None:
        if _LOG_QUEUE_HANDLER in root_logger.handlers:
            root_logger.removeHandler(_LOG_QUEUE_HANDLER)
        _LOG_QUEUE_HANDLER.close()
        _LOG_QUEUE_HANDLER = None

    if _STD_STREAMS_REDIRECTED:
        if isinstance(sys.stdout, StreamToLogger):
            sys.stdout.flush()
            sys.stdout = _ORIGINAL_STDOUT
        if isinstance(sys.stderr, StreamToLogger):
            sys.stderr.flush()
            sys.stderr = _ORIGINAL_STDERR
        _STD_STREAMS_REDIRECTED = False

    sys.excepthook = _ORIGINAL_EXCEPTHOOK
    threading.excepthook = _ORIGINAL_THREAD_EXCEPTHOOK
    _LOGGING_CONFIGURED = False


def _register_atexit_once() -> None:
    global _ATEXIT_REGISTERED

    if _ATEXIT_REGISTERED:
        return

    atexit.register(shutdown_logging)
    _ATEXIT_REGISTERED = True


def _file_handler(path: Path, level: int, formatter: logging.Formatter) -> logging.Handler:
    handler = RotatingFileHandler(
        filename=path,
        maxBytes=_parse_int(os.environ.get("LOG_MAX_BYTES"), 20 * 1024 * 1024),
        backupCount=_parse_int(os.environ.get("LOG_BACKUP_COUNT"), 10),
        encoding="utf-8",
    )
    handler.setLevel(level)
    handler.setFormatter(formatter)
    return handler


def configure_logging(version: str = '', test_mode: bool = False) -> Path:
    """Configure global backend logging once for the process."""
    global _LOGGING_CONFIGURED, _LOG_QUEUE_LISTENER, _LOG_QUEUE_HANDLER

    if _LOGGING_CONFIGURED:
        return get_log_file_path()

    log_file_path = get_log_file_path()
    log_file_path.parent.mkdir(parents=True, exist_ok=True)

    log_level_name = os.environ.get("LOG_LEVEL", "INFO").upper().strip()
    log_level = getattr(logging, log_level_name, logging.INFO)

    readable = TextFormatter()
    handlers: list[logging.Handler] = [
        _file_handler(log_file_path, log_level, readable),
        _file_handler(get_records_file_path(), log_level, JsonFormatter(version, test_mode)),
    ]

    if _parse_bool(os.environ.get("LOG_TO_CONSOLE", "1"), default=True):
        console_handler = logging.StreamHandler(stream=sys.__stdout__)
        console_handler.setLevel(log_level)
        console_handler.setFormatter(readable)
        handlers.append(console_handler)

    for handler in handlers:
        handler.handleError = _count_lost

    log_queue: queue.Queue = queue.Queue(-1)
    queue_handler = _Handoff(log_queue)
    queue_handler.addFilter(Annotate())

    root_logger = logging.getLogger()
    root_logger.handlers.clear()
    root_logger.setLevel(log_level)
    root_logger.addHandler(queue_handler)
    root_logger.propagate = False
    _LOG_QUEUE_HANDLER = queue_handler

    _LOG_QUEUE_LISTENER = QueueListener(log_queue, *handlers, respect_handler_level=True)
    _LOG_QUEUE_LISTENER.start()

    logging.captureWarnings(True)
    _install_exception_hooks()
    _redirect_std_streams()

    _LOGGING_CONFIGURED = True
    _register_atexit_once()

    logging.getLogger("dragoncp.logging").info(
        "Logging configured at %s (level=%s)",
        log_file_path,
        logging.getLevelName(log_level),
    )

    return log_file_path

import logging
import json
import re
import sys
import time
import uuid
from contextvars import ContextVar

request_id_var: ContextVar[str] = ContextVar("request_id", default="-")

# A Telegram bot token is in the PATH of every Bot API request
# (`/bot<id>:<secret>/getMe`), and httpx logs each request URL at INFO -
# a deployment's container log held its working token on every start and every
# admin page load (HMC#54; hmkit blocks/telegram.md). Redacted here, on the
# finished line, because every message, extra field and traceback passes
# through it; quieting httpx alone still leaves `HTTPStatusError`, which
# repeats the URL in its own message.
_BOT_TOKEN = re.compile(r"bot\d+:[A-Za-z0-9_-]{20,}")


def redact(text: str) -> str:
    return _BOT_TOKEN.sub("bot<redacted>", text)


class JSONFormatter(logging.Formatter):
    """Structured JSON log formatter"""
    
    def format(self, record: logging.LogRecord) -> str:
        log_entry = {
            "ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        
        # Add request context
        req_id = request_id_var.get("-")
        if req_id != "-":
            log_entry["request_id"] = req_id
        
        # Add extra fields - pass through any non-standard attributes
        standard_attrs = {
            "name", "msg", "args", "created", "relativeCreated", "exc_info",
            "exc_text", "stack_info", "lineno", "funcName", "pathname", "filename",
            "module", "levelno", "levelname", "msecs", "thread", "threadName",
            "processName", "process", "message", "taskName", "pathname",
            "stack_info",
        }
        for key, val in record.__dict__.items():
            if key.startswith("_") or key in standard_attrs:
                continue
            if key in ("args", "message"):
                continue
            if val is not None and isinstance(val, (str, int, float, bool, list, dict, type(None))):
                log_entry[key] = val
        
        # Add exception info
        if record.exc_info and record.exc_info[0]:
            log_entry["exception"] = self.formatException(record.exc_info)
        
        # Keep a copy for the downloadable diagnostics package.
        #
        # Tapped HERE rather than by a second handler, so the ring buffer and
        # the container log can never disagree about what happened - they are
        # the same dict. The person who needs this has a browser, not a shell
        # on the box; asking them for `podman logs` asks for access they do not
        # have, and their report was "8 done then Failed" with nothing else in
        # it precisely because of that.
        line = redact(json.dumps(log_entry, default=str))
        try:
            from app.api.diagnostics import record

            record(json.loads(line))
        except Exception:
            # Never let bookkeeping break logging: an exception in the
            # formatter loses the line it was trying to write.
            pass

        return line


def setup_logging(log_level: str = "INFO"):
    """Configure structured JSON logging"""
    root = logging.getLogger()
    root.setLevel(getattr(logging, log_level.upper(), logging.INFO))
    
    # Remove default handlers
    for h in root.handlers[:]:
        root.removeHandler(h)
    
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JSONFormatter())
    root.addHandler(handler)
    
    # Quiet noisy libraries
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)
    logging.getLogger("uvicorn.error").setLevel(logging.INFO)
    logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)
    logging.getLogger("httpx").setLevel(logging.WARNING)


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)

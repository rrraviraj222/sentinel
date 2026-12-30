"""
Structured logger for the knowledge graph pipeline.

Writes to:
  - Console (stdout) with color
  - logs/knowledge_graph.log (rotating, 5MB x 3 files)

Usage:
    from src.knowledge_graph.log import kg_log
    kg_log.info("Starting build")
    kg_log.error("GitLab API failed", exc_info=True)
    kg_log.step("Fetching feature files", branch="prod", repo="e2e-tests")
    kg_log.result("Build complete", flows=5, traces=12, services=8)
"""

import logging
import logging.handlers
from pathlib import Path

# ── Log file setup ────────────────────────────────────────────────────────────

# Always write logs relative to the project root, not the working directory
_LOG_DIR  = Path(__file__).resolve().parents[2] / "logs"
_LOG_DIR.mkdir(exist_ok=True)
_LOG_FILE = _LOG_DIR / "knowledge_graph.log"

# ── Formatters ────────────────────────────────────────────────────────────────

_FILE_FMT = logging.Formatter(
    fmt="%(asctime)s [%(levelname)-8s] %(name)s — %(message)s",
    datefmt="%Y-%m-%dT%H:%M:%SZ",
)

_CONSOLE_FMT = logging.Formatter(
    fmt="%(asctime)s \033[96m[KG]\033[0m %(levelname_colored)s %(message)s",
    datefmt="%H:%M:%S",
)


class _ColorFormatter(logging.Formatter):
    """Console formatter that adds ANSI color per log level."""

    _COLORS = {
        logging.DEBUG:    "\033[90m",   # gray
        logging.INFO:     "\033[92m",   # green
        logging.WARNING:  "\033[93m",   # yellow
        logging.ERROR:    "\033[91m",   # red
        logging.CRITICAL: "\033[95m",   # magenta
    }
    _RESET = "\033[0m"

    def format(self, record: logging.LogRecord) -> str:
        color = self._COLORS.get(record.levelno, "")
        record.levelname_colored = f"{color}[{record.levelname}]{self._RESET}"
        return super().format(record)


# ── Build the logger ──────────────────────────────────────────────────────────

def _build_logger() -> logging.Logger:
    logger = logging.getLogger("knowledge_graph")
    if logger.handlers:
        return logger  # already configured

    logger.setLevel(logging.DEBUG)

    # Rotating file handler — 5MB per file, keep 3 files
    fh = logging.handlers.RotatingFileHandler(
        _LOG_FILE, maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8",
    )
    fh.setLevel(logging.DEBUG)
    fh.setFormatter(_FILE_FMT)

    # Console handler
    ch = logging.StreamHandler()
    ch.setLevel(logging.INFO)
    ch.setFormatter(_ColorFormatter(
        fmt="%(asctime)s \033[96m[KG]\033[0m %(levelname_colored)s %(message)s",
        datefmt="%H:%M:%S",
    ))

    logger.addHandler(fh)
    logger.addHandler(ch)
    logger.propagate = False
    return logger


_logger = _build_logger()


# ── Public API ────────────────────────────────────────────────────────────────

class _KGLogger:
    """
    Thin wrapper around the standard logger with convenience methods
    for pipeline step logging.
    """

    def debug(self, msg: str, **kwargs):
        _logger.debug(self._fmt(msg, kwargs))

    def info(self, msg: str, **kwargs):
        _logger.info(self._fmt(msg, kwargs))

    def warning(self, msg: str, **kwargs):
        _logger.warning(self._fmt(msg, kwargs))

    def error(self, msg: str, exc_info: bool = False, **kwargs):
        _logger.error(self._fmt(msg, kwargs), exc_info=exc_info)

    def step(self, msg: str, **kwargs):
        """Log a pipeline step starting."""
        _logger.info(f"\u25b6 {msg}  {self._kv(kwargs)}")

    def result(self, msg: str, **kwargs):
        """Log a pipeline step result."""
        _logger.info(f"\u2713 {msg}  {self._kv(kwargs)}")

    def skip(self, msg: str, **kwargs):
        """Log a skipped step."""
        _logger.info(f"\u23ed SKIP: {msg}  {self._kv(kwargs)}")

    def fail(self, msg: str, reason: str, exc_info: bool = False, **kwargs):
        """Log a pipeline step failure."""
        _logger.error(f"✗ {msg}: {reason}  {self._kv(kwargs)}", exc_info=exc_info)

    @staticmethod
    def _fmt(msg: str, kwargs: dict) -> str:
        if kwargs:
            return f"{msg}  {_KGLogger._kv(kwargs)}"
        return msg

    @staticmethod
    def _kv(kwargs: dict) -> str:
        return "  ".join(f"{k}={v}" for k, v in kwargs.items())


kg_log = _KGLogger()

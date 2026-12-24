import json
import logging
import re
from datetime import UTC, datetime

SENSITIVE = re.compile(r'(?i)(bearer\s+[a-z0-9._-]+|otp["\s:=]+\d+|token["\s:=]+[^\s,"}]+)')


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        message = SENSITIVE.sub('***', record.getMessage())
        payload = {
            'timestamp': datetime.now(UTC).isoformat(),
            'level': record.levelname,
            'logger': record.name,
            'message': message,
        }
        for key in ('request_id', 'method', 'path', 'status_code', 'duration_ms', 'user_id'):
            value = getattr(record, key, None)
            if value is not None:
                payload[key] = value
        if record.exc_info:
            payload['exception'] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str)


def configure_logging(level: str = 'INFO') -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(level)
    logging.getLogger('sqlalchemy.engine').setLevel(logging.WARNING)
    logging.getLogger('uvicorn.access').setLevel(logging.WARNING)

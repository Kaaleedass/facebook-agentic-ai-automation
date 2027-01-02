import json, logging, os
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
os.makedirs('logs', exist_ok=True)
logger = logging.getLogger('facebook_agent')
logger.setLevel(os.getenv('LOG_LEVEL', 'INFO'))
if not logger.handlers:
    fmt = logging.Formatter('%(message)s')
    file_handler = RotatingFileHandler('logs/app.jsonl', maxBytes=5_000_000, backupCount=5, encoding='utf-8')
    file_handler.setFormatter(fmt)
    stream = logging.StreamHandler(); stream.setFormatter(fmt)
    logger.addHandler(file_handler); logger.addHandler(stream)
def log_event(event, **fields):
    logger.info(json.dumps({'timestamp': datetime.now(timezone.utc).isoformat(timespec='seconds'), 'event': event, **fields}, default=str))

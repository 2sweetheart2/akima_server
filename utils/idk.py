import logging
from datetime import datetime, date
from decimal import Decimal
from zoneinfo import ZoneInfo

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
log = logging.getLogger("ws-server")

ZN = ZoneInfo("Europe/Moscow")


def set_zn(zn):
    global ZN
    ZN = zn


def json_serializer(obj):
    if isinstance(obj, Decimal):
        return float(obj)

    if isinstance(obj, (datetime, date)):
        return obj.isoformat()

    raise TypeError(f"Object of type {type(obj).__name__} is not JSON serializable")

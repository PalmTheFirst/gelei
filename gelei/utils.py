import socket
import time
import traceback
import urllib.error
from concurrent.futures import ThreadPoolExecutor

from gi.repository import GLib

from .i18n import _

api_pool = ThreadPoolExecutor(max_workers=6, thread_name_prefix="gelei-api")
image_pool = ThreadPoolExecutor(max_workers=6, thread_name_prefix="gelei-img")


def _call(fn, arg):
    try:
        fn(arg)
    except Exception:
        traceback.print_exc()
    return GLib.SOURCE_REMOVE


def run_async(func, *args, on_done=None, on_error=None, pool=None):
    """Voer func(*args) uit in een achtergrondthread; callbacks draaien op de GTK-thread."""

    def task():
        try:
            result = func(*args)
        except Exception as e:  # noqa: BLE001
            if on_error:
                GLib.idle_add(_call, on_error, e)
            else:
                traceback.print_exc()
            return
        if on_done:
            GLib.idle_add(_call, on_done, result)

    (pool or api_pool).submit(task)


def shutdown_pools():
    image_pool.shutdown(wait=False, cancel_futures=True)
    api_pool.shutdown(wait=False, cancel_futures=False)


TICKS_PER_SECOND = 10_000_000


def ticks_to_seconds(ticks):
    return (ticks or 0) / TICKS_PER_SECOND


def format_time(seconds):
    seconds = max(0, int(seconds or 0))
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m}:{s:02d}"


def format_runtime(ticks):
    minutes = round(ticks_to_seconds(ticks) / 60)
    if minutes <= 0:
        return None
    h, m = divmod(minutes, 60)
    if h and m:
        return _("{h} u {m} min").format(h=h, m=m)
    if h:
        return _("{h} u").format(h=h)
    return _("{m} min").format(m=m)


def ends_at(ticks_remaining):
    t = time.localtime(time.time() + ticks_to_seconds(ticks_remaining))
    return _("Eindigt om {hour}:{minute:02d}").format(hour=t.tm_hour, minute=t.tm_min)


def episode_code(item):
    s, e = item.get("ParentIndexNumber"), item.get("IndexNumber")
    if s is not None and e is not None:
        return f"S{s}:E{e}"
    if e is not None:
        return f"E{e}"
    return ""


def describe_error(e):
    from .api import AuthError, ServerError, ServerNotFound

    if isinstance(e, AuthError):
        return _("Je sessie is verlopen. Log opnieuw in.")
    if isinstance(e, ServerNotFound):
        return str(e)
    if isinstance(e, ServerError):
        return _("Serverfout ({status})").format(status=e.status)
    if isinstance(e, (urllib.error.URLError, socket.timeout, ConnectionError, OSError)):
        return _("Kan de server niet bereiken.")
    return str(e) or e.__class__.__name__

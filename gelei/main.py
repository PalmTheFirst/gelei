import os
import sys

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Gsk", "4.0")
gi.require_version("Graphene", "1.0")
gi.require_version("Adw", "1")
gi.require_version("Gst", "1.0")
gi.require_version("GstAudio", "1.0")
try:
    gi.require_version("Secret", "1")  # optioneel: sleutelbos voor het Wikimedia-token
except ValueError:
    pass

from gi.repository import GLib, Gst

from . import APP_ID, APP_NAME


def main(localedir=None):
    # Applicatienaam vóór Gst.init(): zo meldt de audiostream zich bij PipeWire/PulseAudio als
    # 'Gelei' (met icoon) in plaats van 'python3'.
    GLib.set_prgname(APP_ID)
    GLib.set_application_name(APP_NAME)
    os.environ.setdefault("PULSE_PROP_application.icon_name", APP_ID)

    # Taal kiezen vóór de rest van de app geladen wordt (sommige teksten staan op moduleniveau).
    from . import i18n
    from .config import Config

    i18n.setup(Config().get("language", ""), localedir)
    Gst.init(None)
    from .application import GeleiApplication

    app = GeleiApplication()
    return app.run(sys.argv)

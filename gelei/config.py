import json
import os
import uuid

from gi.repository import GLib


class Config(dict):
    """Instellingen in ~/.config/gelei/config.json (alleen leesbaar voor jou)."""

    def __init__(self):
        super().__init__()
        self.path = os.path.join(GLib.get_user_config_dir(), "gelei", "config.json")
        try:
            with open(self.path, encoding="utf-8") as f:
                self.update(json.load(f))
        except (OSError, ValueError):
            pass

    def device_id(self):
        if not self.get("device_id"):
            self["device_id"] = uuid.uuid4().hex
            self.save()
        return self["device_id"]

    def save(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        tmp = self.path + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(self, f, indent=2)
        os.replace(tmp, self.path)

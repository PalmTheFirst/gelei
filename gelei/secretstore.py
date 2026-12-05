"""Geheimen (zoals het Wikimedia-token) in de sleutelbos van GNOME via libsecret.

In een Flatpak gaat dit via het Secret-portaal. Zonder libsecret valt Gelei terug op het
configuratiebestand, dat alleen voor jou leesbaar is.
"""

try:
    import gi

    gi.require_version("Secret", "1")
    from gi.repository import Secret
except (ImportError, ValueError):
    Secret = None

_SCHEMA = None


def _schema():
    global _SCHEMA
    if _SCHEMA is None:
        _SCHEMA = Secret.Schema.new("nl.gelei.Gelei", Secret.SchemaFlags.NONE,
                                    {"kind": Secret.SchemaAttributeType.STRING})
    return _SCHEMA


def lookup(config, kind):
    """Blokkerend; aanroepen vanuit een achtergrondthread."""
    if Secret is not None:
        try:
            value = Secret.password_lookup_sync(_schema(), {"kind": kind}, None)
            if value:
                return value
        except Exception:  # noqa: BLE001 - geen sleutelbos beschikbaar
            pass
    return (config.get("secrets") or {}).get(kind)


def store(kind, label, value):
    """Blokkerend; True als het in de sleutelbos staat. Bij False bewaart de aanroeper het zelf."""
    if Secret is None:
        return False
    try:
        return bool(Secret.password_store_sync(_schema(), {"kind": kind}, Secret.COLLECTION_DEFAULT,
                                               label, value, None))
    except Exception:  # noqa: BLE001 - geen sleutelbos beschikbaar
        return False


def clear(kind):
    """Blokkerend."""
    if Secret is not None:
        try:
            Secret.password_clear_sync(_schema(), {"kind": kind}, None)
        except Exception:  # noqa: BLE001
            pass


def remember_in_config(config, kind, value):
    """Terugval zonder sleutelbos (of None om te wissen); op de GTK-thread aanroepen."""
    secrets = config.setdefault("secrets", {})
    if value:
        secrets[kind] = value
    else:
        secrets.pop(kind, None)
    if not secrets:
        config.pop("secrets", None)
    config.save()

"""Client CLI `dictee` : appelle le démon via D-Bus (toggle, cancel, status, ...).

Utilisé par les raccourcis globaux kglobalaccel (Exec=dictee toggle).
"""

from __future__ import annotations

import logging
import sys

from PySide6.QtCore import QCoreApplication, QEventLoop
from PySide6.QtDBus import QDBusConnection, QDBusInterface, QDBusMessage, QDBusPendingCallWatcher

from dictee_whisper.config import DBUS_INTERFACE, DBUS_OBJECT, DBUS_SERVICE

log = logging.getLogger("dictee.cli")


def _call_sync(method: str, *args: object) -> object:
    """Appel D-Bus synchrone (boucle d'événements courte)."""
    app = QCoreApplication.instance() or QCoreApplication(sys.argv)
    iface = QDBusInterface(DBUS_SERVICE, DBUS_OBJECT, DBUS_INTERFACE, QDBusConnection.sessionBus())
    if not iface.isValid():
        return None
    watcher = QDBusPendingCallWatcher(iface.asyncCall(method, *args), app)
    out: list[object] = []
    watcher.finished.connect(lambda w: out.append(w.reply()))
    loop = QEventLoop()
    watcher.finished.connect(loop.quit)
    loop.exec()
    if not out:
        return None
    reply = out[0]
    if reply.type() == QDBusMessage.MessageType.ErrorMessage:
        log.error("Appel %s en échec : %s", method, reply.errorMessage())
        return None
    args = reply.arguments()
    return args[0] if args else True


def main() -> int:
    cmd = sys.argv[1] if len(sys.argv) > 1 else "toggle"
    methods = {"toggle": "toggle", "start": "start", "stop": "stop", "cancel": "cancel"}
    if cmd in methods:
        _call_sync(methods[cmd])
        return 0
    if cmd == "status":
        state = _call_sync("getState")
        print(state if state else "injoignable")
        return 0
    if cmd == "setup":
        from dictee_whisper.installer import setup

        logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
        return setup()
    print("Usage : dictee [toggle|start|stop|cancel|status|setup]", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())

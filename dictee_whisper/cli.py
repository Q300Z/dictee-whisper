"""Client CLI `dictee` : appelle le démon via D-Bus (toggle, cancel, status, ...).

Utilisé par les raccourcis globaux kglobalaccel (Exec=dictee toggle).
"""

from __future__ import annotations

import logging
import sys

from PySide6.QtCore import QCoreApplication, QEventLoop, QTimer
from PySide6.QtDBus import QDBusConnection, QDBusMessage, QDBusPendingCallWatcher

from dictee_whisper.config import DBUS_INTERFACE, DBUS_OBJECT, DBUS_SERVICE

log = logging.getLogger("dictee.cli")

CALL_TIMEOUT_MS = 5000


def _call_sync(method: str, *args: object, timeout_ms: int = CALL_TIMEOUT_MS) -> object:
    """Appel D-Bus asynchrone sans introspection (évite QTBUG-14485) avec timeout."""
    app = QCoreApplication.instance() or QCoreApplication(sys.argv)
    bus = QDBusConnection.sessionBus()
    if not bus.isConnected():
        log.error("Bus de session D-Bus indisponible")
        return None
    msg = QDBusMessage.createMethodCall(DBUS_SERVICE, DBUS_OBJECT, DBUS_INTERFACE, method)
    if args:
        msg.setArguments(list(args))
    watcher = QDBusPendingCallWatcher(bus.asyncCall(msg), app)
    out: list[object] = []
    watcher.finished.connect(lambda w: out.append(w.reply()))
    loop = QEventLoop()
    watcher.finished.connect(loop.quit)
    timer = QTimer()
    timer.setSingleShot(True)
    timer.timeout.connect(loop.quit)
    timer.start(timeout_ms)
    loop.exec()
    timer.stop()
    if not out:
        log.error("Appel %s expiré après %d ms", method, timeout_ms)
        return None
    reply = out[0]
    if reply.type() == QDBusMessage.MessageType.ErrorMessage:
        log.error("Appel %s en échec : %s", method, reply.errorMessage())
        return None
    reply_args = reply.arguments()
    return reply_args[0] if reply_args else True


def main() -> int:
    cmd = sys.argv[1] if len(sys.argv) > 1 else "toggle"
    methods = {"toggle": "toggle", "start": "start", "stop": "stop", "cancel": "cancel"}
    if cmd in methods:
        logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")
        res = _call_sync(methods[cmd])
        return 0 if res is not None else 1
    if cmd == "status":
        logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")
        state = _call_sync("getState")
        if state:
            print(state)
            return 0
        print("injoignable")
        return 1
    if cmd == "setup":
        from dictee_whisper.installer import setup

        logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
        return setup()
    if cmd == "migrate":
        from dictee_whisper.config import Config
        from dictee_whisper.daemon.history import HistoryStore
        from dictee_whisper.daemon.transcriber import migrate_history

        logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
        force = "--force" in sys.argv[2:]
        store = HistoryStore()
        try:
            bilan = migrate_history(
                store,
                Config(),
                force=force,
                on_progress=lambda done, total, eid, st: print(f"[{done}/{total}] Entrée #{eid} → {st}"),
            )
        finally:
            store.close()
        print(
            f"Migration terminée : {bilan['migrated']} migrée(s), "
            f"{bilan['skipped']} ignorée(s), {bilan['failed']} en échec."
        )
        return 0 if bilan["failed"] == 0 else 1
    print("Usage : dictee [toggle|start|stop|cancel|status|setup|migrate]", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())

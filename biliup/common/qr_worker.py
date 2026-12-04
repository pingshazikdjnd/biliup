"""Import-safe worker module for spawned QR-code login subprocesses.

Must stay free of imports from ``biliup.app`` or ``biliup.web`` so that
``multiprocessing.get_context("spawn")`` child processes on Windows/macOS
can import this target without bootstrapping the main application config.
"""

import stream_gears


def qr_login_worker(payload_json: str, conn):
    try:
        res = stream_gears.login_by_qrcode(payload_json, None)
        conn.send(('ok', res))
    except Exception as exc:
        try:
            conn.send(('err', str(exc) or type(exc).__name__))
        except Exception:
            pass
    finally:
        try:
            conn.close()
        except Exception:
            pass

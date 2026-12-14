"""
Development launcher: python run_server.py  (see README "Running locally").

Why this exists
---------------
`python -m uvicorn app.main:app` fails on machines where Windows Application
Control blocks the interpreter's `_multiprocessing.pyd`:

    ImportError: DLL load failed while importing _multiprocessing:
    An Application Control policy has blocked this file.

Nothing in this project uses multiprocessing - the server runs in one process
and the CPU-bound modules are dispatched to a thread pool. The import only
happens because `uvicorn/__init__.py` pulls in its reload/worker supervisors,
which call `multiprocessing.allow_connection_pickling()` at import time.

So a stub stands in for the blocked extension module, purely to let that
import complete. If a real subprocess were ever started the stub would fail
loudly rather than silently misbehave, which is the intended trade-off: this
launcher is for a single-process development server.

On a machine without the policy the stub is not installed at all and uvicorn
loads normally.
"""
import sys
import types


def _install_multiprocessing_stub() -> bool:
    """Returns True when the stub was needed and installed."""
    try:
        import _multiprocessing  # noqa: F401
        return False
    except ImportError as exc:
        if "Application Control" not in str(exc) and "DLL load failed" not in str(exc):
            raise

    stub = types.ModuleType("_multiprocessing")

    def _blocked(*args, **kwargs):
        raise RuntimeError(
            "_multiprocessing is blocked by an Application Control policy on this machine; "
            "this development server runs single-process and must not start subprocesses."
        )

    def __getattr__(name):  # PEP 562: any attribute the stdlib reaches for
        if name.startswith("__"):
            raise AttributeError(name)
        return _blocked

    stub.__getattr__ = __getattr__
    sys.modules["_multiprocessing"] = stub
    return True


def main() -> None:
    stubbed = _install_multiprocessing_stub()

    import uvicorn

    if stubbed:
        print("note: _multiprocessing is blocked by system policy - running single-process "
              "(auto-reload is unavailable; restart after backend edits).")

    uvicorn.run(
        "app.main:app",
        host="127.0.0.1",
        port=8000,
        reload=False,   # reload needs the real multiprocessing module
        workers=None,
    )


if __name__ == "__main__":
    main()

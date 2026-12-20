"""Allow invoking the worker via `python -m app.worker`."""

from app.worker.runner import main

if __name__ == "__main__":
    raise SystemExit(main())

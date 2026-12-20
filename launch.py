"""Source entry point. Keep report and request paths relative to the caller."""
from pathlib import Path
import sys

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parent / 'client'))
    from hyol_desktop import entrypoint
    raise SystemExit(entrypoint())

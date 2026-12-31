"""PyInstaller launcher (absolute imports; kva/__main__.py uses relative ones)."""
from kva.cli import main

raise SystemExit(main())

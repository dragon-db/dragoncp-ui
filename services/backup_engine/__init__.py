"""
The Backup Engine — the one flow every backup and every restore goes through.

A sibling of the Sync Engine. Anything in DragonCP that takes a file out of a
library, puts one back, or deletes a kept version asks this engine to do it,
and the engine does it the same way every time:

    receive -> identify -> guard -> move -> file -> verify -> finish

Rules, reasons and where to start: `docs/areas/backup-engine.md`.

See `stages.py` for the seven stages, the kinds of run and the fixed event
names, and `engine.py` for the engine itself. The tree on disk and its index
live in `services/backups/`; nothing outside this package changes them.

Kept import-free on purpose: the storage layer imports the stage catalogue,
and the engine imports the storage layer.
"""

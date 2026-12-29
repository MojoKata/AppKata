"""AppKata GUI (PySide6 / QML)."""

# Before anything of Qt's is imported, by any entry (`python -m appkata`, the Windows build's script): what the
# user's environment holds under the names that import writes, for the programs AppKata starts (R1.3).
from appkata_core.platform import note_before_imports

note_before_imports()

import sys
from pathlib import Path

if not __package__:
    # Suporta também `python app/main.py` e esse ponto de entrada no PyInstaller.
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.ui import BackupApp


def main() -> None:
    BackupApp().mainloop()


if __name__ == "__main__":
    main()

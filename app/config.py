import json
import os
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile


def app_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class Config:
    forever_root: str = ""
    backup_dest: str = ""
    keep_count: int = 5
    window_x: int | None = None
    window_y: int | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.forever_root, str) or not isinstance(self.backup_dest, str):
            raise ValueError("Os caminhos da configuração devem ser textos.")
        if type(self.keep_count) is not int or self.keep_count < 1:
            raise ValueError("A retenção deve ser um número inteiro maior que zero.")
        for name in ("window_x", "window_y"):
            value = getattr(self, name)
            if value is not None and type(value) is not int:
                raise ValueError(f"{name} deve ser um número inteiro.")


def default_config() -> Config:
    root = Path(r"J:\WoWForever")
    candidates = [
        Path(os.environ[key])
        for key in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial")
        if os.environ.get(key)
    ]
    candidates.append(Path.home() / "OneDrive")
    dest = next((folder / "backup_forever" for folder in candidates
                 if (folder / "backup_forever").is_dir()), None)
    if dest is None:
        dest = next((folder / "backup_forever" for folder in candidates if folder.is_dir()), None)
    return Config(str(root) if root.is_dir() else "", str(dest) if dest is not None else "")


def load_config(path: Path | None = None) -> Config:
    path = path if path is not None else app_dir() / "config.json"
    try:
        with path.open(encoding="utf-8-sig") as stream:
            data = json.load(stream)
    except FileNotFoundError:
        return default_config()

    if not isinstance(data, dict):
        raise ValueError("config.json deve conter um objeto JSON.")
    for name in ("window_x", "window_y"):
        if name in data and type(data[name]) is not int:
            raise ValueError(f"{name} deve ser um número inteiro.")
    return Config(data.get("forever_root", ""), data.get("backup_dest", ""), data.get("keep_count", 5),
                  data.get("window_x"), data.get("window_y"))


def save_config(config: Config, path: Path | None = None) -> None:
    path = path if path is not None else app_dir() / "config.json"
    temp_path = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                prefix=".config-", suffix=".tmp", delete=False) as stream:
            temp_path = Path(stream.name)
            data = {key: value for key, value in asdict(config).items() if value is not None}
            json.dump(data, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        temp_path.replace(path)
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)

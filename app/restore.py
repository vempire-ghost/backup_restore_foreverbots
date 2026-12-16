import re
import shutil
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from .backup import backup_folders, path_from_setting, require_script, validate_separate_folders
from .config import Config
from .process import Log, run_pack_script


@dataclass(frozen=True)
class BackupEntry:
    name: str
    date: datetime
    local: bool
    remote: bool

    @property
    def origin(self) -> str:
        if self.local and self.remote:
            return "Ambos"
        return "Local" if self.local else "OneDrive"


def backup_date(path: Path) -> datetime:
    match = re.search(r"(\d{8}-\d{6})$", path.name)
    if match:
        try:
            return datetime.strptime(match[1], "%Y%m%d-%H%M%S")
        except ValueError:
            pass
    return datetime.fromtimestamp(path.stat().st_mtime)


def scan_backups(config: Config, log: Log) -> list[BackupEntry]:
    entries: dict[str, BackupEntry] = {}
    for is_local, setting, label in (
        (True, config.forever_root, "ForeverBots"),
        (False, config.backup_dest, "de destino"),
    ):
        if not setting:
            continue
        try:
            folder = path_from_setting(setting, label)
            if is_local:
                folder /= "backups"
            for path in backup_folders(folder, "pre-"):
                key = path.name.casefold()
                previous = entries.get(key)
                if previous is not None:
                    entries[key] = BackupEntry(previous.name, previous.date, True, True)
                else:
                    entries[key] = BackupEntry(path.name, backup_date(path), is_local, not is_local)
        except (OSError, ValueError) as exc:
            log(f"Aviso ao listar backups da pasta {label}: {exc}")
    return sorted(entries.values(), key=lambda entry: (entry.date, entry.name.casefold()), reverse=True)


def run_restore(config: Config, backup_name: str, log: Log) -> None:
    root = path_from_setting(config.forever_root, "ForeverBots")
    script = require_script(root, "restore-backup.ps1")
    # O script do pack usa caminhos do PowerShell que aceitam curingas.
    if not backup_name.casefold().startswith("pre-") or any(c in backup_name for c in '/\\:*?[]'):
        raise ValueError(f"Nome de backup incompatível com o script do pack: {backup_name}")

    local = root / "backups"
    key = backup_name.casefold()
    selected = next((path for path in backup_folders(local, "pre-") if path.name.casefold() == key), None)
    if selected is None:
        dest = path_from_setting(config.backup_dest, "de destino")
        validate_separate_folders(local, dest)
        remote = next((path for path in backup_folders(dest, "pre-") if path.name.casefold() == key), None)
        if remote is None:
            raise FileNotFoundError(f"Backup não encontrado no pack nem no destino: {backup_name}")
        local.mkdir(parents=True, exist_ok=True)
        selected = local / remote.name
        log(f"Copiando {remote.name} do destino para a pasta de backups do pack…")
        # Uma cópia interrompida não deve aparecer na lista como backup utilizável.
        with TemporaryDirectory(prefix=".restore-", dir=local) as staging:
            copied = Path(staging) / remote.name
            shutil.copytree(remote, copied)
            copied.rename(selected)
        log(f"Cópia local pronta: {selected}")
    else:
        log(f"Usando backup local: {selected}")

    log(f"Executando o restore do pack para {selected.name}…")
    run_pack_script(root, script, log, "-Backup", selected.name, "-Yes")

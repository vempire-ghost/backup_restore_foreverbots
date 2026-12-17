import shutil
import stat
from collections.abc import Iterator
from pathlib import Path

from .config import Config
from .process import Log, run_command, run_pack_script


def require_script(root: Path, name: str) -> Path:
    script = root / "repack" / name
    if not script.is_file():
        raise ValueError(f"Script do pack não encontrado: {script}")
    return script


def path_from_setting(value: str, label: str) -> Path:
    if not value.strip():
        raise ValueError(f"Selecione a pasta {label}.")
    path = Path(value).expanduser()
    if not path.is_absolute():
        raise ValueError(f"Informe um caminho absoluto para a pasta {label}.")
    return path.resolve()


def validate_separate_folders(local: Path, dest: Path) -> None:
    local, dest = local.resolve(), dest.resolve()
    if local.is_relative_to(dest) or dest.is_relative_to(local):
        raise ValueError("O destino e a pasta de backups do pack devem ser separados, sem sobreposição.")


def is_backup_folder(path: Path) -> bool:
    # Não tratar links simbólicos nem junções como backups; placeholders do OneDrive são permitidos.
    info = path.lstat()
    return (stat.S_ISDIR(info.st_mode)
            and getattr(info, "st_reparse_tag", 0) != stat.IO_REPARSE_TAG_MOUNT_POINT)


def backup_folders(folder: Path, prefix: str) -> Iterator[Path]:
    try:
        entries = list(folder.iterdir())
    except FileNotFoundError:
        return
    for path in entries:
        if path.name.casefold().startswith(prefix) and is_backup_folder(path):
            yield path


def copy_local_config(root: Path, backup_folder: Path, log: Log) -> None:
    relative_path = Path("server") / "worldserver.conf.d" / "zz-9-local.conf"
    source = root / relative_path
    if not source.is_file():
        log(f"Aviso: configuração local não encontrada: {source}. Continuando com o backup das bases.")
        return

    target = backup_folder / relative_path
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)
    log(f"Configuração local copiada para {target}.")


def validate_backup_paths(config: Config) -> tuple[Path, Path, Path]:
    root = path_from_setting(config.forever_root, "ForeverBots")
    script = require_script(root, "Backup-Now.ps1")
    dest = path_from_setting(config.backup_dest, "de destino")
    validate_separate_folders(root / "backups", dest)
    return root, script, dest


def run_backup(config: Config, log: Log) -> None:
    log("Validando a pasta ForeverBots e o destino…")
    root, script, dest = validate_backup_paths(config)
    if not (root / "mysql" / "bin" / "mysqldump.exe").is_file():
        log("Aviso: mysql\\bin\\mysqldump.exe não encontrado. O pack verificará o MySQL.")
    local = root / "backups"
    dest.mkdir(parents=True, exist_ok=True)

    log("Executando o backup das bases auth, characters e playerbot pelo pack…")
    run_pack_script(root, script, log)
    folders = sorted(backup_folders(local, "pre-manual-"), key=lambda path: path.name.casefold(), reverse=True)
    if not folders:
        raise FileNotFoundError(f"Nenhuma pasta pre-manual-* encontrada em {local} após executar o backup do pack.")
    copy_local_config(root, folders[0], log)

    log(f"Copiando backups para {dest}…")
    code = run_command(["robocopy.exe", str(local), str(dest), "/E", "/Z", "/R:3", "/W:5"], root, log)
    if code >= 8 or code < 0:
        raise RuntimeError(f"Robocopy falhou (código {code}). A retenção não foi executada.")
    log(f"Cópia concluída (Robocopy: {code}).")

    log(f"Retenção no destino: manter até {config.keep_count} pastas pre-manual-* por nome.")
    folders = sorted(backup_folders(dest, "pre-manual-"), key=lambda path: path.name.casefold(), reverse=True)
    for folder in folders[config.keep_count:]:
        log(f"Removendo do destino: {folder.name}")
        shutil.rmtree(folder)

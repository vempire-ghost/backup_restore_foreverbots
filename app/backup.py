import shutil
import stat
from collections.abc import Iterator
from pathlib import Path

from .backup_info import LOCAL_CONFIG, STAGING_PREFIXES, is_link, write_manifest
from .config import PACK_LABELS, Config, path_from_setting, validate_profile_paths
from .process import Log, run_command, run_pack_script


def require_script(root: Path, name: str) -> Path:
    script = root / "repack" / name
    if not script.is_file():
        raise ValueError(f"Script do pack não encontrado: {script}")
    return script


def is_backup_folder(path: Path) -> bool:
    # Não tratar links simbólicos nem junções como backups; placeholders do OneDrive são permitidos.
    info = path.lstat()
    return stat.S_ISDIR(info.st_mode) and not is_link(info)


def backup_folders(folder: Path, prefix: str) -> Iterator[Path]:
    try:
        entries = list(folder.iterdir())
    except FileNotFoundError:
        return
    for path in entries:
        if path.name.casefold().startswith(prefix) and is_backup_folder(path):
            yield path


def copy_local_config(root: Path, backup_folder: Path, log: Log) -> None:
    source = root / LOCAL_CONFIG
    if not source.is_file():
        log(f"Aviso: configuração local não encontrada: {source}. Continuando com o backup das bases.")
        return

    target = backup_folder / LOCAL_CONFIG
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)
    log(f"Configuração local copiada para {target}.")


def validate_backup_paths(config: Config) -> tuple[Path, Path, Path]:
    validate_profile_paths(config)
    label = PACK_LABELS[config.active_profile]
    root = path_from_setting(config.active.root, f"da instalação {label}")
    script = require_script(root, "Backup-Now.ps1")
    dest = path_from_setting(config.active.backup_dest, f"de destino do {label}")
    return root, script, dest


def run_backup(config: Config, log: Log) -> None:
    log(f"Validando a pasta {PACK_LABELS[config.active_profile]} e o destino…")
    root, script, dest = validate_backup_paths(config)
    if not (root / "mysql" / "bin" / "mysqldump.exe").is_file():
        log("Aviso: mysql\\bin\\mysqldump.exe não encontrado. O pack verificará o MySQL.")
    local = root / "backups"
    dest.mkdir(parents=True, exist_ok=True)
    before = set(backup_folders(local, "pre-manual-"))

    log("Executando o backup das bases auth, characters e playerbot pelo pack…")
    run_pack_script(root, script, log)
    created = set(backup_folders(local, "pre-manual-")) - before
    if len(created) != 1:
        raise RuntimeError(f"Não foi possível identificar uma única pasta pre-manual-* nova em {local}. "
                           "Nenhum backup foi enviado ao destino.")
    folder = created.pop()
    copy_local_config(root, folder, log)
    write_manifest(folder, config.active_profile)
    log(f"Manifesto de {PACK_LABELS[config.active_profile]} gravado em {folder.name}.")

    log(f"Copiando backups para {dest}…")
    code = run_command(["robocopy.exe", str(local), str(dest), "/E", "/Z", "/R:3", "/W:5", "/XJ",
                        "/XD", *(f"{prefix}*" for prefix in STAGING_PREFIXES)], root, log)
    if code >= 8 or code < 0:
        raise RuntimeError(f"Robocopy falhou (código {code}). A retenção não foi executada.")
    log(f"Cópia concluída (Robocopy: {code}).")

    keep_count = config.active.keep_count
    log(f"Retenção no destino: manter até {keep_count} pastas pre-manual-* por nome.")
    folders = sorted(backup_folders(dest, "pre-manual-"), key=lambda path: path.name.casefold(), reverse=True)
    for folder in folders[keep_count:]:
        log(f"Removendo do destino: {folder.name}")
        shutil.rmtree(folder)

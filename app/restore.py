import os
import re
import shutil
import stat
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from .backup import backup_folders, is_backup_folder, require_script
from .backup_info import (LOCAL_CONFIG, STAGING_PREFIXES, available_databases, find_local_config,
                          has_local_config, is_link, is_plain_file, manifest_pack)
from .config import PACK_LABELS, Config, path_from_setting, validate_profile_paths
from .process import Log, run_pack_script

MIGRATION_DATABASES = ("auth", "characters")


@dataclass(frozen=True)
class BackupEntry:
    date: datetime
    location_pack: str
    source_pack: str | None
    databases: tuple[str, ...]
    local_path: Path | None = None
    remote_path: Path | None = None
    contains_local_config: bool = False

    @property
    def source_path(self) -> Path:
        if self.local_path is not None:
            return self.local_path
        if self.remote_path is not None:
            return self.remote_path
        raise ValueError("Backup sem caminho de origem.")

    @property
    def name(self) -> str:
        return self.source_path.name

    @property
    def origin(self) -> str:
        if self.local_path is not None and self.remote_path is not None:
            return "Ambos"
        return "Local" if self.local_path is not None else "OneDrive"

    @property
    def source_label(self) -> str:
        return PACK_LABELS.get(self.source_pack, "Desconhecida")

    @property
    def can_migrate(self) -> bool:
        return all(db in self.databases for db in MIGRATION_DATABASES)


def backup_date(path: Path) -> datetime:
    match = re.search(r"(\d{8}-\d{6})$", path.name)
    if match:
        try:
            return datetime.strptime(match[1], "%Y%m%d-%H%M%S")
        except ValueError:
            pass
    return datetime.fromtimestamp(path.stat().st_mtime)


def _valid_name(name: str) -> bool:
    # O PowerShell do pack usa caminhos que aceitam curingas.
    return (re.fullmatch(r"pre-[A-Za-z0-9._+-]+", name, re.IGNORECASE | re.ASCII) is not None
            and not name.endswith(".") and not name.casefold().startswith(STAGING_PREFIXES))


def _source_folder(config: Config, pack: str, local: bool) -> Path:
    profile = config.profile(pack)
    label = PACK_LABELS[pack]
    if local:
        return (path_from_setting(profile.root, f"da instalação {label}") / "backups").resolve()
    return path_from_setting(profile.backup_dest, f"de destino do {label}")


def _describe(path: Path, pack: str, local: bool, log: Log) -> BackupEntry:
    databases = available_databases(path)
    try:
        declared_pack = manifest_pack(path, databases)
        if declared_pack is not None and declared_pack != pack:
            raise ValueError(f"o manifesto indica {PACK_LABELS[declared_pack]}, mas a pasta pertence a {PACK_LABELS[pack]}")
        source_pack = pack  # Manifesto concordante, ou legado em uma pasta exclusiva.
    except (OSError, ValueError) as exc:
        source_pack = None
        log(f"Aviso: origem desconhecida para {path}: {exc}. Restauração completa bloqueada.")
    return BackupEntry(backup_date(path), pack, source_pack, databases,
                       local_path=path if local else None, remote_path=None if local else path,
                       contains_local_config=has_local_config(path))


def scan_backups(config: Config, log: Log) -> list[BackupEntry]:
    validate_profile_paths(config)
    entries = []
    for pack in PACK_LABELS:
        profile = config.profile(pack)
        local_indices = {}
        for local, setting in ((True, profile.root), (False, profile.backup_dest)):
            if not setting.strip():
                continue
            folder = _source_folder(config, pack, local)
            try:
                for path in backup_folders(folder, "pre-"):
                    if not _valid_name(path.name):
                        continue
                    entry = _describe(path, pack, local, log)
                    if entry.source_pack is not None:
                        key = (entry.name, entry.source_pack, entry.databases, entry.contains_local_config)
                        if local:
                            local_indices[key] = len(entries)
                        elif key in local_indices:
                            index = local_indices.pop(key)
                            entries[index] = replace(entries[index], remote_path=path)
                            continue
                    entries.append(entry)
            except OSError as exc:
                log(f"Aviso ao listar backups de {folder}: {exc}")
    return sorted(entries, key=lambda entry: (entry.date, entry.name.casefold(), entry.local_path is not None),
                  reverse=True)


def _validated_source(config: Config, entry: BackupEntry, log: Log) -> BackupEntry:
    validate_profile_paths(config)
    if entry.location_pack not in PACK_LABELS or not _valid_name(entry.name):
        raise ValueError(f"Nome ou perfil de origem inválido: {entry.name}")
    for local, path in ((True, entry.local_path), (False, entry.remote_path)):
        if path is None:
            continue
        folder = _source_folder(config, entry.location_pack, local)
        invalid = f"A origem não é uma pasta de backup válida em {folder}: {path}"
        if not path.is_absolute() or path.parent != folder or path.name != entry.name:
            raise ValueError(invalid)
        try:
            valid_folder = is_backup_folder(path)
        except FileNotFoundError as exc:
            if local and entry.remote_path is not None:
                continue
            raise ValueError(f"A origem não está mais disponível: {path}. Atualize a lista.") from exc
        if not valid_folder or path.resolve().parent != folder:
            raise ValueError(invalid)
        current = _describe(path, entry.location_pack, local, log)
        if (current.source_pack, current.databases) != (entry.source_pack, entry.databases):
            raise ValueError("A origem ou o conteúdo listado mudou. Atualize a lista antes de continuar.")
        if not local and entry.local_path is not None:
            log(f"Cópia local ausente; usando a cópia validada do OneDrive: {path}.")
        return current
    raise ValueError("Backup sem caminho de origem.")


def _target(config: Config) -> tuple[Path, Path]:
    root = path_from_setting(config.active.root, f"da instalação {PACK_LABELS[config.active_profile]}")
    return root, require_script(root, "restore-backup.ps1")


def _validate_tree(source: Path) -> None:
    def fail(exc: OSError) -> None:
        raise exc

    for parent, dirs, files in os.walk(source, onerror=fail):
        for name in dirs + files:
            path = Path(parent) / name
            info = path.lstat()
            if is_link(info) or not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
                raise ValueError(f"O backup completo contém um link ou arquivo especial: {path}")


def run_restore(config: Config, entry: BackupEntry, log: Log) -> None:
    source = _validated_source(config, entry, log)
    if source.source_pack != config.active_profile:
        raise ValueError("Restauração completa exige origem conhecida da mesma família do perfil ativo.")
    root, script = _target(config)
    _validate_tree(source.source_path)
    log(f"Restauração completa de {source.source_path} para {PACK_LABELS[config.active_profile]} ({root}).")
    if source.local_path is not None:
        run_pack_script(root, script, log, "-Backup", source.name, "-Yes")
        return

    local = root / "backups"
    local.mkdir(parents=True, exist_ok=True)
    # Uma cópia incompleta ou interrompida não aparece na lista de backups.
    with TemporaryDirectory(prefix="pre-restore-", dir=local) as staging:
        shutil.copytree(source.source_path, staging, dirs_exist_ok=True)
        run_pack_script(root, script, log, "-Backup", Path(staging).name, "-Yes")


def run_migration(config: Config, entry: BackupEntry, log: Log) -> None:
    source = _validated_source(config, entry, log)
    if source.source_pack == config.active_profile:
        raise ValueError("A migração é reservada a backups de outra família ou de origem desconhecida.")
    if not source.can_migrate:
        raise ValueError("A migração exige auth.sql.gz e characters.sql.gz.")
    root, script = _target(config)
    local = root / "backups"
    local.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="pre-migration-", dir=local) as staging:
        for db in MIGRATION_DATABASES:
            dump = source.source_path / f"{db}.sql.gz"
            if not is_plain_file(dump):
                raise ValueError(f"Dump ausente ou inválido: {dump}")
            shutil.copy2(dump, Path(staging) / dump.name)
        local_config = find_local_config(source.source_path)
        content = "auth + characters" if local_config is None else f"auth + characters + {LOCAL_CONFIG.name}"
        log(f"Migrando {content} de {source.source_path} para {PACK_LABELS[config.active_profile]} ({root}). "
            "Playerbot, demais arquivos de server, version.json e manifesto excluídos da cópia.")
        if local_config is None:
            log(f"{LOCAL_CONFIG.name} ausente na origem; o {LOCAL_CONFIG.name} do destino permanecerá inalterado.")
        else:
            staged_config = Path(staging) / LOCAL_CONFIG
            staged_config.parent.mkdir(parents=True)
            shutil.copy2(local_config, staged_config)
        run_pack_script(root, script, log, "-Backup", Path(staging).name, "-Yes")

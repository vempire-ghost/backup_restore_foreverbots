import os
import re
import shutil
import stat
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from .backup import backup_folders, is_backup_folder, require_script
from .backup_info import STAGING_PREFIXES, available_databases, is_link, is_plain_file, manifest_pack
from .config import PACK_LABELS, Config, path_from_setting, validate_profile_paths
from .process import Log, run_pack_script

MIGRATION_DATABASES = ("auth", "characters")


@dataclass(frozen=True)
class BackupEntry:
    source_path: Path
    date: datetime
    location_pack: str
    source_pack: str | None
    databases: tuple[str, ...]
    local: bool

    @property
    def name(self) -> str:
        return self.source_path.name

    @property
    def origin(self) -> str:
        return "Local" if self.local else "OneDrive"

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
    return BackupEntry(path, backup_date(path), pack, source_pack, databases, local)


def scan_backups(config: Config, log: Log) -> list[BackupEntry]:
    validate_profile_paths(config)
    entries = []
    for pack in PACK_LABELS:
        profile = config.profile(pack)
        for local, setting in ((True, profile.root), (False, profile.backup_dest)):
            if not setting.strip():
                continue
            folder = _source_folder(config, pack, local)
            try:
                for path in backup_folders(folder, "pre-"):
                    if _valid_name(path.name):
                        entries.append(_describe(path, pack, local, log))
            except OSError as exc:
                log(f"Aviso ao listar backups de {folder}: {exc}")
    # Local e OneDrive são cópias selecionáveis; uma nunca substitui a outra por nome.
    return sorted(entries, key=lambda entry: (entry.date, entry.name.casefold(), entry.local), reverse=True)


def _validated_source(config: Config, entry: BackupEntry, log: Log) -> BackupEntry:
    validate_profile_paths(config)
    if entry.location_pack not in PACK_LABELS or not _valid_name(entry.name):
        raise ValueError(f"Nome ou perfil de origem inválido: {entry.name}")
    folder = _source_folder(config, entry.location_pack, entry.local)
    path = entry.source_path
    if not path.is_absolute() or path.parent != folder or not is_backup_folder(path) or path.resolve().parent != folder:
        raise ValueError(f"A origem não é uma pasta de backup válida em {folder}: {path}")
    current = _describe(path, entry.location_pack, entry.local, log)
    if (current.source_pack, current.databases) != (entry.source_pack, entry.databases):
        raise ValueError("A origem ou o conteúdo listado mudou. Atualize a lista antes de continuar.")
    return current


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
    if source.local:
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
    log(f"Migrando auth + characters de {source.source_path} para {PACK_LABELS[config.active_profile]} ({root}). "
        "Playerbot, arquivos do servidor, configurações, versão e manifesto excluídos da cópia.")
    with TemporaryDirectory(prefix="pre-migration-", dir=local) as staging:
        for db in MIGRATION_DATABASES:
            dump = source.source_path / f"{db}.sql.gz"
            if not is_plain_file(dump):
                raise ValueError(f"Dump ausente ou inválido: {dump}")
            shutil.copy2(dump, Path(staging) / dump.name)
        run_pack_script(root, script, log, "-Backup", Path(staging).name, "-Yes")

import json
import stat
from pathlib import Path

from .config import PACK_LABELS

MANIFEST = "backup-info.json"
FORMAT_VERSION = 1
DATABASES = ("auth", "characters", "playerbot")
LOCAL_CONFIG = Path("server") / "worldserver.conf.d" / "zz-9-local.conf"
STAGING_PREFIXES = ("pre-migration-", "pre-restore-")


def is_link(info) -> bool:
    # Junctions também redirecionam caminhos. Placeholders do OneDrive são permitidos.
    return stat.S_ISLNK(info.st_mode) or getattr(info, "st_reparse_tag", 0) == stat.IO_REPARSE_TAG_MOUNT_POINT


def is_plain_file(path: Path) -> bool:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    return not is_link(info) and stat.S_ISREG(info.st_mode)


def find_local_config(folder: Path) -> Path | None:
    parent = folder
    for part in LOCAL_CONFIG.parts[:-1]:
        parent /= part
        try:
            info = parent.lstat()
        except FileNotFoundError:
            return None
        if is_link(info) or not stat.S_ISDIR(info.st_mode):
            raise ValueError(f"Caminho inválido para {LOCAL_CONFIG.name}: {parent}")

    path = folder / LOCAL_CONFIG
    if is_plain_file(path):
        return path
    try:
        path.lstat()
    except FileNotFoundError:
        return None
    raise ValueError(f"A configuração local não é um arquivo regular: {path}")


def has_local_config(folder: Path) -> bool:
    try:
        return find_local_config(folder) is not None
    except ValueError:
        return False


def available_databases(folder: Path) -> tuple[str, ...]:
    return tuple(db for db in DATABASES if is_plain_file(folder / f"{db}.sql.gz"))


def write_manifest(folder: Path, source_pack: str) -> None:
    data = {
        "format_version": FORMAT_VERSION,
        "source_pack": source_pack,
        "databases": list(available_databases(folder)),
        "contains_server_config": has_local_config(folder),
    }
    version = folder / "version.json"
    try:
        if is_plain_file(version):
            build = json.loads(version.read_text(encoding="utf-8-sig"))
            if isinstance(build, dict):
                data["build"] = build
    except (OSError, ValueError):
        pass  # Metadados opcionais; nunca identificam a família.
    with (folder / MANIFEST).open("x", encoding="utf-8") as stream:
        json.dump(data, stream, ensure_ascii=False, indent=2)
        stream.write("\n")


def manifest_pack(folder: Path, databases: tuple[str, ...]) -> str | None:
    path = folder / MANIFEST
    try:
        path.lstat()
    except FileNotFoundError:
        return None  # Só a ausência permite inferir pela pasta.
    if not is_plain_file(path):
        raise ValueError("o manifesto não é um arquivo regular")
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict):
        raise ValueError("o manifesto deve conter um objeto JSON")
    version = data.get("format_version")
    pack = data.get("source_pack")
    declared = data.get("databases")
    server_config = data.get("contains_server_config")
    if type(version) is not int or version != FORMAT_VERSION:
        raise ValueError("versão de manifesto inválida ou não suportada")
    if not isinstance(pack, str) or pack not in PACK_LABELS:
        raise ValueError("família inválida no manifesto")
    if (not isinstance(declared, list) or len(declared) != len(databases)
            or any(db not in databases for db in declared) or any(db not in declared for db in databases)):
        raise ValueError("os dumps presentes não correspondem ao manifesto")
    if type(server_config) is not bool or server_config != has_local_config(folder):
        raise ValueError("a configuração local não corresponde ao manifesto")
    return pack

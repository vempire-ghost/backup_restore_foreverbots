import json
import locale
import os
import sys
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from tempfile import NamedTemporaryFile

CORE = "forevercore"
BETA = "tortoisebots"
PACK_LABELS = {CORE: "ForeverCore", BETA: "TortoiseBots beta"}


def system_language() -> str:
    try:
        system_locale = locale.getlocale()[0] or ""
    except (TypeError, ValueError):
        system_locale = ""
    return "pt" if system_locale.casefold().startswith("pt") else "en"


def app_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class Profile:
    root: str = ""
    backup_dest: str = ""
    keep_count: int = 5

    def __post_init__(self) -> None:
        if not isinstance(self.root, str) or not isinstance(self.backup_dest, str):
            raise ValueError("Os caminhos da configuração devem ser textos.")
        if type(self.keep_count) is not int or self.keep_count < 1:
            raise ValueError("A retenção deve ser um número inteiro maior que zero.")


@dataclass(frozen=True)
class Config:
    active_profile: str = CORE
    forevercore: Profile = Profile()
    tortoisebots: Profile = Profile()
    window_x: int | None = None
    window_y: int | None = None
    language: str = "pt"

    def __post_init__(self) -> None:
        if self.active_profile not in tuple(PACK_LABELS):
            raise ValueError("Perfil ativo inválido no config.json.")
        for name in ("window_x", "window_y"):
            value = getattr(self, name)
            if value is not None and type(value) is not int:
                raise ValueError(f"{name} deve ser um número inteiro.")
        if self.language not in {"pt", "en"}:
            raise ValueError("Idioma inválido no config.json.")

    @property
    def active(self) -> Profile:
        return self.profile(self.active_profile)

    def profile(self, pack: str) -> Profile:
        return {CORE: self.forevercore, BETA: self.tortoisebots}[pack]

    def with_active_settings(self, root: str, dest: str, keep: int) -> "Config":
        return replace(self, **{self.active_profile: Profile(root, dest, keep)})


def path_from_setting(value: str, label: str) -> Path:
    if not value.strip():
        raise ValueError(f"Selecione a pasta {label}.")
    path = Path(value.strip()).expanduser()
    if not path.is_absolute():
        raise ValueError(f"Informe um caminho absoluto para a pasta {label}.")
    return path.resolve()


def _overlap(first: Path, second: Path) -> bool:
    return first.is_relative_to(second) or second.is_relative_to(first)


def validate_profile_paths(config: Config) -> None:
    roots, destinations = {}, {}
    for pack, label in PACK_LABELS.items():
        profile = config.profile(pack)
        if profile.root.strip():
            roots[pack] = path_from_setting(profile.root, f"da instalação {label}")
        if profile.backup_dest.strip():
            destinations[pack] = path_from_setting(profile.backup_dest, f"de destino do {label}")
    if len(destinations) == 2 and _overlap(*destinations.values()):
        raise ValueError("Os destinos de ForeverCore e TortoiseBots beta não podem ser iguais ou sobrepostos. "
                         "Escolha pastas separadas, por exemplo, pastas irmãs no OneDrive.")
    if len(roots) == 2 and _overlap(*roots.values()):
        raise ValueError("ForeverCore e TortoiseBots beta precisam de pastas de instalação separadas.")
    local_folders = {pack: (root / "backups").resolve() for pack, root in roots.items()}
    if len(local_folders) == 2 and _overlap(*local_folders.values()):
        raise ValueError("As pastas locais de backups dos perfis não podem ser iguais ou sobrepostas.")
    for pack, dest in destinations.items():
        for local_pack, local in local_folders.items():
            if _overlap(dest, local):
                raise ValueError(f"Escolha outro destino para {PACK_LABELS[pack]}: ele se sobrepõe "
                                 f"à pasta local de backups de {PACK_LABELS[local_pack]}.")


def _beta_defaults(core_dest: str) -> Profile:
    root = Path(r"E:\wowforever-TortoiseBots-beta")
    dest = Path(core_dest.strip()).expanduser()
    beta_dest = ""
    if dest.is_absolute() and dest != dest.parent:
        sibling = dest.with_name("backup_tortoisebots")
        if not _overlap(dest.resolve(), sibling.resolve()):
            beta_dest = str(sibling)
    return Profile(str(root) if root.is_dir() else "", beta_dest)


def default_config() -> Config:
    root = next((path for path in (Path(r"J:\WoWForever"), Path(r"E:\wowforever")) if path.is_dir()), None)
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
    core = Profile(str(root) if root is not None else "", str(dest) if dest is not None else "")
    return Config(forevercore=core, tortoisebots=_beta_defaults(core.backup_dest),
                  language=system_language())


def _read_profile(data: object) -> Profile:
    if not isinstance(data, dict):
        raise ValueError("Cada perfil do config.json deve conter um objeto JSON.")
    return Profile(data.get("root", ""), data.get("backup_dest", ""), data.get("keep_count", 5))


def load_config(path: Path | None = None) -> Config:
    path = path if path is not None else app_dir() / "config.json"
    try:
        with path.open(encoding="utf-8-sig") as stream:
            data = json.load(stream)
    except FileNotFoundError:
        return default_config()

    if not isinstance(data, dict):
        raise ValueError("config.json deve conter um objeto JSON.")
    position = {key: data.get(key) for key in ("window_x", "window_y")}
    language = data.get("language", system_language())
    if "profiles" not in data:
        core = Profile(data.get("forever_root", ""), data.get("backup_dest", ""), data.get("keep_count", 5))
        return Config(forevercore=core, tortoisebots=_beta_defaults(core.backup_dest),
                      language=language, **position)
    profiles = data["profiles"]
    if not isinstance(profiles, dict):
        raise ValueError("profiles deve conter um objeto JSON.")
    return Config(data.get("active_profile", CORE), _read_profile(profiles.get(CORE, {})),
                  _read_profile(profiles.get(BETA, {})), language=language, **position)


def save_config(config: Config, path: Path | None = None) -> None:
    validate_profile_paths(config)
    path = path if path is not None else app_dir() / "config.json"
    temp_path = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                prefix=".config-", suffix=".tmp", delete=False) as stream:
            temp_path = Path(stream.name)
            data = {"active_profile": config.active_profile,
                    "profiles": {pack: asdict(config.profile(pack)) for pack in PACK_LABELS}}
            data.update({key: getattr(config, key) for key in ("window_x", "window_y")
                         if getattr(config, key) is not None})
            data["language"] = config.language
            json.dump(data, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        temp_path.replace(path)
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)

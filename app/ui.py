import sys
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from queue import Empty, Queue
from threading import Thread
from tkinter import StringVar, TclError, filedialog, messagebox, ttk

import customtkinter as ctk

from .backup import require_script, run_backup, validate_backup_paths
from .backup_info import LOCAL_CONFIG
from .config import BETA, PACK_LABELS, Config, default_config, load_config, path_from_setting, save_config, validate_profile_paths
from .i18n import tr
from .mysql import HOST, MysqlIdentity, identify_mysql, read_mysql_port, stop_mysql_pack
from .process import Log
from .restore import BackupEntry, run_migration, run_restore, scan_backups


def _confirm_pack_stop(parent, port: int, config: Config, owner: str, details: str) -> bool:
    english = config.language == "en"
    pack = "TortoiseBots beta" if owner == BETA else "ForeverCore"
    return messagebox.askyesno(
        tr(config.language, "Parar instalação", "Stop installation"),
        (f"MySQL at {HOST}:{port}\nSource: {pack}\n{config.profile(owner).root}\n\n"
         "Stop the game and the entire source pack (worldserver, bnetserver, MySQL, and BotChat if in use)? "
         "Stop-WoWForever will try to save characters first. If it times out, the script may force-stop "
         "the processes and the last few minutes of gameplay may be lost.\n\n" if english else
         f"MySQL em {HOST}:{port}\nOrigem: {pack}\n{config.profile(owner).root}\n\n"
         "Deseja encerrar o jogo e parar o pack inteiro da origem (worldserver, bnetserver, MySQL e BotChat, "
         "se estiver em uso)? O Stop-WoWForever tentará salvar os personagens antes de encerrar o jogo. "
         "Se o tempo limite for excedido, o script pode forçar a parada e os últimos minutos de jogo podem "
         "ser perdidos.\n\n") + details,
        parent=parent, icon="warning", default="no",
    )


def _unknown_mysql(port: int, identity: MysqlIdentity, language: str = "pt") -> str:
    pids = f" PID(s) em escuta: {', '.join(map(str, sorted(identity.pids)))}." if identity.pids else ""
    if language == "en":
        pids = f" Listening PID(s): {', '.join(map(str, sorted(identity.pids)))}." if identity.pids else ""
        return (f"Could not verify the MySQL identity at {HOST}:{port}. {identity.detail}{pids} "
                "Check the configured installation paths and stop the process through its pack or service "
                "if the port is occupied.")
    return (f"Identidade do MySQL em {HOST}:{port} não confirmada. {identity.detail}{pids} "
            "Confira as raízes configuradas e, se a porta estiver ocupada, pare o processo pelo próprio "
            "pack ou serviço antes de tentar novamente.")


def _monitor_work_area(x: int, y: int, width: int) -> tuple[int, int, int, int] | None:
    if sys.platform != "win32":
        return None

    from ctypes import POINTER, Structure, byref, sizeof, windll
    from ctypes.wintypes import BOOL, DWORD, HMONITOR, RECT

    class MonitorInfo(Structure):
        _fields_ = [("size", DWORD), ("monitor", RECT), ("work", RECT), ("flags", DWORD)]

    monitor_from_rect = windll.user32.MonitorFromRect
    monitor_from_rect.argtypes = (POINTER(RECT), DWORD)
    monitor_from_rect.restype = HMONITOR
    get_monitor_info = windll.user32.GetMonitorInfoW
    get_monitor_info.argtypes = (HMONITOR, POINTER(MonitorInfo))
    get_monitor_info.restype = BOOL

    # Limita os ints do JSON antes de convertê-los para coordenadas Win32.
    x, y = (max(-(2**30), min(value, 2**30)) for value in (x, y))
    title = RECT(x, y, x + width, y + 32)
    monitor = monitor_from_rect(byref(title), 2)  # MONITOR_DEFAULTTONEAREST
    info = MonitorInfo(size=sizeof(MonitorInfo))
    if monitor and get_monitor_info(monitor, byref(info)):
        return info.work.left, info.work.top, info.work.right, info.work.bottom
    return None


class BackupApp(ctk.CTk):
    def __init__(self) -> None:
        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("blue")
        super().__init__()
        self.title("ForeverBots Backup")
        self.geometry("850x715")
        self.minsize(710, 650)
        self.protocol("WM_DELETE_WINDOW", self._close)

        self.events: Queue = Queue()
        self.busy = False
        self.entries: dict[str, BackupEntry] = {}
        self.controls: list = []

        load_error = None
        try:
            self.config = load_config()
        except (OSError, ValueError) as exc:
            load_error = str(exc)
            self.config = default_config()

        self.profile_var = StringVar(value=PACK_LABELS[self.config.active_profile])
        self.root_var = StringVar(value=self.config.active.root)
        self.dest_var = StringVar(value=self.config.active.backup_dest)
        self.keep_var = StringVar(value=str(self.config.active.keep_count))
        self.status_var = StringVar(value=self._t("Pronto.", "Ready."))
        self.language_var = StringVar(value="English" if self.config.language == "en" else "Português")
        self._build()
        self._restore_window_position()
        self._validate_root()
        if load_error is not None:
            self._log(f"{self._t('Não foi possível ler config.json; usando valores padrão', 'Could not read config.json; using defaults')}: {load_error}")
        self.after(50, self._drain_events)
        if any(self.config.profile(pack).root or self.config.profile(pack).backup_dest for pack in PACK_LABELS):
            self._refresh()

    def _restore_window_position(self) -> None:
        x, y = self.config.window_x, self.config.window_y
        if x is None or y is None:
            return

        self.update_idletasks()
        width = self.winfo_width()
        left, top, right, bottom = _monitor_work_area(x, y, width) or (
            0, 0, self.winfo_screenwidth(), self.winfo_screenheight(),
        )
        visible = min(64, width, right - left, bottom - top)
        if not left - width + visible <= x <= right - visible or not top <= y <= bottom - visible:
            # Quando o título não está acessível, traz a janela para dentro da área útil.
            x = min(max(x, left), max(left, right - width))
            y = min(max(y, top), max(top, bottom - self.winfo_height()))

        # O '+' indica coordenada absoluta no Tk, inclusive em '+-100'.
        self.geometry(f"+{x}+{y}")

    def _build(self) -> None:
        for child in self.winfo_children():
            child.destroy()
        self.controls = []
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=2)
        self.grid_rowconfigure(2, weight=1)

        header = ctk.CTkFrame(self)
        header.grid(row=0, column=0, sticky="ew", padx=18, pady=(16, 6))
        header.grid_columnconfigure(1, weight=1)
        title_row = ctk.CTkFrame(header, fg_color="transparent")
        title_row.grid(row=0, column=0, columnspan=3, sticky="ew", padx=14, pady=(10, 5))
        ctk.CTkLabel(title_row, text="ForeverBots Backup", font=ctk.CTkFont(size=24, weight="bold")).pack(side="left")
        self._button(title_row, self._t("Verificar / parar MySQL", "Check / stop MySQL"),
                     self._check_mysql, width=165).pack(side="right")
        ctk.CTkLabel(title_row, text=self._t("Idioma", "Language")).pack(side="right", padx=(8, 4))
        language_selector = ctk.CTkOptionMenu(
            title_row, values=["Português", "English"], variable=self.language_var,
            command=self._switch_language, width=110,
        )
        language_selector.pack(side="right", padx=(0, 8))
        self.controls.append(language_selector)
        ctk.CTkLabel(header, text=self._t("Perfil ativo", "Active profile")).grid(row=1, column=0, sticky="w", padx=14, pady=3)
        selector = ctk.CTkOptionMenu(header, values=[self._pack_label(pack) for pack in PACK_LABELS],
                                     variable=self.profile_var,
                                     command=self._switch_profile, width=190)
        selector.grid(row=1, column=1, sticky="w", pady=3)
        self.controls.append(selector)
        self._path_row(header, 2, self._t("Pasta da instalação", "Installation folder"), self.root_var)
        self._path_row(header, 3, self._t("Destino (OneDrive)", "Destination (OneDrive)"), self.dest_var)
        self.validation = ctk.CTkLabel(header, text="", anchor="w", justify="left", wraplength=500)
        self.validation.grid(row=4, column=0, columnspan=2, sticky="ew", padx=14, pady=(2, 8))
        self._button(header, self._t("Salvar", "Save"), lambda: self._apply_settings(announce=True), width=105).grid(
            row=4, column=2, sticky="e", padx=(0, 14), pady=(2, 8))

        tabs = ctk.CTkTabview(self)
        tabs.grid(row=1, column=0, sticky="nsew", padx=18, pady=(0, 7))
        self._build_backup_tab(tabs.add(self._t("Backup", "Backup")))
        self._build_restore_tab(tabs.add("Restore"))

        log_frame = ctk.CTkFrame(self)
        log_frame.grid(row=2, column=0, sticky="nsew", padx=18, pady=(0, 16))
        log_frame.grid_columnconfigure(0, weight=1)
        log_frame.grid_rowconfigure(1, weight=1)
        ctk.CTkLabel(log_frame, text=self._t("Log de atividades", "Activity log"), font=ctk.CTkFont(weight="bold")).grid(
            row=0, column=0, sticky="w", padx=12, pady=(5, 0))
        self.log_box = ctk.CTkTextbox(log_frame, height=100, wrap="word", state="disabled")
        self.log_box.grid(row=1, column=0, sticky="nsew", padx=10, pady=(0, 2))
        ctk.CTkLabel(log_frame, textvariable=self.status_var, anchor="w").grid(
            row=2, column=0, sticky="ew", padx=12, pady=(0, 4))

    def _t(self, portuguese: str, english: str) -> str:
        return tr(self.config.language, portuguese, english)

    def _pack_label(self, pack: str) -> str:
        if pack == BETA and self.config.language == "en":
            return "TortoiseBots beta"
        if pack != BETA and self.config.language == "en":
            return "ForeverCore"
        return PACK_LABELS[pack]

    def _switch_language(self, label: str) -> None:
        language = "en" if label == "English" else "pt"
        if language == self.config.language:
            return
        entries = list(self.entries.values())
        try:
            config = self.config.with_active_settings(
                self.root_var.get().strip(), self.dest_var.get().strip(), int(self.keep_var.get()),
            )
            config = replace(config, language=language)
            save_config(config)
        except (OSError, ValueError) as exc:
            self._error(str(exc))
            self.language_var.set("English" if self.config.language == "en" else "Português")
            return
        self.config = config
        self.profile_var.set(self._pack_label(config.active_profile))
        self.language_var.set(label)
        self._build()
        self._validate_root()
        self._show_entries(entries)

    def _button(self, parent, text: str, command: Callable, **kwargs) -> ctk.CTkButton:
        button = ctk.CTkButton(parent, text=text, command=command, **kwargs)
        self.controls.append(button)
        return button

    def _path_row(self, parent, row: int, label: str, variable: StringVar) -> None:
        ctk.CTkLabel(parent, text=label).grid(row=row, column=0, sticky="w", padx=14, pady=3)
        entry = ctk.CTkEntry(parent, textvariable=variable)
        entry.grid(row=row, column=1, sticky="ew", padx=(0, 8), pady=3)
        entry.bind("<Return>", lambda _: self._apply_settings(announce=True))
        self.controls.append(entry)
        button = self._button(parent, self._t("Procurar…", "Browse…"), lambda: self._browse(variable, label), width=105)
        button.grid(row=row, column=2, padx=(0, 14), pady=3)

    def _build_backup_tab(self, tab) -> None:
        tab.grid_columnconfigure(0, weight=1)
        summary = ctk.CTkLabel(
            tab, text=self._t(
                "1. Gerar os dumps de auth, characters e playerbot com o script do pack.\n"
                "2. Salvar a configuração local zz-9-local.conf, se existir.\n"
                "3. Copiar a pasta de backups para o destino com Robocopy.\n"
                "4. Manter no destino as N pastas pre-manual-* mais novas por nome.",
                "1. Generate auth, characters, and playerbot dumps with the pack script.\n"
                "2. Save the local zz-9-local.conf file, if present.\n"
                "3. Copy the backups folder to the destination with Robocopy.\n"
                "4. Keep the newest N pre-manual-* folders at the destination.",
            ),
            justify="left", anchor="w",
        )
        summary.grid(row=0, column=0, sticky="ew", padx=14, pady=(14, 8))

        retention = ctk.CTkFrame(tab, fg_color="transparent")
        retention.grid(row=1, column=0, sticky="w", padx=14, pady=4)
        ctk.CTkLabel(retention, text=self._t("Backups manuais no destino:", "Manual backups at destination:")).pack(side="left", padx=(0, 8))
        keep_entry = ctk.CTkEntry(retention, width=64, textvariable=self.keep_var)
        keep_entry.pack(side="left")
        keep_entry.bind("<Return>", lambda _: self._apply_settings(announce=True))
        self.controls.append(keep_entry)
        ctk.CTkLabel(tab, text=self._t("A retenção local é controlada pelo script do pack.",
                                       "Local retention is managed by the pack script."),
                     text_color="#b8c2ce").grid(row=2, column=0, sticky="w", padx=14, pady=2)
        self._button(tab, self._t("Fazer backup", "Run backup"), self._backup).grid(row=3, column=0, sticky="w", padx=14, pady=10)

    def _build_restore_tab(self, tab) -> None:
        tab.grid_columnconfigure(0, weight=1)
        tab.grid_rowconfigure(1, weight=1)
        actions = ctk.CTkFrame(tab, fg_color="transparent")
        actions.grid(row=0, column=0, sticky="ew", padx=8, pady=(5, 7))
        self._button(actions, self._t("Atualizar lista", "Refresh list"), self._refresh).pack(side="left", padx=(0, 8))
        self.restore_button = self._button(actions, self._t("Restaurar", "Restore"), self._restore, state="disabled")
        self.restore_button.pack(side="left")

        frame = ctk.CTkFrame(tab, fg_color="transparent")
        frame.grid(row=1, column=0, sticky="nsew", padx=8, pady=(0, 6))
        frame.grid_columnconfigure(0, weight=1)
        frame.grid_rowconfigure(0, weight=1)
        style = ttk.Style(self)
        style.theme_use("clam")
        style.configure("Backup.Treeview", background="#24272d", fieldbackground="#24272d",
                        foreground="#f0f2f5", borderwidth=0, rowheight=26)
        style.map("Backup.Treeview", background=[("selected", "#225b91")],
                  foreground=[("selected", "#ffffff")])
        style.configure("Backup.Treeview.Heading", background="#333943", foreground="#f0f2f5", relief="flat")
        style.map("Backup.Treeview.Heading", background=[("active", "#404958")])
        self.tree = ttk.Treeview(frame, style="Backup.Treeview", columns=("name", "pack", "date", "origin", "dumps"),
                                 show="headings", selectmode="browse", height=5)
        for column, heading, width in (("name", self._t("Nome", "Name"), 205),
                                       ("pack", self._t("Família", "Family"), 114),
                                       ("date", self._t("Data", "Date"), 124),
                                       ("origin", self._t("Origem", "Source"), 68),
                                       ("dumps", self._t("Conteúdo", "Contents"), 238)):
            self.tree.heading(column, text=heading, anchor="w")
            self.tree.column(column, width=width, minwidth=width // 2, stretch=column == "name")
        self.tree.grid(row=0, column=0, sticky="nsew")
        self.tree.bind("<<TreeviewSelect>>", lambda _: self._update_restore_button())
        scrollbar = ctk.CTkScrollbar(frame, command=self.tree.yview)
        scrollbar.grid(row=0, column=1, sticky="ns")
        self.tree.configure(yscrollcommand=scrollbar.set)

    def _browse(self, variable: StringVar, title: str) -> None:
        current = Path(variable.get()).expanduser()
        start = current if current.is_absolute() and current.is_dir() else Path.home()
        selected = filedialog.askdirectory(parent=self, title=title, initialdir=str(start))
        if selected:
            selected_path = Path(selected)
            if variable is self.root_var:
                try:
                    require_script(selected_path, "Backup-Now.ps1")
                except (OSError, ValueError, RuntimeError) as exc:
                    prompt = self._t(f"Selecione a pasta do {self._root_label()}.",
                                     f"Select the {self._root_label()} folder.")
                    self._error(f"{prompt}\n\n{self._localized_script_error(exc)}")
                    self._validate_root()
                    return
            variable.set(str(selected_path))
            self._apply_settings(announce=True)

    def _validate_root(self) -> None:
        try:
            if not self.root_var.get().strip():
                raise ValueError(self._t(f"Selecione a pasta do {self._root_label()}.",
                                         f"Select the {self._root_label()} folder."))
            root = path_from_setting(self.root_var.get(), f"da instalação {PACK_LABELS[self.config.active_profile]}")
            require_script(root, "Backup-Now.ps1")
            if not (root / "mysql" / "bin" / "mysqldump.exe").is_file():
                result, color = self._t("Aviso: mysqldump.exe não encontrado em mysql\\bin.",
                                        "Warning: mysqldump.exe not found in mysql\\bin."), "#f5c16c"
            else:
                result, color = self._t("Pasta da instalação validada.", "Installation folder validated."), "#91d6ac"
        except (OSError, ValueError, RuntimeError) as exc:
            result, color = self._localized_script_error(exc), "#f5c16c"
        self.validation.configure(text=result, text_color=color)

    def _root_label(self) -> str:
        return "TortoiseBots beta" if self.config.active_profile == BETA else "ForeverBots"

    def _localized_script_error(self, error: Exception) -> str:
        message = str(error)
        prefix = "Script do pack não encontrado: "
        if self.config.language == "en" and message.startswith(prefix):
            return f"Pack script not found: {message[len(prefix):]}"
        return message

    def _switch_profile(self, label: str) -> None:
        previous = self.config.active_profile
        pack = next(pack for pack in PACK_LABELS if self._pack_label(pack) == label)
        if pack == previous:
            return
        if self._apply_settings(active_profile=pack) is None:
            self.profile_var.set(self._pack_label(previous))
            return
        self.root_var.set(self.config.active.root)
        self.dest_var.set(self.config.active.backup_dest)
        self.keep_var.set(str(self.config.active.keep_count))
        self._validate_root()
        self._log(f"{self._t('Perfil ativo', 'Active profile')}: {label}.")
        self._refresh()

    def _apply_settings(self, *, announce: bool = False, active_profile: str | None = None) -> Config | None:
        if self.busy:
            return None
        try:
            keep_count = int(self.keep_var.get())
        except ValueError:
            self._error(self._t("A retenção deve ser um número inteiro maior que zero.",
                                "Retention must be a positive integer."))
            return None
        try:
            root_setting = self.root_var.get().strip()
            if root_setting:
                root = path_from_setting(root_setting, f"da instalação {PACK_LABELS[self.config.active_profile]}")
                try:
                    require_script(root, "Backup-Now.ps1")
                except (OSError, ValueError, RuntimeError) as exc:
                    prompt = self._t(f"Selecione a pasta do {self._root_label()}.",
                                     f"Select the {self._root_label()} folder.")
                    raise ValueError(f"{prompt}\n\n{self._localized_script_error(exc)}") from exc
            config = self.config.with_active_settings(self.root_var.get().strip(), self.dest_var.get().strip(), keep_count)
            if active_profile is not None:
                config = replace(config, active_profile=active_profile)
            if announce or config != self.config:
                save_config(config)
            else:
                validate_profile_paths(config)
        except (OSError, ValueError) as exc:
            self._error(f"{self._t('Não foi possível salvar a configuração', 'Could not save settings')}: {exc}")
            return None
        paths_changed = (config.active_profile != self.config.active_profile
                         or (config.active.root, config.active.backup_dest) !=
                         (self.config.active.root, self.config.active.backup_dest))
        self.config = config
        if active_profile is None:
            self._validate_root()
        if announce:
            self._log(self._t("Configuração salva.", "Settings saved."))
            self.status_var.set(self._t("Configuração salva.", "Settings saved."))
        if paths_changed:
            self._show_entries([])
            self.status_var.set(self._t("Pastas alteradas. Use «Atualizar lista» para consultar os backups.",
                                        "Folders changed. Use “Refresh list” to scan for backups."))
        return config

    def _show_entries(self, entries: list[BackupEntry]) -> None:
        self.tree.delete(*self.tree.get_children())
        self.entries.clear()
        for entry in entries:
            content = entry.databases + ((LOCAL_CONFIG.name,) if entry.contains_local_config else ())
            item = self.tree.insert("", "end", values=(entry.name, entry.source_label,
                                    entry.date.strftime("%d/%m/%Y %H:%M:%S"), entry.origin,
                                    ", ".join(content) or "—"))
            self.entries[item] = entry
        self._update_restore_button()

    def _update_restore_button(self) -> None:
        selection = self.tree.selection()
        entry = self.entries.get(selection[0]) if selection else None
        full = entry is not None and entry.source_pack == self.config.active_profile
        enabled = not self.busy and entry is not None and (full or entry.can_migrate)
        text = (self._t("Restaurar completo", "Full restore") if full else
                self._t("Migrar auth + characters", "Migrate auth + characters") if entry else
                self._t("Selecione um backup", "Select a backup"))
        self.restore_button.configure(text=text, state="normal" if enabled else "disabled")

    def _check_mysql(self) -> None:
        if self.busy:
            return
        try:
            root = path_from_setting(self.root_var.get().strip(), "ForeverBots")
            if not root.is_dir():
                raise ValueError(f"Pasta ForeverBots não encontrada ou inválida: {root}")
            port = read_mysql_port(root, require_config=True)
            # Usa o caminho exibido sem depender do destino/retenção ou salvar configurações.
            config = self.config.with_active_settings(str(root), self.config.active.backup_dest,
                                                      self.config.active.keep_count)
        except (OSError, ValueError, RuntimeError) as exc:
            self._error(str(exc))
            return

        endpoint = f"{HOST}:{port}"
        identity = identify_mysql(config, port)
        if identity.owner == "none":
            status = self._t(f"Nenhum listener MySQL em {endpoint}.",
                             f"No MySQL listener at {endpoint}.")
        elif identity.owner not in PACK_LABELS:
            status = _unknown_mysql(port, identity, self.config.language)
        else:
            owner = self._pack_label(identity.owner)
            if _confirm_pack_stop(
                self, port, config, identity.owner,
                self._t("Nenhum backup será iniciado por esta ação.", "No backup will be started by this action."),
            ):
                self._start(self._t(f"Parando o pack {owner}…", f"Stopping the {owner} pack…"),
                            self._t(f"Parada de {owner} concluída; porta {port} liberada.",
                                    f"{owner} stopped; port {port} is now free."),
                            lambda log: stop_mysql_pack(config, port, identity, log))
                return
            status = self._t(f"MySQL de {owner} em {endpoint} mantido em execução.",
                             f"MySQL for {owner} at {endpoint} remains running.")

        self.status_var.set(status)
        self._log(status)

    def _backup(self) -> None:
        if (config := self._apply_settings()) is None:
            return
        try:
            root, _, _ = validate_backup_paths(config)
            port = read_mysql_port(root)
        except (OSError, ValueError) as exc:
            self._error(str(exc))
            return

        identity = identify_mysql(config, port)
        if identity.owner == "unknown":
            self._error(f"{self._t('Backup bloqueado.', 'Backup blocked.')} "
                        f"{_unknown_mysql(port, identity, config.language)}")
            return
        target = self._pack_label(config.active_profile)
        stop_other = identity.owner in PACK_LABELS and identity.owner != config.active_profile
        if stop_other:
            if not _confirm_pack_stop(
                self, port, config, identity.owner,
                self._t(f"Destino do backup: {target}\n{root}\n\n"
                        "O backup só começa após a liberação da porta. Se escolher Não, o backup será cancelado.",
                        f"Backup destination: {target}\n{root}\n\n"
                        "The backup starts only after the port is free. Choosing No cancels the backup."),
            ):
                status = self._t("Backup cancelado. Nenhuma instalação foi parada.",
                                 "Backup canceled. No installation was stopped.")
                self.status_var.set(status)
                self._log(status)
                return

        def work(log: Log) -> list[BackupEntry]:
            def verify_target_port() -> None:
                if read_mysql_port(root) != port:
                    raise RuntimeError("A porta configurada do destino mudou. Confirme o my.ini e tente novamente.")

            verify_target_port()
            expected = identity
            if stop_other:
                stop_mysql_pack(config, port, identity, log)
                expected = MysqlIdentity("none")
                verify_target_port()
            current = identify_mysql(config, port)
            if current.owner == "unknown":
                    raise RuntimeError(f"{self._t('Backup bloqueado.', 'Backup blocked.')} "
                                       f"{_unknown_mysql(port, current, config.language)}")
            if current != expected:
                raise RuntimeError(f"Os listeners da porta {port} mudaram. Backup bloqueado; tente novamente.")
            if current.owner == config.active_profile:
                log(f"Reutilizando o MySQL de {target} em {HOST}:{port} (--single-transaction); "
                    "servidor mantido em execução.")
            run_backup(config, log)
            return scan_backups(config, log)

        self._start(self._t("Backup em execução…", "Backup running…"),
                    self._t("Backup concluído.", "Backup complete."), work)

    def _refresh(self) -> None:
        if (config := self._apply_settings()) is not None:
            self._start(self._t("Consultando backups…", "Scanning backups…"),
                        self._t("Lista de backups atualizada.", "Backup list updated."),
                        lambda log: scan_backups(config, log))

    def _restore(self) -> None:
        config = self._apply_settings()
        selection = self.tree.selection()  # A seleção é limpa se as pastas tiverem mudado.
        if config is None or not selection:
            return
        entry = self.entries[selection[0]]
        full = entry.source_pack == config.active_profile
        if not full and not entry.can_migrate:
            self._error(self._t("A migração exige auth.sql.gz e characters.sql.gz.",
                                "Migration requires auth.sql.gz and characters.sql.gz."))
            return
        if full:
            action = self._t("Restaurar completo", "Full restore")
            details = self._t(
                "As bases presentes no backup serão sobrescritas, incluindo playerbot se presente. "
                "Arquivos do servidor, configurações e version.json também serão restaurados se presentes.",
                "Databases in the backup will be overwritten, including playerbot if present. Server files, "
                "configuration, and version.json will also be restored if present.",
            )
        else:
            action = self._t("Migrar auth + characters", "Migrate auth + characters")
            details = self._t(
                "Esta migração sobrescreverá as bases auth (contas) e characters (personagens) do destino. "
                f"Se existir no backup, o {LOCAL_CONFIG.name} substituirá o arquivo do destino. "
                "A base playerbot do destino ficará intacta, assim como os demais arquivos do servidor "
                "e version.json.",
                f"This migration overwrites the destination auth (accounts) and characters databases. "
                f"If present in the backup, {LOCAL_CONFIG.name} replaces the destination file. The destination "
                "playerbot database and other server files, including version.json, remain unchanged.",
            )
            if entry.source_pack is None:
                details += self._t("\n\nA família da origem é desconhecida; somente a migração restrita está disponível.",
                                   "\n\nThe source family is unknown; only restricted migration is available.")
        origin = self._t(f"Origem: {entry.source_label} ({entry.origin})\n{entry.source_path}",
                         f"Source: {entry.source_label} ({entry.origin})\n{entry.source_path}")
        if entry.local_path is not None and entry.remote_path is not None:
            origin += self._t(f"\nSe a cópia local não estiver mais disponível: {entry.remote_path}",
                              f"\nIf the local copy is no longer available: {entry.remote_path}")
        if not messagebox.askyesno(
            action,
            f"{origin}\n\n{self._t('Destino', 'Destination')}: "
            f"{self._pack_label(config.active_profile)}\n{config.active.root}\n\n{details}",
            parent=self, icon="warning", default="no",
        ):
            return

        def work(log: Log) -> list[BackupEntry]:
            operation = run_restore if full else run_migration
            operation(config, entry, log)
            return scan_backups(config, log)

        task = self._t("Restauração", "Restore") if full else self._t("Migração", "Migration")
        self._start(f"{task} {self._t('em execução', 'running')}…",
                    f"{task} {self._t('concluída', 'complete')}.", work)

    def _start(self, status: str, success: str, action: Callable[[Log], list[BackupEntry] | None]) -> None:
        self._set_busy(True)
        self._log(status)
        self.status_var.set(status)

        def worker() -> None:
            try:
                entries = action(lambda line: self.events.put(("log", line)))
            except Exception as exc:
                self.events.put(("error", str(exc)))
            else:
                self.events.put(("done", (success, entries)))

        Thread(target=worker, daemon=True).start()

    def _set_busy(self, busy: bool) -> None:
        self.busy = busy
        for control in self.controls:
            control.configure(state="disabled" if busy else "normal")
        self._update_restore_button()

    def _drain_events(self) -> None:
        for _ in range(150):
            try:
                event, payload = self.events.get_nowait()
            except Empty:
                break
            if event == "log":
                self._log(payload)
            elif event == "error":
                self._error(payload)
                self._set_busy(False)
            elif event == "done":
                status, entries = payload
                if entries is not None:
                    self._show_entries(entries)
                self.status_var.set(status)
                self._log(status)
                self._set_busy(False)
        self.after(50, self._drain_events)

    def _log(self, message: str) -> None:
        self.log_box.configure(state="normal")
        self.log_box.insert("end", f"[{datetime.now():%H:%M:%S}] {message}\n")
        self.log_box.see("end")
        self.log_box.configure(state="disabled")

    def _error(self, message: str) -> None:
        self._log(f"{self._t('Erro', 'Error')}: {message}")
        self.status_var.set(self._t("Erro. Consulte o log de atividades.", "Error. See the activity log."))
        messagebox.showerror(self._t("Erro", "Error"), message, parent=self)

    def _close(self) -> None:
        if self.busy:
            messagebox.showinfo(self._t("Operação em andamento", "Operation in progress"),
                                self._t("Aguarde a operação terminar antes de fechar.",
                                        "Wait for the operation to finish before closing."),
                                parent=self)
            return
        try:
            save_config(replace(self.config, window_x=self.winfo_x(), window_y=self.winfo_y()))
        except (OSError, ValueError, TclError):
            pass
        finally:
            self.destroy()

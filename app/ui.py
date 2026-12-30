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
from .mysql import HOST, MysqlIdentity, identify_mysql, read_mysql_port, stop_mysql_pack
from .process import Log
from .restore import BackupEntry, run_migration, run_restore, scan_backups


def _confirm_pack_stop(parent, port: int, config: Config, owner: str, details: str) -> bool:
    return messagebox.askyesno(
        "Parar instalação",
        f"MySQL em {HOST}:{port}\nOrigem: {PACK_LABELS[owner]}\n{config.profile(owner).root}\n\n"
        "Deseja encerrar o jogo e parar o pack inteiro da origem (worldserver, bnetserver, MySQL e BotChat, "
        "se estiver em uso)? O Stop-WoWForever tentará salvar os personagens antes de encerrar o jogo. "
        "Se o tempo limite for excedido, o script pode forçar a parada e os últimos minutos de jogo podem "
        f"ser perdidos.\n\n{details}",
        parent=parent, icon="warning", default="no",
    )


def _unknown_mysql(port: int, identity: MysqlIdentity) -> str:
    pids = f" PID(s) em escuta: {', '.join(map(str, sorted(identity.pids)))}." if identity.pids else ""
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
        self.status_var = StringVar(value="Pronto.")
        self._build()
        self._restore_window_position()
        self._validate_root()
        if load_error is not None:
            self._log(f"Não foi possível ler config.json; usando valores padrão: {load_error}")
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
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=2)
        self.grid_rowconfigure(2, weight=1)

        header = ctk.CTkFrame(self)
        header.grid(row=0, column=0, sticky="ew", padx=18, pady=(16, 6))
        header.grid_columnconfigure(1, weight=1)
        title_row = ctk.CTkFrame(header, fg_color="transparent")
        title_row.grid(row=0, column=0, columnspan=3, sticky="ew", padx=14, pady=(10, 5))
        ctk.CTkLabel(title_row, text="ForeverBots Backup", font=ctk.CTkFont(size=24, weight="bold")).pack(side="left")
        self._button(title_row, "Verificar / parar MySQL", self._check_mysql, width=165).pack(side="right")
        ctk.CTkLabel(header, text="Perfil ativo").grid(row=1, column=0, sticky="w", padx=14, pady=3)
        selector = ctk.CTkOptionMenu(header, values=list(PACK_LABELS.values()), variable=self.profile_var,
                                     command=self._switch_profile, width=190)
        selector.grid(row=1, column=1, sticky="w", pady=3)
        self.controls.append(selector)
        self._path_row(header, 2, "Pasta da instalação", self.root_var)
        self._path_row(header, 3, "Destino (OneDrive)", self.dest_var)
        self.validation = ctk.CTkLabel(header, text="", anchor="w", justify="left", wraplength=500)
        self.validation.grid(row=4, column=0, columnspan=2, sticky="ew", padx=14, pady=(2, 8))
        self._button(header, "Salvar", lambda: self._apply_settings(announce=True), width=105).grid(
            row=4, column=2, sticky="e", padx=(0, 14), pady=(2, 8))

        tabs = ctk.CTkTabview(self)
        tabs.grid(row=1, column=0, sticky="nsew", padx=18, pady=(0, 7))
        self._build_backup_tab(tabs.add("Backup"))
        self._build_restore_tab(tabs.add("Restore"))

        log_frame = ctk.CTkFrame(self)
        log_frame.grid(row=2, column=0, sticky="nsew", padx=18, pady=(0, 16))
        log_frame.grid_columnconfigure(0, weight=1)
        log_frame.grid_rowconfigure(1, weight=1)
        ctk.CTkLabel(log_frame, text="Log de atividades", font=ctk.CTkFont(weight="bold")).grid(
            row=0, column=0, sticky="w", padx=12, pady=(5, 0))
        self.log_box = ctk.CTkTextbox(log_frame, height=100, wrap="word", state="disabled")
        self.log_box.grid(row=1, column=0, sticky="nsew", padx=10, pady=(0, 2))
        ctk.CTkLabel(log_frame, textvariable=self.status_var, anchor="w").grid(
            row=2, column=0, sticky="ew", padx=12, pady=(0, 4))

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
        button = self._button(parent, "Procurar…", lambda: self._browse(variable, label), width=105)
        button.grid(row=row, column=2, padx=(0, 14), pady=3)

    def _build_backup_tab(self, tab) -> None:
        tab.grid_columnconfigure(0, weight=1)
        summary = ctk.CTkLabel(
            tab, text="1. Gerar os dumps de auth, characters e playerbot com o script do pack.\n"
                      "2. Salvar a configuração local zz-9-local.conf, se existir.\n"
                      "3. Copiar a pasta de backups para o destino com Robocopy.\n"
                      "4. Manter no destino as N pastas pre-manual-* mais novas por nome.",
            justify="left", anchor="w",
        )
        summary.grid(row=0, column=0, sticky="ew", padx=14, pady=(14, 8))

        retention = ctk.CTkFrame(tab, fg_color="transparent")
        retention.grid(row=1, column=0, sticky="w", padx=14, pady=4)
        ctk.CTkLabel(retention, text="Backups manuais no destino:").pack(side="left", padx=(0, 8))
        keep_entry = ctk.CTkEntry(retention, width=64, textvariable=self.keep_var)
        keep_entry.pack(side="left")
        keep_entry.bind("<Return>", lambda _: self._apply_settings(announce=True))
        self.controls.append(keep_entry)
        ctk.CTkLabel(tab, text="A retenção local é controlada pelo script do pack.",
                     text_color="#b8c2ce").grid(row=2, column=0, sticky="w", padx=14, pady=2)
        self._button(tab, "Fazer backup", self._backup).grid(row=3, column=0, sticky="w", padx=14, pady=10)

    def _build_restore_tab(self, tab) -> None:
        tab.grid_columnconfigure(0, weight=1)
        tab.grid_rowconfigure(1, weight=1)
        actions = ctk.CTkFrame(tab, fg_color="transparent")
        actions.grid(row=0, column=0, sticky="ew", padx=8, pady=(5, 7))
        self._button(actions, "Atualizar lista", self._refresh).pack(side="left", padx=(0, 8))
        self.restore_button = self._button(actions, "Restaurar", self._restore, state="disabled")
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
        for column, heading, width in (("name", "Nome", 205), ("pack", "Família", 114), ("date", "Data", 124),
                                       ("origin", "Origem", 68), ("dumps", "Conteúdo", 238)):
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
                    self._error(f"Selecione a pasta do {self._root_label()}.\n\n{exc}")
                    self._validate_root()
                    return
            variable.set(str(selected_path))
            self._apply_settings(announce=True)

    def _validate_root(self) -> None:
        try:
            if not self.root_var.get().strip():
                raise ValueError(f"Selecione a pasta do {self._root_label()}.")
            root = path_from_setting(self.root_var.get(), f"da instalação {PACK_LABELS[self.config.active_profile]}")
            require_script(root, "Backup-Now.ps1")
            if not (root / "mysql" / "bin" / "mysqldump.exe").is_file():
                result, color = "Aviso: mysqldump.exe não encontrado em mysql\\bin.", "#f5c16c"
            else:
                result, color = "Pasta da instalação validada.", "#91d6ac"
        except (OSError, ValueError, RuntimeError) as exc:
            result, color = str(exc), "#f5c16c"
        self.validation.configure(text=result, text_color=color)

    def _root_label(self) -> str:
        return "TortoiseBots beta" if self.config.active_profile == BETA else "ForeverBots"

    def _switch_profile(self, label: str) -> None:
        previous = self.config.active_profile
        pack = next(pack for pack, name in PACK_LABELS.items() if name == label)
        if pack == previous:
            return
        if self._apply_settings(active_profile=pack) is None:
            self.profile_var.set(PACK_LABELS[previous])
            return
        self.root_var.set(self.config.active.root)
        self.dest_var.set(self.config.active.backup_dest)
        self.keep_var.set(str(self.config.active.keep_count))
        self._validate_root()
        self._log(f"Perfil ativo: {label}.")
        self._refresh()

    def _apply_settings(self, *, announce: bool = False, active_profile: str | None = None) -> Config | None:
        if self.busy:
            return None
        try:
            keep_count = int(self.keep_var.get())
        except ValueError:
            self._error("A retenção deve ser um número inteiro maior que zero.")
            return None
        try:
            root_setting = self.root_var.get().strip()
            if root_setting:
                root = path_from_setting(root_setting, f"da instalação {PACK_LABELS[self.config.active_profile]}")
                try:
                    require_script(root, "Backup-Now.ps1")
                except (OSError, ValueError, RuntimeError) as exc:
                    raise ValueError(f"Selecione a pasta do {self._root_label()}.\n\n{exc}") from exc
            config = self.config.with_active_settings(self.root_var.get().strip(), self.dest_var.get().strip(), keep_count)
            if active_profile is not None:
                config = replace(config, active_profile=active_profile)
            if announce or config != self.config:
                save_config(config)
            else:
                validate_profile_paths(config)
        except (OSError, ValueError) as exc:
            self._error(f"Não foi possível salvar a configuração: {exc}")
            return None
        paths_changed = (config.active_profile != self.config.active_profile
                         or (config.active.root, config.active.backup_dest) !=
                         (self.config.active.root, self.config.active.backup_dest))
        self.config = config
        if active_profile is None:
            self._validate_root()
        if announce:
            self._log("Configuração salva.")
            self.status_var.set("Configuração salva.")
        if paths_changed:
            self._show_entries([])
            self.status_var.set("Pastas alteradas. Use «Atualizar lista» para consultar os backups.")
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
        text = "Restaurar completo" if full else "Migrar auth + characters" if entry else "Selecione um backup"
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
            status = f"Nenhum listener MySQL em {endpoint}."
        elif identity.owner not in PACK_LABELS:
            status = _unknown_mysql(port, identity)
        else:
            owner = PACK_LABELS[identity.owner]
            if _confirm_pack_stop(self, port, config, identity.owner, "Nenhum backup será iniciado por esta ação."):
                self._start(f"Parando o pack {owner}…", f"Parada de {owner} concluída; porta {port} liberada.",
                            lambda log: stop_mysql_pack(config, port, identity, log))
                return
            status = f"MySQL de {owner} em {endpoint} mantido em execução."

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
            self._error(f"Backup bloqueado. {_unknown_mysql(port, identity)}")
            return
        target = PACK_LABELS[config.active_profile]
        stop_other = identity.owner in PACK_LABELS and identity.owner != config.active_profile
        if stop_other:
            if not _confirm_pack_stop(
                self, port, config, identity.owner,
                f"Destino do backup: {target}\n{root}\n\n"
                "O backup só começa após a liberação da porta. Se escolher Não, o backup será cancelado.",
            ):
                status = "Backup cancelado. Nenhuma instalação foi parada."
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
                raise RuntimeError(f"Backup bloqueado. {_unknown_mysql(port, current)}")
            if current != expected:
                raise RuntimeError(f"Os listeners da porta {port} mudaram. Backup bloqueado; tente novamente.")
            if current.owner == config.active_profile:
                log(f"Reutilizando o MySQL de {target} em {HOST}:{port} (--single-transaction); "
                    "servidor mantido em execução.")
            run_backup(config, log)
            return scan_backups(config, log)

        self._start("Backup em execução…", "Backup concluído.", work)

    def _refresh(self) -> None:
        if (config := self._apply_settings()) is not None:
            self._start("Consultando backups…", "Lista de backups atualizada.", lambda log: scan_backups(config, log))

    def _restore(self) -> None:
        config = self._apply_settings()
        selection = self.tree.selection()  # A seleção é limpa se as pastas tiverem mudado.
        if config is None or not selection:
            return
        entry = self.entries[selection[0]]
        full = entry.source_pack == config.active_profile
        if not full and not entry.can_migrate:
            self._error("A migração exige auth.sql.gz e characters.sql.gz.")
            return
        if full:
            action = "Restaurar completo"
            details = ("As bases presentes no backup serão sobrescritas, incluindo playerbot se presente. "
                       "Arquivos do servidor, configurações e version.json também serão restaurados se presentes.")
        else:
            action = "Migrar auth + characters"
            details = ("Esta migração sobrescreverá as bases auth (contas) e characters (personagens) do destino. "
                       f"Se existir no backup, o {LOCAL_CONFIG.name} substituirá o arquivo do destino. "
                       "A base playerbot do destino ficará intacta, assim como os demais arquivos do servidor "
                       "e version.json.")
            if entry.source_pack is None:
                details += "\n\nA família da origem é desconhecida; somente a migração restrita está disponível."
        origin = f"Origem: {entry.source_label} ({entry.origin})\n{entry.source_path}"
        if entry.local_path is not None and entry.remote_path is not None:
            origin += f"\nSe a cópia local não estiver mais disponível: {entry.remote_path}"
        if not messagebox.askyesno(
            action,
            f"{origin}\n\n"
            f"Destino: {PACK_LABELS[config.active_profile]}\n{config.active.root}\n\n{details}",
            parent=self, icon="warning", default="no",
        ):
            return

        def work(log: Log) -> list[BackupEntry]:
            operation = run_restore if full else run_migration
            operation(config, entry, log)
            return scan_backups(config, log)

        task = "Restauração" if full else "Migração"
        self._start(f"{task} em execução…", f"{task} concluída.", work)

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
        self._log(f"Erro: {message}")
        self.status_var.set("Erro. Consulte o log de atividades.")
        messagebox.showerror("Erro", message, parent=self)

    def _close(self) -> None:
        if self.busy:
            messagebox.showinfo("Operação em andamento", "Aguarde a operação terminar antes de fechar.", parent=self)
            return
        try:
            save_config(replace(self.config, window_x=self.winfo_x(), window_y=self.winfo_y()))
        except (OSError, ValueError, TclError):
            pass
        finally:
            self.destroy()

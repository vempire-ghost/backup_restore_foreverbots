import ctypes
import os
import struct
import subprocess
import sys
import unittest
from contextlib import nullcontext
from functools import partial
from pathlib import Path
from queue import Queue
from tempfile import TemporaryDirectory
from unittest.mock import Mock, call, patch

from app import mysql, ui, windows_process
from app.config import BETA, CORE, Config, Profile
from app.process import run_command
from app.mysql import MysqlIdentity


class MySqlTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))

    def test_reads_same_port_as_pack(self):
        self.assertEqual(mysql.read_mysql_port(self.root), 3307)
        ini = self.root / "config" / "my.ini"
        ini.parent.mkdir()
        ini.write_text("[mysqld]\n# port=3306\n", encoding="utf-8")
        self.assertEqual(mysql.read_mysql_port(self.root), 3307)
        ini.write_text("[mysqld]\n PORT = 4412 # MySQL\n[client]\nport=4413\n", encoding="utf-8-sig")
        self.assertEqual(mysql.read_mysql_port(self.root), 4412)
        ini.write_text("port=65536\n", encoding="utf-8")
        with self.assertRaises(ValueError):
            mysql.read_mysql_port(self.root)

    def test_probe_distinguishes_mysql_from_another_service(self):
        greeting = b"\x0a8.0.40\0" + b"\x01\0\0\0abcdefgh\0\xff\xff"
        error = b"\xff\x10\x04#08004Too many connections"
        for packet, expected in ((greeting, True), (error, True), (b"HTTP/1.1 200 OK\r\n", False)):
            with self.subTest(packet=packet), patch.object(mysql.socket, "create_connection") as connect:
                sock = connect.return_value
                sock.__enter__.return_value = sock
                if expected:
                    sock.recv.side_effect = [len(packet).to_bytes(3, "little") + b"\0", packet[:3], packet[3:]]
                else:
                    sock.recv.return_value = packet[:4]
                self.assertEqual(mysql.mysql_is_active(4412), expected)
                connect.assert_called_once_with(("127.0.0.1", 4412), timeout=1.0)

    def test_probe_distinguishes_refusal_from_inconclusive_error(self):
        with patch.object(mysql.socket, "create_connection", side_effect=ConnectionRefusedError):
            self.assertFalse(mysql.mysql_is_active(4412))
        with patch.object(mysql.socket, "create_connection", side_effect=TimeoutError):
            with self.assertRaises(TimeoutError):
                mysql.mysql_is_active(4412)

    def test_windows_wait_returns_without_connecting_when_no_listener_exists(self):
        with patch.object(mysql.os, "name", "nt"), \
                patch.object(mysql, "_windows_listener_pids", return_value=set()) as listeners, \
                patch.object(mysql.socket, "create_connection", side_effect=TimeoutError) as connect:
            mysql.wait_for_port_release(4412)
        listeners.assert_called_once_with(4412)
        connect.assert_not_called()

    def test_windows_wait_retries_until_listener_exits(self):
        with patch.object(mysql.os, "name", "nt"), patch.object(mysql, "sleep") as sleep, \
                patch.object(mysql, "_windows_listener_pids", side_effect=[{123}, set()]) as listeners:
            mysql.wait_for_port_release(4412)
        self.assertEqual(listeners.call_args_list, [call(4412), call(4412)])
        sleep.assert_called_once()

    def test_windows_wait_reports_port_and_remaining_pids(self):
        with patch.object(mysql.os, "name", "nt"), patch.object(mysql, "sleep"), \
                patch.object(mysql, "monotonic", side_effect=[0, 19.9, 20]), \
                patch.object(mysql, "_windows_listener_pids", side_effect=[{99}, {456, 123}]):
            with self.assertRaisesRegex(RuntimeError, r"porta 4412 .*LISTEN \(PID\(s\): 123, 456\)"):
                mysql.wait_for_port_release(4412)

    def test_windows_wait_reports_api_error(self):
        with patch.object(mysql.os, "name", "nt"), \
                patch.object(mysql.ctypes, "windll", create=True) as dll, \
                patch.object(mysql.socket, "create_connection") as connect:
            dll.iphlpapi.GetExtendedTcpTable.return_value = 5
            with self.assertRaisesRegex(RuntimeError, r"Não foi possível verificar .*porta 4412.*Win32 5"):
                mysql.wait_for_port_release(4412)
        connect.assert_not_called()

    def test_windows_listener_table_reads_ports_and_pids_after_buffer_growth(self):
        ipv4, ipv6 = mysql.socket.AF_INET, mysql.socket.AF_INET6

        def ipv4_row(port, pid):
            # Port ocupa os primeiros dois bytes do DWORD, em ordem de rede.
            return struct.pack("<II", 2, 0) + struct.pack("!H", port) + b"\xff\xff" + struct.pack("<III", 0, 0, pid)

        tables = {
            ipv4: struct.pack("<I", 3) + ipv4_row(4412, 123) + ipv4_row(4413, 999) + ipv4_row(4412, 123),
            ipv6: struct.pack("<I", 1) + bytes(20) + struct.pack("!H", 4412) + bytes(26) + struct.pack("<II", 2, 456),
        }

        def query(buffer, size, order, family, table_class, reserved):
            self.assertEqual((order, table_class, reserved), (0, 3, 0))
            size = ctypes.cast(size, ctypes.POINTER(ctypes.c_uint32)).contents
            if buffer is None:
                size.value = 4
                return 122
            data = tables[family]
            if size.value < len(data):
                size.value = len(data)
                return 122
            ctypes.memmove(buffer, data, len(data))
            return 0

        with patch.object(mysql.ctypes, "windll", create=True) as dll:
            api = dll.iphlpapi.GetExtendedTcpTable
            api.side_effect = query
            self.assertEqual(mysql._windows_listener_pids(4412), {123, 456})
        self.assertEqual(api.call_count, 6)

    def test_socket_fallback_retries_until_refusal(self):
        with patch.object(mysql.os, "name", "posix"), patch.object(mysql, "sleep"), \
                patch.object(mysql.socket, "create_connection",
                             side_effect=[TimeoutError, nullcontext(), ConnectionRefusedError]) as connect:
            mysql.wait_for_port_release(4412)
        self.assertEqual(connect.call_count, 3)

    def test_socket_fallback_reports_inconclusive_timeout(self):
        with patch.object(mysql.os, "name", "posix"), \
                patch.object(mysql, "monotonic", side_effect=[0, 0, 20]), \
                patch.object(mysql.socket, "create_connection", side_effect=TimeoutError):
            with self.assertRaisesRegex(RuntimeError, "porta 4412.*resultado inconclusivo"):
                mysql.wait_for_port_release(4412)

    def test_socket_fallback_reports_unexpected_network_error(self):
        with patch.object(mysql.os, "name", "posix"), \
                patch.object(mysql.socket, "create_connection", side_effect=OSError("rede indisponível")):
            with self.assertRaisesRegex(RuntimeError, "Não foi possível verificar .*porta 4412.*rede indisponível"):
                mysql.wait_for_port_release(4412)

    def fake_admin(self):
        admin = self.root / "mysql" / "bin" / "mysqladmin.exe"
        admin.parent.mkdir(parents=True)
        admin.touch()
        return admin

    def test_credentials_are_escaped_removed_and_never_logged(self):
        admin = self.fake_admin()
        password = " secret\\\"'#;\n\r\t\b "
        expected = r'''[client]
password=" secret\\\"'#;\n\r\t\b "
'''
        for result in (0, 1, subprocess.TimeoutExpired("mysqladmin", 25)):
            with self.subTest(result=result):
                def fake_command(args, cwd, log, *, timeout, env):
                    self.assertEqual(args[0], str(admin))
                    self.assertEqual(cwd, self.root)
                    self.assertEqual(args[-1], "shutdown")
                    self.assertNotIn(password.strip(), " ".join(args))
                    self.assertFalse(any(arg.startswith(("--password", "-p")) for arg in args))
                    self.assertIn("--port=4412", args)
                    self.assertIn("--host=127.0.0.1", args)
                    self.assertNotIn("MYSQL_PWD", env)
                    self.assertFalse(Path(env["MYSQL_TEST_LOGIN_FILE"]).exists())
                    self.assertGreater(timeout, 0)
                    prefix = "--defaults-file="
                    self.assertTrue(args[1].startswith(prefix))
                    paths.append(Path(args[1][len(prefix):]))
                    self.assertEqual(paths[-1].read_bytes(), expected.encode())
                    log("Access denied: secret")
                    if isinstance(result, Exception):
                        raise result
                    return result

                paths, logs = [], []
                with patch.dict(os.environ, {"MYSQL_PWD": "inherited"}), \
                        patch.object(mysql, "run_command", side_effect=fake_command), \
                        patch.object(mysql, "wait_for_port_release") as wait:
                    if result == 0:
                        mysql.shutdown_mysql(self.root, 4412, password, logs.append)
                        wait.assert_called_once_with(4412)
                        self.assertEqual(logs[-1], "Porta 4412 liberada.")
                    else:
                        with self.assertRaisesRegex(RuntimeError, "mysqladmin"):
                            mysql.shutdown_mysql(self.root, 4412, password, logs.append)
                        wait.assert_not_called()
                self.assertEqual(len(paths), 1)
                self.assertFalse(paths[0].exists())
                self.assertNotIn("secret", "\n".join(logs))

    def test_blank_password_has_no_password_option(self):
        self.fake_admin()
        with patch.object(mysql, "run_command", return_value=0) as command, \
                patch.object(mysql, "wait_for_port_release"):
            mysql.shutdown_mysql(self.root, 4412, "", Mock())
        args = command.call_args.args[0]
        self.assertEqual(args[1], "--no-defaults")
        self.assertFalse(any(arg == "-p" or arg.startswith("--password") for arg in args))

    def test_missing_admin_reports_error_without_running_command(self):
        with patch.object(mysql, "run_command") as command:
            with self.assertRaisesRegex(RuntimeError, "mysqladmin.exe não encontrado"):
                mysql.shutdown_mysql(self.root, 4412, "", Mock())
            command.assert_not_called()

    def test_process_timeout_does_not_wait_for_silent_child(self):
        with self.assertRaises(subprocess.TimeoutExpired):
            run_command([sys.executable, "-c", "import time; time.sleep(60)"], self.root, Mock(), timeout=0.2)


class WindowsProcessTests(unittest.TestCase):
    def setUp(self):
        self.kernel = self.enterContext(patch.object(windows_process, "_kernel32")).return_value
        self.last_error = self.enterContext(patch.object(ctypes, "get_last_error", create=True))
        self.enterContext(patch.object(ctypes, "WinError", side_effect=lambda code: OSError(code), create=True))

    def test_process_image_queries_pid_and_closes_handle_on_success_or_failure(self):
        image = r"C:\Packs\Beta\mysql\bin\mysqld.exe"
        self.kernel.OpenProcess.return_value = 147

        def query(handle, flags, buffer, size):
            self.assertEqual((handle, flags), (147, 0))
            self.assertGreater(size._obj.value, len(image))
            buffer.value = image
            return True

        self.kernel.QueryFullProcessImageNameW.side_effect = query
        self.assertEqual(windows_process.process_image(456), image)
        self.kernel.OpenProcess.assert_called_once_with(0x1000, False, 456)
        self.kernel.CloseHandle.assert_called_once_with(147)

        self.kernel.QueryFullProcessImageNameW.side_effect = None
        self.kernel.QueryFullProcessImageNameW.return_value = False
        self.last_error.return_value = 5
        with self.assertRaisesRegex(OSError, "5"):
            windows_process.process_image(456)
        self.assertEqual(self.kernel.CloseHandle.call_args_list, [call(147), call(147)])

    def test_process_snapshot_collects_both_game_names_and_propagates_errors(self):
        self.kernel.CreateToolhelp32Snapshot.return_value = 369

        def reader(rows):
            rows = iter(rows)

            def read(handle, entry):
                self.assertEqual(handle, 369)
                row = next(rows, None)
                if row is None:
                    return False
                entry._obj.th32ProcessID, entry._obj.szExeFile = row
                return True
            return read

        self.kernel.Process32FirstW.side_effect = reader([(123, "WorldServer.EXE")])
        self.kernel.Process32NextW.side_effect = reader([(456, "bnetserver.exe"), (789, "mysqld.exe")])
        self.last_error.return_value = 18
        self.assertEqual(windows_process.gameplay_processes(), [(123, "worldserver"), (456, "bnetserver")])
        self.kernel.CloseHandle.assert_called_once_with(369)

        self.kernel.Process32FirstW.side_effect = reader([(123, "WorldServer.EXE")])
        self.last_error.return_value = 5
        with self.assertRaisesRegex(OSError, "5"):
            windows_process.gameplay_processes()
        self.assertEqual(self.kernel.CloseHandle.call_args_list, [call(369), call(369)])


class PackFixture(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.roots = {CORE: folder / "Pack A", BETA: folder / "Pack B"}
        self.images = {}
        for pack, root in self.roots.items():
            self.images[pack] = root / "mysql" / "bin" / "mysqld.exe"
            self.images[pack].parent.mkdir(parents=True)
            self.images[pack].touch()
            (root / "config").mkdir()
            (root / "config" / "my.ini").write_text(
                "[mysqld]\nport=4412\n[client]\nport=4412\nhost=127.0.0.1\n", encoding="utf-8")
            (root / "repack").mkdir()
            (root / "repack" / "Stop-WoWForever.ps1").touch()
            (root / "worldserver.exe").touch()
        self.root, self.source = self.roots[CORE], self.roots[BETA]
        self.config = Config(forevercore=Profile(str(self.root)), tortoisebots=Profile(str(self.source)))
        self.core = MysqlIdentity(CORE, frozenset({123}))
        self.beta = MysqlIdentity(BETA, frozenset({456}))
        self.free = MysqlIdentity("none")
        self.unknown = MysqlIdentity("unknown", detail="Acesso negado ao PID 456.")


class IdentityTests(PackFixture):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(mysql.sys, "platform", "win32"))
        self.listeners = self.enterContext(patch.object(mysql, "_windows_listener_pids", return_value={123}))
        self.image = self.enterContext(patch.object(mysql, "process_image", return_value=str(self.images[CORE])))
        self.probe = self.enterContext(patch.object(mysql, "mysql_is_active", return_value=True))

    def identify(self):
        return mysql.identify_mysql(self.config, 4412)

    def test_core_and_beta_paths_identify_configured_profiles(self):
        self.assertEqual(self.identify(), self.core)
        self.listeners.return_value = {456}
        self.image.return_value = str(self.images[BETA])
        self.assertEqual(self.identify(), self.beta)

    def test_multiple_listeners_of_one_family_are_allowed(self):
        self.listeners.return_value = {123, 789}
        self.assertEqual(self.identify(), MysqlIdentity(CORE, frozenset({123, 789})))

    def test_no_listeners_skips_image_and_handshake(self):
        self.listeners.return_value = set()
        self.assertEqual(self.identify(), self.free)
        self.image.assert_not_called()
        self.probe.assert_not_called()
        self.listeners.assert_called_once_with(4412)

    def test_foreign_inaccessible_and_mixed_listeners_are_unknown(self):
        foreign = self.root.parent / "Foreign" / "mysqld.exe"
        foreign.parent.mkdir()
        foreign.touch()
        for images, detail in (([str(foreign)], "PID 123"), ([PermissionError("negado")], "negado"),
                               ([str(self.images[CORE]), str(self.images[BETA])], "perfis diferentes")):
            with self.subTest(images=images):
                self.listeners.return_value = {123, 456} if len(images) == 2 else {123}
                self.image.side_effect = images
                identity = self.identify()
                self.assertEqual(identity.owner, "unknown")
                self.assertIn(detail, identity.detail)

    def test_api_handshake_or_listener_change_fails_closed(self):
        self.listeners.side_effect = OSError("falha na tabela")
        self.assertIn("falha na tabela", self.identify().detail)
        self.listeners.side_effect = None
        self.probe.return_value = False
        self.assertIn("protocolo MySQL", self.identify().detail)
        self.probe.side_effect = TimeoutError
        self.assertEqual(self.identify().owner, "unknown")
        self.probe.side_effect = None
        self.probe.return_value = True
        self.listeners.side_effect = [{123}, {456}]
        self.assertIn("mudaram", self.identify().detail)


class ActionFixture(PackFixture):
    def setUp(self):
        super().setUp()
        self.identity = self.enterContext(patch.object(ui, "identify_mysql", return_value=self.beta))
        self.recheck = self.enterContext(patch.object(mysql, "identify_mysql", return_value=self.beta))
        self.confirm = self.enterContext(patch.object(ui.messagebox, "askyesno", return_value=True))
        self.list_games = self.enterContext(patch.object(mysql, "gameplay_processes", return_value=[(789, "worldserver")]))
        self.image = self.enterContext(patch.object(mysql, "process_image", return_value=str(self.source / "worldserver.exe")))
        self.script = self.enterContext(patch.object(mysql, "run_pack_script"))
        self.release = self.enterContext(patch.object(mysql, "wait_for_port_release"))
        self.shutdown = self.enterContext(patch.object(mysql, "shutdown_mysql"))
        self.addCleanup(self.shutdown.assert_not_called)
        self.backup = self.enterContext(patch.object(ui, "run_backup"))
        self.scan = self.enterContext(patch.object(ui, "scan_backups"))


class BackupUiTests(ActionFixture):
    def setUp(self):
        super().setUp()
        self.gui = Mock()
        self.gui._apply_settings.return_value = self.config
        self.gui._t.side_effect = lambda portuguese, english: portuguese
        self.gui._pack_label.side_effect = lambda pack: ui.PACK_LABELS[pack]
        self.enterContext(patch.object(ui, "validate_backup_paths", return_value=(self.root, None, None)))
        self.log = Mock()

    def start_backup(self):
        ui.BackupApp._backup(self.gui)
        self.script.assert_not_called()
        self.backup.assert_not_called()
        self.gui._start.assert_called_once()
        return self.gui._start.call_args.args[2]

    def test_inactive_mysql_runs_backup_without_dialogs(self):
        self.identity.return_value = self.free
        self.start_backup()(self.log)
        self.confirm.assert_not_called()
        self.script.assert_not_called()
        self.backup.assert_called_once_with(self.config, self.log)

    def test_same_profile_reuses_mysql_without_prompt_or_stop(self):
        self.identity.return_value = self.core
        self.start_backup()(self.log)
        self.confirm.assert_not_called()
        self.script.assert_not_called()
        self.list_games.assert_not_called()
        self.assertIn("Reutilizando o MySQL de ForeverCore", self.log.call_args.args[0])
        self.backup.assert_called_once_with(self.config, self.log)

    def test_declining_other_profile_stop_cancels_backup(self):
        self.confirm.return_value = False
        ui.BackupApp._backup(self.gui)
        self.confirm.assert_called_once()
        self.gui._start.assert_not_called()
        self.script.assert_not_called()
        self.backup.assert_not_called()

    def test_confirming_stops_owner_and_releases_port_before_target_backup(self):
        self.identity.side_effect = [self.beta, self.free]
        order = Mock()
        order.attach_mock(self.list_games, "list_games")
        order.attach_mock(self.recheck, "recheck")
        order.attach_mock(self.script, "script")
        order.attach_mock(self.release, "release")
        order.attach_mock(self.backup, "backup")
        self.start_backup()(self.log)
        self.assertEqual([item[0] for item in order.mock_calls], ["list_games", "recheck", "script", "release", "backup"])
        self.assertEqual(self.script.call_args.args, (self.source, self.source / "repack" / "Stop-WoWForever.ps1", self.log))
        self.assertGreater(self.script.call_args.kwargs["timeout"], 600)
        self.release.assert_called_once_with(4412)
        self.backup.assert_called_once_with(self.config, self.log)
        warning = self.confirm.call_args.args[1]
        for text in ("TortoiseBots beta", "ForeverCore", str(self.source), str(self.root), "personagens", "forçar", "BotChat"):
            self.assertIn(text, warning)
        self.assertEqual(self.confirm.call_args.kwargs["default"], "no")

    def test_foreign_or_unresolved_gameplay_blocks_stop_and_backup(self):
        work = self.start_backup()
        (self.root / "bnetserver.exe").touch()
        self.list_games.return_value = [(789, "worldserver"), (987, "bnetserver")]
        for image in (str(self.root / "bnetserver.exe"), PermissionError("negado")):
            self.image.side_effect = [str(self.source / "worldserver.exe"), image]
            with self.subTest(image=image), self.assertRaisesRegex(RuntimeError, "bnetserver.*pare .*manualmente"):
                work(self.log)
        self.script.assert_not_called()
        self.release.assert_not_called()
        self.backup.assert_not_called()

    def test_unknown_owner_blocks_backup_without_confirmation(self):
        self.identity.return_value = self.unknown
        ui.BackupApp._backup(self.gui)
        self.gui._error.assert_called_once()
        self.assertIn("pelo próprio pack ou serviço", self.gui._error.call_args.args[0])
        self.confirm.assert_not_called()
        self.gui._start.assert_not_called()
        self.script.assert_not_called()
        self.backup.assert_not_called()

    def test_changed_pid_after_confirmation_blocks_stop_and_backup(self):
        self.recheck.return_value = MysqlIdentity(BETA, frozenset({999}))
        with self.assertRaisesRegex(RuntimeError, "PIDs da porta 4412 mudaram"):
            self.start_backup()(self.log)
        self.script.assert_not_called()
        self.backup.assert_not_called()

    def test_source_mysqladmin_endpoint_must_match_before_stop(self):
        with (self.source / "config" / "my.ini").open("a", encoding="utf-8") as stream:
            stream.write("[mysqladmin]\nport=3306\n")
        with self.assertRaisesRegex(RuntimeError, "Opção port do mysqladmin diverge"):
            self.start_backup()(self.log)
        self.script.assert_not_called()
        self.backup.assert_not_called()

    def test_stop_error_or_timeout_blocks_backup_without_waiting(self):
        work = self.start_backup()
        for error, detail in ((RuntimeError("falha do script"), "falha do script"),
                              (subprocess.TimeoutExpired("powershell", 960), "tempo limite")):
            self.script.side_effect = error
            with self.subTest(error=error), self.assertRaisesRegex(RuntimeError, detail):
                work(self.log)
        self.release.assert_not_called()
        self.backup.assert_not_called()

    def test_port_not_released_blocks_backup(self):
        self.release.side_effect = RuntimeError("porta ocupada")
        with self.assertRaisesRegex(RuntimeError, "porta ocupada"):
            self.start_backup()(self.log)
        self.backup.assert_not_called()

    def test_listener_appearing_after_initial_check_blocks_backup(self):
        self.identity.side_effect = [self.free, self.beta]
        with self.assertRaisesRegex(RuntimeError, "listeners da porta 4412 mudaram"):
            self.start_backup()(self.log)
        self.script.assert_not_called()
        self.backup.assert_not_called()


class ManualMySqlUiTests(ActionFixture):
    def setUp(self):
        super().setUp()
        self.ini = self.root / "config" / "my.ini"
        self.button = Mock()
        self.gui = Mock(busy=False, events=Queue(), controls=[self.button], config=self.config)
        self.gui._t.side_effect = lambda portuguese, english: portuguese
        self.gui._pack_label.side_effect = lambda pack: ui.PACK_LABELS[pack]
        self.gui.root_var.get.return_value = str(self.root)
        self.gui.dest_var.get.return_value = ""
        self.enterContext(patch.object(ui.messagebox, "showerror"))
        for method in ("_check_mysql", "_start", "_set_busy", "_drain_events", "_error"):
            setattr(self.gui, method, partial(getattr(ui.BackupApp, method), self.gui))
        self.thread = self.enterContext(patch.object(ui, "Thread"))

    def tearDown(self):
        self.backup.assert_not_called()
        self.scan.assert_not_called()
        self.gui._apply_settings.assert_not_called()
        self.gui.dest_var.get.assert_not_called()
        self.gui._show_entries.assert_not_called()

    def assert_status(self, text):
        self.assertIn(text, self.gui.status_var.set.call_args.args[0])

    def assert_no_stop(self):
        self.thread.assert_not_called()
        self.script.assert_not_called()

    def test_inactive_mysql_reports_endpoint_without_dialogs(self):
        self.identity.return_value = self.free
        self.gui._check_mysql()
        self.identity.assert_called_once_with(self.config, 4412)
        self.confirm.assert_not_called()
        self.assert_no_stop()
        status = "Nenhum listener MySQL em 127.0.0.1:4412."
        self.assert_status(status)
        self.gui._log.assert_called_once_with(status)

    def test_declining_leaves_mysql_running(self):
        self.confirm.return_value = False
        self.gui._check_mysql()
        self.assertIn("4412", self.confirm.call_args.args[1])
        self.assertIn("Nenhum backup será iniciado", self.confirm.call_args.args[1])
        self.assert_no_stop()
        self.assert_status("mantido em execução")

    def test_unknown_owner_only_reports_identity(self):
        self.identity.return_value = self.unknown
        self.gui._check_mysql()
        self.confirm.assert_not_called()
        self.assert_no_stop()
        self.assert_status("não confirmada")

    def test_confirming_stops_named_owner_in_worker_not_selected_pack(self):
        self.gui._check_mysql()
        self.assertIn("TortoiseBots beta", self.confirm.call_args.args[1])
        self.assertIn("encerrar o jogo", self.confirm.call_args.args[1])
        self.thread.return_value.start.assert_called_once()
        self.script.assert_not_called()
        self.assertTrue(self.gui.busy)
        self.button.configure.assert_called_once_with(state="disabled")
        self.thread.call_args.kwargs["target"]()
        self.script.assert_called_once()
        self.assertEqual(self.script.call_args.args[:2], (self.source, self.source / "repack" / "Stop-WoWForever.ps1"))
        self.release.assert_called_once_with(4412)
        self.gui._drain_events()
        self.assertFalse(self.gui.busy)
        self.button.configure.assert_called_with(state="normal")
        self.assert_status("Parada de TortoiseBots beta concluída; porta 4412 liberada.")

    def test_stop_error_is_reported_and_controls_are_reenabled(self):
        self.release.side_effect = RuntimeError("porta ocupada")
        self.gui._check_mysql()
        self.thread.call_args.kwargs["target"]()
        self.gui._drain_events()
        self.assertIn("Erro: porta ocupada", self.gui._log.call_args.args[0])
        self.assert_status("Erro.")
        self.button.configure.assert_called_with(state="normal")

    def test_invalid_root_is_reported_without_probing(self):
        self.gui.root_var.get.return_value = str(self.root / "missing")
        self.gui._check_mysql()
        self.assertIn("Pasta ForeverBots não encontrada", self.gui._log.call_args.args[0])
        self.identity.assert_not_called()
        self.confirm.assert_not_called()
        self.assert_no_stop()

    def test_missing_mysql_config_is_reported_without_probing_default_port(self):
        self.ini.unlink()
        self.gui._check_mysql()
        self.assertIn("Configuração do MySQL não encontrada", self.gui._log.call_args.args[0])
        self.assertIn("my.ini", self.gui._log.call_args.args[0])
        self.identity.assert_not_called()
        self.confirm.assert_not_called()
        self.assert_no_stop()

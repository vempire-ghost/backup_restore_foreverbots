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

from app import mysql, ui
from app.config import Config
from app.process import run_command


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


class BackupUiTests(unittest.TestCase):
    def setUp(self):
        self.gui = Mock()
        self.config = Config(active_profile="forevercore")
        self.gui._apply_settings.return_value = self.config
        self.root = Path("pack")
        self.enterContext(patch.object(ui, "validate_backup_paths", return_value=(self.root, None, None)))
        self.enterContext(patch.object(ui, "read_mysql_port", return_value=4412))
        self.probe = self.enterContext(patch.object(ui, "mysql_is_active", return_value=True))
        self.confirm = self.enterContext(patch.object(ui.messagebox, "askyesno", return_value=True))
        self.password = self.enterContext(patch.object(ui.simpledialog, "askstring", return_value=""))
        self.shutdown = self.enterContext(patch.object(ui, "shutdown_mysql"))
        self.backup = self.enterContext(patch.object(ui, "run_backup"))
        self.enterContext(patch.object(ui, "scan_backups"))
        self.log = Mock()

    def start_backup(self):
        ui.BackupApp._backup(self.gui)
        self.shutdown.assert_not_called()
        self.backup.assert_not_called()
        self.gui._start.assert_called_once()
        return self.gui._start.call_args.args[2]

    def test_inactive_mysql_runs_backup_without_dialogs(self):
        self.probe.return_value = False
        self.start_backup()(self.log)
        self.confirm.assert_not_called()
        self.password.assert_not_called()
        self.shutdown.assert_not_called()
        self.backup.assert_called_once_with(self.config, self.log)

    def test_declining_shutdown_runs_backup_unchanged(self):
        self.confirm.return_value = False
        self.start_backup()(self.log)
        self.confirm.assert_called_once()
        self.password.assert_not_called()
        self.shutdown.assert_not_called()
        self.backup.assert_called_once_with(self.config, self.log)

    def test_inconclusive_probe_logs_warning_without_trying_shutdown(self):
        self.probe.side_effect = TimeoutError
        self.start_backup()(self.log)
        self.gui._log.assert_called_once()
        self.confirm.assert_not_called()
        self.shutdown.assert_not_called()
        self.backup.assert_called_once_with(self.config, self.log)

    def test_canceling_password_does_not_start_worker(self):
        self.password.return_value = None
        ui.BackupApp._backup(self.gui)
        self.gui._start.assert_not_called()
        self.shutdown.assert_not_called()
        self.backup.assert_not_called()

    def test_confirming_runs_shutdown_before_backup(self):
        order = Mock()
        order.attach_mock(self.shutdown, "shutdown")
        order.attach_mock(self.backup, "backup")
        self.start_backup()(self.log)
        self.password.assert_called_once()
        self.assertEqual(self.password.call_args.kwargs["show"], "*")
        self.assertEqual(order.mock_calls, [call.shutdown(self.root, 4412, "", self.log),
                                           call.backup(self.config, self.log)])

    def test_shutdown_or_wait_failure_blocks_backup(self):
        self.shutdown.side_effect = RuntimeError("porta ocupada")
        with self.assertRaisesRegex(RuntimeError, "porta ocupada"):
            self.start_backup()(self.log)
        self.backup.assert_not_called()


class ManualMySqlUiTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.ini = self.root / "config" / "my.ini"
        self.ini.parent.mkdir()
        self.ini.write_text("[mysqld]\nport=4412\n", encoding="utf-8")
        self.button = Mock()
        self.gui = Mock(busy=False, events=Queue(), controls=[self.button])
        self.gui.root_var.get.return_value = str(self.root)
        self.gui.dest_var.get.return_value = ""
        for method in ("_check_mysql", "_start", "_set_busy", "_drain_events", "_error"):
            setattr(self.gui, method, partial(getattr(ui.BackupApp, method), self.gui))
        self.probe = self.enterContext(patch.object(ui, "mysql_is_active", return_value=True))
        self.confirm = self.enterContext(patch.object(ui.messagebox, "askyesno", return_value=True))
        self.password = self.enterContext(patch.object(ui.simpledialog, "askstring", return_value=""))
        self.shutdown = self.enterContext(patch.object(ui, "shutdown_mysql"))
        self.backup = self.enterContext(patch.object(ui, "run_backup"))
        self.scan = self.enterContext(patch.object(ui, "scan_backups"))
        self.thread = self.enterContext(patch.object(ui, "Thread"))

    def tearDown(self):
        self.backup.assert_not_called()
        self.scan.assert_not_called()
        self.gui._apply_settings.assert_not_called()
        self.gui.dest_var.get.assert_not_called()
        self.gui._show_entries.assert_not_called()

    def assert_status(self, text):
        self.assertIn(text, self.gui.status_var.set.call_args.args[0])

    def assert_no_shutdown(self):
        self.thread.assert_not_called()
        self.shutdown.assert_not_called()

    def test_inactive_mysql_reports_endpoint_without_dialogs(self):
        self.probe.return_value = False
        self.gui._check_mysql()
        self.probe.assert_called_once_with(4412)
        self.confirm.assert_not_called()
        self.password.assert_not_called()
        self.assert_no_shutdown()
        status = "Nenhum MySQL respondendo em 127.0.0.1:4412."
        self.assert_status(status)
        self.gui._log.assert_called_once_with(status)

    def test_declining_leaves_mysql_running(self):
        self.confirm.return_value = False
        self.gui._check_mysql()
        self.assertIn("4412", self.confirm.call_args.args[1])
        self.assertIn("Nenhum backup será iniciado", self.confirm.call_args.args[1])
        self.password.assert_not_called()
        self.assert_no_shutdown()
        self.assert_status("mantido em execução")

    def test_canceling_password_does_not_shut_down_mysql(self):
        self.password.return_value = None
        self.gui._check_mysql()
        self.assert_no_shutdown()
        self.assert_status("Parada cancelada")

    def test_confirming_with_blank_password_stops_mysql_in_worker(self):
        self.gui._check_mysql()
        self.password.assert_called_once()
        self.assertEqual(self.password.call_args.kwargs["show"], "*")
        self.thread.return_value.start.assert_called_once()
        self.shutdown.assert_not_called()
        self.assertTrue(self.gui.busy)
        self.button.configure.assert_called_once_with(state="disabled")
        self.thread.call_args.kwargs["target"]()
        self.shutdown.assert_called_once()
        self.assertEqual(self.shutdown.call_args.args[:3], (self.root, 4412, ""))
        self.gui._drain_events()
        self.assertFalse(self.gui.busy)
        self.button.configure.assert_called_with(state="normal")
        self.assert_status("MySQL em 127.0.0.1:4412 encerrado.")

    def test_shutdown_error_is_reported_and_controls_are_reenabled(self):
        self.shutdown.side_effect = RuntimeError("porta ocupada")
        self.gui._check_mysql()
        self.thread.call_args.kwargs["target"]()
        self.gui._drain_events()
        self.gui._log.assert_called_with("Erro: porta ocupada")
        self.assert_status("Erro.")
        self.button.configure.assert_called_with(state="normal")

    def test_invalid_root_is_reported_without_probing(self):
        self.gui.root_var.get.return_value = str(self.root / "missing")
        self.gui._check_mysql()
        self.assertIn("Pasta ForeverBots não encontrada", self.gui._log.call_args.args[0])
        self.probe.assert_not_called()
        self.confirm.assert_not_called()
        self.assert_no_shutdown()

    def test_missing_mysql_config_is_reported_without_probing_default_port(self):
        self.ini.unlink()
        self.gui._check_mysql()
        self.assertIn("Configuração do MySQL não encontrada", self.gui._log.call_args.args[0])
        self.assertIn("my.ini", self.gui._log.call_args.args[0])
        self.probe.assert_not_called()
        self.confirm.assert_not_called()
        self.assert_no_shutdown()

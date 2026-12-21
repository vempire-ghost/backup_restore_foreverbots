import ctypes
import os
import re
import socket
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep

from .process import Log, run_command

HOST = "127.0.0.1"
DEFAULT_PORT = 3307
_TCP_TABLE_OWNER_PID_LISTENER = 3
_ERROR_INSUFFICIENT_BUFFER = 122

# O DWORD do Windows tem 32 bits, inclusive no Python de 64 bits.
_DWORD = ctypes.c_uint32


class _Tcp4ListenerRow(ctypes.Structure):
    _fields_ = [(name, _DWORD) for name in (
        "state", "local_addr", "local_port", "remote_addr", "remote_port", "pid",
    )]


class _Tcp6ListenerRow(ctypes.Structure):
    _fields_ = [
        ("local_addr", ctypes.c_ubyte * 16), ("local_scope_id", _DWORD), ("local_port", _DWORD),
        ("remote_addr", ctypes.c_ubyte * 16), ("remote_scope_id", _DWORD), ("remote_port", _DWORD),
        ("state", _DWORD), ("pid", _DWORD),
    ]


def read_mysql_port(root: Path, *, require_config: bool = False) -> int:
    path = root / "config" / "my.ini"
    try:
        ini = path.read_text(encoding="utf-8-sig", errors="replace")
    except FileNotFoundError:
        if require_config:
            raise FileNotFoundError(f"Configuração do MySQL não encontrada: {path}. Verifique a pasta ForeverBots.") from None
        return DEFAULT_PORT
    # Mesma regra do Get-OurMySqlPort: primeira diretiva port no arquivo do pack.
    match = re.search(r"^\s*port\s*=\s*([0-9]+)", ini, re.MULTILINE | re.IGNORECASE)
    port = int(match[1]) if match else DEFAULT_PORT
    if not 1 <= port <= 65535:
        raise ValueError("Porta MySQL fora do intervalo válido em config\\my.ini.")
    return port


def _receive(sock: socket.socket, size: int, deadline: float) -> bytes:
    data = bytearray()
    while len(data) < size:
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise TimeoutError("tempo limite do handshake MySQL excedido")
        sock.settimeout(remaining)
        chunk = sock.recv(size - len(data))
        if not chunk:
            break
        data.extend(chunk)
    return bytes(data)


def mysql_is_active(port: int, timeout: float = 1.0) -> bool:
    """Detecta o protocolo pelo primeiro pacote do servidor, sem autenticar.

    Erros de rede inconclusivos são propagados; porta recusada não é um erro.
    """
    deadline = monotonic() + timeout
    try:
        connection = socket.create_connection((HOST, port), timeout=timeout)
    except ConnectionRefusedError:
        return False
    with connection:
        header = _receive(connection, 4, deadline)
        if len(header) != 4 or header[3] != 0:
            return False
        size = int.from_bytes(header[:3], "little")
        if not 9 <= size <= 4096:
            return False
        packet = _receive(connection, size, deadline)
    if len(packet) != size:
        return False
    if packet[0] == 10:  # Protocolo v10: versão terminada em NUL e campos fixos.
        end = packet.find(b"\0", 1)
        return end > 1 and packet[1:2].isdigit() and end + 16 <= size and packet[end + 13] == 0
    # MySQL também pode enviar um pacote ERR antes do handshake (ex.: excesso de conexões).
    return packet[0] == 0xff and packet[3:4] == b"#" and packet[4:9].isalnum()


def _listener_pids(table, row_type, port: int) -> set[int]:
    # O cabeçalho e as estruturas de linha têm alinhamento de 4 bytes.
    offset = ctypes.sizeof(_DWORD)
    if len(table) < offset:
        raise OSError("GetExtendedTcpTable retornou um cabeçalho incompleto.")
    count = _DWORD.from_buffer(table).value
    if count > (len(table) - offset) // ctypes.sizeof(row_type):
        raise OSError("GetExtendedTcpTable retornou uma tabela de listeners incompleta.")
    rows = (row_type * count).from_buffer(table, offset)
    return {row.pid for row in rows if socket.ntohs(row.local_port & 0xffff) == port}


def _read_windows_listener_table(query, family: int):
    size = _DWORD()
    table = None
    # A tabela pode crescer entre a consulta do tamanho e a leitura.
    for _ in range(5):
        result = query(table, ctypes.byref(size), 0, family, _TCP_TABLE_OWNER_PID_LISTENER, 0)
        if result == 0 and table is not None:
            return table
        if result != _ERROR_INSUFFICIENT_BUFFER or not size.value:
            raise OSError(f"GetExtendedTcpTable (família {family}): código Win32 {result}.")
        table = ctypes.create_string_buffer(size.value)
    raise OSError(f"GetExtendedTcpTable (família {family}): buffer ainda insuficiente (Win32 {result}).")


def _windows_listener_pids(port: int) -> set[int]:
    query = ctypes.windll.iphlpapi.GetExtendedTcpTable
    query.argtypes = (ctypes.c_void_p, ctypes.POINTER(_DWORD), ctypes.c_int, _DWORD, ctypes.c_int, _DWORD)
    query.restype = _DWORD
    pids = set()
    for family, row_type in ((socket.AF_INET, _Tcp4ListenerRow), (socket.AF_INET6, _Tcp6ListenerRow)):
        pids.update(_listener_pids(_read_windows_listener_table(query, family), row_type, port))
    return pids


def wait_for_port_release(port: int, timeout: float = 20.0) -> None:
    deadline = monotonic() + timeout
    windows = os.name == "nt"
    inconclusive = f"Não foi possível verificar se a porta {port} foi liberada"
    failure = f"{inconclusive}: prazo esgotado sem uma consulta."
    while True:
        try:
            if windows:
                pids = _windows_listener_pids(port)
                if not pids:
                    return
                owners = ", ".join(map(str, sorted(pids)))
                failure = (f"A porta {port} não foi liberada em {timeout:g} s: ainda em LISTEN "
                           f"(PID(s): {owners}). Outro processo ou servidor pode estar usando a porta.")
            else:
                remaining = deadline - monotonic()
                if remaining <= 0:
                    break
                try:
                    with socket.create_connection((HOST, port), timeout=min(0.5, remaining)):
                        pass
                except ConnectionRefusedError:
                    return
                except TimeoutError:
                    failure = f"{inconclusive}: a tentativa de conexão expirou (resultado inconclusivo)."
                else:
                    failure = (f"A porta {port} não foi liberada em {timeout:g} s: "
                               "outro processo ou servidor pode estar usando a porta.")
        except (OSError, AttributeError) as exc:
            raise RuntimeError(f"{inconclusive}: {exc}") from exc
        remaining = deadline - monotonic()
        if remaining <= 0:
            break
        sleep(min(0.25, remaining))
    raise RuntimeError(failure)


def shutdown_mysql(root: Path, port: int, password: str, log: Log) -> None:
    admin = root / "mysql" / "bin" / "mysqladmin.exe"
    if not admin.is_file():
        raise RuntimeError(f"mysqladmin.exe não encontrado em {admin.parent}. Verifique a pasta ForeverBots.")

    log(f"Solicitando o encerramento do MySQL em {HOST}:{port}…")
    try:
        with TemporaryDirectory(prefix="foreverbots-mysql-") as temp:
            options = Path(temp) / "client.ini"
            defaults = "--no-defaults"
            if password:
                if "\0" in password:
                    raise RuntimeError("A senha MySQL não pode conter um caractere NUL.")
                escaped = password.translate(str.maketrans({
                    '\\': r'\\', '"': r'\"', '\n': r'\n', '\r': r'\r', '\t': r'\t', '\b': r'\b',
                }))
                options.write_bytes(f'[client]\npassword="{escaped}"\n'.encode("utf-8"))
                defaults = f"--defaults-file={options}"

            env = os.environ.copy()
            env.pop("MYSQL_PWD", None)
            # Ignora .mylogin.cnf, que o MySQL lê até com --no-defaults.
            env["MYSQL_TEST_LOGIN_FILE"] = str(Path(temp) / "no-login.cnf")
            args = [str(admin), defaults, f"--host={HOST}", f"--port={port}", "--protocol=TCP",
                    "--user=root", "--connect-timeout=3", "--shutdown-timeout=20", "shutdown"]

            def log_diagnostic(line: str) -> None:
                # Não replica texto retornado pelo cliente ou servidor no log de credenciais.
                if "access denied" in line.casefold():
                    log("MySQL negou o acesso da conta root.")

            code = run_command(args, root, log_diagnostic, timeout=25, env=env)
    except subprocess.TimeoutExpired:
        raise RuntimeError("O mysqladmin não concluiu o encerramento a tempo. "
                           "Verifique se o MySQL ainda está em execução antes de tentar novamente.") from None
    except (OSError, UnicodeError):
        raise RuntimeError("Não foi possível executar o mysqladmin ou preparar/remover o arquivo temporário. "
                           "Verifique a pasta ForeverBots e as permissões da pasta temporária.") from None

    if code != 0:
        raise RuntimeError(f"mysqladmin shutdown falhou (código {code}). Confira a senha do root e se a conta "
                           f"tem permissão SHUTDOWN no MySQL da porta {port}.")
    log(f"Aguardando a liberação da porta {port}…")
    wait_for_port_release(port)
    log(f"Porta {port} liberada.")

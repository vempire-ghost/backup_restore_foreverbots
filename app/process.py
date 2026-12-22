import ctypes
import os
import subprocess
from collections.abc import Callable
from pathlib import Path

Log = Callable[[str], None]


def run_command(args: list[str], cwd: Path, log: Log, *,
                timeout: float | None = None, env: dict[str, str] | None = None) -> int:
    fallback = f"cp{ctypes.windll.kernel32.GetOEMCP()}" if os.name == "nt" else "utf-8"
    with subprocess.Popen(
        args, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    ) as process:
        assert process.stdout is not None
        if timeout is None:
            lines = process.stdout  # Mantém o log em tempo real para os scripts do pack.
        else:
            try:
                output, _ = process.communicate(timeout=timeout)
            except subprocess.TimeoutExpired:
                process.kill()
                process.communicate()
                raise
            lines = output.splitlines()
        for raw in lines:
            try:
                line = raw.decode("utf-8")
            except UnicodeDecodeError:
                line = raw.decode(fallback, errors="replace")
            if line.strip():
                log(line.rstrip("\r\n"))
        return process.wait()


def run_pack_script(root: Path, script: Path, log: Log, *args: str,
                    timeout: float | None = None, env: dict[str, str] | None = None) -> None:
    code = run_command(
        ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script), *args],
        root, log, timeout=timeout, env=env,
    )
    if code != 0:
        raise RuntimeError(f"{script.name} falhou (código {code}). Consulte o log acima.")

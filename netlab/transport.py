"""Management-plane transport: `docker exec` into containerlab nodes.

Every lab node is a container, so `docker exec` is the most reliable
management channel: no SSH daemon, no credentials and no reliance on the
data plane being up. See docs/adr/0002-docker-exec-transport.md.
"""

from __future__ import annotations

import shlex
import subprocess
from dataclasses import dataclass


class TransportError(RuntimeError):
    pass


@dataclass
class DockerExec:
    container: str
    timeout: int = 60

    def run(self, cmd: str, check: bool = True, stdin: str | None = None, timeout: int | None = None) -> subprocess.CompletedProcess:
        argv = ["docker", "exec", "-i", self.container, "sh", "-c", cmd]
        proc = subprocess.run(
            argv,
            input=stdin,
            capture_output=True,
            text=True,
            timeout=timeout or self.timeout,
        )
        if check and proc.returncode != 0:
            raise TransportError(f"{self.container}: command failed ({proc.returncode}): {cmd}\n{proc.stderr.strip()}")
        return proc

    def out(self, cmd: str, check: bool = True) -> str:
        return self.run(cmd, check=check).stdout

    def start_detached(self, cmd: str, log: str) -> None:
        """Start a long-running process inside the container (no supervisor)."""
        wrapped = f"mkdir -p /var/log/netlab && exec {cmd} >>{shlex.quote(log)} 2>&1"
        proc = subprocess.run(
            ["docker", "exec", "-d", self.container, "sh", "-c", wrapped],
            capture_output=True,
            text=True,
            timeout=self.timeout,
        )
        if proc.returncode != 0:
            raise TransportError(f"{self.container}: could not start {cmd}: {proc.stderr.strip()}")

    def read_file(self, path: str) -> str | None:
        proc = self.run(f"cat {shlex.quote(path)}", check=False)
        return proc.stdout if proc.returncode == 0 else None

    def write_file(self, path: str, content: str, mode: str = "0644") -> None:
        q = shlex.quote(path)
        self.run(
            f'mkdir -p "$(dirname {q})" && cat > {q}.netlab-tmp && chmod {mode} {q}.netlab-tmp && mv {q}.netlab-tmp {q}',
            stdin=content,
        )

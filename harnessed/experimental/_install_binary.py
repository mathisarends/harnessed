"""Run with python3 -I inside the sandbox. Never fetch or execute a binary on the host."""

import hashlib
import os
import shutil
import sys
from base64 import b64decode
from pathlib import Path
from urllib.request import BaseHandler, Request, build_opener


class _HttpsOnly(BaseHandler):
    """Reject redirects to the other network schemes supported by urllib."""

    def http_request(self, request: Request) -> Request:
        raise ValueError(f"Refusing a redirect to {request.type}")

    ftp_request = http_request


def _digest(path: Path) -> str:
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def _install(name: str, digest: str, token: str, *, payload: list[str]) -> None:
    directory = Path.home() / ".local" / "bin"
    if str(directory) not in os.get_exec_path():
        raise SystemExit(f"Add {directory} to the sandbox PATH")
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / name
    first = len(payload) == 1 or payload[0] == "0"
    if first and target.is_file() and not target.is_symlink() and _digest(target) == digest:
        target.chmod(0o755)
        print("ready")
        return
    stage = directory / f".install-{token}"
    try:
        if len(payload) == 1:
            opener = build_opener(_HttpsOnly())
            with stage.open("xb") as output, opener.open(payload[0]) as response:
                shutil.copyfileobj(response, output)
        else:
            offset, status, chunk = payload
            with stage.open("xb" if offset == "0" else "ab") as output:
                if output.tell() != int(offset):
                    raise SystemExit("Unexpected bundled file offset")
                output.write(b64decode(chunk, validate=True))
                if status == "more":
                    return
        if _digest(stage) != digest:
            raise SystemExit(f"SHA-256 mismatch for {name}")
        stage.chmod(0o755)
        stage.replace(target)
    except BaseException:
        # A failed transfer must leave the previously installed executable intact.
        stage.unlink(missing_ok=True)
        raise


if __name__ == "__main__":
    _install(sys.argv[1], sys.argv[2], sys.argv[3], payload=sys.argv[4:])

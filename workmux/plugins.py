"""Explicit, safe installation and removal of the owned Pi extension."""

import hashlib
from importlib.resources import files
import json
import os
from pathlib import Path
import re
import tempfile

from .core import WorkmuxError


PI_FILENAME = "workmux-notify.ts"
_HEADER = b"// workmux-managed: pi-notify sha256="
_RELOAD = "Run /reload in Pi; test with /workmux-notify-test."
_PI_PROMPTS = {
    "shared": "shared.md",
    "lead": "lead.md",
    "teammate 1": "teammate-1-liaison.md",
    "teammate 2": "teammate-2.md",
}
_PI_PROMPT_SLOT = b"/* workmux:team-prompts */ {}"


def pi_agent_dir(directory: str | None = None) -> Path:
    """Use Pi's personal agent directory, never project configuration."""
    if directory is not None:
        return Path(directory).expanduser()
    selected = os.environ.get("PI_CODING_AGENT_DIR")
    return Path(selected).expanduser() if selected else Path.home() / ".pi" / "agent"


def pi_extension() -> bytes:
    resources = files("workmux").joinpath("resources")
    body = resources.joinpath("pi-notify.ts").read_bytes()
    directory = resources.joinpath("prompts", "pi", "team")
    prompts = {key: directory.joinpath(name).read_text(encoding="utf-8").strip()
               for key, name in _PI_PROMPTS.items()}
    if body.count(_PI_PROMPT_SLOT) != 1 or not all(prompts.values()):
        raise WorkmuxError("Invalid bundled Pi team prompt resources.")
    # JSON string literals preserve Markdown verbatim without TS interpolation.
    body = body.replace(_PI_PROMPT_SLOT, json.dumps(prompts, indent=2).encode("ascii"), 1)
    return _HEADER + hashlib.sha256(body).hexdigest().encode() + b"\n" + body


def _owned(content: bytes) -> bool:
    """Verify older intact versions too; a filename alone never proves ownership."""
    header, separator, body = content.partition(b"\n")
    match = re.fullmatch(re.escape(_HEADER) + rb"([0-9a-f]{64})", header)
    return bool(separator and match and match[1].decode() == hashlib.sha256(body).hexdigest())


def _existing(target: Path) -> bytes | None:
    if target.is_symlink():
        raise WorkmuxError(f"Refusing to modify symlink: {target}")
    try:
        content = target.read_bytes()
    except FileNotFoundError:
        return None
    if not _owned(content):
        raise WorkmuxError(
            f"Refusing to modify an unowned or edited Pi extension: {target}. "
            "Move it aside manually if you want workmux to manage this path."
        )
    return content


def pi_status(directory: str | None = None) -> tuple[str, Path]:
    """Read-only status of the owned Pi extension."""
    target = pi_agent_dir(directory) / "extensions" / PI_FILENAME
    if target.is_symlink():
        return "conflict (symlink)", target
    try:
        content = target.read_bytes()
    except FileNotFoundError:
        return "not installed", target
    except IsADirectoryError:
        return "conflict (directory)", target
    if not _owned(content):
        return "conflict (unowned or edited file)", target
    return "installed" if content == pi_extension() else "installed (update available)", target


def _write(target: Path, content: bytes, existing: bytes | None) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.is_symlink():
        raise WorkmuxError(f"Refusing to modify symlink: {target}")
    if existing is None:
        with target.open("xb") as output:
            output.write(content)
        return
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".workmux-", delete=False) as output:
            temporary = Path(output.name)
            output.write(content)
            os.fchmod(output.fileno(), target.stat().st_mode & 0o777)
        if target.is_symlink() or target.read_bytes() != existing:
            raise WorkmuxError(f"Pi extension changed during installation: {target}")
        temporary.replace(target)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def install_pi(directory: str | None = None) -> str:
    target = pi_agent_dir(directory) / "extensions" / PI_FILENAME
    content, existing = pi_extension(), _existing(target)
    if existing != content:
        _write(target, content, existing)
    prefix = "Already installed" if existing == content else "Installed"
    return f"{prefix}: {target}. {_RELOAD}"


def uninstall_pi(directory: str | None = None) -> str:
    target = pi_agent_dir(directory) / "extensions" / PI_FILENAME
    existing = _existing(target)
    if existing is not None:
        if target.is_symlink() or target.read_bytes() != existing:
            raise WorkmuxError(f"Pi extension changed during removal: {target}")
        target.unlink()
    prefix = "Not installed" if existing is None else "Removed"
    return f"{prefix}: {target}. {_RELOAD}"

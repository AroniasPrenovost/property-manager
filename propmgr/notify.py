"""Tiny wrapper around macOS desktop notifications."""
import subprocess

from . import config


def notify(title: str, message: str) -> None:
    if not config.NOTIFY:
        return
    # Escape double quotes for AppleScript.
    title = title.replace('"', "'")
    message = message.replace('"', "'")
    script = f'display notification "{message}" with title "{title}" sound name "Glass"'
    try:
        subprocess.run(["osascript", "-e", script], check=False,
                       capture_output=True, timeout=5)
    except Exception:
        pass  # notifications are best-effort, never crash processing

"""Copy text room templates through the journalled storage writer."""
import os

from . import storage


def create_from_template(dest):
    # Empty directories left by rollback are not committed rooms.
    if os.path.lexists(dest) and (os.path.islink(dest) or not os.path.isdir(dest)
                               or any(files for _, _, files in os.walk(dest))):
        raise ValueError(f"Room destination already exists: {dest}")
    if os.path.islink(storage.TEMPLATE_DIR):
        raise ValueError("Room template must not be a symlink")
    if not os.path.isfile(os.path.join(storage.TEMPLATE_DIR, "state.yaml")):
        raise ValueError("Room template state.yaml is missing; run orchctl init")
    for directory, subdirs, files in os.walk(storage.TEMPLATE_DIR):
        for name in subdirs + files:
            if os.path.islink(os.path.join(directory, name)):
                raise ValueError("Room template must not contain symlinks")
        for name in files:
            source = os.path.join(directory, name)
            with open(source, encoding="utf-8") as stream:
                text = stream.read()
            target = os.path.join(dest, os.path.relpath(source, storage.TEMPLATE_DIR))
            storage.safe_write_text(storage.ORCHESTRATOR_DIR, target, text)

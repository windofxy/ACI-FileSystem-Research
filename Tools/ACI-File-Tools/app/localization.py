from __future__ import annotations

from collections.abc import Callable
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from app.ui_common import OUTPUT_DIR, PROJECT_DIR, confirm, pick_path, show_error


CONFIG_DIR = PROJECT_DIR / 'config'


def write_file(path: Path, writer: Callable[[Path], object]) -> Path:
    """Publish a file after its writer has finished validating it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix='.aci-write-', dir=path.parent) as temporary:
        staged = Path(temporary) / path.name
        writer(staged)
        staged.replace(path)
    return path


def write_json(path: Path, payload: object) -> None:
    write_file(path, lambda staged: staged.write_text(
        json.dumps(payload, ensure_ascii=True, indent=2) + '\n', encoding='utf-8',
    ))


def read_json(path: Path):
    return json.loads(path.read_text(encoding='utf-8-sig'))


async def choose_output(name: str, *, source: Path | None = None, suffix: str = '') -> Path | None:
    path = await pick_path(OUTPUT_DIR / name, mode='save', suffix=suffix, start=OUTPUT_DIR)
    if path is None:
        return None
    if source is not None and path.resolve() == source.resolve():
        show_error('Choose output', 'Choose a different output path from the source file.')
        return None
    if path.exists() and not await confirm('Overwrite file?', str(path), 'Overwrite'):
        return None
    return path

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Callable, Iterable, Iterator

from app.pac_parser import PACFile, parse_pac_file, parse_tss_file


@dataclass(frozen=True, slots=True)
class PackDates:
    current: int
    references: dict[int, tuple[int, Path]]

    def for_root(self, hash_id: int) -> int:
        reference = self.references.get(hash_id)
        if reference is None or reference[0] == 0:
            return self.current

        raw, path = reference
        year_month, day = divmod(raw // 100, 100)
        year, month = divmod(year_month, 100)
        try:
            next_date = _date_raw(date(year, month, day) + timedelta(days=1))
        except (OverflowError, ValueError) as error:
            raise ValueError(f'Cannot advance DateRaw {raw} for FHM 0x{hash_id:08X} in {path}.') from error
        if next_date > 0xFFFFFFFF:
            raise ValueError(f'DateRaw for FHM 0x{hash_id:08X} in {path} exceeds 32 bits after adding one day.')
        return next_date


def load_pack_dates(
    reference_dir: str | Path | tuple[Path, ...] | None = None,
    progress_callback: Callable[[int, int, str], None] | None = None,
) -> PackDates:
    return pack_dates_from_archives(iter_pack_reference_archives(reference_dir, progress_callback))


def pack_dates_from_archives(archives: Iterable[PACFile]) -> PackDates:
    current = _date_raw(date.today())
    references: dict[int, tuple[int, Path]] = {}
    for archive in archives:
        for header in archive.fhm_headers:
            previous = references.get(header.hash_id)
            if previous is None or header.date_raw > previous[0]:
                references[header.hash_id] = (header.date_raw, archive.path)
    return PackDates(current, references)


def iter_pack_reference_archives(
    reference_dir: str | Path | tuple[Path, ...] | None,
    progress_callback: Callable[[int, int, str], None] | None = None,
) -> Iterator[PACFile]:
    if reference_dir is None:
        return

    directories = reference_dir if isinstance(reference_dir, tuple) else (Path(reference_dir),)
    archives: set[Path] = set()
    for directory in directories:
        if not directory.is_dir():
            raise ValueError(f'The PAC/TSS reference folder does not exist or is not a directory ({directory}).')
        archives.update(
            path for path in directory.rglob('*') if path.suffix.lower() in ('.pac', '.tss') and path.is_file()
        )
    for index, path in enumerate(sorted(archives), 1):
        if progress_callback is not None:
            progress_callback(index - 1, len(archives), f'Reading reference {path.name}')
        try:
            if path.suffix.lower() == '.tss':
                archive = parse_tss_file(path).pac_file
            else:
                with path.open('rb') as stream:
                    signature = stream.read(4)
                # The game's CPK archives and region marker also use the .PAC extension.
                if signature == b'CPK ' or (path.name.casefold() == 'data99.pac' and signature[:3] != b'DPL'):
                    continue
                archive = parse_pac_file(path)
        except (OSError, ValueError) as error:
            raise ValueError(f'Could not read reference archive {path}\n{error}') from error
        yield archive


def _date_raw(day: date) -> int:
    return day.year * 1_000_000 + day.month * 10_000 + day.day * 100 + 1

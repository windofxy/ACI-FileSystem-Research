from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
import json
from pathlib import Path
import re

from app.fhm_precedence import TSS_PRIORITY, fhm_precedence


PACKAGE_NAME = re.compile(r'NPWR04428_00-(\d+)', re.IGNORECASE)
ROOT_NAME = re.compile(r'0x[0-9a-f]{8}', re.IGNORECASE)
ROOT_METADATA_SUFFIX = '.metadata.json'

# Region indices 1, 3 and 4 share the same slots.
REGIONAL_TSS_PROFILES = {
    'region_0': (0, 5, 6),
    'regions_1_3_4': (0, 1, 2),
    'region_2': (0, 9, 10),
}

FULL_SCAN_SLOTS = tuple(range(16))
TSS_PROFILES = {
    **REGIONAL_TSS_PROFILES,
    'full_scan': FULL_SCAN_SLOTS,
    # The full scan leaves already mounted, unchanged regional files registered in their original order.
    **{
        f'full_scan_after_{region}': slots + tuple(slot for slot in FULL_SCAN_SLOTS if slot not in slots)
        for region, slots in REGIONAL_TSS_PROFILES.items()
    },
}
TSS_PROFILE_LABELS = {
    'region_0': 'Region 0 · 0 → 5 → 6',
    'regions_1_3_4': 'Regions 1 / 3 / 4 · 0 → 1 → 2',
    'region_2': 'Region 2 · 0 → 9 → 10',
    'full_scan': 'Full-slot path · 0 → 15',
    'full_scan_after_region_0': 'Full-slot path after region 0',
    'full_scan_after_regions_1_3_4': 'Full-slot path after regions 1 / 3 / 4',
    'full_scan_after_region_2': 'Full-slot path after region 2',
}


def suggest_tss_profile(available: set[int]) -> str:
    matches = {name: len(available.intersection(slots[1:])) for name, slots in REGIONAL_TSS_PROFILES.items()}
    profile = max(matches, key=matches.__getitem__)
    return 'full_scan' if available - {0} and not matches[profile] else profile


def package_number(name: str) -> int:
    match = PACKAGE_NAME.fullmatch(name)
    return int(match[1]) if match else -1


def runtime_package_slot(name: str) -> int | None:
    slot = package_number(name)
    return slot if slot in FULL_SCAN_SLOTS and name.casefold() == f'npwr04428_00-{slot}' else None


def root_hash(name: str) -> int | None:
    return int(name, 16) if ROOT_NAME.fullmatch(name) else None


def path_root(path: Path) -> int | None:
    return root_hash(path.parts[0]) if len(path.parts) > 1 else None


@dataclass(frozen=True, slots=True)
class TssRoot:
    package: str
    hash_id: int
    date_raw: int | None
    deleted: bool | None


def read_tss_roots(package: Path, warnings: list[str]) -> dict[int, TssRoot]:
    roots = {}
    for path in sorted(package.iterdir()):
        if path.is_dir() and (hash_id := root_hash(path.name)) is not None:
            roots[hash_id] = TssRoot(package.name, hash_id, None, False)
    for path in sorted(package.glob(f'*{ROOT_METADATA_SUFFIX}')):
        hash_id = root_hash(path.name.removesuffix(ROOT_METADATA_SUFFIX))
        if hash_id is None or not path.is_file():
            continue
        try:
            header = json.loads(path.read_text(encoding='utf-8-sig'))['FHMHeader']
            date_raw, deleted = header['DateRaw'], header['IsDeleted']
            if (
                header['HashID'] != hash_id or type(date_raw) is not int
                or not 0 <= date_raw <= 0xFFFFFFFF or type(deleted) is not bool
            ):
                raise ValueError('Invalid FHM root hash, date or deletion flag.')
        except (OSError, ValueError, KeyError, TypeError) as error:
            warnings.append(f'{path}: {error}')
            date_raw, deleted = None, None
        roots[hash_id] = TssRoot(package.name, hash_id, date_raw, deleted)
    return roots


def resolve_tss_roots(packages: list[dict[int, TssRoot]]) -> tuple[dict[int, TssRoot], set[int]]:
    candidates: dict[int, list[TssRoot]] = defaultdict(list)
    for roots in packages:
        for hash_id, root in roots.items():
            candidates[hash_id].append(root)

    winners: dict[int, TssRoot] = {}
    unresolved: set[int] = set()
    for hash_id, roots in candidates.items():
        if any(root.deleted is None or (len(roots) > 1 and root.date_raw is None) for root in roots):
            unresolved.add(hash_id)
            continue
        # TSS sources have the same type priority. A newer registration wins equal dates.
        winners[hash_id] = max(reversed(roots), key=lambda root: fhm_precedence(root.date_raw or 0, TSS_PRIORITY))
    return winners, unresolved

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
from typing import Callable

from app.pack_dates import PackDates, load_pack_dates
from app.pac_builder import (
    BuiltPACInfo,
    PACArchiveSource,
    PACPackWarning,
    load_pac_pack_source,
    pack_directory_to_pac_bytes,
    preview_pac_pack_info,
)
from app.pac_parser import PAC_ARCHIVE_METADATA_FILE_NAME


_TSS_NAME_RE = re.compile(r"^[^\\\\/:*?\"<>|]+$")
_WRAPPED_ZERO_SUFFIX_RE = re.compile(r".+-0$")
_DEFAULT_ZERO_WRAPPER = b"GST444444\r\n"


@dataclass(slots=True)
class TSSPackSource:
    source_dir: Path
    tss_name: str
    wrapper_bytes: bytes
    archive_source: PACArchiveSource


@dataclass(slots=True)
class BuiltTSSInfo:
    source_dir: Path
    tss_name: str
    wrapper_size: int
    inner_offset: int
    pac_info: BuiltPACInfo
    output_size: int
    warnings: list[PACPackWarning]
    output_path: Path | None = None


@dataclass(slots=True)
class TSSBatchSource:
    source_dir: Path
    mode: str
    packages: list[TSSPackSource]


def load_tss_pack_source(
    path: str | Path, *, reference_dir: Path | None = None,
    progress_callback: Callable[[int, int, str], None] | None = None,
) -> TSSPackSource:
    source_dir = Path(path)
    if not source_dir.exists():
        raise FileNotFoundError(f"TSS source directory does not exist: {source_dir}")
    if not source_dir.is_dir():
        raise ValueError(f"TSS source path is not a directory: {source_dir}")

    tss_name = source_dir.name
    if not _TSS_NAME_RE.fullmatch(tss_name):
        raise ValueError(f"Invalid TSS source directory name: {tss_name}")

    archive_source = load_pac_pack_source(source_dir, progress_callback, reference_dir=reference_dir)
    archive_metadata = archive_source.archive_metadata or {}
    wrapper = archive_metadata.get("TSS")
    if wrapper is None:
        wrapper_bytes = _infer_wrapper_bytes(tss_name)
    elif isinstance(wrapper, dict) and isinstance(wrapper.get("WrapperHex"), str):
        wrapper_bytes = bytes.fromhex(wrapper["WrapperHex"])
    else:
        raise ValueError(f"Invalid TSS wrapper metadata in {source_dir}.")
    return TSSPackSource(
        source_dir=source_dir,
        tss_name=tss_name,
        wrapper_bytes=wrapper_bytes,
        archive_source=archive_source,
    )


def load_tss_batch_source(path: str | Path) -> TSSBatchSource:
    source_dir = Path(path)
    if not source_dir.exists():
        raise FileNotFoundError(f"TSS source directory does not exist: {source_dir}")
    if not source_dir.is_dir():
        raise ValueError(f"TSS source path is not a directory: {source_dir}")

    if (
        (source_dir / PAC_ARCHIVE_METADATA_FILE_NAME).is_file()
        or source_dir.with_name(f"{source_dir.name}.metadata.json").is_file()
        or any(re.fullmatch(r"0x[0-9a-fA-F]{1,8}\.metadata\.json", child.name) for child in source_dir.iterdir())
    ):
        return TSSBatchSource(source_dir, "single", [load_tss_pack_source(source_dir)])

    child_dirs = [child for child in sorted(source_dir.iterdir(), key=lambda item: (item.name.casefold(), item.name)) if child.is_dir()]
    packages: list[TSSPackSource] = []
    for child in child_dirs:
        if not _TSS_NAME_RE.fullmatch(child.name):
            continue
        try:
            packages.append(load_tss_pack_source(child))
        except Exception as exc:  # noqa: BLE001
            raise ValueError(f"{child.name}: {exc}") from exc

    if packages:
        return TSSBatchSource(
            source_dir=source_dir,
            mode="batch",
            packages=packages,
        )

    return TSSBatchSource(
        source_dir=source_dir,
        mode="single",
        packages=[load_tss_pack_source(source_dir)],
    )


def preview_tss_pack_info(source: TSSPackSource | str | Path, *, dates: PackDates | None = None) -> BuiltTSSInfo:
    pack_source = load_tss_pack_source(source) if isinstance(source, (str, Path)) else source
    try:
        pac_info = preview_pac_pack_info(pack_source.archive_source, dates=dates)
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"{pack_source.tss_name}: {exc}") from exc
    return BuiltTSSInfo(
        source_dir=pack_source.source_dir,
        tss_name=pack_source.tss_name,
        wrapper_size=len(pack_source.wrapper_bytes),
        inner_offset=len(pack_source.wrapper_bytes),
        pac_info=pac_info,
        output_size=len(pack_source.wrapper_bytes) + pac_info.output_size,
        warnings=list(pack_source.archive_source.warnings),
    )


def pack_directory_to_tss(
    source: TSSPackSource | str | Path,
    output_path: str | Path,
    progress_callback: Callable[[int, int, str], None] | None = None,
    *,
    dates: PackDates | None = None,
) -> BuiltTSSInfo:
    pack_source = load_tss_pack_source(source) if isinstance(source, (str, Path)) else source
    try:
        pac_bytes, pac_info = pack_directory_to_pac_bytes(
            pack_source.archive_source,
            output_path=None,
            progress_callback=progress_callback,
            dates=dates,
        )
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"{pack_source.tss_name}: {exc}") from exc
    tss_bytes = pack_source.wrapper_bytes + pac_bytes

    target = Path(output_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(tss_bytes)

    info = BuiltTSSInfo(
        source_dir=pack_source.source_dir,
        tss_name=pack_source.tss_name,
        wrapper_size=len(pack_source.wrapper_bytes),
        inner_offset=len(pack_source.wrapper_bytes),
        pac_info=pac_info,
        output_size=len(tss_bytes),
        warnings=list(pack_source.archive_source.warnings),
        output_path=target,
    )
    return info


def suggest_tss_output_path(source: TSSPackSource | str | Path, output_dir: str | Path | None = None) -> Path:
    pack_source = load_tss_pack_source(source) if isinstance(source, (str, Path)) else source
    base_dir = Path(output_dir) if output_dir is not None else pack_source.source_dir.parent
    return base_dir / f"{pack_source.tss_name}.tss"


def preview_tss_batch_info(source: TSSBatchSource | str | Path, *, dates: PackDates | None = None) -> list[BuiltTSSInfo]:
    batch_source = load_tss_batch_source(source) if isinstance(source, (str, Path)) else source
    build_dates = dates or load_pack_dates()
    return [preview_tss_pack_info(package, dates=build_dates) for package in batch_source.packages]


def pack_directory_to_tss_batch(
    source: TSSBatchSource | str | Path,
    output_dir: str | Path,
    progress_callback: Callable[[int, int, str], None] | None = None,
    *,
    dates: PackDates | None = None,
) -> list[BuiltTSSInfo]:
    batch_source = load_tss_batch_source(source) if isinstance(source, (str, Path)) else source
    build_dates = dates or load_pack_dates()
    target_dir = Path(output_dir)
    target_dir.mkdir(parents=True, exist_ok=True)

    built_infos: list[BuiltTSSInfo] = []
    total = len(batch_source.packages)
    for index, package in enumerate(batch_source.packages, start=1):
        if progress_callback is not None:
            progress_callback(index - 1, total, package.tss_name)
        built_infos.append(
            pack_directory_to_tss(
                package,
                target_dir / f"{package.tss_name}.tss",
                dates=build_dates,
            )
        )
        if progress_callback is not None:
            progress_callback(index, total, package.tss_name)
    return built_infos


def _infer_wrapper_bytes(tss_name: str) -> bytes:
    if _WRAPPED_ZERO_SUFFIX_RE.fullmatch(tss_name):
        return _DEFAULT_ZERO_WRAPPER
    return b""

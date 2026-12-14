from pathlib import Path


SLOT_15_TSS = 'NPWR04428_00-15.tss'

# NPUB31347 02.11. StartLoadTss adds slots 0 and 15 to the regional main mask.
SLOT_15_PATCH = """Version: 1.2

PPU-11c753d6e0dd75f571e961e4f9f6c6500b57e74a:
  "ACI File Tools - Load TSS slot 15 during the main startup phase":
    Games:
      "Ace Combat Infinity":
        NPUB31347: [02.11]
    Patch:
      - [ be32, 0x000B94C0, 0x60848001 ] # ori r4, r4, 0x8001
"""


def slot_15_patch_path(target: Path) -> Path:
    if target.name.casefold() != SLOT_15_TSS.casefold():
        raise ValueError(f'The RPCS3 startup patch requires the output name {SLOT_15_TSS}.')
    return target.with_suffix('.rpcs3.patch.yml')

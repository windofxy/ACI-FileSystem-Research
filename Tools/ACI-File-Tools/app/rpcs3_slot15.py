from pathlib import Path


SLOT_15_TSS = 'NPWR04428_00-15.tss'

# NPUB31347 02.11. Keep the menu loader's return check and set bit 15 in its
# existing request immediately before calling sub_969800.
SLOT_15_PATCH = """Version: 1.2

PPU-11c753d6e0dd75f571e961e4f9f6c6500b57e74a:
  "ACI File Tools - Load TSS slot 15 after the regional menu slot":
    Games:
      "Ace Combat Infinity":
        NPUB31347: [02.11]
    Patch:
      - [ be32, 0x000B8378, 0x5463063F ] # clrlwi. r3, r3, 24
      - [ be32, 0x000B8380, 0x38C00001 ] # li r6, 1
      - [ be32, 0x000B8384, 0x41820018 ] # beq cr0, 0xB839C
      - [ be32, 0x000B8388, 0x8062B784 ] # lwz r3, -0x487C(r2)
      - [ be32, 0x000B838C, 0x8083005C ] # lwz r4, 0x5C(r3)
      - [ be32, 0x000B8390, 0x60848000 ] # ori r4, r4, 0x8000
"""


def slot_15_patch_path(target: Path) -> Path:
    if target.name.casefold() != SLOT_15_TSS.casefold():
        raise ValueError(f'The RPCS3 startup patch requires the output name {SLOT_15_TSS}.')
    return target.with_suffix('.rpcs3.patch.yml')

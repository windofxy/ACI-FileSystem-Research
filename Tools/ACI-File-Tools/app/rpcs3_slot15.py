from pathlib import Path


SLOT_15_TSS = 'NPWR04428_00-15.tss'

# NPUB31347 02.11. The first successful PSN clock poll precedes startup FHM lookups.
# RPCS3 writes the instructions following calloc into its allocated PPC block.
SLOT_15_PATCH = """Version: 1.2

PPU-11c753d6e0dd75f571e961e4f9f6c6500b57e74a:
  "ACI File Tools - Preload TSS slot 15 before startup resources":
    Games:
      "Ace Combat Infinity":
        NPUB31347: [02.11]
    Patch:
      - [ be32, 0x000B94C0, 0x60848001 ] # Keep the normal main-phase slot 15 request
      - [ alloc, 0x08400000, 0x1000 ] # Per-boot guard
      - [ calloc, 0x001D9754, 46 ] # Successful sceNpManagerGetNetworkTime
      - [ be32, 0x001D9758, 0x3D600840 ] # lis r11, 0x840
      - [ be32, 0x001D9758, 0x814B0008 ] # lwz r10, 8(r11)
      - [ be32, 0x001D9758, 0x2C0A0000 ] # cmpwi r10, 0
      - [ be32, 0x001D9758, 0x408200A8 ] # bne resume
      - [ be32, 0x001D9758, 0x3D8000DF ] # lis r12, 0xdf
      - [ be32, 0x001D9758, 0x618C02F0 ] # ori r12, r12, 0x2f0
      - [ be32, 0x001D9758, 0x814C0000 ] # lwz r10, 0(r12). TSS manager vtable
      - [ be32, 0x001D9758, 0x2C0A0000 ] # cmpwi r10, 0
      - [ be32, 0x001D9758, 0x41820094 ] # beq resume
      - [ be32, 0x001D9758, 0x39400001 ] # li r10, 1
      - [ be32, 0x001D9758, 0x914B0008 ] # stw r10, 8(r11). One attempt per boot
      - [ be32, 0x001D9758, 0xF821FF81 ] # stdu r1, -0x80(r1)
      - [ be32, 0x001D9758, 0x7C0802A6 ] # mflr r0
      - [ be32, 0x001D9758, 0xF8010090 ] # std r0, 0x90(r1)
      - [ be32, 0x001D9758, 0xF8410030 ] # std r2, 0x30(r1)
      - [ be32, 0x001D9758, 0xF8610038 ] # std r3, 0x38(r1). Preserve the network clock result
      - [ be32, 0x001D9758, 0xF9810040 ] # std r12, 0x40(r1)
      - [ be32, 0x001D9758, 0x38600000 ] # li r3, 0
      - [ be32, 0x001D9758, 0x3D8000B3 ] # lis r12, 0xb3
      - [ be32, 0x001D9758, 0x618C6914 ] # ori r12, r12, 0x6914
      - [ be32, 0x001D9758, 0x7D8903A6 ] # mtctr r12
      - [ be32, 0x001D9758, 0x4E800421 ] # bctrl. sceNpTusInit
      - [ be32, 0x001D9758, 0x2C030000 ] # cmpwi r3, 0
      - [ be32, 0x001D9758, 0x41800044 ] # blt restore
      - [ be32, 0x001D9758, 0xE8610040 ] # ld r3, 0x40(r1). TSS manager
      - [ be32, 0x001D9758, 0x38800000 ] # li r4, 0
      - [ be32, 0x001D9758, 0x60848000 ] # ori r4, r4, 0x8000
      - [ be32, 0x001D9758, 0x38A00258 ] # li r5, 600
      - [ be32, 0x001D9758, 0x38C00000 ] # li r6, 0. Synchronous dispatch
      - [ be32, 0x001D9758, 0x3C4000DB ] # lis r2, 0xdb
      - [ be32, 0x001D9758, 0x604202E8 ] # ori r2, r2, 0x2e8
      - [ be32, 0x001D9758, 0x3D800096 ] # lis r12, 0x96
      - [ be32, 0x001D9758, 0x618C9800 ] # ori r12, r12, 0x9800
      - [ be32, 0x001D9758, 0x7D8903A6 ] # mtctr r12
      - [ be32, 0x001D9758, 0x4E800421 ] # bctrl. Submit the slot 15 request
      - [ be32, 0x001D9758, 0xE8410030 ] # ld r2, 0x30(r1)
      - [ be32, 0x001D9758, 0x3D8000B3 ] # lis r12, 0xb3
      - [ be32, 0x001D9758, 0x618C67F4 ] # ori r12, r12, 0x67f4
      - [ be32, 0x001D9758, 0x7D8903A6 ] # mtctr r12
      - [ be32, 0x001D9758, 0x4E800421 ] # bctrl. sceNpTusTerm
      - [ be32, 0x001D9758, 0xE8610038 ] # restore: ld r3, 0x38(r1)
      - [ be32, 0x001D9758, 0xE8410030 ] # ld r2, 0x30(r1)
      - [ be32, 0x001D9758, 0xE8010090 ] # ld r0, 0x90(r1)
      - [ be32, 0x001D9758, 0x7C0803A6 ] # mtlr r0
      - [ be32, 0x001D9758, 0x38210080 ] # addi r1, r1, 0x80
      - [ be32, 0x001D9758, 0xE9210070 ] # resume: ld r9, 0x70(r1). Resume the network clock success path
"""


def slot_15_patch_path(target: Path) -> Path:
    if target.name.casefold() != SLOT_15_TSS.casefold():
        raise ValueError(f'The RPCS3 startup patch requires the output name {SLOT_15_TSS}.')
    return target.with_suffix('.rpcs3.patch.yml')

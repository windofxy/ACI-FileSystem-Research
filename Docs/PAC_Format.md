# Ace Combat Infinity `.PAC` Format Notes

This document records the `.PAC` file structure inferred from the `Tools/Ulysses` project.

In `Ulysses`, `.PAC` is treated as a `DPL` container with magic `DPL\x01`. Each `DPL` entry points to a compressed `FHM` blob, and each decompressed `FHM` blob contains one or more actual resource items.

## Scope

- Source of truth: `Tools/Ulysses`
- Confidence:
  - High: fields and parsing flow directly used by code
  - Medium: fields present in structs but not consumed by current code

## High-Level Layout

```text
PAC file
  DPLHeader
  FHM directory entry 0
  FHM directory entry 1
  ...
  compressed data stream for FHM A
  compressed data stream for FHM B
  ...
```

The overall layering is:

```text
.PAC
  -> DPL container
    -> many FHM records
      -> each record points to a compressed FHM byte stream
        -> decompressed FHM contains actual resource items
```

## Endianness

`Ulysses` reads these structures and then calls `ReverseEndianness()` on them. That strongly indicates that integer fields in `.PAC/.DPL` and `FHM` are stored in big-endian form.

The ACE magic struct also contains an `IsBigEndian` flag in its 4th byte.

## Outer Container: DPL

`Ulysses` identifies `.PAC` as `DPL\x01`.

### DPL Header

Size: `0x14`

```c
struct DPLHeader {
  ACEHeader ace;   // "DPL\x01"
  s32 count;       // number of FHM directory entries
  s32 size;        // present in struct, not used by current code
}
```

### ACE Header

Size: `0x0C`

```c
struct ACEMagic {
  u8  b0;
  u8  b1;
  u8  b2;
  u8  isBigEndian;
}

struct ACEHeader {
  ACEMagic magic;
  u32 version;
  u32 date;
}
```

Notes:

- `magic` for the outer file is `DPL\x01`
- `version` and `date` are interpreted by the tool as build metadata

## DPL Directory Entries

After `DPLHeader`, the parser reads `count` entries in sequence.

Each entry is:

```text
FHMHeader
FHMMemoryRange[memoryRangeCount]
```

This area is not fixed-size because `memoryRangeCount` varies per entry.

PAC/TSS Explorer uses the installed-game source layout for PAC folders. Base `DATA00/01.PAC` use source priority `7`, installed `DATA90–94.PAC` use `4`, and DLC `DATA%03d_%02d.PAC` use `5`. DLC catalogs register in descending order and their PAC parts in ascending order. TSS folders use priority `2` and the selected slot order. These priority values break ties only after comparing FHM `DateRaw`. [Runtime lookup and deletion markers](Game_Event_Configuration.md#同哈希资源的覆盖)

### FHM Header

Size: `0x48`

```c
struct FHMHeader {
  ACEHeader ace;          // likely "FHM\x01"
  s32 memoryRangeCount;
  s32 fhmTableSize;
  s32 memorySize;         // decompressed size of the FHM blob
  s32 cpuMemorySize;
  s32 gpuMemorySize;
  s32 sharedMemorySize;
  s32 cpuAlignment;
  s32 gpuAlignment;
  s32 sharedAlignment;
  s64 offset;             // absolute offset of compressed data stream in PAC
  s32 diskSize;           // total compressed/on-disk size
  u32 groupId;
  u32 hashId;
  u16 seed;               // XOR seed
  u8  isDeleted;          // bool
}
```

Field behavior confirmed by code:

- `offset`: used to seek to the compressed data stream
- `diskSize`: used as the accessible range for that stream
- `memorySize`: used as the total target size after decompression
- `groupId`: added to a group-to-id map
- `hashId`: used as the primary lookup key
- `seed`: controls XOR decoding
- `isDeleted`: deleted entries are skipped

Field present but not meaningfully consumed by the current code:

- `fhmTableSize`
- `cpuMemorySize`
- `gpuMemorySize`
- `sharedMemorySize`
- `cpuAlignment`
- `gpuAlignment`
- `sharedAlignment`

Interpretation of those unused fields is still a best-effort guess based on names.

### Memory Range Records

Size: `0x0C`

```c
struct FHMMemoryRange {
  u32 memoryType;   // 0 = CPU, 1 = GPU, 2 = Shared
  s32 size;
  s32 alignment;
}
```

Known enum values:

- `0`: `CPU`
- `1`: `GPU`
- `2`: `Shared`

`Ulysses` reads and stores these records but does not otherwise use them during simple extraction.

## Compressed Data Stream

Each `FHMHeader` points to one compressed byte stream inside the `.PAC` file.

That stream is not one single compressed blob. It is a sequence of blocks:

```text
DPLCompressionHeader
block data
DPLCompressionHeader
block data
...
until total output size == FHMHeader.memorySize
```

### Compression Block Header

Size: `0x10`

```c
struct DPLCompressionHeader {
  u8  magic;         // must be 'C' (0x43)
  u8  compressType;  // 0 = Lz77, 1 = Deflate, 2 = None
  u16 index;         // block index, not used by current code
  u32 checksum;      // present, not validated by current code
  s32 memorySize;    // output size of this block
  s32 diskSize;      // stored size of this block
}
```

Known compression enum values:

- `0`: `Lz77`
- `1`: `Deflate`
- `2`: `None`

Current `Ulysses` support:

- `Deflate`: supported
- `None`: supported
- `Lz77`: recognized but not implemented in this codebase

## XOR Layer

Before block decompression, the code optionally XOR-decodes the block payload.

Rule:

- if `FHMHeader.seed == 0`, no XOR is applied
- otherwise, the tool derives an 8-byte XOR key from a precomputed table
- the selected key index is `(seed & 0xFF)`
- the key is repeated across the whole compressed block payload

Important detail:

- the XOR table is generated from digits of pi using Machin's formula
- this is implemented directly in `DPLFile.MachinCrypto`

So the actual block decode pipeline is:

```text
read block payload
  -> XOR decode if seed != 0
  -> decompress according to compressType
  -> append to output buffer
```

## Decompressed Inner Format: FHM

After all DPL blocks are decoded and decompressed, the result is one full `FHM` buffer.

`Ulysses` then parses that buffer as a separate recursive container.

### FHM Top-Level Layout

```text
be32 itemCount
FHMItemHeader[itemCount]
... item-specific records ...
... raw data blobs ...
```

The item count is read explicitly as big-endian.

### FHM Item Header

Size: `0x08`

```c
struct FHMItemHeader {
  u32 type;      // 0 = Normal, 1 = Child
  s32 offset;    // points to either item data header or nested child FHM
}
```

Known item types:

- `0`: `Normal`
- `1`: `Child`

### FHM Normal Item Data Header

Size: `0x10`

```c
struct FHMItemDataHeader {
  u16 memoryIndex;
  u16 memoryType;   // CPU/GPU/Shared
  s32 alignment;
  s32 offset;       // offset to actual payload
  s32 size;         // payload size
}
```

Interpretation:

- `FHMItemHeader.offset` points to this header
- `FHMItemDataHeader.offset` points to the real resource data
- `size` is the resource data length

### FHM Child Items

If `FHMItemHeader.type == Child`, then `offset` points directly to another nested `FHM` structure.

This means `FHM` is recursive.

## Practical Summary

For extraction or repacking, the structure can be treated as:

```text
PAC/DPL
  header
  FHM entry table
  block-compressed streams

Each stream
  block header + block data repeated
  optional XOR on block payload
  decompressed result = one FHM blob

Each FHM blob
  item count
  item headers
  normal item metadata and payloads
  optional nested FHM children
```

## Archive Padding

Empirical samples from the game show that bare `DPL/PAC` archives are padded to a `0x800` byte boundary after the final used root FHM stream.

The padding is not necessarily zero-filled. Original files can also contain non-zero bytes in the data-section gaps before the first root stream or between root streams. These bytes appear to be builder residue rather than referenced payload, but they matter for byte-exact repacking.

`ACI-File-Tools` therefore writes an archive sidecar during full PAC export:

```text
_pac_archive.metadata.json
```

This sidecar records:

- original file size
- last used data offset
- `0x800` data alignment
- tail padding size
- original bytes for all PAC padding regions when available

When packing, the tool preserves those original padding region bytes if the source tree still maps cleanly to the same gaps. If a modified resource changes the data end or removes a gap, the packer falls back to zero padding up to the `0x800` boundary.

## What Is Directly Proven vs Inferred

Directly proven by code:

- `.PAC` is parsed as `DPL`
- outer magic is `DPL\x01`
- inner record magic is expected to be `FHM\x01`
- most fields are big-endian
- `FHMHeader.offset`, `diskSize`, `memorySize`, `hashId`, `groupId`, `seed`, and `isDeleted` are actively used
- compressed streams are split into `DPLCompressionHeader + payload` blocks
- block payload may be XOR-decoded before decompression
- decompressed output is parsed as a recursive `FHM`
- bare `DPL/PAC` output is padded to a `0x800` byte boundary after the final used data stream

Reasonable but still partly inferred:

- `fhmTableSize` likely describes FHM metadata/table size
- `cpu/gpu/shared` sizes and alignments likely describe memory layout expected by the game runtime
- `checksum` is probably intended for block validation, but `Ulysses` does not verify it
- `index` is probably the sequential block index

## Suggested Next Steps

Useful follow-up artifacts for reverse engineering:

- a `010 Editor` binary template for `PAC/DPL + FHM`
- a `Kaitai Struct` schema
- a standalone parser/repacker script for rapid experimentation

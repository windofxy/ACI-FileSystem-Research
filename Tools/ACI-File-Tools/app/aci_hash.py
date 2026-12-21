def aci_hash(label: str) -> int:
    value = 0xFFFFFFFF
    for byte in label.encode('ascii'):
        value ^= byte << 24
        for _ in range(8):
            value = ((value << 1) ^ (0x04C11DB7 if value & 0x80000000 else 0)) & 0xFFFFFFFF
    return value ^ 0xFFFFFFFF

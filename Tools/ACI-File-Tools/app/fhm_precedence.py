"""Root selection order used by the game's DPL registry."""

SOURCE_PRIORITIES = (8, 3, 7, 6, 5, 1, 4, 2)
TSS_PRIORITY = SOURCE_PRIORITIES[7]


def fhm_precedence(date_raw: int, source_priority: int) -> tuple[int, int]:
    return date_raw, -source_priority

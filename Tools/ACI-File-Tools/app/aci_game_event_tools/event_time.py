from __future__ import annotations

from dataclasses import dataclass
from datetime import date
import re

from app.aci_text_tools.ace_table_parser import decode_packed_time, encode_packed_time


def decode_date(value: int) -> str:
    if not value:
        return ''
    year, rest = divmod(value, 10000)
    month, day = divmod(rest, 100)
    try:
        return date(year, month, day).isoformat()
    except ValueError:
        return f'Raw 0x{value:08X}'


@dataclass(frozen=True, slots=True)
class EventWindow:
    date_from: int
    time_from: int
    date_to: int
    time_to: int

    @property
    def raw(self) -> tuple[int, int, int, int]:
        return self.date_from, self.time_from, self.date_to, self.time_to

    @property
    def fields(self) -> tuple[str, str, str, str]:
        start_time = decode_packed_time(self.time_from) if self.date_from or self.time_from else ''
        end_time = decode_packed_time(self.time_to) if self.date_to or self.time_to else ''
        return decode_date(self.date_from), start_time, decode_date(self.date_to), end_time

    @property
    def start(self) -> str:
        return ' '.join(value for value in self.fields[:2] if value) or '—'

    @property
    def end(self) -> str:
        return ' '.join(value for value in self.fields[2:] if value) or '—'

    def compare(self, other: EventWindow) -> str:
        if any(not window.date_from or not window.date_to or any('Raw ' in field for field in window.fields)
               for window in (self, other)):
            return 'Incomplete window'
        if self.raw[:2] > self.raw[2:] or other.raw[:2] > other.raw[2:]:
            return 'Invalid window'
        if self.raw[:2] <= other.raw[2:] and other.raw[:2] <= self.raw[2:]:
            return 'Overlaps'
        return 'Separate windows'


def parse_window(fields: tuple[str, str, str, str], original: EventWindow) -> EventWindow:
    values = []
    for index, (text, previous, raw) in enumerate(zip(fields, original.fields, original.raw)):
        text = text.strip()
        if text == previous:
            values.append(raw)
        elif not text:
            values.append(0)
        elif index % 2 == 0:
            if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', text):
                raise ValueError('Enter dates as YYYY-MM-DD.')
            parsed = date.fromisoformat(text)
            values.append(parsed.year * 10000 + parsed.month * 100 + parsed.day)
        else:
            values.append(encode_packed_time(text))
    window = EventWindow(*values)
    if window.raw[:2] != original.raw[:2] and window.time_from and not window.date_from:
        raise ValueError('A start time needs a start date.')
    if window.raw[2:] != original.raw[2:] and window.time_to and not window.date_to:
        raise ValueError('An end time needs an end date.')
    if window.compare(window) == 'Invalid window':
        raise ValueError('The end of the window must be at or after the start.')
    return window

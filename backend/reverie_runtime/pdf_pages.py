"""Page boundaries in parsed PDF Markdown, independent of the storage adapter."""

from bisect import bisect_right
import re

_EXPLICIT = re.compile(r"<!--\s*page\s*(\d{1,9})\s*-->", re.IGNORECASE)
_LEGACY_END = re.compile(r"--- end of page=(\d{1,9}) ---", re.IGNORECASE)
MAX_PAGE_MARKER_LINE = 128


class PdfPageMarkers:
    def __init__(self) -> None:
        self.explicit: list[tuple[int, int]] = []
        self.legacy: list[tuple[int, int]] = []

    def observe(self, line_number: int, line: str) -> None:
        if len(line) > MAX_PAGE_MARKER_LINE:
            return
        marker = line.strip()
        if explicit := _EXPLICIT.fullmatch(marker):
            if page := int(explicit[1]):
                self.explicit.append((line_number, page))
        elif legacy := _LEGACY_END.fullmatch(marker):
            # The older PyMuPDF format marks the end of a zero-based page.
            self.legacy.append((line_number, int(legacy[1]) + 2))

    @property
    def boundaries(self) -> list[tuple[int, int]]:
        return self.explicit or self.legacy

    def page_at(self, line_number: int) -> int | None:
        if not self.boundaries:
            return None
        # A legacy end marker still belongs to the page it ends.
        if not self.explicit:
            line_number -= 1
        index = bisect_right(self.boundaries, (line_number, float("inf")))
        return self.boundaries[index - 1][1] if index else 1

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QFrame, QLabel, QVBoxLayout, QWidget

from app.fhm_explorer import FHMExplorerPage
from app.fhm_packer import FHMPackerPage
from app.pac_diff import PACDiffPage
from app.pac_explorer import PACExplorerPage
from app.pac_packer import PACPackerPage
from app.tss_explorer import TSSExplorerPage
from app.tss_packer import TSSPackerPage


class ToolPage(QWidget):
    def __init__(self, title: str, description: str, status: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(36, 36, 36, 36)
        layout.setSpacing(24)

        hero = QFrame()
        hero.setObjectName("heroCard")
        hero_layout = QVBoxLayout(hero)
        hero_layout.setContentsMargins(28, 28, 28, 28)
        hero_layout.setSpacing(12)

        eyebrow = QLabel("ACE COMBAT INFINITY TOOL")
        eyebrow.setObjectName("eyebrowLabel")

        title_label = QLabel(title)
        title_label.setObjectName("pageTitleLabel")

        description_label = QLabel(description)
        description_label.setObjectName("pageDescriptionLabel")
        description_label.setWordWrap(True)

        status_label = QLabel(f"Status: {status}")
        status_label.setObjectName("statusLineLabel")
        status_label.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)

        body_label = QLabel(
            "This workspace is ready for tool-specific controls. Once a parser or viewer is implemented, "
            "its widgets can replace this placeholder without changing the application shell."
        )
        body_label.setObjectName("emptyBodyLabel")
        body_label.setWordWrap(True)

        hero_layout.addWidget(eyebrow)
        hero_layout.addWidget(title_label)
        hero_layout.addWidget(description_label)
        hero_layout.addWidget(status_label)
        hero_layout.addWidget(body_label)

        layout.addWidget(hero)
        layout.addStretch(1)


def build_tool_pages() -> list[tuple[str, str, QWidget]]:
    return [
        (
            "PAC Explorer",
            "Browse `.PAC` archives, inspect the outer DPL container, and review FHM directory entries.",
            PACExplorerPage(),
        ),
        (
            "TSS Explorer",
            "Browse `.tss` packages, inspect each TSS file's root FHM directory, and recursively export its root resources.",
            TSSExplorerPage(),
        ),
        (
            "PAC Packer",
            "Rebuild a single-root `.PAC` from an exported root FHM directory tree and its sidecar metadata JSON files.",
            PACPackerPage(),
        ),
        (
            "PAC Diff",
            "Compare an original `.PAC` against a rebuilt `.PAC`, matched by root `HashID`, to spot dangerous FHM header and memory-range differences.",
            PACDiffPage(),
        ),
        (
            "TSS Packer",
            "Rebuild one unpacked `.tss` directory back into a `.tss` file by packing its exported root FHM trees into an inner DPL and restoring the optional TSS wrapper.",
            TSSPackerPage(),
        ),
        (
            "FHM Explorer",
            "Browse standalone `.fhm` files, inspect nested child containers, and review item metadata.",
            FHMExplorerPage(),
        ),
        (
            "FHM Packer",
            "Build recursive `.fhm` trees from folders, with files as Normal items and subfolders as Child FHM containers.",
            FHMPackerPage(),
        ),
    ]

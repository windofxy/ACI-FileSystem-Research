from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import (
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from app.pages import build_tool_pages


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()

        self.setWindowTitle("ACI File Tools")
        self.resize(1440, 900)
        self.setMinimumSize(1100, 720)

        self._page_descriptions: dict[int, str] = {}
        self._title_by_index: dict[int, str] = {}

        central = QWidget()
        self.setCentralWidget(central)

        root_layout = QHBoxLayout(central)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        sidebar = self._build_sidebar()
        content = self._build_content_panel()

        root_layout.addWidget(sidebar)
        root_layout.addWidget(content, 1)

        self._populate_tools()
        self._switch_page(0)

    def _build_sidebar(self) -> QFrame:
        sidebar = QFrame()
        sidebar.setObjectName("sidebar")
        sidebar.setFixedWidth(280)

        layout = QVBoxLayout(sidebar)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(18)

        brand_label = QLabel("ACI FILE TOOLS")
        brand_label.setObjectName("brandLabel")

        subtitle_label = QLabel("Ace Combat Infinity resource research workspace")
        subtitle_label.setObjectName("sidebarSubtitleLabel")
        subtitle_label.setWordWrap(True)

        nav_header = QLabel("Navigation")
        nav_header.setObjectName("navHeaderLabel")

        self.nav_button_group = QButtonGroup(self)
        self.nav_button_group.setExclusive(True)
        self.nav_button_group.buttonClicked[int].connect(self._switch_page)

        self.nav_layout = QVBoxLayout()
        self.nav_layout.setSpacing(10)

        footer_label = QLabel("Shell layout ready for future parsers, viewers, and editors.")
        footer_label.setObjectName("sidebarFooterLabel")
        footer_label.setWordWrap(True)

        layout.addWidget(brand_label)
        layout.addWidget(subtitle_label)
        layout.addSpacing(12)
        layout.addWidget(nav_header)
        layout.addLayout(self.nav_layout)
        layout.addStretch(1)
        layout.addWidget(footer_label)
        return sidebar

    def _build_content_panel(self) -> QFrame:
        panel = QFrame()
        panel.setObjectName("contentPanel")

        layout = QVBoxLayout(panel)
        layout.setContentsMargins(28, 24, 28, 28)
        layout.setSpacing(18)

        header = QFrame()
        header.setObjectName("contentHeader")
        header_layout = QVBoxLayout(header)
        header_layout.setContentsMargins(20, 18, 20, 18)
        header_layout.setSpacing(6)

        self.section_label = QLabel("Workspace")
        self.section_label.setObjectName("sectionLabel")

        self.section_description_label = QLabel("")
        self.section_description_label.setObjectName("sectionDescriptionLabel")
        self.section_description_label.setWordWrap(True)

        header_layout.addWidget(self.section_label)
        header_layout.addWidget(self.section_description_label)

        self.stack = QStackedWidget()
        self.stack.setObjectName("contentStack")
        self.stack.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

        layout.addWidget(header)
        layout.addWidget(self.stack, 1)
        return panel

    def _populate_tools(self) -> None:
        for index, (name, description, page) in enumerate(build_tool_pages()):
            button = QPushButton(name)
            button.setCheckable(True)
            button.setCursor(Qt.PointingHandCursor)
            button.setObjectName("navButton")
            button.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            button.setMinimumHeight(54)

            self.nav_button_group.addButton(button, index)
            self.nav_layout.addWidget(button)

            self.stack.addWidget(page)
            self._page_descriptions[index] = description
            self._title_by_index[index] = name

        first_button = self.nav_button_group.button(0)
        if first_button is not None:
            first_button.setChecked(True)

    def _switch_page(self, index: int) -> None:
        self.stack.setCurrentIndex(index)
        self.section_label.setText(self._title_by_index.get(index, "Workspace"))
        self.section_description_label.setText(self._page_descriptions.get(index, ""))


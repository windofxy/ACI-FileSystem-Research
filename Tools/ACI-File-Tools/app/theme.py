APP_STYLE = """
QWidget {
    background: #f4efe6;
    color: #1f1914;
    font-family: "Segoe UI", "Microsoft YaHei UI", sans-serif;
    font-size: 10.5pt;
}

QMainWindow {
    background: #f4efe6;
}

QFrame#sidebar {
    background: #1f3a3a;
    border-right: 1px solid #335554;
}

QLabel#brandLabel {
    background: transparent;
    color: #f4efe6;
    font-size: 18pt;
    font-weight: 700;
    letter-spacing: 1px;
}

QLabel#sidebarSubtitleLabel,
QLabel#sidebarFooterLabel {
    background: transparent;
    color: #c8d9d7;
    font-size: 9.5pt;
    line-height: 1.4;
}

QLabel#navHeaderLabel {
    background: transparent;
    color: #f0c989;
    font-size: 9pt;
    font-weight: 700;
    text-transform: uppercase;
}

QPushButton#navButton {
    background: transparent;
    color: #e8f0ef;
    text-align: left;
    padding: 14px 16px;
    border-radius: 14px;
    border: 1px solid transparent;
    font-size: 10.5pt;
    font-weight: 600;
}

QPushButton#navButton:hover {
    background: rgba(240, 201, 137, 0.12);
    border: 1px solid rgba(240, 201, 137, 0.25);
}

QPushButton#navButton:checked {
    background: #f0c989;
    color: #233535;
}

QFrame#contentPanel {
    background: #efe6d7;
}

QFrame#contentHeader {
    background: #f9f4ec;
    border: 1px solid #e2d3be;
    border-radius: 18px;
}

QLabel#sectionLabel {
    color: #2d241c;
    font-size: 20pt;
    font-weight: 700;
}

QLabel#sectionDescriptionLabel {
    color: #6d5b4d;
    font-size: 10pt;
}

QStackedWidget#contentStack {
    background: transparent;
}

QFrame#heroCard,
QFrame#infoCard,
QFrame#emptyPanel {
    background: #fbf8f2;
    border: 1px solid #e1d6c8;
    border-radius: 22px;
}

QLabel#eyebrowLabel {
    color: #956f2b;
    font-size: 8.8pt;
    font-weight: 700;
    letter-spacing: 1px;
}

QLabel#pageTitleLabel {
    color: #2b2118;
    font-size: 26pt;
    font-weight: 700;
}

QLabel#pageDescriptionLabel {
    color: #5c4b3d;
    font-size: 11pt;
    line-height: 1.5;
}

QLabel#infoHeadingLabel {
    color: #8a704d;
    font-size: 8.8pt;
    font-weight: 700;
    text-transform: uppercase;
}

QLabel#infoValueLabel,
QLabel#emptyBodyLabel {
    color: #342920;
    font-size: 10.5pt;
}

QLabel#emptyTitleLabel {
    color: #2d241c;
    font-size: 16pt;
    font-weight: 700;
}

QLabel#statusLineLabel {
    color: #6a553c;
    font-size: 10pt;
    font-weight: 600;
}

QFrame#toolbarFrame,
QFrame#pathBarFrame,
QFrame#searchBarFrame,
QFrame#explorerPanel {
    background: #fbf8f2;
    border: 1px solid #e1d6c8;
    border-radius: 20px;
}

QPushButton#toolbarButton {
    background: #c96b3a;
    color: #fffaf6;
    border: none;
    border-radius: 14px;
    padding: 12px 18px;
    font-size: 10.5pt;
    font-weight: 700;
}

QPushButton#toolbarButton:hover {
    background: #d67744;
}

QPushButton#toolbarButton:pressed {
    background: #b75e31;
}

QPushButton#pathButton {
    background: #e9dcc9;
    color: #352b23;
    border: 1px solid #dcc8ac;
    border-radius: 12px;
    padding: 10px 16px;
    font-size: 10pt;
    font-weight: 700;
}

QPushButton#pathButton:hover:!disabled {
    background: #f1e4d1;
}

QPushButton#pathButton:disabled {
    color: #9f907f;
    background: #f2ebe1;
    border-color: #e8ddce;
}

QPushButton#searchButton {
    background: #6e8d7d;
    color: #fffdf9;
    border: none;
    border-radius: 12px;
    padding: 10px 16px;
    font-size: 10pt;
    font-weight: 700;
}

QPushButton#searchButton:hover {
    background: #7da08d;
}

QCheckBox#recursiveSearchCheckbox {
    color: #4c3e33;
    font-size: 10pt;
    font-weight: 600;
    spacing: 8px;
}

QCheckBox#recursiveSearchCheckbox::indicator {
    width: 18px;
    height: 18px;
}

QCheckBox#recursiveSearchCheckbox::indicator:unchecked {
    background: #fffdf9;
    border: 1px solid #dccdb9;
    border-radius: 5px;
}

QCheckBox#recursiveSearchCheckbox::indicator:checked {
    background: #6e8d7d;
    border: 1px solid #5f7a6d;
    border-radius: 5px;
}

QComboBox#typeFilterCombo {
    background: #fffdf9;
    color: #30261d;
    border: 1px solid #dccdb9;
    border-radius: 12px;
    padding: 10px 12px;
    font-size: 10pt;
}

QComboBox#typeFilterCombo {
    min-width: 260px;
}

QComboBox#typeFilterCombo::drop-down {
    border: none;
    width: 24px;
}

QComboBox#typeFilterCombo QAbstractItemView {
    background: #fffdf9;
    color: #30261d;
    border: 1px solid #dccdb9;
    selection-background-color: #f0c989;
    selection-color: #2b2118;
}

QLabel#toolbarMetaLabel,
QLabel#panelBodyLabel {
    color: #5e4d40;
    font-size: 10pt;
}

QLabel#pathLabel {
    color: #4c3e33;
    font-size: 10.5pt;
    font-weight: 600;
}

QLabel#panelTitleLabel {
    color: #2d241c;
    font-size: 15pt;
    font-weight: 700;
}

QListWidget#explorerList,
QTableWidget#headerTable,
QTreeWidget#sourceTree {
    background: #fffdf9;
    alternate-background-color: #f7f0e4;
    border: 1px solid #e1d6c8;
    border-radius: 14px;
    padding: 8px;
    gridline-color: #eadfce;
}

QListWidget#explorerList::item {
    padding: 12px 14px;
    margin: 4px 0;
    border-radius: 10px;
    color: #30261d;
}

QListWidget#explorerList::item:selected {
    background: #f0c989;
    color: #2b2118;
}

QListWidget#explorerList::item:hover {
    background: #f6e7c9;
}

QTreeWidget#sourceTree::item {
    padding: 8px 10px;
    color: #30261d;
}

QTreeWidget#sourceTree::item:selected {
    background: #f0c989;
    color: #2b2118;
}

QHeaderView::section {
    background: #efe4d3;
    color: #5a4837;
    border: none;
    border-bottom: 1px solid #e0d1bd;
    padding: 10px 12px;
    font-weight: 700;
}
"""

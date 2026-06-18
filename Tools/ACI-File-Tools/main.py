import sys

from PyQt5.QtWidgets import QApplication

from app.main_window import MainWindow
from app.theme import APP_STYLE


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("ACI File Tools")
    app.setStyleSheet(APP_STYLE)

    window = MainWindow()
    window.show()
    return app.exec_()


if __name__ == "__main__":
    raise SystemExit(main())

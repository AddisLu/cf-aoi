"""全程式的外觀：深色主題，色系同「相機工具」cam_align（cf-aoi/tools/cam_align）。

Fusion 風格＋深色調色盤＋一份樣式表；按鈕用 role 屬性分顏色：
    theme.apply_theme(app)                  # 程式啟動時一次
    theme.role(btn, "primary")              # 主要動作（藍底）
    theme.role(btn, "go")                   # 取像、開始對焦等最常按的大按鈕（綠底）
    theme.role(btn, "warn")                 # 會改相機開機設定（橘框）
    theme.role(btn, "danger")               # 寫入名稱/IP、停止等（紅框）
    theme.role(btn, "subtle")               # 次要、清除類（灰字）
圖表顏色在 charts.py（同一組色，存 PDF 時自動切白底）。
"""
from PySide6 import QtGui, QtWidgets

# cam_align 的色票
BG = "#101318"          # 視窗底色
PANEL = "#191e26"       # 卡片 / 輸入框
PANEL2 = "#20262f"      # 按鈕、表頭
LINE = "#2b323d"        # 框線
TX = "#e8edf4"          # 文字
DIM = "#8b96a5"         # 次要文字
ACC = "#4f8ef7"         # 主色（藍）
OK = "#3fb960"
WARN = "#e8a13c"
BAD = "#e5534b"
DARK_TX = "#0b1220"     # 亮色按鈕上的字

QSS = f"""
QWidget {{ color: {TX}; }}
QMainWindow, QDialog, QTabWidget > QWidget, QScrollArea, QScrollArea > QWidget > QWidget {{ background: {BG}; }}
QToolTip {{ background: {PANEL2}; color: {TX}; border: 1px solid {LINE}; padding: 6px; border-radius: 6px; }}
QLabel {{ background: transparent; }}
QLabel#summary {{
    background: {PANEL}; border: 1px solid {LINE}; border-left: 4px solid {ACC}; border-radius: 10px; padding: 10px;
}}

/* ---------- 分頁：選中＝藍色底線 */
QTabWidget::pane {{ border: none; border-top: 1px solid {LINE}; top: -1px; background: {BG}; }}
QTabBar {{ background: {PANEL}; }}
QTabBar::tab {{
    background: transparent; color: {DIM}; border: none; border-bottom: 3px solid transparent;
    padding: 9px 22px; margin-right: 2px; font-weight: bold; min-width: 70px;
}}
QTabBar::tab:hover {{ color: {TX}; }}
QTabBar::tab:selected {{ color: {TX}; border-bottom: 3px solid {ACC}; }}

/* ---------- 按鈕 */
QPushButton {{
    background: {PANEL2}; color: {TX}; border: 1px solid {LINE}; border-radius: 10px; padding: 7px 16px;
}}
QPushButton:hover {{ border-color: {ACC}; }}
QPushButton:focus {{ border-color: {ACC}; }}
QPushButton:pressed {{ background: #262e39; }}
QPushButton:disabled {{ color: #4d5664; border-color: #232a33; background: #1a1f27; }}

QPushButton[role="primary"] {{ background: {ACC}; border-color: {ACC}; color: {DARK_TX}; font-weight: bold; }}
QPushButton[role="primary"]:hover {{ background: #6aa0f8; border-color: #6aa0f8; }}
QPushButton[role="go"] {{ background: {OK}; border-color: {OK}; color: {DARK_TX}; font-weight: bold; border-radius: 12px; }}
QPushButton[role="go"]:hover {{ background: #52c972; border-color: #52c972; }}
QPushButton[role="warn"] {{ background: transparent; border-color: {WARN}; color: #f2c98c; font-weight: bold; }}
QPushButton[role="warn"]:hover {{ background: #2a2312; }}
QPushButton[role="danger"] {{ background: transparent; border-color: {BAD}; color: #ff9d97; font-weight: bold; }}
QPushButton[role="danger"]:hover {{ background: #2b1a1a; }}
QPushButton[role="subtle"] {{ background: transparent; color: {DIM}; }}
QPushButton[role="subtle"]:hover {{ color: {TX}; }}
QPushButton[role="primary"]:disabled, QPushButton[role="go"]:disabled,
QPushButton[role="warn"]:disabled, QPushButton[role="danger"]:disabled {{
    background: #1a1f27; border-color: #232a33; color: #4d5664;
}}

/* ---------- 輸入（數字框、下拉選單交給 Fusion＋深色調色盤畫，才保有上下箭頭） */
QLineEdit {{
    background: {PANEL2}; border: 1px solid {LINE}; border-radius: 8px; padding: 4px 8px;
    selection-background-color: {ACC}; selection-color: {DARK_TX};
}}
QLineEdit:focus {{ border-color: {ACC}; }}
QLineEdit:disabled {{ color: #4d5664; }}
QAbstractSpinBox QLineEdit, QComboBox QLineEdit {{ border: none; padding: 0; background: transparent; }}
QComboBox QAbstractItemView {{ background: {PANEL2}; border: 1px solid {LINE};
    selection-background-color: #24344f; selection-color: {TX}; }}
QCheckBox {{ spacing: 6px; }}

/* ---------- 群組框（卡片） */
QGroupBox {{
    background: {PANEL}; border: 1px solid {LINE}; border-radius: 14px;
    margin-top: 18px; padding: 12px 10px 10px 10px;
}}
QGroupBox::title {{
    subcontrol-origin: margin; subcontrol-position: top left; left: 12px; padding: 1px 4px;
    color: {DIM}; font-weight: bold;
}}

/* ---------- 取像縮圖卡片（上緣色條＝狀態） */
QFrame#tile {{ background: {PANEL}; border: 1px solid {LINE}; border-top: 4px solid {ACC}; border-radius: 14px; }}
QFrame#tile[bad="true"] {{ border-top: 4px solid {BAD}; border-color: #553030; }}
QLabel#tileTitle {{ color: {TX}; font-weight: bold; font-size: 15px; }}
QLabel#modLabel {{ color: {ACC}; font-weight: bold; font-size: 16px; min-width: 38px; }}

/* ---------- 表格 */
QTableWidget, QTableView {{
    background: {PANEL}; alternate-background-color: #1c222b; gridline-color: {LINE};
    border: 1px solid {LINE}; border-radius: 10px;
    selection-background-color: #24344f; selection-color: {TX};
}}
QHeaderView {{ background: {PANEL}; }}
QHeaderView::section {{
    background: {PANEL2}; color: {DIM}; font-weight: bold; padding: 5px 6px;
    border: none; border-right: 1px solid {LINE}; border-bottom: 1px solid {LINE};
}}
QTableCornerButton::section {{ background: {PANEL2}; border: none; }}

/* ---------- 捲軸 */
QScrollBar:vertical {{ background: transparent; width: 12px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: #333c48; border-radius: 4px; min-height: 30px; }}
QScrollBar::handle:vertical:hover {{ background: #46515f; }}
QScrollBar:horizontal {{ background: transparent; height: 12px; margin: 2px; }}
QScrollBar::handle:horizontal {{ background: #333c48; border-radius: 4px; min-width: 30px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}
QMessageBox {{ background: {PANEL}; }}
QTextBrowser#helpView {{ background: {PANEL}; border: 1px solid {LINE}; border-radius: 14px; padding: 14px 22px; }}
"""

# 存報告 PDF 時套在摘要、表格上的白底樣式（印出來是白紙黑字）
PRINT_QSS = """
* { color: #1d2430; background: #ffffff; }
QLabel#summary { background: #ffffff; border: 1px solid #d3dbe6; border-left: 4px solid #2b6cb0;
                 border-radius: 6px; padding: 8px; }
QTableWidget, QTableView { background: #ffffff; alternate-background-color: #f7f9fc; gridline-color: #e3e8ef;
                           border: 1px solid #d3dbe6; }
QHeaderView::section { background: #e4ebf4; color: #2d3b4e; font-weight: bold; padding: 4px 6px;
                       border: none; border-right: 1px solid #d3dbe6; border-bottom: 1px solid #d3dbe6; }
QTableCornerButton::section { background: #e4ebf4; border: none; }
"""


def apply_theme(app):
    app.setStyle("Fusion")
    pal = QtGui.QPalette()
    c = QtGui.QColor
    for role_, col in ((QtGui.QPalette.Window, BG), (QtGui.QPalette.WindowText, TX),
                       (QtGui.QPalette.Base, PANEL2), (QtGui.QPalette.AlternateBase, "#1c222b"),
                       (QtGui.QPalette.Text, TX), (QtGui.QPalette.Button, PANEL2),
                       (QtGui.QPalette.ButtonText, TX), (QtGui.QPalette.ToolTipBase, PANEL2),
                       (QtGui.QPalette.ToolTipText, TX), (QtGui.QPalette.Highlight, ACC),
                       (QtGui.QPalette.HighlightedText, DARK_TX), (QtGui.QPalette.Link, ACC),
                       (QtGui.QPalette.PlaceholderText, "#5b6675"), (QtGui.QPalette.Light, "#2f3742"),
                       (QtGui.QPalette.Midlight, "#262d37"), (QtGui.QPalette.Mid, LINE),
                       (QtGui.QPalette.Dark, "#0d1014"), (QtGui.QPalette.Shadow, "#000000")):
        pal.setColor(role_, c(col))
    for role_ in (QtGui.QPalette.Text, QtGui.QPalette.ButtonText, QtGui.QPalette.WindowText):
        pal.setColor(QtGui.QPalette.Disabled, role_, c("#4d5664"))
    app.setPalette(pal)
    app.setStyleSheet(QSS)


def role(btn, name):
    """設定按鈕顏色角色（見檔頭說明），已顯示的按鈕也會立即更新。"""
    btn.setProperty("role", name)
    st = btn.style()
    st.unpolish(btn)
    st.polish(btn)
    return btn


def set_flag(w, prop, value):
    """設定布林屬性（例如縮圖卡片的 bad）並重新套用樣式。"""
    w.setProperty(prop, "true" if value else "false")
    st = w.style()
    st.unpolish(w)
    st.polish(w)

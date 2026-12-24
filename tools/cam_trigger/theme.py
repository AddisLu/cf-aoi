"""全程式的外觀：日班淺色灰階（2026-12-20 操作介面改版；與 cf-aoi assets/ui、Control、狀態看板同一套 token）。
灰階為底、顏色只給狀態；主按鈕＝深墨色。影像、對焦與量測圖維持深色量測底（charts.py / focus.py）。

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

# assets/ui 設計系統（日班）的色票
BG = "#E2E5E8"          # 視窗底色（機台面板灰）
PANEL = "#F6F7F8"       # 卡片 / 輸入框
PANEL2 = "#ECEEF0"      # 按鈕、表頭（凹槽）
LINE = "#C4CAD0"        # 框線
TX = "#1B2630"          # 文字（深墨）
DIM = "#56636F"         # 次要文字
ACC = "#1B2630"         # 主色＝深墨（主按鈕、選中分頁）
OK = "#1E8A5A"          # 運轉 / 正常
WARN = "#E5A11A"        # 注意（框、色條）
BAD = "#D0202E"         # 異常
DARK_TX = "#F6F7F8"     # 深色按鈕上的字
READY = "#2A63AE"       # 就緒 / 連結
WARN_TX = "#8F5D00"     # 注意的字（淺底上讀得清楚）
WASH_WARN = "#FDF1D6"; WASH_BAD = "#FBE3E4"; WASH_SEL = "#DCE1E6"

QSS = f"""
QWidget {{ color: {TX}; }}
QMainWindow, QDialog, QTabWidget > QWidget, QScrollArea, QScrollArea > QWidget > QWidget {{ background: {BG}; }}
QToolTip {{ background: {PANEL2}; color: {TX}; border: 1px solid {LINE}; padding: 6px; border-radius: 6px; }}
QLabel {{ background: transparent; }}
QLabel#summary {{
    background: {PANEL}; border: 1px solid {LINE}; border-left: 4px solid {TX}; border-radius: 6px; padding: 10px;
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
    background: {PANEL}; color: {TX}; border: 1px solid {LINE}; border-radius: 4px; padding: 7px 16px; font-weight: bold;
}}
QPushButton:hover {{ border-color: {TX}; background: {PANEL2}; }}
QPushButton:focus {{ border-color: {ACC}; }}
QPushButton:pressed {{ background: {WASH_SEL}; }}
QPushButton:disabled {{ color: #9AA3AB; border-color: #D5DADF; background: {PANEL2}; }}

QPushButton[role="primary"] {{ background: {ACC}; border-color: {ACC}; color: {DARK_TX}; font-weight: bold; }}
QPushButton[role="primary"]:hover {{ background: #33414D; border-color: #33414D; }}
QPushButton[role="go"] {{ background: {OK}; border-color: {OK}; color: #FFFFFF; font-weight: bold; border-radius: 6px; }}
QPushButton[role="go"]:hover {{ background: #18744B; border-color: #18744B; }}
QPushButton[role="warn"] {{ background: {PANEL}; border-color: {WARN}; color: {WARN_TX}; font-weight: bold; }}
QPushButton[role="warn"]:hover {{ background: {WASH_WARN}; }}
QPushButton[role="danger"] {{ background: {PANEL}; border-color: {BAD}; color: {BAD}; font-weight: bold; }}
QPushButton[role="danger"]:hover {{ background: {WASH_BAD}; }}
QPushButton[role="subtle"] {{ background: transparent; color: {DIM}; }}
QPushButton[role="subtle"]:hover {{ color: {TX}; }}
QPushButton[role="primary"]:disabled, QPushButton[role="go"]:disabled,
QPushButton[role="warn"]:disabled, QPushButton[role="danger"]:disabled {{
    background: {PANEL2}; border-color: #D5DADF; color: #9AA3AB;
}}

/* ---------- 輸入（數字框、下拉選單交給 Fusion＋深色調色盤畫，才保有上下箭頭） */
QLineEdit {{
    background: #FFFFFF; border: 1px solid {LINE}; border-radius: 4px; padding: 4px 8px;
    selection-background-color: {ACC}; selection-color: {DARK_TX};
}}
QLineEdit:focus {{ border-color: {ACC}; }}
QLineEdit:disabled {{ color: #9AA3AB; }}
QAbstractSpinBox QLineEdit, QComboBox QLineEdit {{ border: none; padding: 0; background: transparent; }}
QComboBox QAbstractItemView {{ background: {PANEL2}; border: 1px solid {LINE};
    selection-background-color: {WASH_SEL}; selection-color: {TX}; }}
QCheckBox {{ spacing: 6px; }}

/* ---------- 群組框（卡片） */
QGroupBox {{
    background: {PANEL}; border: 1px solid {LINE}; border-radius: 8px;
    margin-top: 18px; padding: 12px 10px 10px 10px;
}}
QGroupBox::title {{
    subcontrol-origin: margin; subcontrol-position: top left; left: 12px; padding: 1px 4px;
    color: {DIM}; font-weight: bold;
}}

/* ---------- 取像縮圖卡片（上緣色條＝狀態） */
QFrame#tile {{ background: {PANEL}; border: 1px solid {LINE}; border-top: 4px solid {OK}; border-radius: 8px; }}
QFrame#tile[bad="true"] {{ border-top: 4px solid {BAD}; border-color: {BAD}; background: {WASH_BAD}; }}
QLabel#tileTitle {{ color: {TX}; font-weight: bold; font-size: 15px; }}
QLabel#modLabel {{ color: {READY}; font-weight: bold; font-size: 16px; min-width: 38px; }}

/* ---------- 表格 */
QTableWidget, QTableView {{
    background: {PANEL}; alternate-background-color: {PANEL2}; gridline-color: {LINE};
    border: 1px solid {LINE}; border-radius: 6px;
    selection-background-color: {WASH_SEL}; selection-color: {TX};
}}
QHeaderView {{ background: {PANEL}; }}
QHeaderView::section {{
    background: {PANEL2}; color: {DIM}; font-weight: bold; padding: 5px 6px;
    border: none; border-right: 1px solid {LINE}; border-bottom: 1px solid {LINE};
}}
QTableCornerButton::section {{ background: {PANEL2}; border: none; }}

/* ---------- 捲軸 */
QScrollBar:vertical {{ background: transparent; width: 12px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: #B5BDC4; border-radius: 4px; min-height: 30px; }}
QScrollBar::handle:vertical:hover {{ background: #8C969E; }}
QScrollBar:horizontal {{ background: transparent; height: 12px; margin: 2px; }}
QScrollBar::handle:horizontal {{ background: #B5BDC4; border-radius: 4px; min-width: 30px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}
QMessageBox {{ background: {PANEL}; }}
QTextBrowser#helpView {{ background: {PANEL}; border: 1px solid {LINE}; border-radius: 8px; padding: 14px 22px; }}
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
                       (QtGui.QPalette.Base, "#FFFFFF"), (QtGui.QPalette.AlternateBase, PANEL2),
                       (QtGui.QPalette.Text, TX), (QtGui.QPalette.Button, PANEL2),
                       (QtGui.QPalette.ButtonText, TX), (QtGui.QPalette.ToolTipBase, PANEL2),
                       (QtGui.QPalette.ToolTipText, TX), (QtGui.QPalette.Highlight, ACC),
                       (QtGui.QPalette.HighlightedText, DARK_TX), (QtGui.QPalette.Link, ACC),
                       (QtGui.QPalette.PlaceholderText, "#8C969E"), (QtGui.QPalette.Light, "#FFFFFF"),
                       (QtGui.QPalette.Midlight, PANEL2), (QtGui.QPalette.Mid, LINE),
                       (QtGui.QPalette.Dark, "#8C969E"), (QtGui.QPalette.Shadow, "#56636F")):
        pal.setColor(role_, c(col))
    for role_ in (QtGui.QPalette.Text, QtGui.QPalette.ButtonText, QtGui.QPalette.WindowText):
        pal.setColor(QtGui.QPalette.Disabled, role_, c("#9AA3AB"))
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

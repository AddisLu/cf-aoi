"""程式旁邊、使用者可以直接替換的資料夾（打包後放在執行檔同一層，換電腦時整包帶走）。

    raL8192-12gm設定檔/   相機 .pfs 設定檔（「相機設定」分頁輸出 / 載入）
    說明圖片/             「說明」分頁的圖片（PPT 更新時換掉同名圖檔即可）
    CCD_IP設定紀錄/       相機名稱 / IP / MAC 與主機網口的紀錄（CSV，可用 Excel 開）
"""
import os
import sys

PFS_NAME = "raL8192-12gm設定檔"
DOCS_NAME = "說明圖片"
RECORDS_NAME = "CCD_IP設定紀錄"


def app_dir():
    """執行檔所在資料夾（打包後）；從原始碼執行時是專案資料夾。"""
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def _desktop():
    for d in ("~/桌面", "~/Desktop"):
        p = os.path.expanduser(d)
        if os.path.isdir(p):
            return p
    return os.path.expanduser("~")


def pfs_dir():
    """設定檔資料夾：桌面上有「raL8192-12gm設定檔」就用桌面那份（開發機的主要版本）；
    其他電腦沒有桌面那份，就用程式旁邊的（安裝檔帶過去的）。"""
    for p in (os.path.join(_desktop(), PFS_NAME), os.path.join(app_dir(), PFS_NAME)):
        if os.path.isdir(p):
            return p
    return os.path.join(app_dir(), PFS_NAME)


def docs_dir():
    """說明圖片：程式旁邊的「說明圖片」優先（可替換）；沒有才用打包在程式裡的那份。"""
    p = os.path.join(app_dir(), DOCS_NAME)
    if os.path.isdir(p) and os.listdir(p):
        return p
    base = getattr(sys, "_MEIPASS", None) or os.path.dirname(os.path.abspath(__file__))
    return os.path.join(base, "docs")


def records_dir():
    p = os.path.join(app_dir(), RECORDS_NAME)
    os.makedirs(p, exist_ok=True)
    return p

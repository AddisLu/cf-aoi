"""「說明」分頁：把現場的調整手法（來源：隨身碟 raL_8192/調整影像手法.pptx）整理成給後續使用者看的說明。

圖片：程式旁「說明圖片/」（ccd_numbering.png、level_adjust.png，可替換）；沒有就用打包在程式內的 docs/。
"""
import os
import sys

import app_paths

from PySide6 import QtCore, QtWidgets


def docs_dir():
    # 程式旁的「說明圖片」資料夾優先（PPT 更新時換掉同名圖檔即可），沒有才用打包在程式內的
    return app_paths.docs_dir()


def _img(name, width=1000):
    p = os.path.join(docs_dir(), name)
    if not os.path.exists(p):
        return f"<p style='color:#ff7b72'>（找不到圖片 {name}）</p>"
    url = QtCore.QUrl.fromLocalFile(p).toString()
    return f"<p align='center'><img src='{url}' width='{width}'></p>"


def html(img_w=1000):
    acc, ok, warn, bad, dim = "#4f8ef7", "#3fb960", "#e8a13c", "#ff7b72", "#8b96a5"
    h2 = f"style='color:{acc}; margin-top:22px'"
    return f"""
<h1 style='margin-bottom:2px'>CCD 影像水平調整說明</h1>
<p style='color:{dim}; margin-top:0'>來源：隨身碟 <code>raL_8192/調整影像手法.pptx</code>（2 頁），整理給後續接手的同仁參考。
圖為依 PPT 重繪。</p>

<h2 {h2}>1. CCD 編號方式（全線 37 支）</h2>
{_img("ccd_numbering.png", img_w)}
<table cellspacing='0' cellpadding='6' style='border:1px solid #2b323d'>
<tr style='background:#20262f'><th align='left'>位置</th><th align='left'>模組</th><th align='left'>總編號</th></tr>
<tr><td rowspan='3'>左半邊 CCD</td><td><b>M1</b></td><td>#1 ~ #6</td></tr>
<tr><td><b>M2</b></td><td>#7 ~ #12</td></tr>
<tr><td><b>M3</b></td><td>#13 ~ #18</td></tr>
<tr><td>中心</td><td><b style='color:#e879f9'>C1</b></td><td>#19</td></tr>
<tr><td rowspan='3'>右半邊 CCD</td><td><b>M4</b></td><td>#20 ~ #25</td></tr>
<tr><td><b>M5</b></td><td>#26 ~ #31</td></tr>
<tr><td><b>M6</b></td><td>#32 ~ #37</td></tr>
</table>
<ul>
<li>每個模組 6 支，CCD 名稱為「模組_序號」，例如 <b>M1_1、M1_2 … M1_6</b>（PPT 右側「編號方式」示意圖）。</li>
<li>畫面由左到右的順序：M1 → M2 → M3 → C1 → M4 → M5 → M6；模組內是 _6 → _1。
本程式會依名稱自動排好，基準相機：單一模組時用 _4，全線時用中間的 C1。</li>
<li>PPT 中藍色虛線框標示「<b>已完成模組（影像）水平調整</b>」的範圍為<b>左半邊（M1～M3）</b>（PPT 製作當時的進度）。</li>
</ul>

<h2 {h2}>2. 光路架構</h2>
{_img("level_adjust.png", img_w)}
<ul>
<li><b>CCD</b> 鎖在 <b>龍門 / 背板</b> 上，斜向往下拍；<b>光源</b>在另一側斜向打光，兩者對準同一條線（藍色光路交會在待測物表面）。</li>
</ul>

<h2 {h2}>3. 水平差異調整手法</h2>
<p>以影像中的刻線（或分析頁「調整示意圖」上的粗線）和水平虛線比較，繞中心點旋轉 CCD 把線轉平：</p>
<table cellspacing='0' cellpadding='8' style='border:1px solid #2b323d'>
<tr style='background:#20262f'><th align='left'>影像中的線</th><th align='left'>調整方向（手順）</th></tr>
<tr><td><b style='color:#ff4d4d'>紅線：左低右高</b>（右端偏高）</td><td><b style='color:#ff4d4d'>逆時針</b></td></tr>
<tr><td><b style='color:#6b7bff'>藍線：左高右低</b>（右端偏低）</td><td><b style='color:#6b7bff'>順時針</b></td></tr>
</table>
<ul>
<li>一次轉一點點，轉完重新取像、分析，確認數字變小再繼續（避免轉過頭）。</li>
</ul>

<h2 {h2}>4. 搭配本程式的調整流程</h2>
<ol>
<li><b>取像</b>分頁：讓尺完整、等速通過所有相機，按「取像」（空白鍵 / Enter）。每支相機下方的健檢要是
<span style='color:{ok}'>完整度 100%、掉包 0</span>。</li>
<li><b>分析</b>分頁（勾「取像後自動分析」會自動跑）：看「調整示意圖」與「左→右高低差」。
綠色＝在允收內；<span style='color:{warn}'>橘色</span>、<span style='color:{bad}'>紅色</span>＝需要調整。
示意圖上每支 CCD 的粗線方向和影像相同（傾斜放大顯示），對照上表決定逆時針或順時針。</li>
<li>調整前按「<b>把本次存為「前次」</b>」，調整後再取像分析，長條圖會並列前次與本次，確認有改善。</li>
<li>全線（37 支）時可在「分析範圍」選單一模組，只看該模組 6 支（基準用該模組的 _4）。</li>
<li>對焦：用「<b>對焦輔助</b>」分頁的「掃尺」模式看 0–100 分數；分析頁接縫圖上「清晰度略低」是灰字時不用處理，
<span style='color:{bad}'>「⚠ X 失焦」</span>才要重新調焦。</li>
<li>改相機參數或名稱 / IP：在「<b>相機設定</b>」分頁；設定檔（.pfs）放在桌面「raL8192-12gm設定檔」資料夾。</li>
</ol>
"""


class HelpTab(QtWidgets.QWidget):
    def __init__(self):
        super().__init__()
        self.view = QtWidgets.QTextBrowser()
        self.view.setOpenExternalLinks(True)
        self.view.setObjectName("helpView")
        self.view.document().setDefaultStyleSheet(
            "h1{font-size:24px;} h2{font-size:19px;} li{margin-bottom:5px;} td,th{border-bottom:1px solid #2b323d;}"
            " code{color:#e8a13c;}")
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.addWidget(self.view)
        self._w = 0
        self._render()

    def _render(self):
        w = max(600, min(1300, self.view.viewport().width() - 40))
        if abs(w - self._w) < 40:
            return
        self._w = w
        bar = self.view.verticalScrollBar().value()
        self.view.setHtml(html(w))
        self.view.verticalScrollBar().setValue(bar)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        QtCore.QTimer.singleShot(0, self._render)

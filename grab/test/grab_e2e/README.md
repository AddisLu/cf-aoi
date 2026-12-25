# grab_e2e

真的 `cfaoi_grab` 主程式＋假相機（`pylon_sim`，12000 Hz 即時出圖）＋假 ip。不碰相機、真 ip、8100 埠。

```bash
grab/test/grab_e2e/run.sh <本機 RoCE IP>
```

驗：預熱、量 Edge、ip 閒置中 / 取像中消失、重連時相機不重開、重連後影像全部送到。

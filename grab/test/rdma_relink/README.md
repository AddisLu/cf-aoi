# rdma_relink

ip 消失 → 偵測 → 重連、不漏註冊記憶體（`src/rdma_sender.cpp`）。需要一張 RoCE 網卡，用本機自連，不碰真 ip。用法見 `rdma_relink_test.cpp` 檔頭。

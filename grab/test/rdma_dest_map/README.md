# --rdma-dest-map 解析測試

驗證 `src/rdma_dest_map.h`：default / cams / dests 三種寫法、同台不同目的地衝突、IP:PORT 與 cam_id 格式、
未知鍵 fail-fast。純邏輯，不需相機、不需 RDMA 對端。

```bash
g++ -std=c++17 -Wall -Wextra -Igrab/src grab/test/rdma_dest_map/rdma_dest_map_test.cpp \
    -o /tmp/rdma_dest_map_test && /tmp/rdma_dest_map_test
```

預期 `全數通過`、exit 0（2026-12-04 DownGrab，22 項）。
實際路由表可用主程式檢查（不開相機、不連 RDMA）：
`./build/cfaoi_grab --rdma-dest-map <檔> --print-rdma-routes`。
**不涵蓋**：多目的地實際 ARM/送圖（需兩台 Spark 或兩個 IP 端 RDMA server）。

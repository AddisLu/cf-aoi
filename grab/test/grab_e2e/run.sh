#!/usr/bin/env bash
# 整合測試：真的 cfaoi_grab 主程式 + 假相機 + 假 ip（本機 RoCE 自連，不碰相機、真 ip、8100）
#   test/grab_e2e/run.sh <本機 RoCE IP> [工作目錄]
#   SAN="-fsanitize=address -g" 加在前面 = 連記憶體錯誤一起查
set -e
cd "$(dirname "$0")/../.."
IP=${1:?用法：run.sh <本機 RoCE IP>}; W=${2:-$(mktemp -d)}; mkdir -p "$W"
g++ -std=c++17 -O2 $SAN -pthread -I.. -Itest/grab_e2e/pylon_sim -Isrc src/main.cpp src/cam_manager.cpp src/cam_pylon.cpp \
    src/rdma_sender.cpp src/control_server.cpp -lrdmacm -libverbs -lz -ldl -o "$W/grab_sim" &
g++ -std=c++17 -O2 -I. -Isrc test/grab_e2e/fake_ip.cpp -lrdmacm -libverbs -o "$W/fake_ip" &
wait
[ -n "$BUILD_ONLY" ] || python3 test/grab_e2e/e2e.py "$IP" "$W"

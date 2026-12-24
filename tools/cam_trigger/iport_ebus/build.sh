#!/usr/bin/env bash
# 編譯 iport_ctl（需要 eBUS SDK：/opt/pleora/ebus/*）。改過 iport_ctl.cpp / l800.h 後重跑。
set -euo pipefail
cd "$(dirname "$0")"
E=$(ls -d /opt/pleora/ebus/*/ | head -1); E=${E%/}
[ -f "$E/include/PvDevice.h" ] || { echo "✗ 找不到 eBUS SDK（/opt/pleora/ebus）"; exit 1; }
mkdir -p build
g++ -std=c++17 -O2 -Wall -D_UNIX_ -D_LINUX_ -I"$E/include" iport_ctl.cpp -o build/iport_ctl -L"$E/lib" \
  -lPvBase -lPvDevice -lPvStream -lPvBuffer -lPvGenICam -lPvSystem -lPvSerial -pthread \
  -Wl,--disable-new-dtags,-rpath,"$E/lib:$E/lib/genicam/bin/Linux64_x64"
echo "✓ $(pwd)/build/iport_ctl"

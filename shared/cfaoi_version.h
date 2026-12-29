// CF-AOI 各軟體發行版號（2026-12-08 起）。規則見 docs/VERSIONS.md。
// 格式：V.<元件>.<年>.<月>.<當月第幾版>，例：V.Grab.2026.12.01 = Grab 2026 年 12 月第一版。
// 每個元件各自跳號：只改到 Grab 就只改 CFAOI_GRAB_VERSION（同步改 docs/VERSIONS.md 的表）。
#pragma once

#define CFAOI_GRAB_VERSION "V.Grab.2026.12.06"   // 12.06：連 ip 加 8 秒逾時；12.05：停用相機時預熱不再卡死；12.04：RDMA 斷線不再靜默丟圖、可只重連不重開相機、GET_EDGE 觸發調機；12.03：12.03：8100 死連線偵測 / 新連線接手、systemctl stop 不再卡 90 秒
#define CFAOI_IP_VERSION   "V.IP.2026.12.04"   // 12.04：存原圖存滿設定趟數 / 硬碟剩 15% 自動停；12.03：8200 死連線偵測 / 新連線接手、stop 不卡、連線 log 立刻寫出

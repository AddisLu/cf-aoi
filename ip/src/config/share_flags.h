#ifndef CFAOI_SHARE_FLAGS_H
#define CFAOI_SHARE_FLAGS_H

#include <string>

// 共用旗標（由 Control LOAD_RECIPE share_flags 欄位傳入，per-recipe 重置）。
struct ShareFlags {
    bool tuning_recipe   = false;  // true → GPU 跑、結果回 TCP、但完全不寫磁碟（量速/調參模式）
    bool save_source_image = false; // true → 同時把原始 payload 非同步存到 source ring（Step 5）
    int  save_source_passes = 0;    // 存幾趟就自動停（一趟 = 一次 GRAB_START）；0 = 不限（仍受硬碟保護）
    std::string save_source_token;  // 人員每按一次「套用」換一個 → 重新計數；同一個 token 重送 LOAD_RECIPE 不重算
};

#endif // CFAOI_SHARE_FLAGS_H

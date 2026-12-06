#ifndef CFAOI_DEFECT_INFO_H
#define CFAOI_DEFECT_INFO_H

// 缺陷資訊（純 POD，CUDA-free）。從 cuda_kernels.h 抽出，供 CPU 後處理（defect_rules）
// 與單元測試（rules_verify，純 g++ 不需 nvcc）重用；欄位與佈局保持位元一致。
struct DefectInfo {
    int label;
    float center_x;
    float center_y;
    int size;
    float avg_brightness;
    int min_x, max_x, min_y, max_y;
    int is_bright;  // 1 for bright, 0 for dark
    // ── 2026-12-06 舊版對照 B18–B23 新增（只加在尾端，前面欄位位置不變）──
    // 形狀特徵：GPU kernelBlobShapeFeatures 計算（配方 BlobElongation / BlobFeretElong 有設才算）；0 = 沒算
    float feret_max;   // 8 個角度投影寬度最大值（像素）
    float feret_min;   // 8 個角度投影寬度最小值（像素）
    int   perimeter;   // 4 鄰邊界邊數（像素邊長）
    // 合併結果型別（defect_rules::apply_blob）：0 = 原始、1 = PointMergeBright、2 = PointMergeDark、3 = PointMergeAll
    int   merge_type;
};

#endif  // CFAOI_DEFECT_INFO_H

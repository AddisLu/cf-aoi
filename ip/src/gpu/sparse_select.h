#pragma once
// 兩段式第一段 GPU 壓縮回傳：d_binary 非零像素 → (索引遞增的線性索引, 值)。見 sparse_select.cu。
#include <cstddef>
#include <cstdint>
#include <cuda_runtime.h>

size_t sparse_select_temp_bytes(int n);
// d_idx / d_val 需容得下 n 筆（最壞全非零）；*d_num = 非零像素數。非同步（stream）。
cudaError_t sparse_select(const uint8_t* d_bin, int n, int* d_idx, uint8_t* d_val, int* d_num,
                          void* d_temp, size_t temp_bytes, cudaStream_t stream);

// 兩段式第一段的 GPU 壓縮回傳（新增檔，不改 cuda_kernels.cu 任何既有 kernel，符合不變式 1）。
// d_binary（0 / 128 暗 / 255 亮）→ 依索引遞增（穩定）挑出非零像素：(線性索引, 值)。
// cub::DeviceSelect::Flagged 保序 → host 端拿到的清單已是列優先順序，可直接做稀疏 8 連通。
#include "sparse_select.h"
#include <cub/cub.cuh>
#include <thrust/iterator/counting_iterator.h>

namespace {
__global__ void gather_values(const uint8_t* __restrict__ bin, const int* __restrict__ idx,
                              const int* __restrict__ num, uint8_t* __restrict__ val) {
    const int n = *num;
    for (int i = blockIdx.x * blockDim.x + threadIdx.x; i < n; i += gridDim.x * blockDim.x) val[i] = bin[idx[i]];
}
}  // namespace

size_t sparse_select_temp_bytes(int n) {
    size_t bytes = 0;
    thrust::counting_iterator<int> it(0);
    cub::DeviceSelect::Flagged(nullptr, bytes, it, (const uint8_t*)nullptr, (int*)nullptr, (int*)nullptr, n);
    return bytes;
}

cudaError_t sparse_select(const uint8_t* d_bin, int n, int* d_idx, uint8_t* d_val, int* d_num,
                          void* d_temp, size_t temp_bytes, cudaStream_t stream) {
    thrust::counting_iterator<int> it(0);
    cudaError_t e = cub::DeviceSelect::Flagged(d_temp, temp_bytes, it, d_bin, d_idx, d_num, n, stream);
    if (e != cudaSuccess) return e;
    gather_values<<<256, 256, 0, stream>>>(d_bin, d_idx, d_num, d_val);
    return cudaGetLastError();
}

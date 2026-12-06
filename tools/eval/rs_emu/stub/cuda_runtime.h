// CPU 模擬用的假 cuda_runtime.h（只給 tools/eval/rs_emu 用；讓 RowStat kernel 原始碼原封不動用 g++ 編、在 CPU 上跑）
#pragma once
#include <atomic>
#include <barrier>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <sstream>
#include <thread>
#include <vector>
#include <algorithm>
#define __global__
#define __device__
#define __forceinline__ inline
#define __shared__ static
#define __restrict__ __restrict
struct dim3 { unsigned x, y, z; dim3(unsigned a = 1, unsigned b = 1, unsigned c = 1) : x(a), y(b), z(c) {} };
static thread_local dim3 blockIdx, threadIdx;
static dim3 blockDim;
static std::barrier<>* g_emu_bar = nullptr;
inline void __syncthreads() { g_emu_bar->arrive_and_wait(); }
inline int atomicAdd(int* p, int v) { return __sync_fetch_and_add(p, v); }
typedef void* cudaStream_t;
typedef void* cudaEvent_t;
typedef int cudaError_t;
enum { cudaSuccess = 0 };
enum cudaMemcpyKind { cudaMemcpyHostToDevice, cudaMemcpyDeviceToHost };
template <class T> inline cudaError_t cudaMalloc(T** p, size_t n) { *p = (T*)std::malloc(n); return 0; }
template <class T> inline cudaError_t cudaMallocHost(T** p, size_t n) { *p = (T*)std::malloc(n); return 0; }
inline cudaError_t cudaFree(void* p) { std::free(p); return 0; }
inline cudaError_t cudaFreeHost(void* p) { std::free(p); return 0; }
inline cudaError_t cudaMemcpyAsync(void* d, const void* s, size_t n, cudaMemcpyKind, cudaStream_t) { std::memcpy(d, s, n); return 0; }
inline cudaError_t cudaMemsetAsync(void* d, int v, size_t n, cudaStream_t) { std::memset(d, v, n); return 0; }
inline cudaError_t cudaStreamSynchronize(cudaStream_t) { return 0; }
inline cudaError_t cudaGetLastError() { return 0; }
inline const char* cudaGetErrorString(cudaError_t) { return "emu"; }
using std::abs;
using std::max;
using std::min;
// 一個 block 內所有執行緒都會走到同樣次數的 __syncthreads（用 shared memory 做加總的 kernel）→ 每個 CUDA 執行緒開一條真的執行緒
template <class F> inline void emu_launch(dim3 g, dim3 b, bool sync, F f)
{
    blockDim = b;
    const long nblk = (long)g.x * g.y * g.z;
    if (!sync) {
#pragma omp parallel for schedule(dynamic, 64)
        for (long bi = 0; bi < nblk; ++bi) {
            blockIdx = dim3((unsigned)(bi % g.x), (unsigned)((bi / g.x) % g.y), (unsigned)(bi / ((long)g.x * g.y)));
            for (unsigned tz = 0; tz < b.z; ++tz) for (unsigned ty = 0; ty < b.y; ++ty) for (unsigned tx = 0; tx < b.x; ++tx) {
                threadIdx = dim3(tx, ty, tz);
                f();
            }
        }
        return;
    }
    const int n = (int)(b.x * b.y * b.z);
    for (long bi = 0; bi < nblk; ++bi) {
        const dim3 blk((unsigned)(bi % g.x), (unsigned)((bi / g.x) % g.y), (unsigned)(bi / ((long)g.x * g.y)));
        std::barrier<> bar(n);
        g_emu_bar = &bar;
        std::vector<std::thread> th;
        for (int t = 0; t < n; ++t)
            th.emplace_back([&, t]() { blockIdx = blk; threadIdx = dim3(t % b.x, (t / b.x) % b.y, t / (b.x * b.y)); f(); });
        for (auto& x : th) x.join();
    }
}

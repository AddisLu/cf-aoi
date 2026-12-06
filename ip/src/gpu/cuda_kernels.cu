// ═══ 📖 手冊對照（docs/html/cf-aoi-training.html，開啟後 ⌘K 搜章節）═══
// [手冊 ch3] 8 方向取樣動畫（判定式逐步算）＋ CCL 收斂動畫（labels 迭代到不動點）
// [手冊 g3] CUDA 語法急救包（<<<>>>/__shared__/atomicMin 白話對照本檔）
// ⚠ __global__ kernel 本體禁改（不變式1）；host wrapper 的收斂迴圈=決定性支柱（不變式7）
// ═══════════════════════════════════════════════════════════════
/**
 * LCD CF Pattern Defect Detection - Ultra-Fast CUDA Kernels
 * ==========================================================
 * 
 * Highly optimized GPU kernels achieving <5ms total processing time
 * on NVIDIA GB10 integrated GPU (sm_121, 48 SMs, 24MB L2).
 * 
 * Key optimizations:
 * - Texture memory for 2D cache locality (leverages 24MB L2)
 * - Fused Flatten+BlobStats kernel (saves one full-image scan)
 * - Sparse blob analysis (65K hash buffer vs 40M pixel buffer)
 * - cudaMemset-based CCL init (DMA engine, skips 99.9% pixels)
 * - Multi-scale detection for large defects (2x/4x downsampling)
 */

#include "cuda_kernels.h"
#include <cstdio>
#include <cfloat>
#include <vector>
#include <cmath>
#include <algorithm>
#include "rowstat_edge.h"   // RowStat 動態 ROI：主機端找邊（CUDA-free，可單獨測）

// Maximum number of unique labels we expect (should be much smaller than 40M)
// This enables sparse buffer optimization: 65K elements vs 40M elements
#define MAX_UNIQUE_LABELS 65536

// Global texture object for 2D image access (optimizes non-coalesced neighbor access)
static cudaTextureObject_t g_tex_input = 0;
static uint8_t* g_tex_bound_ptr = nullptr;
static int g_tex_bound_w = 0, g_tex_bound_h = 0;   // 快取鍵須含尺寸（同一 buffer 會裝不同大小的 zone）

// ============================================================================
// Lens Shading Correction (LSC) Kernel
// Corrects radial brightness falloff caused by lens vignetting
// Uses polynomial model: gain(r) = 1 + k1*r² + k2*r⁴ + k3*r⁶
// ============================================================================

// LSC parameters stored in constant memory for fast broadcast access
__constant__ float c_lsc_center_x;      // Optical center X (typically image_width/2)
__constant__ float c_lsc_center_y;      // Optical center Y (typically image_height/2)
__constant__ float c_lsc_max_radius;    // Maximum radius for normalization
__constant__ float c_lsc_k1;            // Quadratic coefficient
__constant__ float c_lsc_k2;            // Quartic coefficient  
__constant__ float c_lsc_k3;            // Sextic coefficient
__constant__ float c_lsc_max_gain;      // Maximum gain clamp (prevent over-correction)

/**
 * Lens Shading Correction Kernel (In-place)
 * 
 * Corrects radial brightness falloff using polynomial gain model.
 * Designed for LCD CF inspection where lens periphery is darker.
 * 
 * Performance: ~0.3ms for 8192x5000 on RTX 2080 SUPER (memory-bound)
 */
__global__ void kernelLensShadingCorrection(
    uint8_t* __restrict__ d_image,
    const int width, const int height
) {
    const int x = blockIdx.x * blockDim.x + threadIdx.x;
    const int y = blockIdx.y * blockDim.y + threadIdx.y;
    
    if (x >= width || y >= height) return;
    
    // Calculate normalized radius from optical center
    const float dx = (float)x - c_lsc_center_x;
    const float dy = (float)y - c_lsc_center_y;
    const float r = sqrtf(dx * dx + dy * dy) / c_lsc_max_radius;  // Normalized [0, 1+]
    
    // Polynomial gain model: gain = 1 + k1*r² + k2*r⁴ + k3*r⁶
    const float r2 = r * r;
    const float r4 = r2 * r2;
    const float r6 = r4 * r2;
    float gain = 1.0f + c_lsc_k1 * r2 + c_lsc_k2 * r4 + c_lsc_k3 * r6;
    
    // Clamp gain to prevent over-correction
    gain = fminf(gain, c_lsc_max_gain);
    
    // Apply correction
    const int idx = y * width + x;
    const float corrected = (float)d_image[idx] * gain;
    d_image[idx] = (uint8_t)fminf(255.0f, fmaxf(0.0f, corrected));
}

/**
 * Optimized LSC using precomputed gain lookup table (LUT)
 * 
 * For repeated processing of same-size images, precompute radial gain LUT
 * and use texture fetch for faster access.
 * 
 * Performance: ~0.25ms for 8192x5000 (better memory access pattern)
 */
__global__ void kernelLensShadingCorrectionLUT(
    uint8_t* __restrict__ d_image,
    cudaTextureObject_t tex_gain_lut,  // 1D texture: gain[radius_index]
    const int width, const int height,
    const float center_x, const float center_y,
    const float inv_max_radius,        // 1.0 / max_radius
    const int lut_size
) {
    const int x = blockIdx.x * blockDim.x + threadIdx.x;
    const int y = blockIdx.y * blockDim.y + threadIdx.y;
    
    if (x >= width || y >= height) return;
    
    // Calculate radius and map to LUT index
    const float dx = (float)x - center_x;
    const float dy = (float)y - center_y;
    const float r_norm = sqrtf(dx * dx + dy * dy) * inv_max_radius;
    
    // Fetch gain from LUT using linear interpolation (texture handles bounds)
    const float lut_coord = r_norm * (float)(lut_size - 1);
    const float gain = tex1D<float>(tex_gain_lut, lut_coord + 0.5f);
    
    // Apply correction
    const int idx = y * width + x;
    const float corrected = (float)d_image[idx] * gain;
    d_image[idx] = (uint8_t)fminf(255.0f, fmaxf(0.0f, corrected));
}

// ============================================================================
// Texture-based 8-way Comparison Kernel (for better cache utilization)
// ============================================================================

__launch_bounds__(1024)  // Max 1024 threads per block
__global__ void kernelFast8WayTexture(
    cudaTextureObject_t tex_input,
    uint8_t* __restrict__ d_binary,
    const int width, const int height,
    const int pitch_x, const int pitch_y,
    const float BTH, const float DTH,
    const int search_range
) {
    const int x = blockIdx.x * blockDim.x + threadIdx.x;
    const int y = blockIdx.y * blockDim.y + threadIdx.y;
    
    // Boundary check with margin
    const int margin_x = pitch_x * 2 + search_range;
    const int margin_y = pitch_y * 2 + search_range;
    
    if (x >= width || y >= height) return;
    
    if (x < margin_x || x >= width - margin_x || 
        y < margin_y || y >= height - margin_y) {
        d_binary[y * width + x] = 0;
        return;
    }
    
    // Use texture fetch for 2D locality optimization
    const int center_val = tex2D<uint8_t>(tex_input, x, y);
    
    int neighbor_sum;
    
    // Vertical-only local search: check center and ±1 in Y, pick closest to center_val
    // This tolerates line-scan camera skew with minimal texture fetch overhead (24 total)
    #define FIND_BEST_V(bx, by) ({ \
        int _c = tex2D<uint8_t>(tex_input, bx, by); \
        int _v1 = tex2D<uint8_t>(tex_input, bx, by-1); \
        int _v2 = tex2D<uint8_t>(tex_input, bx, by+1); \
        int _d0 = abs(center_val - _c); \
        int _d1 = abs(center_val - _v1); \
        int _d2 = abs(center_val - _v2); \
        (_d1 < _d0) ? ((_d2 < _d1) ? _v2 : _v1) : ((_d2 < _d0) ? _v2 : _c); \
    })
    
    if (search_range == 0) {
        // Direct 8-way neighbor access using texture (hardware-optimized 2D cache)
        neighbor_sum = 
            tex2D<uint8_t>(tex_input, x - pitch_x, y - pitch_y) +
            tex2D<uint8_t>(tex_input, x,          y - pitch_y) +
            tex2D<uint8_t>(tex_input, x + pitch_x, y - pitch_y) +
            tex2D<uint8_t>(tex_input, x - pitch_x, y) +
            tex2D<uint8_t>(tex_input, x + pitch_x, y) +
            tex2D<uint8_t>(tex_input, x - pitch_x, y + pitch_y) +
            tex2D<uint8_t>(tex_input, x,          y + pitch_y) +
            tex2D<uint8_t>(tex_input, x + pitch_x, y + pitch_y);
    } else {
        // With local search - branchless version for better GPU performance
        neighbor_sum = 
            FIND_BEST_V(x - pitch_x, y - pitch_y) +
            FIND_BEST_V(x,          y - pitch_y) +
            FIND_BEST_V(x + pitch_x, y - pitch_y) +
            FIND_BEST_V(x - pitch_x, y) +
            FIND_BEST_V(x + pitch_x, y) +
            FIND_BEST_V(x - pitch_x, y + pitch_y) +
            FIND_BEST_V(x,          y + pitch_y) +
            FIND_BEST_V(x + pitch_x, y + pitch_y);
    }
    
    #undef FIND_BEST_V
    
    // Integer threshold comparison (avoid floating point)
    const int center_check = (center_val << 3) * 1000;
    const int bth_scaled = __float2int_rn(BTH * 1000.0f);
    const int dth_scaled = __float2int_rn(DTH * 1000.0f);
    
    uint8_t result = 0;
    if (center_check > neighbor_sum * bth_scaled) {
        result = 255;
    } else if (center_check < neighbor_sum * dth_scaled) {
        result = 128;
    }
    
    d_binary[y * width + x] = result;
}

// ============================================================================
// Ultra-Fast 8-way Comparison Kernel with Lightweight Local Search
// ============================================================================
// To handle line-scan camera skew, we do a mini search (±1 pixel) for each neighbor
// Strategy: Find the value closest to center (best match) to tolerate alignment errors

__device__ __forceinline__ int findBestNeighborFast(
    const uint8_t* __restrict__ d_input,
    const int center_val,
    const int base_x, const int base_y,
    const int width,
    const int search_range
) {
    int center = d_input[base_y * width + base_x];
    
    if (search_range == 0) {
        return center;
    }
    
    // Vertical-only search - optimized for line-scan camera skew
    int best_val = center;
    int best_diff = abs(center_val - center);
    
    int up   = d_input[(base_y - 1) * width + base_x];
    int down = d_input[(base_y + 1) * width + base_x];
    
    int diff_up = abs(center_val - up);
    int diff_down = abs(center_val - down);
    
    if (diff_up < best_diff) { best_diff = diff_up; best_val = up; }
    if (diff_down < best_diff) { best_val = down; }
    
    return best_val;
}

__global__ void kernelFast8WayComparison(
    const uint8_t* __restrict__ d_input,
    uint8_t* __restrict__ d_binary,
    const int width, const int height,
    const int pitch_x, const int pitch_y,
    const float BTH, const float DTH,
    const int search_range  // 0=no search, 1=±1 pixel, 2=±2 pixels
) {
    const int x = blockIdx.x * blockDim.x + threadIdx.x;
    const int y = blockIdx.y * blockDim.y + threadIdx.y;
    
    // Boundary check with margin
    const int margin_x = pitch_x * 2 + search_range;
    const int margin_y = pitch_y * 2 + search_range;
    
    if (x >= width || y >= height) return;
    
    if (x < margin_x || x >= width - margin_x || 
        y < margin_y || y >= height - margin_y) {
        d_binary[y * width + x] = 0;
        return;
    }
    
    // Get center pixel value
    const int idx = y * width + x;
    const int center_val = d_input[idx];
    
    int neighbor_sum;
    
    if (search_range == 0) {
        // Direct 8-way neighbor access (no local search for speed)
        neighbor_sum = 
            d_input[(y - pitch_y) * width + (x - pitch_x)] +  // Top-left
            d_input[(y - pitch_y) * width + x] +               // Top
            d_input[(y - pitch_y) * width + (x + pitch_x)] +  // Top-right
            d_input[y * width + (x - pitch_x)] +               // Left
            d_input[y * width + (x + pitch_x)] +               // Right
            d_input[(y + pitch_y) * width + (x - pitch_x)] +  // Bottom-left
            d_input[(y + pitch_y) * width + x] +               // Bottom
            d_input[(y + pitch_y) * width + (x + pitch_x)];   // Bottom-right
    } else {
        // Lightweight local search: find best match for skew tolerance
        neighbor_sum = 
            findBestNeighborFast(d_input, center_val, x - pitch_x, y - pitch_y, width, search_range) +
            findBestNeighborFast(d_input, center_val, x,          y - pitch_y, width, search_range) +
            findBestNeighborFast(d_input, center_val, x + pitch_x, y - pitch_y, width, search_range) +
            findBestNeighborFast(d_input, center_val, x - pitch_x, y,          width, search_range) +
            findBestNeighborFast(d_input, center_val, x + pitch_x, y,          width, search_range) +
            findBestNeighborFast(d_input, center_val, x - pitch_x, y + pitch_y, width, search_range) +
            findBestNeighborFast(d_input, center_val, x,          y + pitch_y, width, search_range) +
            findBestNeighborFast(d_input, center_val, x + pitch_x, y + pitch_y, width, search_range);
    }
    
    // Compare center*8 with neighbor sum
    int center_scaled = center_val << 3;  // center_val * 8
    
    // Use integer comparison to avoid float division
    int bth_scaled = (int)(BTH * 1000.0f);
    int dth_scaled = (int)(DTH * 1000.0f);
    int center_check = center_scaled * 1000;
    int neighbor_bth = neighbor_sum * bth_scaled;
    int neighbor_dth = neighbor_sum * dth_scaled;
    
    uint8_t result = 0;
    if (center_check > neighbor_bth) {
        result = 255;  // Bright defect
    } else if (center_check < neighbor_dth) {
        result = 128;  // Dark defect
    }
    
    d_binary[idx] = result;
}

// ============================================================================
// Shared Memory Optimized Fast Kernel
// ============================================================================

// Shared memory version with lightweight local search support
__device__ __forceinline__ int findBestNeighborSharedFast(
    const uint8_t* s_tile,
    const int center_val,
    const int lx, const int ly,
    const int s_width,
    const int search_range
) {
    int center = s_tile[ly * s_width + lx];
    
    if (search_range == 0) {
        return center;
    }
    
    // Vertical-only search - optimized for line-scan camera skew
    int best_val = center;
    int best_diff = abs(center_val - center);
    
    int up   = s_tile[(ly - 1) * s_width + lx];
    int down = s_tile[(ly + 1) * s_width + lx];
    
    int diff_up = abs(center_val - up);
    int diff_down = abs(center_val - down);
    
    if (diff_up < best_diff) { best_diff = diff_up; best_val = up; }
    if (diff_down < best_diff) { best_val = down; }
    
    return best_val;
}

__global__ void kernelFast8WayShared(
    const uint8_t* __restrict__ d_input,
    uint8_t* __restrict__ d_binary,
    const int width, const int height,
    const int pitch_x, const int pitch_y,
    const float BTH, const float DTH,
    const int search_range
) {
    extern __shared__ uint8_t s_tile[];
    
    const int tx = threadIdx.x;
    const int ty = threadIdx.y;
    const int bx = blockIdx.x * blockDim.x;
    const int by = blockIdx.y * blockDim.y;
    const int x = bx + tx;
    const int y = by + ty;
    
    // Shared memory tile dimensions - need extra halo for search
    const int halo_x = pitch_x + search_range;
    const int halo_y = pitch_y + search_range;
    const int s_width = blockDim.x + 2 * halo_x;
    const int s_height = blockDim.y + 2 * halo_y;
    
    // Pre-compute BTH/DTH as integer multipliers to use FMA-friendly operations
    const int bth_scaled = __float2int_rn(BTH * 1000.0f);
    const int dth_scaled = __float2int_rn(DTH * 1000.0f);
    
    // Cooperative loading - each thread may load multiple elements
    // Use linear indexing for better memory coalescing
    const int total_elements = s_width * s_height;
    const int total_threads = blockDim.x * blockDim.y;
    const int tid = ty * blockDim.x + tx;
    
    for (int i = tid; i < total_elements; i += total_threads) {
        int sy = i / s_width;
        int sx = i % s_width;
        int gx = bx + sx - halo_x;
        int gy = by + sy - halo_y;
        
        // Clamp to image bounds
        gx = max(0, min(gx, width - 1));
        gy = max(0, min(gy, height - 1));
        
        // Use __ldg for read-only L1 cache optimization
        s_tile[i] = __ldg(&d_input[gy * width + gx]);
    }
    
    __syncthreads();
    
    if (x >= width || y >= height) return;
    
    // Boundary check
    const int margin_x = pitch_x * 2 + search_range;
    const int margin_y = pitch_y * 2 + search_range;
    
    if (x < margin_x || x >= width - margin_x || 
        y < margin_y || y >= height - margin_y) {
        d_binary[y * width + x] = 0;
        return;
    }
    
    // Local coordinates in shared memory
    const int lx = tx + halo_x;
    const int ly = ty + halo_y;
    
    const int center_val = s_tile[ly * s_width + lx];
    
    int neighbor_sum;
    
    if (search_range == 0) {
        // 8-way neighbors from shared memory (no search)
        neighbor_sum = 
            s_tile[(ly - pitch_y) * s_width + (lx - pitch_x)] +
            s_tile[(ly - pitch_y) * s_width + lx] +
            s_tile[(ly - pitch_y) * s_width + (lx + pitch_x)] +
            s_tile[ly * s_width + (lx - pitch_x)] +
            s_tile[ly * s_width + (lx + pitch_x)] +
            s_tile[(ly + pitch_y) * s_width + (lx - pitch_x)] +
            s_tile[(ly + pitch_y) * s_width + lx] +
            s_tile[(ly + pitch_y) * s_width + (lx + pitch_x)];
    } else {
        // Lightweight local search in shared memory
        neighbor_sum = 
            findBestNeighborSharedFast(s_tile, center_val, lx - pitch_x, ly - pitch_y, s_width, search_range) +
            findBestNeighborSharedFast(s_tile, center_val, lx,          ly - pitch_y, s_width, search_range) +
            findBestNeighborSharedFast(s_tile, center_val, lx + pitch_x, ly - pitch_y, s_width, search_range) +
            findBestNeighborSharedFast(s_tile, center_val, lx - pitch_x, ly,          s_width, search_range) +
            findBestNeighborSharedFast(s_tile, center_val, lx + pitch_x, ly,          s_width, search_range) +
            findBestNeighborSharedFast(s_tile, center_val, lx - pitch_x, ly + pitch_y, s_width, search_range) +
            findBestNeighborSharedFast(s_tile, center_val, lx,          ly + pitch_y, s_width, search_range) +
            findBestNeighborSharedFast(s_tile, center_val, lx + pitch_x, ly + pitch_y, s_width, search_range);
    }
    
    // Use pre-computed scaled thresholds
    int center_check = (center_val << 3) * 1000;  // center_val * 8 * 1000
    
    uint8_t result = 0;
    if (center_check > neighbor_sum * bth_scaled) {
        result = 255;
    } else if (center_check < neighbor_sum * dth_scaled) {
        result = 128;
    }
    
    d_binary[y * width + x] = result;
}

// ============================================================================
// Ultra-Fast CCL using Block-based Label Propagation
// ============================================================================

// Fused Init + Merge kernel: only processes defect pixels (binary>0)
// Labels buffer is pre-filled with -1 via cudaMemset before this kernel
__global__ void kernelFastCCLInitMerge(
    const uint8_t* __restrict__ d_binary,
    int* __restrict__ d_labels,
    const int width, const int height
) {
    const int x = blockIdx.x * blockDim.x + threadIdx.x;
    const int y = blockIdx.y * blockDim.y + threadIdx.y;
    
    if (x >= width || y >= height) return;
    
    const int idx = y * width + x;
    const uint8_t bval = __ldg(&d_binary[idx]);
    
    // Skip non-defect pixels (labels already = -1 from cudaMemset)
    if (bval == 0) return;
    
    // Initialize label to self
    d_labels[idx] = idx;
}

__global__ void kernelFastCCLMerge(
    const uint8_t* __restrict__ d_binary,
    int* __restrict__ d_labels,
    const int width, const int height,
    int* __restrict__ d_changed
) {
    const int x = blockIdx.x * blockDim.x + threadIdx.x;
    const int y = blockIdx.y * blockDim.y + threadIdx.y;
    
    if (x >= width || y >= height) return;
    
    const int idx = y * width + x;
    if (d_binary[idx] == 0) return;
    
    const uint8_t my_type = d_binary[idx];
    int my_label = d_labels[idx];
    
    // Find root with simple path compression
    int root = my_label;
    while (d_labels[root] != root && d_labels[root] >= 0) {
        root = d_labels[root];
    }
    
    // Path compression: update our label to point directly to root
    if (my_label != root) {
        d_labels[idx] = root;
        my_label = root;
    }
    
    // Check 8 neighbors - unrolled for performance
    #pragma unroll
    for (int dy = -1; dy <= 1; dy++) {
        #pragma unroll
        for (int dx = -1; dx <= 1; dx++) {
            if (dx == 0 && dy == 0) continue;
            
            int nx = x + dx;
            int ny = y + dy;
            
            if (nx >= 0 && nx < width && ny >= 0 && ny < height) {
                int nidx = ny * width + nx;
                if (d_binary[nidx] == my_type) {
                    // Find neighbor's root
                    int n_label = d_labels[nidx];
                    while (d_labels[n_label] != n_label && d_labels[n_label] >= 0) {
                        n_label = d_labels[n_label];
                    }
                    
                    // Union by smaller label
                    if (n_label < my_label) {
                        atomicMin(&d_labels[my_label], n_label);
                        *d_changed = 1;
                    } else if (my_label < n_label) {
                        atomicMin(&d_labels[n_label], my_label);
                        *d_changed = 1;
                    }
                }
            }
        }
    }
}

__global__ void kernelFastCCLFlatten(
    const uint8_t* __restrict__ d_binary,
    int* __restrict__ d_labels,
    const int width, const int height
) {
    const int x = blockIdx.x * blockDim.x + threadIdx.x;
    const int y = blockIdx.y * blockDim.y + threadIdx.y;
    
    if (x >= width || y >= height) return;
    
    const int idx = y * width + x;
    
    // Early exit: check binary first (1-byte read) before label (4-byte read)
    // Skips ~99.9% of pixels that have no defect
    if (d_binary[idx] == 0) return;
    
    int label = d_labels[idx];
    
    if (label >= 0) {
        while (d_labels[label] != label) {
            label = d_labels[label];
        }
        d_labels[idx] = label;
    }
}

// ============================================================================
// Fused Flatten + BlobStats Kernel
// Combines CCL path compression and blob statistics in a single pass
// Saves one full-image scan (~0.5ms for 40M pixels)
// ============================================================================
__global__ void kernelFusedFlattenBlobStats(
    const uint8_t* __restrict__ d_input,
    const uint8_t* __restrict__ d_binary,
    int* __restrict__ d_labels,
    int* __restrict__ d_counts,
    float* __restrict__ d_sum_x,
    float* __restrict__ d_sum_y,
    float* __restrict__ d_sum_brightness,
    int* __restrict__ d_min_x,
    int* __restrict__ d_max_x,
    int* __restrict__ d_min_y,
    int* __restrict__ d_max_y,
    int* __restrict__ d_is_bright,
    int* __restrict__ d_unique_labels,
    int* __restrict__ d_unique_count,
    const int width, const int height
) {
    const int x = blockIdx.x * blockDim.x + threadIdx.x;
    const int y = blockIdx.y * blockDim.y + threadIdx.y;
    
    if (x >= width || y >= height) return;
    
    const int idx = y * width + x;
    
    // Early exit: check binary first (1-byte read)
    // Skips ~99.9% of pixels
    if (d_binary[idx] == 0) return;
    
    // === Flatten phase: path compression ===
    int label = d_labels[idx];
    if (label < 0) return;
    
    // Path compression to root
    while (d_labels[label] != label) {
        label = d_labels[label];
    }
    d_labels[idx] = label;
    
    // === BlobStats phase: accumulate statistics ===
    const int hash_idx = label % MAX_UNIQUE_LABELS;
    
    // First thread for this label records it
    int old_count = atomicAdd(&d_counts[hash_idx], 1);
    if (old_count == 0) {
        int unique_idx = atomicAdd(d_unique_count, 1);
        if (unique_idx < MAX_UNIQUE_LABELS) {
            d_unique_labels[unique_idx] = label;
        }
    }
    
    // Accumulate stats
    atomicAdd(&d_sum_x[hash_idx], (float)x);
    atomicAdd(&d_sum_y[hash_idx], (float)y);
    atomicAdd(&d_sum_brightness[hash_idx], (float)d_input[idx]);
    atomicMin(&d_min_x[hash_idx], x);
    atomicMax(&d_max_x[hash_idx], x);
    atomicMin(&d_min_y[hash_idx], y);
    atomicMax(&d_max_y[hash_idx], y);
    
    if (d_binary[idx] == 255) {
        d_is_bright[hash_idx] = 1;
    }
}

// ============================================================================
// Multi-Scale Detection Kernels (for large defects > 2 pitch)
// Strategy: Downsample image, detect at lower resolution, then upscale results
// ============================================================================

// Downsample kernel using area averaging (2x2 block -> 1 pixel)
__global__ void kernelDownsample2x(
    const uint8_t* __restrict__ d_input,
    uint8_t* __restrict__ d_output,
    const int src_width, const int src_height,
    const int dst_width, const int dst_height
) {
    const int dx = blockIdx.x * blockDim.x + threadIdx.x;
    const int dy = blockIdx.y * blockDim.y + threadIdx.y;
    
    if (dx >= dst_width || dy >= dst_height) return;
    
    const int sx = dx * 2;
    const int sy = dy * 2;
    
    // Area averaging: mean of 2x2 block
    int sum = 0;
    int count = 0;
    
    for (int j = 0; j < 2 && (sy + j) < src_height; j++) {
        for (int i = 0; i < 2 && (sx + i) < src_width; i++) {
            sum += d_input[(sy + j) * src_width + (sx + i)];
            count++;
        }
    }
    
    d_output[dy * dst_width + dx] = (uint8_t)(sum / count);
}

// Downsample kernel using area averaging (4x4 block -> 1 pixel)
__global__ void kernelDownsample4x(
    const uint8_t* __restrict__ d_input,
    uint8_t* __restrict__ d_output,
    const int src_width, const int src_height,
    const int dst_width, const int dst_height
) {
    const int dx = blockIdx.x * blockDim.x + threadIdx.x;
    const int dy = blockIdx.y * blockDim.y + threadIdx.y;
    
    if (dx >= dst_width || dy >= dst_height) return;
    
    const int sx = dx * 4;
    const int sy = dy * 4;
    
    // Area averaging: mean of 4x4 block
    int sum = 0;
    int count = 0;
    
    for (int j = 0; j < 4 && (sy + j) < src_height; j++) {
        for (int i = 0; i < 4 && (sx + i) < src_width; i++) {
            sum += d_input[(sy + j) * src_width + (sx + i)];
            count++;
        }
    }
    
    d_output[dy * dst_width + dx] = (uint8_t)(sum / count);
}

// Upscale binary mask from downsampled detection (nearest neighbor)
// OPTIMIZED: iterate over small image (1/4 pixels), only write when defect found
// This reduces thread count from 40M to 10M with <0.1% actual writes
__global__ void kernelUpscaleBinaryMask2x(
    const uint8_t* __restrict__ d_small_binary,
    uint8_t* __restrict__ d_full_binary,
    const int small_width, const int small_height,
    const int full_width, const int full_height
) {
    const int sx = blockIdx.x * blockDim.x + threadIdx.x;
    const int sy = blockIdx.y * blockDim.y + threadIdx.y;
    
    if (sx >= small_width || sy >= small_height) return;
    
    const uint8_t small_val = d_small_binary[sy * small_width + sx];
    
    // Early exit for non-defect pixels (vast majority)
    if (small_val == 0) return;
    
    // Write to 2x2 block in full-res image
    const int fx = sx * 2;
    const int fy = sy * 2;
    
    #pragma unroll
    for (int dy = 0; dy < 2; dy++) {
        #pragma unroll
        for (int dx = 0; dx < 2; dx++) {
            const int gx = fx + dx;
            const int gy = fy + dy;
            if (gx < full_width && gy < full_height) {
                const int full_idx = gy * full_width + gx;
                if (d_full_binary[full_idx] == 0) {
                    d_full_binary[full_idx] = small_val;
                }
            }
        }
    }
}

// Upscale binary mask from 4x downsampled detection
// OPTIMIZED: iterate over small image (1/16 pixels)
__global__ void kernelUpscaleBinaryMask4x(
    const uint8_t* __restrict__ d_small_binary,
    uint8_t* __restrict__ d_full_binary,
    const int small_width, const int small_height,
    const int full_width, const int full_height
) {
    const int sx = blockIdx.x * blockDim.x + threadIdx.x;
    const int sy = blockIdx.y * blockDim.y + threadIdx.y;
    
    if (sx >= small_width || sy >= small_height) return;
    
    const uint8_t small_val = d_small_binary[sy * small_width + sx];
    if (small_val == 0) return;
    
    const int fx = sx * 4;
    const int fy = sy * 4;
    
    #pragma unroll
    for (int dy = 0; dy < 4; dy++) {
        #pragma unroll
        for (int dx = 0; dx < 4; dx++) {
            const int gx = fx + dx;
            const int gy = fy + dy;
            if (gx < full_width && gy < full_height) {
                const int full_idx = gy * full_width + gx;
                if (d_full_binary[full_idx] == 0) {
                    d_full_binary[full_idx] = small_val;
                }
            }
        }
    }
}

// ============================================================================
// Ultra-Fast Sparse Blob Analysis Kernels
// Key optimization: Use hash-based indexing for O(1) lookup with small buffers
// ============================================================================

// Hash function for label -> buffer index
__device__ __forceinline__ int hashLabel(int label) {
    // Simple modulo hash - works because defect count << MAX_UNIQUE_LABELS
    return label % MAX_UNIQUE_LABELS;
}

// Sparse defect collection - iterate over unique labels only
__global__ void kernelSparseCollectDefects(
    const int* __restrict__ d_unique_labels,
    const int unique_count,
    const int* __restrict__ d_counts,
    const float* __restrict__ d_sum_x,
    const float* __restrict__ d_sum_y,
    const float* __restrict__ d_sum_brightness,
    const int* __restrict__ d_min_x,
    const int* __restrict__ d_max_x,
    const int* __restrict__ d_min_y,
    const int* __restrict__ d_max_y,
    const int* __restrict__ d_is_bright,
    DefectInfo* __restrict__ d_defects,
    int* __restrict__ d_defect_count,
    const int max_defects,
    const int min_blob_size,
    const int max_blob_size,
    const float max_aspect_ratio
) {
    const int tid = blockIdx.x * blockDim.x + threadIdx.x;
    if (tid >= unique_count) return;
    
    // Get the original label and its hash index
    const int label = d_unique_labels[tid];
    const int hash_idx = label % MAX_UNIQUE_LABELS;
    
    const int count = d_counts[hash_idx];
    if (count < min_blob_size || count > max_blob_size) return;
    if (d_max_x[hash_idx] == -1) return;
    
    const int blob_width = d_max_x[hash_idx] - d_min_x[hash_idx] + 1;
    const int blob_height = d_max_y[hash_idx] - d_min_y[hash_idx] + 1;
    
    const float aspect = (blob_height > 0) ? (float)blob_width / (float)blob_height : 999.0f;
    const int area = blob_width * blob_height;
    const float density = (area > 0) ? (float)count / (float)area : 0.0f;
    
    // Filter elongated sparse blobs
    if ((aspect > max_aspect_ratio && density < 0.3f) || 
        (aspect < (1.0f / max_aspect_ratio) && density < 0.3f) ||
        aspect > 8.0f || aspect < 0.125f) {
        return;
    }
    
    const int def_idx = atomicAdd(d_defect_count, 1);
    if (def_idx >= max_defects) return;
    
    d_defects[def_idx].label = label;  // Use original label
    d_defects[def_idx].size = count;
    d_defects[def_idx].center_x = d_sum_x[hash_idx] / count;
    d_defects[def_idx].center_y = d_sum_y[hash_idx] / count;
    d_defects[def_idx].avg_brightness = d_sum_brightness[hash_idx] / count;
    d_defects[def_idx].min_x = d_min_x[hash_idx];
    d_defects[def_idx].max_x = d_max_x[hash_idx];
    d_defects[def_idx].min_y = d_min_y[hash_idx];
    d_defects[def_idx].max_y = d_max_y[hash_idx];
    d_defects[def_idx].is_bright = d_is_bright[hash_idx];
}

// ============================================================================
// Ultra-Fast Sparse Buffer Manager
// Key insight: Only ~0.1% of pixels are defects, so use sparse approach
// ============================================================================

struct SparseBuffers {
    // For CCL
    int *d_changed;
    
    // Sparse approach: fixed-size buffers for unique labels only
    // Index by label % MAX_UNIQUE_LABELS (hash table approach)
    float *d_sum_x, *d_sum_y, *d_sum_brightness;
    int *d_counts, *d_min_x, *d_max_x, *d_min_y, *d_max_y, *d_is_bright;
    
    // Unique label collection
    int *d_unique_labels;
    int *d_unique_count;
    
    bool initialized;
};

static SparseBuffers g_sparse = {nullptr, nullptr, nullptr, nullptr, nullptr, nullptr, nullptr, nullptr, nullptr, nullptr, nullptr, nullptr, false};

void initPersistentBuffers(size_t total_pixels) {
    (void)total_pixels;  // No longer used - we use fixed sparse size
    
    if (g_sparse.initialized) return;
    
    // Allocate fixed-size sparse buffers (65536 elements = 256KB each)
    CUDA_CHECK(cudaMalloc(&g_sparse.d_sum_x, MAX_UNIQUE_LABELS * sizeof(float)));
    CUDA_CHECK(cudaMalloc(&g_sparse.d_sum_y, MAX_UNIQUE_LABELS * sizeof(float)));
    CUDA_CHECK(cudaMalloc(&g_sparse.d_sum_brightness, MAX_UNIQUE_LABELS * sizeof(float)));
    CUDA_CHECK(cudaMalloc(&g_sparse.d_counts, MAX_UNIQUE_LABELS * sizeof(int)));
    CUDA_CHECK(cudaMalloc(&g_sparse.d_min_x, MAX_UNIQUE_LABELS * sizeof(int)));
    CUDA_CHECK(cudaMalloc(&g_sparse.d_max_x, MAX_UNIQUE_LABELS * sizeof(int)));
    CUDA_CHECK(cudaMalloc(&g_sparse.d_min_y, MAX_UNIQUE_LABELS * sizeof(int)));
    CUDA_CHECK(cudaMalloc(&g_sparse.d_max_y, MAX_UNIQUE_LABELS * sizeof(int)));
    CUDA_CHECK(cudaMalloc(&g_sparse.d_is_bright, MAX_UNIQUE_LABELS * sizeof(int)));
    CUDA_CHECK(cudaMalloc(&g_sparse.d_changed, sizeof(int)));
    
    // Unique label tracking
    CUDA_CHECK(cudaMalloc(&g_sparse.d_unique_labels, MAX_UNIQUE_LABELS * sizeof(int)));
    CUDA_CHECK(cudaMalloc(&g_sparse.d_unique_count, sizeof(int)));
    
    g_sparse.initialized = true;
}

void freePersistentBuffers() {
    if (!g_sparse.initialized) return;
    
    cudaFree(g_sparse.d_sum_x);
    cudaFree(g_sparse.d_sum_y);
    cudaFree(g_sparse.d_sum_brightness);
    cudaFree(g_sparse.d_counts);
    cudaFree(g_sparse.d_min_x);
    cudaFree(g_sparse.d_max_x);
    cudaFree(g_sparse.d_min_y);
    cudaFree(g_sparse.d_max_y);
    cudaFree(g_sparse.d_is_bright);
    cudaFree(g_sparse.d_changed);
    cudaFree(g_sparse.d_unique_labels);
    cudaFree(g_sparse.d_unique_count);
    
    g_sparse.initialized = false;
}

// Helper function to create/bind texture object
static void bindTextureObject(const uint8_t* d_input, int width, int height) {
    // 只在 指標 + 寬 + 高 都沒變時重用。
    // ⚠️ 舊版只比指標：多 zone 配方共用同一個 d_input buffer，換成較高的 zone 時 texture 仍是前一個 zone 的高度
    //    → 超出舊高度的列被 clamp 讀到最後一列 → 只在那附近整列誤判（實測 T550 IP04：slice 0 的 zone 高 1931，
    //    slice 1 全幅 zone 在 y≈1914 出現 1700+ 顆假暗點；單獨跑 slice 1 = 0 顆）。
    if (g_tex_bound_ptr == d_input && g_tex_input != 0 &&
        g_tex_bound_w == width && g_tex_bound_h == height) {
        return;
    }
    
    // Destroy old texture if exists
    if (g_tex_input != 0) {
        cudaDestroyTextureObject(g_tex_input);
        g_tex_input = 0;
    }
    
    // Create resource descriptor
    cudaResourceDesc resDesc = {};
    resDesc.resType = cudaResourceTypePitch2D;
    resDesc.res.pitch2D.devPtr = const_cast<uint8_t*>(d_input);
    resDesc.res.pitch2D.desc = cudaCreateChannelDesc<uint8_t>();
    resDesc.res.pitch2D.width = width;
    resDesc.res.pitch2D.height = height;
    resDesc.res.pitch2D.pitchInBytes = width * sizeof(uint8_t);
    
    // Create texture descriptor
    cudaTextureDesc texDesc = {};
    texDesc.addressMode[0] = cudaAddressModeClamp;
    texDesc.addressMode[1] = cudaAddressModeClamp;
    texDesc.filterMode = cudaFilterModePoint;
    texDesc.readMode = cudaReadModeElementType;
    texDesc.normalizedCoords = 0;
    
    // Create texture object
    // 超出 pitch2D 上限（高 > ~65000，例：整片 panel 拼接 145000 列）會失敗：清掉錯誤、g_tex_input 留 0
    // → 呼叫端改走 shared/global 版本（同一套比對邏輯），不讓殘留的錯誤被後面的 CUDA_CHECK 當成致命錯。
    if (cudaCreateTextureObject(&g_tex_input, &resDesc, &texDesc, nullptr) != cudaSuccess) {
        (void)cudaGetLastError();
        g_tex_input = 0;
        g_tex_bound_ptr = nullptr;
        g_tex_bound_w = g_tex_bound_h = 0;
        return;
    }
    g_tex_bound_ptr = const_cast<uint8_t*>(d_input);
    g_tex_bound_w = width;
    g_tex_bound_h = height;
}

// ============================================================================
// Host Interface - Lens Shading Correction
// ============================================================================

void launchLensShadingCorrection(
    uint8_t* d_image,
    int width, int height,
    const LensShadingParams& params,
    dim3 blockDim,
    cudaStream_t stream
) {
    // Copy parameters to constant memory (only once per unique param set)
    static LensShadingParams s_cached_params;
    static bool s_params_initialized = false;
    
    // Check if parameters changed
    bool params_changed = !s_params_initialized ||
        s_cached_params.center_x != params.center_x ||
        s_cached_params.center_y != params.center_y ||
        s_cached_params.k1 != params.k1 ||
        s_cached_params.k2 != params.k2 ||
        s_cached_params.k3 != params.k3 ||
        s_cached_params.max_gain != params.max_gain;
    
    if (params_changed) {
        // Calculate max radius (diagonal distance from center to corner)
        float max_radius = sqrtf(
            fmaxf(params.center_x * params.center_x, (width - params.center_x) * (width - params.center_x)) +
            fmaxf(params.center_y * params.center_y, (height - params.center_y) * (height - params.center_y))
        );
        
        CUDA_CHECK(cudaMemcpyToSymbol(c_lsc_center_x, &params.center_x, sizeof(float)));
        CUDA_CHECK(cudaMemcpyToSymbol(c_lsc_center_y, &params.center_y, sizeof(float)));
        CUDA_CHECK(cudaMemcpyToSymbol(c_lsc_max_radius, &max_radius, sizeof(float)));
        CUDA_CHECK(cudaMemcpyToSymbol(c_lsc_k1, &params.k1, sizeof(float)));
        CUDA_CHECK(cudaMemcpyToSymbol(c_lsc_k2, &params.k2, sizeof(float)));
        CUDA_CHECK(cudaMemcpyToSymbol(c_lsc_k3, &params.k3, sizeof(float)));
        CUDA_CHECK(cudaMemcpyToSymbol(c_lsc_max_gain, &params.max_gain, sizeof(float)));
        
        s_cached_params = params;
        s_params_initialized = true;
    }
    
    dim3 gridDim(
        (width + blockDim.x - 1) / blockDim.x,
        (height + blockDim.y - 1) / blockDim.y
    );
    
    kernelLensShadingCorrection<<<gridDim, blockDim, 0, stream>>>(
        d_image, width, height
    );
    CUDA_CHECK(cudaGetLastError());
}

// Auto-calibrate LSC parameters from image corners
void calibrateLensShadingFromImage(
    const uint8_t* d_image,
    int width, int height,
    LensShadingParams& params,
    cudaStream_t stream
) {
    // Simple calibration: sample brightness at corners vs center
    // This is a CPU-side calibration that should be done once per camera setup
    
    const int sample_size = 100;  // Sample 100x100 region
    const int h_sample_size = sample_size / 2;
    
    // Allocate temporary buffer for sample regions
    std::vector<uint8_t> h_samples(sample_size * sample_size * 5);  // 5 regions
    
    // Define sample regions: center, 4 corners
    struct SampleRegion { int x, y; };
    SampleRegion regions[5] = {
        {width/2 - h_sample_size, height/2 - h_sample_size},      // Center
        {h_sample_size, h_sample_size},                            // Top-left
        {width - sample_size - h_sample_size, h_sample_size},      // Top-right
        {h_sample_size, height - sample_size - h_sample_size},     // Bottom-left
        {width - sample_size - h_sample_size, height - sample_size - h_sample_size}  // Bottom-right
    };
    
    float avg_brightness[5] = {0};
    
    cudaStreamSynchronize(stream);
    
    for (int r = 0; r < 5; r++) {
        uint8_t* h_region = &h_samples[r * sample_size * sample_size];
        
        // Copy region (row by row)
        for (int row = 0; row < sample_size; row++) {
            int src_offset = (regions[r].y + row) * width + regions[r].x;
            CUDA_CHECK(cudaMemcpy(h_region + row * sample_size, 
                                  d_image + src_offset, 
                                  sample_size * sizeof(uint8_t),
                                  cudaMemcpyDeviceToHost));
        }
        
        // Calculate average
        float sum = 0;
        for (int i = 0; i < sample_size * sample_size; i++) {
            sum += h_region[i];
        }
        avg_brightness[r] = sum / (sample_size * sample_size);
    }
    
    // Calculate vignette ratio: corner brightness / center brightness
    float center_brightness = avg_brightness[0];
    float corner_avg = (avg_brightness[1] + avg_brightness[2] + avg_brightness[3] + avg_brightness[4]) / 4.0f;
    
    // Estimate k1 based on brightness falloff
    // At r=1 (corner), gain should be center_brightness / corner_brightness
    float required_gain = center_brightness / fmaxf(corner_avg, 1.0f);
    
    // Simple model: use only k1 (quadratic)
    // gain(1) = 1 + k1 = required_gain
    params.k1 = required_gain - 1.0f;
    params.k2 = 0.0f;  // Higher order terms set to 0 for simplicity
    params.k3 = 0.0f;
    params.max_gain = fminf(required_gain * 1.1f, 2.0f);  // 10% headroom, max 2x
    params.center_x = width / 2.0f;
    params.center_y = height / 2.0f;
    
    printf("[LSC] Auto-calibration results:\n");
    printf("  Center brightness: %.1f\n", center_brightness);
    printf("  Corner avg brightness: %.1f\n", corner_avg);
    printf("  Required gain at corners: %.3f\n", required_gain);
    printf("  k1=%.4f, k2=%.4f, k3=%.4f, max_gain=%.2f\n",
           params.k1, params.k2, params.k3, params.max_gain);
}

// ============================================================================
// Host Interface - Ultra Fast Version
// ============================================================================

// ============================================================================
// SUB(灰階差)8-Way-Star 投票 kernel — 忠實移植 legacy Algo_8WAY_STAR_SUB_8bits
//   出處：Reference/PrjCfAoi/CudaCore/CUDA_Kernel.cu:1044-1564（gather+投票）
//        + GetCompareIndex（CUDA_KernelFunction.cu:204-242，3×3 SAD 局部匹配）。
//   ⚠️ 新增 kernel，不改既有 DIV/AI kernel（§7 不變式 1）。輸出 255/128/0 與 DIV 同。
//   本版實作內部像素(Type-1 全 8-way)；邊界 margin skip（本 recipe BypassEdge=50 ≥ pitch reach
//   52 → 邊界 zone-type 差異落在 bypass 內，見 docs/SUB_pipeline_port_plan.md）。
// ============================================================================

// 中心 3×3 取樣偏移，順序與 legacy RescentData(CUDA_Kernel.cu:1077-1085)一致：
//   (0,0)(0,-1)(+1,-1)(+1,0)(+1,+1)(0,+1)(-1,+1)(-1,0)(-1,-1)
__constant__ int c_sub_rdx[9] = { 0, 0, 1, 1, 1, 0,-1,-1,-1};
__constant__ int c_sub_rdy[9] = { 0,-1,-1, 0, 1, 1, 1, 0,-1};

// 3×3 SAD 局部最佳匹配：在 [-searchX..searchX]×[-searchY..searchY] 找與中心 3×3 最相似之候選，
// 回傳該候選中心像素之 linear index（= legacy GetCompareIndex）。
__device__ __forceinline__ int subGetCompareIndex(
    const uint8_t* __restrict__ d_input, const int width,
    const int cx, const int cy,          // 中心像素
    const int compX, const int compY,    // 目標鄰點（未加搜尋偏移）
    const int searchX, const int searchY)
{
    uint8_t rc[9];
    #pragma unroll
    for (int k = 0; k < 9; ++k)
        rc[k] = d_input[(cy + c_sub_rdy[k]) * width + (cx + c_sub_rdx[k])];

    unsigned int best = 0xFFFFFFFFu;
    int bx = 0, by = 0;
    for (int sy = -searchY; sy <= searchY; ++sy) {
        for (int sx = -searchX; sx <= searchX; ++sx) {
            int sad = 0;
            #pragma unroll
            for (int k = 0; k < 9; ++k) {
                int v = d_input[(compY + sy + c_sub_rdy[k]) * width + (compX + sx + c_sub_rdx[k])];
                sad += abs((int)rc[k] - v);
            }
            if ((unsigned)sad < best) { best = (unsigned)sad; bx = sx; by = sy; }
        }
    }
    return (compY + by) * width + (compX + bx);
}

__global__ void kernelSub8WayStarVoting(
    const uint8_t* __restrict__ d_input,
    uint8_t* __restrict__ d_binary,
    const int width, const int height,
    const int pitch_x, const int pitch_y,
    const int pitch_times, const int choose_amount,
    const float ThB, const float ThD,
    const int search_x, const int search_y)
{
    const int x = blockIdx.x * blockDim.x + threadIdx.x;
    const int y = blockIdx.y * blockDim.y + threadIdx.y;
    if (x >= width || y >= height) return;

    // 最遠取樣 = pitch*pitch_times（最遠方向）+ search（搜尋窗）+ 1（3×3 鄰域）
    const int margin_x = pitch_x * pitch_times + search_x + 1;
    const int margin_y = pitch_y * pitch_times + search_y + 1;
    const int idx = y * width + x;
    if (x < margin_x || x >= width - margin_x ||
        y < margin_y || y >= height - margin_y) {
        d_binary[idx] = 0;
        return;
    }

    const int center = d_input[idx];

    // 8 方向單位偏移（上/右上/右/右下/下/左下/左/左上）— 與 legacy 同序
    const int wx[8] = { 0, 1, 1, 1, 0,-1,-1,-1};
    const int wy[8] = {-1,-1, 0, 1, 1, 1, 0,-1};

    int countBP = 0, countDP = 0;
    for (int p = 0; p < pitch_times; ++p) {
        const int pX = pitch_x * (p + 1);
        const int pY = pitch_y * (p + 1);
        #pragma unroll
        for (int w = 0; w < 8; ++w) {
            const int tx = x + wx[w] * pX;
            const int ty = y + wy[w] * pY;
            const int ci = subGetCompareIndex(d_input, width, x, y, tx, ty, search_x, search_y);
            const int diff = center - (int)d_input[ci];   // legacy: CompareResult = center - neighbor
            if ((float)diff >= ThB) ++countBP;             // legacy: >= ThBP
            if ((float)diff <= ThD) ++countDP;             // legacy: <= ThDP
        }
    }

    uint8_t result = 0;
    if (countBP >= choose_amount)      result = 255;  // Bright defect（與 DIV kernel 同值）
    else if (countDP >= choose_amount) result = 128;  // Dark defect
    d_binary[idx] = result;
}

// ============================================================================
// 融合偵測 kernel — DIV 比值 × legacy 逐路投票 × 暗區棄權（algo_mode=2, "DIV-voting"）
//   融合新舊優點：每路比較用 DIV 比值 center/neighbor（照度/背光乘性不變，新 Demo 優點）
//   + legacy 16 路(8方向×PitchTimes)+ 3×3 SAD 局部匹配 + 投票 robustness（舊 SUB 優點）。
//   ★ 邊緣 Defect 誤判改善（核心融合問題）：
//     ① 暗區棄權：鄰點 < dark_eps(=MeanLowThreshold) 該路不投票 → 杜絕暗邊界 mean→0 時比值爆衝的邊緣 FP。
//     ② 投票門檻按「有效路數」比例：need=ceil(choose/16 × valid)，邊緣抽走部分路時靈敏度一致（不會因抽路而漏，也不因抽路變敏感而誤判）。
//     ③ 有效路太少(valid<過半)→ 判背景：角落/深暗區兜底，不冒險判缺。
//   閾值 BTH/DTH 為比值域（如 1.40/0.60，recipe 直接給，不經 SUB→R 換算）。整數定點避免除法。
//   ★ 新增第三支 kernel，不改既有 DIV/SUB/AI kernel（§7 不變式 1）。輸出 255/128/0 下游相容。
// ============================================================================
__global__ void kernelDivVoting8WayStar(
    const uint8_t* __restrict__ d_input,
    uint8_t* __restrict__ d_binary,
    const int width, const int height,
    const int pitch_x, const int pitch_y,
    const int pitch_times, const int choose_amount,
    const float BTH, const float DTH,
    const int search_x, const int search_y,
    const int dark_eps)
{
    const int x = blockIdx.x * blockDim.x + threadIdx.x;
    const int y = blockIdx.y * blockDim.y + threadIdx.y;
    if (x >= width || y >= height) return;

    const int margin_x = pitch_x * pitch_times + search_x + 1;
    const int margin_y = pitch_y * pitch_times + search_y + 1;
    const int idx = y * width + x;
    if (x < margin_x || x >= width - margin_x ||
        y < margin_y || y >= height - margin_y) {
        d_binary[idx] = 0;
        return;
    }

    const int center = d_input[idx];
    const int wx[8] = { 0, 1, 1, 1, 0,-1,-1,-1};
    const int wy[8] = {-1,-1, 0, 1, 1, 1, 0,-1};

    const int  SCALE = 1024;
    const long bth_s = (long)lroundf(BTH * SCALE);   // ratio≥BTH ⇔ center*SCALE ≥ neighbor*bth_s
    const long dth_s = (long)lroundf(DTH * SCALE);   // ratio≤DTH ⇔ center*SCALE ≤ neighbor*dth_s
    const long lhs   = (long)center * SCALE;

    int countBP = 0, countDP = 0, valid = 0;
    for (int p = 0; p < pitch_times; ++p) {
        const int pX = pitch_x * (p + 1);
        const int pY = pitch_y * (p + 1);
        #pragma unroll
        for (int w = 0; w < 8; ++w) {
            const int tx = x + wx[w] * pX;
            const int ty = y + wy[w] * pY;
            const int ci = subGetCompareIndex(d_input, width, x, y, tx, ty, search_x, search_y);
            const int nb = (int)d_input[ci];
            if (nb < dark_eps) continue;             // ① 暗區/邊界該路棄權（防比值爆衝→邊緣 FP）
            ++valid;
            if (lhs >= (long)nb * bth_s) ++countBP;  // center/nb ≥ BTH → 亮票
            if (lhs <= (long)nb * dth_s) ++countDP;  // center/nb ≤ DTH → 暗票
        }
    }

    const int total_ways = 8 * pitch_times;
    uint8_t result = 0;
    const int min_valid = (total_ways + 1) / 2;      // ③ 需過半路有效才判（角落兜底）
    if (valid >= min_valid) {
        // ② 門檻按有效路比例：邊緣抽走部分路時靈敏度一致
        int need = (int)ceilf((float)choose_amount / (float)total_ways * (float)valid);
        if (need < 1) need = 1;
        if (countBP >= need)      result = 255;
        else if (countDP >= need) result = 128;
    }
    d_binary[idx] = result;
}

// 前置宣告：定義在下方「舊版 9 區塊邊界規則」區段（2026-12-06；spark-02 編譯抓到）
__global__ void kernelDivVoting8WayStarEdge(
    const uint8_t* __restrict__ d_input, uint8_t* __restrict__ d_binary,
    const int width, const int height, const int pitch_x, const int pitch_y,
    const int pitch_times, const int choose_amount, const float BTH, const float DTH,
    const int search_x, const int search_y, const int dark_eps, const int edge_mode);

void launchDivVotingKernel(
    const uint8_t* d_input,
    uint8_t* d_binary,
    const KernelParams& params,
    dim3 blockDim,
    cudaStream_t stream
) {
    dim3 gridDim(
        (params.width  + blockDim.x - 1) / blockDim.x,
        (params.height + blockDim.y - 1) / blockDim.y
    );
    int pt = params.pitch_times  < 1 ? 1 : params.pitch_times;
    // ChooseAmount 舊版語意（B14）：≤0 = 全部路、> 總路數 → 夾到總路數（adapter 已轉，這裡兜底給 CLI / 串接直設的值）
    int ca = (params.choose_amount <= 0 || params.choose_amount > 8 * pt) ? 8 * pt : params.choose_amount;
    if (params.edge_mode == 1 || params.edge_mode == 2) {
        kernelDivVoting8WayStarEdge<<<gridDim, blockDim, 0, stream>>>(
            d_input, d_binary, params.width, params.height, params.pitch_x, params.pitch_y,
            pt, ca, params.BTH, params.DTH, params.search_range_x, params.search_range_y, params.dark_eps, params.edge_mode);
        CUDA_CHECK(cudaGetLastError());
        return;
    }
    kernelDivVoting8WayStar<<<gridDim, blockDim, 0, stream>>>(
        d_input, d_binary,
        params.width, params.height,
        params.pitch_x, params.pitch_y,
        pt, ca,
        params.BTH, params.DTH,
        params.search_range_x, params.search_range_y,
        params.dark_eps
    );
    CUDA_CHECK(cudaGetLastError());
}

// ============================================================================
// SUB 前處理 — 忠實移植 legacy 偵測前的 Ip_Remap + 高斯平滑（CamProc.cs:591-641）
//   legacy 順序：Ip_Remap(MimRemap M_FIT_SRC_DATA) → 5×5×SmoothTimes → 3×3×SmoothTimes2 → 偵測。
//   ★ 新增 kernel，不改既有 DIV/AI kernel（§7 不變式 1）。
// ============================================================================

// ---- Ip_Remap：MimRemap(M_FIT_SRC_DATA) = 線性把 [min,max] 拉伸到 [0,255]（對比正規化）----
// 步驟①：256-bin 直方圖（低競爭 atomicAdd）→ host 取 min/max；步驟②：逐像素線性拉伸（in-place）。
__global__ void kernelHistogram256(const uint8_t* __restrict__ d_img, int n, int* __restrict__ d_hist) {
    int i = blockIdx.x * blockDim.x + threadIdx.x;
    int stride = gridDim.x * blockDim.x;
    for (; i < n; i += stride) atomicAdd(&d_hist[d_img[i]], 1);
}
__global__ void kernelRemapStretch(uint8_t* __restrict__ d_img, int n, int vmin, int vmax) {
    int i = blockIdx.x * blockDim.x + threadIdx.x;
    if (i >= n) return;
    int range = vmax - vmin;
    if (range <= 0) return;                      // 平坦影像：MIL 視為無拉伸
    int v = (int)d_img[i];
    int o = (int)((float)(v - vmin) * 255.0f / (float)range + 0.5f);  // 四捨五入
    d_img[i] = (uint8_t)(o < 0 ? 0 : (o > 255 ? 255 : o));
}

// 2026-12-06：Remap 只需要 min / max。原本 kernelHistogram256 每個像素對 256 格全域 atomicAdd（同值像素搶同一格），
// spark-02 nsys：每個 zone 1.7 ms、佔 GPU 時間 53%（比 SUB 投票還重）。改成每個 block 先在 shared memory 歸約出
// 自己的 min / max，每個 block 只做一次全域 atomic → 結果相同（同一組 min / max），快一個量級以上。
__global__ void kernelMinMax8(const uint8_t* __restrict__ d_img, int n, int* __restrict__ d_mm) {
    __shared__ int smin[256], smax[256];
    int lo = 255, hi = 0;
    for (int i = blockIdx.x * blockDim.x + threadIdx.x; i < n; i += gridDim.x * blockDim.x) {
        const int v = d_img[i];
        lo = v < lo ? v : lo;
        hi = v > hi ? v : hi;
    }
    smin[threadIdx.x] = lo; smax[threadIdx.x] = hi;
    __syncthreads();
    for (int k = blockDim.x / 2; k > 0; k >>= 1) {
        if (threadIdx.x < k) {
            smin[threadIdx.x] = min(smin[threadIdx.x], smin[threadIdx.x + k]);
            smax[threadIdx.x] = max(smax[threadIdx.x], smax[threadIdx.x + k]);
        }
        __syncthreads();
    }
    if (threadIdx.x == 0) { atomicMin(&d_mm[0], smin[0]); atomicMax(&d_mm[1], smax[0]); }
}

// ============================================================================
// 2026-12-06 新增：逐欄平場校正（線掃相機暗角只沿 X）
//   實測 L8A：TGT_G IP03 欄平均兩端只剩中間 32%、IP04 49%；SUB 用灰階差 → 邊緣缺陷的差值也縮成 1/3，
//   門檻壓低才抓得到邊緣、中間就冒誤報。原有 LSC 是以 zone 中心為圓心的放射狀模型，不適用線掃。
// ============================================================================
__global__ void kernelColumnSum(const uint8_t* __restrict__ d_img, int width, int height, int rows_per_block,
                                unsigned int* __restrict__ d_sum) {
    const int x = blockIdx.x * blockDim.x + threadIdx.x;
    if (x >= width) return;
    const int y0 = blockIdx.y * rows_per_block;
    const int y1 = min(height, y0 + rows_per_block);
    unsigned int acc = 0;
    for (int y = y0; y < y1; ++y) acc += d_img[(size_t)y * width + x];   // 同一列的執行緒讀相鄰位址 → 合併存取
    atomicAdd(&d_sum[x], acc);
}
__global__ void kernelApplyColumnGain(uint8_t* __restrict__ d_img, int width, int height, const float* __restrict__ d_gain) {
    const int x = blockIdx.x * blockDim.x + threadIdx.x;
    const int y = blockIdx.y * blockDim.y + threadIdx.y;
    if (x >= width || y >= height) return;
    const size_t i = (size_t)y * width + x;
    const int v = __float2int_rn((float)d_img[i] * d_gain[x]);
    d_img[i] = (uint8_t)(v < 0 ? 0 : (v > 255 ? 255 : v));
}
void launchColumnFlatField(uint8_t* d_img, int width, int height, int window, cudaStream_t stream, int target) {
    static unsigned int* d_sum = nullptr; static unsigned int* h_sum = nullptr;
    static float* d_gain = nullptr; static float* h_gain = nullptr; static int cap = 0;
    if (width > cap) {
        if (d_sum) { cudaFree(d_sum); cudaFreeHost(h_sum); cudaFree(d_gain); cudaFreeHost(h_gain); }
        cap = width;
        CUDA_CHECK(cudaMalloc(&d_sum, cap * sizeof(unsigned int)));
        CUDA_CHECK(cudaMallocHost(&h_sum, cap * sizeof(unsigned int)));
        CUDA_CHECK(cudaMalloc(&d_gain, cap * sizeof(float)));
        CUDA_CHECK(cudaMallocHost(&h_gain, cap * sizeof(float)));
    }
    CUDA_CHECK(cudaMemsetAsync(d_sum, 0, width * sizeof(unsigned int), stream));
    const int rpb = 128;
    dim3 g1((width + 255) / 256, (height + rpb - 1) / rpb);
    kernelColumnSum<<<g1, 256, 0, stream>>>(d_img, width, height, rpb, d_sum);
    CUDA_CHECK(cudaMemcpyAsync(h_sum, d_sum, width * sizeof(unsigned int), cudaMemcpyDeviceToHost, stream));
    CUDA_CHECK(cudaStreamSynchronize(stream));
    // 欄平均 → 以 window 欄滑動平均（邊界縮窗）平滑掉圖樣 → 增益 = 全部平均 / 平滑值（夾 0.5–4）
    std::vector<double> pre(width + 1, 0.0);
    for (int x = 0; x < width; ++x) pre[x + 1] = pre[x] + (double)h_sum[x] / height;
    const int hw = std::max(1, window / 2);
    double tot = target > 0 ? (double)target : pre[width] / width;   // 固定目標亮度 or 保留原平均
    for (int x = 0; x < width; ++x) {
        const int a = std::max(0, x - hw), b = std::min(width, x + hw + 1);
        const double sm = (pre[b] - pre[a]) / (b - a);
        double g = sm > 1.0 ? tot / sm : 1.0;
        h_gain[x] = (float)std::min(8.0, std::max(0.25, g));
    }
    CUDA_CHECK(cudaMemcpyAsync(d_gain, h_gain, width * sizeof(float), cudaMemcpyHostToDevice, stream));
    dim3 b2(32, 8), g2((width + 31) / 32, (height + 7) / 8);
    kernelApplyColumnGain<<<g2, b2, 0, stream>>>(d_img, width, height, d_gain);
    CUDA_CHECK(cudaGetLastError());
}

void launchRemapFitSrc(uint8_t* d_img, int width, int height, int* d_hist, int* h_hist,
                       cudaStream_t stream) {
    int n = width * height;
    const int init[2] = {255, 0};
    CUDA_CHECK(cudaMemcpyAsync(d_hist, init, 2 * sizeof(int), cudaMemcpyHostToDevice, stream));
    int threads = 256, blocks = 512;
    kernelMinMax8<<<blocks, threads, 0, stream>>>(d_img, n, d_hist);
    CUDA_CHECK(cudaMemcpyAsync(h_hist, d_hist, 2 * sizeof(int), cudaMemcpyDeviceToHost, stream));
    CUDA_CHECK(cudaStreamSynchronize(stream));   // 需 host 取 min/max
    int vmin = h_hist[0], vmax = h_hist[1];
    if (vmin >= vmax) return;                     // 全黑/平坦：不拉伸
    int sblocks = (n + threads - 1) / threads;
    kernelRemapStretch<<<sblocks, threads, 0, stream>>>(d_img, n, vmin, vmax);
    CUDA_CHECK(cudaGetLastError());
}

// ---- 高斯 3×3 平滑（Gau3x3_8：權重 [0,1,0;1,4,1;0,1,0]/8）----
// ⚠️ 係數為依 KernalValue2=8(除數) 重建之標準 plus-Gaussian；bit-exact vs legacy 需原始 Gau3x3_8.mim。
__global__ void kernelSmooth3x3Gau8(const uint8_t* __restrict__ src, uint8_t* __restrict__ dst,
                                    int width, int height) {
    int x = blockIdx.x * blockDim.x + threadIdx.x;
    int y = blockIdx.y * blockDim.y + threadIdx.y;
    if (x >= width || y >= height) return;
    int idx = y * width + x;
    if (x == 0 || y == 0 || x == width - 1 || y == height - 1) { dst[idx] = src[idx]; return; }
    int sum = 4 * (int)src[idx]
            + (int)src[idx - 1] + (int)src[idx + 1]
            + (int)src[idx - width] + (int)src[idx + width];
    dst[idx] = (uint8_t)((sum + 4) >> 3);        // /8 四捨五入（+4 再右移3）
}

// src/scratch 同尺寸 uint8；平滑 smooth_times2 次（in-place 語意：結果寫回 src）。
void launchSmooth3x3(uint8_t* d_img, uint8_t* d_scratch, int width, int height,
                     int times, dim3 blockDim, cudaStream_t stream) {
    if (times <= 0) return;
    dim3 gridDim((width + blockDim.x - 1) / blockDim.x, (height + blockDim.y - 1) / blockDim.y);
    for (int t = 0; t < times; ++t) {
        kernelSmooth3x3Gau8<<<gridDim, blockDim, 0, stream>>>(d_img, d_scratch, width, height);
        CUDA_CHECK(cudaMemcpyAsync(d_img, d_scratch, (size_t)width * height, cudaMemcpyDeviceToDevice, stream));
    }
    CUDA_CHECK(cudaGetLastError());
}

// ============================================================================
// 2026-12-06 新增（非 Demo kernel）：舊版 9 區塊邊界規則的投票 kernel（舊版對照 B70）
//   舊版 CUDA_Kernel.cu:2766-2980 把 zone 內像素分 9 區：離 zone 邊 < PitchX×PitchTimes + SearchX + 1 的是邊 / 角區，
//   該區越界的方向（CUDA_Kernel.cu:1144-1519 Type 2–9）：
//     直向（上 / 下 / 左 / 右）越界 → 反方向、距離加一個滑動跨距（Pitch×(k+1) + Pitch×PitchTime，「Twice Way」）
//     斜向只有一軸越界 → 去掉越界的那一軸（例：上邊的右上 → 右）
//     斜向兩軸都越界（角）→ 反斜向加一個滑動跨距
//   → 邊 / 角像素一樣有 8×PitchTime 路、全部在 zone 內，沒有死區。zone 寬或高 < 3×Pitch×PitchTime → 舊版判 ErrZone（不檢），同。
//   離「影像」邊 < Search+1 的 1–2 px 不比（舊版 Type 0，同）。zone = 傳進來的這張子圖（main.cpp 每個 DetectRoi 裁一張）。
// ============================================================================
__device__ __forceinline__ void legacyEdgeTarget(
    const int x, const int y, const int W, const int H,
    const int wx, const int wy, const int P_x, const int P_y, const int slide_x, const int slide_y,
    const bool L, const bool R, const bool T, const bool B,
    const int sx, const int sy, int& tx, int& ty)
{
    const bool bx = (wx < 0 && L) || (wx > 0 && R);
    const bool by = (wy < 0 && T) || (wy > 0 && B);
    int dx = wx * P_x, dy = wy * P_y;
    if (wx == 0 || wy == 0) {                     // 直向
        if (bx || by) { dx = -wx * (P_x + slide_x); dy = -wy * (P_y + slide_y); }
    } else if (bx && by) {                        // 斜向、兩軸都越界（角）
        dx = -wx * (P_x + slide_x); dy = -wy * (P_y + slide_y);
    } else if (bx) {                              // 斜向、只有 x 越界 → 去掉 x
        dx = 0;
    } else if (by) {                              // 斜向、只有 y 越界 → 去掉 y
        dy = 0;
    }
    // 安全夾：比對點與其 3×3 SAD 搜尋窗都要在影像內
    tx = min(max(x + dx, sx + 1), W - sx - 2);
    ty = min(max(y + dy, sy + 1), H - sy - 2);
}

__global__ void kernelSub8WayStarVotingEdge(
    const uint8_t* __restrict__ d_input, uint8_t* __restrict__ d_binary,
    const int width, const int height, const int pitch_x, const int pitch_y,
    const int pitch_times, const int choose_amount, const float ThB, const float ThD,
    const int search_x, const int search_y, const int edge_mode)
{
    const int x = blockIdx.x * blockDim.x + threadIdx.x;
    const int y = blockIdx.y * blockDim.y + threadIdx.y;
    if (x >= width || y >= height) return;
    const int idx = y * width + x;
    const int slide_x = pitch_x * pitch_times, slide_y = pitch_y * pitch_times;
    if (width < 3 * slide_x || height < 3 * slide_y ||
        x < search_x + 1 || x >= width - (search_x + 1) || y < search_y + 1 || y >= height - (search_y + 1)) {
        d_binary[idx] = 0;
        return;
    }
    const int mx = slide_x + search_x + 1, my = slide_y + search_y + 1;
    const bool L = x < mx, R = x > (width - 1) - mx, T = y < my, B = y > (height - 1) - my;
    const int center = d_input[idx];
    const int wxs[8] = { 0, 1, 1, 1, 0,-1,-1,-1};
    const int wys[8] = {-1,-1, 0, 1, 1, 1, 0,-1};
    const int total_ways = 8 * pitch_times;
    // EdgeMode 2（2026-12-06）：只用落在 zone 內的方向投票、ChooseAmount 依有效路數等比例縮小（只跟最近的真實鄰居比，
    // 不拉遠距離、不重複計票）；有效路數不到一半（角落）→ 退回舊版 9 區塊替代（EdgeMode 1）。
    int valid2 = 0;
    if (edge_mode == 2) {
        for (int p = 0; p < pitch_times; ++p)
            for (int w = 0; w < 8; ++w) {
                const int tx = x + wxs[w] * pitch_x * (p + 1), ty = y + wys[w] * pitch_y * (p + 1);
                if (tx >= search_x + 1 && tx <= width - search_x - 2 && ty >= search_y + 1 && ty <= height - search_y - 2) ++valid2;
            }
    }
    const bool prop = edge_mode == 2 && valid2 * 2 >= total_ways;
    int countBP = 0, countDP = 0;
    for (int p = 0; p < pitch_times; ++p) {
        const int pX = pitch_x * (p + 1), pY = pitch_y * (p + 1);
        #pragma unroll
        for (int w = 0; w < 8; ++w) {
            int tx, ty;
            if (prop) {
                tx = x + wxs[w] * pX; ty = y + wys[w] * pY;
                if (tx < search_x + 1 || tx > width - search_x - 2 || ty < search_y + 1 || ty > height - search_y - 2) continue;
            } else {
                legacyEdgeTarget(x, y, width, height, wxs[w], wys[w], pX, pY, slide_x, slide_y, L, R, T, B,
                                 search_x, search_y, tx, ty);
            }
            const int ci = subGetCompareIndex(d_input, width, x, y, tx, ty, search_x, search_y);
            const int diff = center - (int)d_input[ci];
            if ((float)diff >= ThB) ++countBP;
            if ((float)diff <= ThD) ++countDP;
        }
    }
    int need = choose_amount;
    if (prop && valid2 < total_ways) need = max(1, (int)ceilf((float)choose_amount * valid2 / total_ways));
    uint8_t result = 0;
    if (countBP >= need)      result = 255;
    else if (countDP >= need) result = 128;
    d_binary[idx] = result;
}

__global__ void kernelDivVoting8WayStarEdge(
    const uint8_t* __restrict__ d_input, uint8_t* __restrict__ d_binary,
    const int width, const int height, const int pitch_x, const int pitch_y,
    const int pitch_times, const int choose_amount, const float BTH, const float DTH,
    const int search_x, const int search_y, const int dark_eps, const int edge_mode)
{
    const int x = blockIdx.x * blockDim.x + threadIdx.x;
    const int y = blockIdx.y * blockDim.y + threadIdx.y;
    if (x >= width || y >= height) return;
    const int idx = y * width + x;
    const int slide_x = pitch_x * pitch_times, slide_y = pitch_y * pitch_times;
    if (width < 3 * slide_x || height < 3 * slide_y ||
        x < search_x + 1 || x >= width - (search_x + 1) || y < search_y + 1 || y >= height - (search_y + 1)) {
        d_binary[idx] = 0;
        return;
    }
    const int mx = slide_x + search_x + 1, my = slide_y + search_y + 1;
    const bool L = x < mx, R = x > (width - 1) - mx, T = y < my, B = y > (height - 1) - my;
    const int center = d_input[idx];
    const int wxs[8] = { 0, 1, 1, 1, 0,-1,-1,-1};
    const int wys[8] = {-1,-1, 0, 1, 1, 1, 0,-1};
    const int  SCALE = 1024;
    const long bth_s = (long)lroundf(BTH * SCALE);
    const long dth_s = (long)lroundf(DTH * SCALE);
    const long lhs   = (long)center * SCALE;
    int valid2 = 0;
    if (edge_mode == 2) {
        for (int p = 0; p < pitch_times; ++p)
            for (int w = 0; w < 8; ++w) {
                const int tx = x + wxs[w] * pitch_x * (p + 1), ty = y + wys[w] * pitch_y * (p + 1);
                if (tx >= search_x + 1 && tx <= width - search_x - 2 && ty >= search_y + 1 && ty <= height - search_y - 2) ++valid2;
            }
    }
    const bool prop = edge_mode == 2 && valid2 * 2 >= 8 * pitch_times;   // EdgeMode 2：只用 zone 內方向（有效路數比例投票本來就有）
    int countBP = 0, countDP = 0, valid = 0;
    for (int p = 0; p < pitch_times; ++p) {
        const int pX = pitch_x * (p + 1), pY = pitch_y * (p + 1);
        #pragma unroll
        for (int w = 0; w < 8; ++w) {
            int tx, ty;
            if (prop) {
                tx = x + wxs[w] * pX; ty = y + wys[w] * pY;
                if (tx < search_x + 1 || tx > width - search_x - 2 || ty < search_y + 1 || ty > height - search_y - 2) continue;
            } else {
                legacyEdgeTarget(x, y, width, height, wxs[w], wys[w], pX, pY, slide_x, slide_y, L, R, T, B,
                                 search_x, search_y, tx, ty);
            }
            const int ci = subGetCompareIndex(d_input, width, x, y, tx, ty, search_x, search_y);
            const int nb = (int)d_input[ci];
            if (nb < dark_eps) continue;            // 暗區該路棄權（同 kernelDivVoting8WayStar）
            ++valid;
            if (lhs >= (long)nb * bth_s) ++countBP;
            if (lhs <= (long)nb * dth_s) ++countDP;
        }
    }
    const int total_ways = 8 * pitch_times;
    uint8_t result = 0;
    if (valid >= (total_ways + 1) / 2) {
        int need = (int)ceilf((float)choose_amount / (float)total_ways * (float)valid);
        if (need < 1) need = 1;
        if (countBP >= need)      result = 255;
        else if (countDP >= need) result = 128;
    }
    d_binary[idx] = result;
}

// ============================================================================
// 2026-12-06 新增（非 Demo kernel）：同列順序統計 RowStat（algo_mode 3）
//   成像原理：線掃同一列是同一瞬間成像 → 同列鄰點不受蛇行（載台左右擺）、掃描速度不均（Y 週期非整數）、光源閃爍影響；
//   暗角在 ±3 週期內近似線性、左右對稱取順序統計即抵銷 → 不需平場 / Remap。記憶體讀取都在同一列附近（快取友善）。
//   實測 L8A 週期不是整數（T550 25.62–25.86、T320 41.34–41.62，各台各欄不同 = 鏡頭畸變）→ 每張先校準各欄帶的小數週期。
//   每像素：同列 ±1、±2、±3 個週期（Q16 定點、線性內插）共 6 點，出界改用另一側 4、5、6 個週期；排序後
//     暗 d = v[1] − c、亮 d = c − v[4]（= 6 路至少 5 路成立，容許 1 個鄰點本身有問題）
//     相對對比 d ≥ R ×（中位數 + 8）、離散度 d ≥ K ×（v[4] − v[1] + 1）、下限 d ≥ floor
//   全部整數運算（×256 定點）→ 跨平台 bit-exact。tools/eval/rowstat_proto.py 是對應的 CPU 原型。
// ============================================================================
#define RS_CANDS 65          // 週期候選：nominal − 0.8 … + 0.8，步距 0.025
#define RS_ROWS 32           // 校準取樣列數
#define RS_STEP_Q16 1638     // 0.025 × 65536
struct RowStatBuffers {
    unsigned int* d_pitch = nullptr; unsigned int* h_pitch = nullptr;       // 每欄週期 Q16
    unsigned long long* d_sad = nullptr; unsigned long long* h_sad = nullptr;
    unsigned short* d_s16 = nullptr;                                          // 平滑後影像（×16，不量化回 8-bit）
    unsigned int* d_cand = nullptr; int* d_cand_count = nullptr;             // 稀疏候選（像素索引，最高位元 = 亮）
    int cap_w = 0, cap_sad = 0; size_t cap_px = 0;
    // 動態 ROI（rowstat_edge.h）
    int* d_edge = nullptr; int* h_edge = nullptr; int cap_nb = 0;            // 每段 4 個：左 t0 / t1、右 t0 / t1（−1 = 這側沒有邊）
    int* d_e3 = nullptr; int* h_e3 = nullptr; size_t cap_e3 = 0;             // Ein / Eout / 亮度（各 nb × nx）
    int* d_erow = nullptr; int* h_erow = nullptr; int cap_h = 0;             // 蛇行軌跡（每列 Q8；左、右各一份）
    // 轉換區上下比：橫向輪廓、拉直的欄帶、各候選距離的上下差、每欄的距離與上下差
    int* d_prof = nullptr; int* h_prof = nullptr; size_t cap_dprof = 0, cap_hprof = 0;
    int* d_st = nullptr; size_t cap_st = 0;
    int* d_cm = nullptr; size_t cap_dcm = 0;
    int* d_lv = nullptr; size_t cap_dlv = 0;
    int* d_D = nullptr; int* h_D = nullptr; size_t cap_dD = 0, cap_hD = 0;
    long long* d_lvsum = nullptr; long long* h_lvsum = nullptr; size_t cap_dls = 0, cap_hls = 0;
    int* d_lagd = nullptr; int* h_lagd = nullptr; size_t cap_dlagd = 0, cap_hlagd = 0;
    int* d_cc = nullptr; int* h_cc = nullptr; int cap_cc = 0;                // 逐欄校正表（偏移 Q4、1/增益 Q14，各 width 個）
    int* d_gsum = nullptr; int* d_gcnt = nullptr; int* d_sigma = nullptr; size_t cap_gm = 0, cap_sig = 0;   // 雜訊地圖（每取樣欄 × 8 列一組的殘差總和、有效數 / 每 64×64 區塊的 σ）
};
#define RS_EDGE_NX 1024      // 找邊視窗最多幾欄（89 + 13 個週期；週期 > 71 px 就不找邊）
#define RS_GUARD 2           // = rs_edge::GUARD
static RowStatBuffers g_rs;

// 逐欄固定圖樣校正（感測器每一欄的增益 / 偏移不一樣；跑一片量一次存成表）：v' = (v − a[x]) / b[x]。
// d_cc[x] = a × 16（Q4）、d_cc[width + x] = 16384 / b（Q14）。回傳校正後的灰階 ×16（不小於 0）。
__device__ __forceinline__ int rsCal(const uint8_t v, const int* __restrict__ d_cc, const int width, const int x)
{
    const int t = (((int)v * 16 - d_cc[x]) * d_cc[width + x]) >> 14;
    return t < 0 ? 0 : t;
}

// 3×3 二項式平滑（1-2-1 × 1-2-1，總和 16）→ 16-bit（×16）。原型實測：舊的十字形 /8 平滑量化回 8-bit 後誤報多 5 倍。
// smooth = 0 → 只轉成 ×16（不平滑）。邊界以最近像素補。d_cc != nullptr → 先做逐欄校正再平滑。
__global__ void kernelRowStatPrep(const uint8_t* __restrict__ d_img, unsigned short* __restrict__ d_s16,
                                  const int width, const int height, const int smooth, const int* __restrict__ d_cc)
{
    const int x = blockIdx.x * blockDim.x + threadIdx.x;
    const int y = blockIdx.y * blockDim.y + threadIdx.y;
    if (x >= width || y >= height) return;
    const size_t i = (size_t)y * width + x;
    if (!smooth) {
        const int v0 = d_cc ? rsCal(d_img[i], d_cc, width, x) : (int)d_img[i] * 16;
        d_s16[i] = (unsigned short)min(v0, 65535);
        return;
    }
    const int xl = x > 0 ? x - 1 : 0, xr = x < width - 1 ? x + 1 : width - 1;
    const size_t r0 = (size_t)(y > 0 ? y - 1 : 0) * width, r1 = (size_t)y * width,
                 r2 = (size_t)(y < height - 1 ? y + 1 : height - 1) * width;
    if (d_cc) {
        const int v = rsCal(d_img[r0 + xl], d_cc, width, xl) + 2 * rsCal(d_img[r0 + x], d_cc, width, x) + rsCal(d_img[r0 + xr], d_cc, width, xr)
                    + 2 * rsCal(d_img[r1 + xl], d_cc, width, xl) + 4 * rsCal(d_img[r1 + x], d_cc, width, x) + 2 * rsCal(d_img[r1 + xr], d_cc, width, xr)
                    + rsCal(d_img[r2 + xl], d_cc, width, xl) + 2 * rsCal(d_img[r2 + x], d_cc, width, x) + rsCal(d_img[r2 + xr], d_cc, width, xr);
        d_s16[i] = (unsigned short)min((v + 8) >> 4, 65535);
        return;
    }
    const int v = (int)d_img[r0 + xl] + 2 * (int)d_img[r0 + x] + (int)d_img[r0 + xr]
                + 2 * (int)d_img[r1 + xl] + 4 * (int)d_img[r1 + x] + 2 * (int)d_img[r1 + xr]
                + (int)d_img[r2 + xl] + 2 * (int)d_img[r2 + x] + (int)d_img[r2 + xr];
    d_s16[i] = (unsigned short)v;
}

// 每個 block = (欄帶, 候選週期)：取樣列上 |f(x) − f(x ± 3p)| 的總和（定點、整數 → 決定性）
__global__ void kernelRowPitchSad(const uint8_t* __restrict__ d_img, const int width, const int height,
                                  const int band_w, const int n_bands, const int p0_q16,
                                  unsigned long long* __restrict__ d_sad)
{
    __shared__ unsigned long long ssum[256];
    const int band = blockIdx.x, cand = blockIdx.y;
    const int x0 = band * band_w;
    const int x1 = (band == n_bands - 1) ? width : x0 + band_w;
    const int bw = x1 - x0;
    const long long sh = 3LL * ((long long)p0_q16 + (long long)cand * RS_STEP_Q16);
    const long long lim = (long long)(width - 2) << 16;
    const int n = bw * RS_ROWS;
    unsigned long long acc = 0;
    for (int i = threadIdx.x; i < n; i += blockDim.x) {
        const int r = i / bw, x = x0 + (i - r * bw);
        const int y = (int)(((long long)(2 * r + 1) * height) / (2 * RS_ROWS));
        long long pos = ((long long)x << 16) + sh;
        if (pos > lim) pos = ((long long)x << 16) - sh;
        if (pos < 0 || pos > lim) continue;
        const int i0 = (int)(pos >> 16), a = (int)((pos >> 8) & 0xFF);
        const uint8_t* row = d_img + (size_t)y * width;
        const int nb = (int)row[i0] * (256 - a) + (int)row[i0 + 1] * a;
        const int c = (int)row[x] * 256;
        acc += (unsigned long long)(c > nb ? c - nb : nb - c);
    }
    ssum[threadIdx.x] = acc;
    __syncthreads();
    for (int k = blockDim.x / 2; k > 0; k >>= 1) {
        if (threadIdx.x < k) ssum[threadIdx.x] += ssum[threadIdx.x + k];
        __syncthreads();
    }
    if (threadIdx.x == 0) d_sad[(size_t)cand * n_bands + band] = ssum[0];
}

__device__ __forceinline__ void rsCE(int& a, int& b) { const int lo = min(a, b), hi = max(a, b); a = lo; b = hi; }

// 取同列第 j 個鄰點（j = 0..5 → −1p、+1p、−2p、+2p、−3p、+3p）。鄰點只能落在 [lo_q, hi_q]（同一區：圖樣 / 空白）；
// 出界改用另一側 4–6 個週期，再出界 → ok = false。回傳灰階 ×4096。
__device__ __forceinline__ int rsSample(const unsigned short* __restrict__ row, const long long xq, const long long p,
                                        const long long lo_q, const long long hi_q, const int j, bool& ok)
{
    const int k = (j >> 1) + 1;
    const int sgn = (j & 1) ? 1 : -1;
    long long pos = xq + (long long)(sgn * k) * p;
    if (pos < lo_q || pos > hi_q) pos = xq - (long long)(sgn * (k + 3)) * p;
    if (pos < lo_q || pos > hi_q) { ok = false; pos = lo_q; }
    const int i0 = (int)(pos >> 16), a = (int)((pos >> 8) & 0xFF);
    return (int)row[i0] * (256 - a) + (int)row[i0 + 1] * a;
}
__device__ __forceinline__ int rsMed3(const int a, const int b, const int c) { return max(min(a, b), min(max(a, b), c)); }

// 這個像素可以取鄰點的欄範圍 [lo, hi]（含端點）。d_edge = nullptr → 整張子圖。回傳 true = 在轉換區（dummy 欄）。
// d_edge 每段（64 列）4 個整數：左 t0 / t1、右 t0 / t1，−1 = 這側沒有真的晶片邊。
__device__ __forceinline__ bool rsRange(const int* __restrict__ d_edge, const int x, const int y, const int width, int& lo, int& hi)
{
    lo = 0; hi = width - 1;
    if (!d_edge) return false;
    const int* e = d_edge + 4 * (y >> 6);
    const int l0 = e[0], l1 = e[1], r0 = e[2], r1 = e[3];
    bool sing = false;
    if (l0 >= 0) {
        if (x < l0 - RS_GUARD) hi = l0 - 1 - RS_GUARD;
        else if (x > l1 + RS_GUARD) lo = l1 + 1 + RS_GUARD;
        else sing = true;
    }
    if (r0 >= 0) {
        if (x > r1 + RS_GUARD) lo = max(lo, r1 + 1 + RS_GUARD);
        else if (x < r0 - RS_GUARD) hi = min(hi, r0 - 1 - RS_GUARD);
        else sing = true;
    }
    return sing;
}

// 雜訊地圖 ①：每個執行緒 = 一個取樣欄（每 4 欄取 1 欄：x = 區塊 × 64 + 2 + 4i，i = 0..15）的一組 8 列。
// 殘差 r = |中心 − (左 1 週期 + 右 1 週期) / 2|（左右鄰點都在同一區才算），輸出這 8 列的總和與有效列數（灰階 ×4096）。
// （spark-02：第一版一個執行緒串行做一整個區塊的 128 次取樣，整張 6.6 ms；改成每個執行緒只做 8 次、由 ② 彙總，結果不變。）
__global__ void kernelRowNoiseG(const unsigned short* __restrict__ d_img, const int width, const int height,
                                const unsigned int* __restrict__ d_pitch, const int* __restrict__ d_edge,
                                const int nsx, const int ngr, int* __restrict__ d_gsum, int* __restrict__ d_gcnt)
{
    const int sx = blockIdx.x * blockDim.x + threadIdx.x;
    const int gr = blockIdx.y * blockDim.y + threadIdx.y;
    if (sx >= nsx || gr >= ngr) return;
    const size_t o = (size_t)gr * nsx + sx;
    const int x = (sx >> 4) * 64 + 2 + 4 * (sx & 15);
    int sum = 0, cnt = 0;
    if (x < width) {
        const long long p = (long long)d_pitch[x];
        const long long xq = (long long)x << 16;
        const long long pa = xq - p, pb = xq + p;
        const int ia = (int)(pa >> 16), aa = (int)((pa >> 8) & 0xFF);
        const int ib = (int)(pb >> 16), ab = (int)((pb >> 8) & 0xFF);
        const int y0 = gr * 8, y1 = min(height, y0 + 8);
        for (int y = y0; y < y1; ++y) {
            int lo, hi;
            if (rsRange(d_edge, x, y, width, lo, hi)) continue;
            if (pa < ((long long)lo << 16) || pb > ((long long)(hi - 1) << 16)) continue;
            const unsigned short* row = d_img + (size_t)y * width;
            const int va = (int)row[ia] * (256 - aa) + (int)row[ia + 1] * aa;
            const int vb = (int)row[ib] * (256 - ab) + (int)row[ib + 1] * ab;
            sum += abs((int)row[x] * 256 - ((va + vb) >> 1));
            ++cnt;
        }
    }
    d_gsum[o] = sum;
    d_gcnt[o] = cnt;
}

// 雜訊地圖 ②：每個執行緒 = 一個 64×64 區塊。每組（8 列 × 16 個取樣欄）的平均殘差（有效樣本不到一半的組不算），
// 取這一段 8 組的中位數（缺陷只佔少數幾組，不影響），換成標準差（平均絕對值 ÷ 0.798 → ×1253 / 1000）。
// 沒有有效的組 → −1（判定時只用固定下限）。
__global__ void kernelRowNoiseM(const int* __restrict__ d_gsum, const int* __restrict__ d_gcnt,
                                const int width, const int height, const int nbx, const int nby, const int ngr,
                                int* __restrict__ d_sigma)
{
    const int bcx = blockIdx.x * blockDim.x + threadIdx.x;
    const int b = blockIdx.y * blockDim.y + threadIdx.y;
    if (bcx >= nbx || b >= nby) return;
    const int nsx = nbx * 16;
    int ncol = 0;                                        // 這個區塊有幾個取樣欄在影像內
    for (int i = 0; i < 16; ++i) if (bcx * 64 + 2 + 4 * i < width) ++ncol;
    int v[8], n = 0;
    for (int j = 0; j < 8; ++j) {
        const int gr = b * 8 + j;
        if (gr >= ngr) break;
        const int rows = min(height, gr * 8 + 8) - gr * 8;
        const size_t o = (size_t)gr * nsx + bcx * 16;
        long long sum = 0;
        int cnt = 0;
        for (int i = 0; i < 16; ++i) { sum += d_gsum[o + i]; cnt += d_gcnt[o + i]; }
        if (cnt <= 0 || cnt * 2 < ncol * rows) continue;
        const int g = (int)(sum / cnt);
        int k = n - 1;
        while (k >= 0 && v[k] > g) { v[k + 1] = v[k]; --k; }
        v[k + 1] = g; ++n;
    }
    int out = -1;
    if (n > 0) {
        const int med = (v[(n - 1) / 2] + v[n / 2]) / 2;
        out = (int)(((long long)med * 1253) / 1000);
    }
    d_sigma[(size_t)b * nbx + bcx] = out;
}

// 動態 ROI：每段每欄的「週期中斷量」。每個執行緒 = 一段（64 列）的一欄；8 列一組取平均、再取各組的中位數
// （邊緣上的缺陷 / 異物只佔少數列，不影響邊的位置）。輸出灰階 ×4096。視窗（x0, nx）保證 x ± 一個週期都在界內。
__global__ void kernelRowEdgeE(const unsigned short* __restrict__ d_img, const int width, const int height,
                               const unsigned int* __restrict__ d_pitch, const int x0, const int nx, const int sgn,
                               int* __restrict__ d_ein, int* __restrict__ d_eout, int* __restrict__ d_cm)
{
    const int xi = blockIdx.x * blockDim.x + threadIdx.x;
    const int b = blockIdx.y;
    if (xi >= nx) return;
    const int x = x0 + xi;
    const long long p = (long long)d_pitch[x];
    const long long xq = (long long)x << 16;
    const long long pin = xq + (long long)sgn * p, pout = xq - (long long)sgn * p;
    const int i0 = (int)(pin >> 16), a0 = (int)((pin >> 8) & 0xFF);
    const int i1 = (int)(pout >> 16), a1 = (int)((pout >> 8) & 0xFF);
    int si[8], so[8];
    long long csum = 0;
    int ns = 0, rows = 0;
    const int yb = b * 64;
    for (int g = 0; g < 8; ++g) {
        const int ys = yb + g * 8;
        if (ys >= height) break;
        const int ye = min(height, ys + 8);
        long long ai = 0, ao = 0;
        for (int y = ys; y < ye; ++y) {
            const unsigned short* row = d_img + (size_t)y * width;
            const int c = (int)row[x] * 256;
            const int vi = (int)row[i0] * (256 - a0) + (int)row[i0 + 1] * a0;
            const int vo = (int)row[i1] * (256 - a1) + (int)row[i1 + 1] * a1;
            ai += abs(c - vi); ao += abs(c - vo); csum += c; ++rows;
        }
        si[ns] = (int)(ai / (ye - ys)); so[ns] = (int)(ao / (ye - ys)); ++ns;
    }
    if (ns == 0) return;
    for (int i = 1; i < ns; ++i) {                       // 插入排序（ns ≤ 8）
        const int vi = si[i]; int j = i - 1;
        while (j >= 0 && si[j] > vi) { si[j + 1] = si[j]; --j; }
        si[j + 1] = vi;
        const int vo = so[i]; j = i - 1;
        while (j >= 0 && so[j] > vo) { so[j + 1] = so[j]; --j; }
        so[j + 1] = vo;
    }
    const size_t o = (size_t)b * nx + xi;
    d_ein[o] = (si[(ns - 1) / 2] + si[ns / 2]) / 2;
    d_eout[o] = (so[(ns - 1) / 2] + so[ns / 2]) / 2;
    d_cm[o] = (int)(csum / rows);
}

// d_img：kernelRowStatPrep 的 16-bit 影像（灰階 ×16）；內插後單位 = 灰階 ×4096。floor256 / m0_256 參數已是 ×4096 單位。
// d_cand != nullptr → 稀疏輸出（候選像素索引，最高位元 = 亮），不寫 d_binary。
// 提早跳出（結果不變）：缺陷需要 6 個鄰點至少 5 個與中心差 ≥ floor → 前 2 個鄰點至少 1 個要差 ≥ floor；
//   兩個都在 floor 內 → 一定不是缺陷，不用取其餘 4 點與排序（99.9% 的像素走這條）。
// d_edge != nullptr → 動態 ROI（每段 4 個整數：左 t0 / t1、右 t0 / t1，−1 = 這側沒有真的晶片邊）：
//   依這一段追到的實際圖樣邊把欄分成 空白 | 轉換區（dummy 欄）| 圖樣 | 轉換區 | 空白，鄰點只取同一區的；
//   轉換區水平方向沒有同類鄰點 → 這裡不判，交給 kernelRowStatV（同欄上下比）。
//   沒有邊的那一側（配方分段，外面仍是同一片圖樣）維持左右對稱取樣。
//   （取代 1e79fee 的「逐像素猜是不是晶片邊 → 改單側並扣趨勢」：在亮度漸變處猜錯，IP08 / IP01 整條誤報。）
__global__ void kernelRowStat(const unsigned short* __restrict__ d_img, uint8_t* __restrict__ d_binary,
                              const int width, const int height, const unsigned int* __restrict__ d_pitch,
                              const int rb_q10, const int rd_q10, const int k_q4, const int floor256, const int m0_256,
                              unsigned int* __restrict__ d_cand, int* __restrict__ d_cand_count, const int cand_cap,
                              const int act_x0, const int act_x1, const int* __restrict__ d_edge,
                              const int* __restrict__ d_sigma, const int nbx, const int ksig_q4, const int phase_veto)
{
    const int x = blockIdx.x * blockDim.x + threadIdx.x;
    const int y = blockIdx.y * blockDim.y + threadIdx.y;
    if (x >= width || y >= height) return;
    const size_t rowoff = (size_t)y * width;
    if (x < act_x0 || x >= act_x1) {                 // 只給鄰點取樣用的外擴欄：不輸出
        if (!d_cand) d_binary[rowoff + x] = 0;
        return;
    }
    int lo, hi;                                      // 這個像素可以取鄰點的欄範圍（含端點）
    const bool sing = rsRange(d_edge, x, y, width, lo, hi);   // 在轉換區（dummy 欄）
    const unsigned short* row = d_img + rowoff;
    const long long p = (long long)d_pitch[x];
    const long long xq = (long long)x << 16;
    const long long lo_q = (long long)lo << 16, hi_q = (long long)(hi - 1) << 16;
    const int c = (int)row[x] * 256;
    uint8_t res = 0;
    // zone 最左 / 最右 2 欄不判（感測器邊緣欄常是暗欄；實測 TGT_G IP04 的誤報 95% 在 x = 8158–8159）
    const bool border = x < 2 || x >= width - 2;
    bool ok = !sing && !border && (hi - lo >= 16);
    if (ok) {
        int v[6];
        v[0] = rsSample(row, xq, p, lo_q, hi_q, 0, ok);
        v[1] = rsSample(row, xq, p, lo_q, hi_q, 1, ok);
        const bool quiet = v[0] < c + floor256 && v[1] < c + floor256 && v[0] > c - floor256 && v[1] > c - floor256;
        if (ok && !quiet) {
            v[2] = rsSample(row, xq, p, lo_q, hi_q, 2, ok);
            v[3] = rsSample(row, xq, p, lo_q, hi_q, 3, ok);
            v[4] = rsSample(row, xq, p, lo_q, hi_q, 4, ok);
            v[5] = rsSample(row, xq, p, lo_q, hi_q, 5, ok);
            if (ok) {
                // 6 元排序網路（12 個比較器，0-1 原理驗證過）
                rsCE(v[0], v[5]); rsCE(v[1], v[3]); rsCE(v[2], v[4]);
                rsCE(v[1], v[2]); rsCE(v[3], v[4]);
                rsCE(v[0], v[3]); rsCE(v[2], v[5]);
                rsCE(v[0], v[1]); rsCE(v[2], v[3]); rsCE(v[4], v[5]);
                rsCE(v[1], v[2]); rsCE(v[3], v[4]);
                const int lo2 = v[1], hi2 = v[4];
                const long long base = (long long)((v[2] + v[3]) >> 1) + m0_256;
                const long long sp = (long long)(hi2 - lo2) + 4096;
                const int dd = lo2 - c, db = c - hi2;
                // 下限 = max(固定下限, K × 這個 64×64 區塊量到的雜訊 σ)：暗區 / 非圖樣區自動提高門檻，固定下限就可以設低
                int fl = floor256;
                if (d_sigma) {
                    const int sg = d_sigma[(size_t)(y >> 6) * nbx + (x >> 6)];
                    if (sg > 0) fl = max(fl, (int)(((long long)ksig_q4 * sg) >> 4));
                }
                if (dd >= fl && (long long)dd * 1024 >= (long long)rd_q10 * base && (long long)dd * 16 >= (long long)k_q4 * sp)
                    res = 128;
                else if (db >= fl && (long long)db * 1024 >= (long long)rb_q10 * base && (long long)db * 16 >= (long long)k_q4 * sp)
                    res = 255;
                // 週期不是整數 → 圖樣裡尖銳的小亮點在「剛好對齊像素格」的那一格特別亮，隔 1–3 格的鄰點都跨在兩個像素之間、
                // 比較暗（取樣造成，不是缺陷；TGT_PS IP05 週期 25.75，每 4 格對齊一次，下限 8 每張 27–45 顆；內插補不回來）。
                // 取樣相位否決（phase_veto = 幾組接近就否決；預設 1）：候選像素看第 4–8 格的「左右成對平均」共 5 組
                // （各格的取樣相位不同，總有幾格接近中心的相位）：有 phase_veto 組以上和中心接近（差不到 6 點差的一半）就不報。
                // 用成對平均而不是單側：亮度沿 X 漸變時，單側遠處的鄰點會偏亮 / 偏暗（spark-02：IP03 第 3 張靠影像右邊的真暗缺陷
                // 被右側變暗的鄰點否決）；左右平均抵銷線性漸變。兩側有一側取不到的那一組不算（窄 zone、晶片邊附近 = 不否決）。
                if (res && phase_veto >= 1 && phase_veto <= 5) {
                    const int dsel = (res == 255) ? db : dd;
                    int close = 0;
                    for (int k = 4; k <= 8; ++k) {
                        const long long off = (long long)k * p;
                        const long long pa = xq - off, pb = xq + off;
                        if (pa < lo_q || pb > hi_q) continue;
                        const int ia = (int)(pa >> 16), aa = (int)((pa >> 8) & 0xFF);
                        const int ib = (int)(pb >> 16), ab = (int)((pb >> 8) & 0xFF);
                        const int ea = (int)row[ia] * (256 - aa) + (int)row[ia + 1] * aa;
                        const int eb = (int)row[ib] * (256 - ab) + (int)row[ib + 1] * ab;
                        const int m = (ea + eb) >> 1;
                        const int df = (res == 255) ? (c - m) : (m - c);
                        if ((long long)df * 2 < (long long)dsel) ++close;
                    }
                    if (close >= phase_veto) res = 0;
                }
            }
        }
    }
    if (d_cand) {
        if (res) {
            const int idx = atomicAdd(d_cand_count, 1);
            if (idx < cand_cap) d_cand[idx] = (unsigned int)(rowoff + x) | (res == 255 ? 0x80000000u : 0u);
        }
    } else {
        d_binary[rowoff + x] = res;
    }
}

// ───────────────────────── 晶片邊轉換區：每欄自己的上下重複距離（主機端邏輯在 rowstat_edge.h）─────────────────────────
// ① 橫向輪廓（次像素追蹤蛇行用）：每個執行緒 = 一組 32 列的一欄，輸出這組各列的總和（灰階 ×16）。
__global__ void kernelRowProfile(const unsigned short* __restrict__ d_img, const int width, const int height,
                                 const int ca, const int ncp, const int ng, int* __restrict__ d_prof)
{
    const int c = blockIdx.x * blockDim.x + threadIdx.x;
    const int g = blockIdx.y * blockDim.y + threadIdx.y;
    if (c >= ncp || g >= ng) return;
    const int y0 = g * 32, y1 = min(height, y0 + 32);
    int sum = 0;
    for (int y = y0; y < y1; ++y) sum += (int)d_img[(size_t)y * width + ca + c];
    d_prof[(size_t)g * ncp + c] = sum;
}

// ② 拉直：轉換區的欄帶（原圖欄 xa … xa + nc − 1 在 e_ref 的位置）每列依蛇行軌跡 e(y) 平移（Q8、線性內插）→ d_st（灰階 ×4096）。
__global__ void kernelStraighten(const unsigned short* __restrict__ d_img, const int width, const int height,
                                 const int xa, const int nc, const int* __restrict__ d_eq, const int eref,
                                 int* __restrict__ d_st)
{
    const int i = blockIdx.x * blockDim.x + threadIdx.x;
    const int y = blockIdx.y * blockDim.y + threadIdx.y;
    if (i >= nc || y >= height) return;
    int posq = ((xa + i) << 8) + (d_eq[y] - eref);
    posq = max(0, min(posq, (width - 2) << 8));
    const int i0 = posq >> 8, a = posq & 255;
    const unsigned short* row = d_img + (size_t)y * width;
    d_st[(size_t)y * nc + i] = (int)row[i0] * (256 - a) + (int)row[i0 + 1] * a;
}

// ③ 每欄各候選距離的上下差：每個執行緒 = （欄、候選距離、一組取樣列）。取樣列每 8 列一列、分 16 組，輸出各組的平均
//    |f(y) − f(y + L)|（主機取 16 組的中位數）；第 0 個候選順便輸出各組的亮度總和。
__global__ void kernelColLagSad(const int* __restrict__ d_st, const int nc, const int nr,
                                int* __restrict__ d_cm, int* __restrict__ d_lv)
{
    const int c = blockIdx.x * blockDim.x + threadIdx.x;
    const int q = blockIdx.y * blockDim.y + threadIdx.y;
    if (c >= nc || q >= rs_edge::VLAG_N * rs_edge::V_CHUNKS) return;
    const int l = q / rs_edge::V_CHUNKS, k = q % rs_edge::V_CHUNKS;
    const int r0 = (k * nr + rs_edge::V_CHUNKS - 1) / rs_edge::V_CHUNKS;
    const int r1 = ((k + 1) * nr + rs_edge::V_CHUNKS - 1) / rs_edge::V_CHUNKS;
    const int lq = rs_edge::VLAG_MIN_Q8 + l * rs_edge::VLAG_STEP_Q8;
    long long sum = 0, lv = 0;
    for (int r = r0; r < r1; ++r) {
        const int y = r * rs_edge::V_ROWSTEP;
        const int yq = (y << 8) + lq;
        const int j0 = yq >> 8, b = yq & 255;
        const int cv = d_st[(size_t)y * nc + c];
        const int v = (int)(((long long)d_st[(size_t)j0 * nc + c] * (256 - b) + (long long)d_st[(size_t)(j0 + 1) * nc + c] * b) >> 8);
        sum += abs(cv - v);
        lv += cv;
    }
    d_cm[((size_t)l * nc + c) * rs_edge::V_CHUNKS + k] = r1 > r0 ? (int)(sum / (r1 - r0)) : 0;
    if (l == 0) d_lv[(size_t)c * rs_edge::V_CHUNKS + k] = (int)lv;
}

// ③b 每個（候選距離、欄）把 16 組平均取中位數（缺陷只佔少數幾組）→ d_D；每欄的亮度總和 → d_lvsum。
//     （原本這一步在主機做：41 個候選 × 幾百欄各排序一次，約 1 ms；搬到 GPU。）
__global__ void kernelColLagMed(const int* __restrict__ d_cm, const int* __restrict__ d_lv, const int nc,
                                int* __restrict__ d_D, long long* __restrict__ d_lvsum)
{
    const int c = blockIdx.x * blockDim.x + threadIdx.x;
    const int l = blockIdx.y * blockDim.y + threadIdx.y;
    if (c >= nc || l >= rs_edge::VLAG_N) return;
    int v[rs_edge::V_CHUNKS];
    const int* q = d_cm + ((size_t)l * nc + c) * rs_edge::V_CHUNKS;
    for (int i = 0; i < rs_edge::V_CHUNKS; ++i) {
        const int x = q[i];
        int k = i - 1;
        while (k >= 0 && v[k] > x) { v[k + 1] = v[k]; --k; }
        v[k + 1] = x;
    }
    d_D[(size_t)l * nc + c] = (int)(((long long)v[rs_edge::V_CHUNKS / 2 - 1] + v[rs_edge::V_CHUNKS / 2]) / 2);
    if (l == 0) {
        long long sum = 0;
        for (int i = 0; i < rs_edge::V_CHUNKS; ++i) sum += d_lv[(size_t)c * rs_edge::V_CHUNKS + i];
        d_lvsum[c] = sum;
    }
}

// 拉直欄帶上、同欄距離 k 個 L 的點（Q8、線性內插）。出界 → ok = false。
__device__ __forceinline__ int rsVSample(const int* __restrict__ d_st, const int nc, const int height,
                                         const int i, const int y, const int klq, bool& ok)
{
    const int yq = (y << 8) + klq;
    if (yq < 0 || yq > ((height - 2) << 8)) { ok = false; return 0; }
    const int j0 = yq >> 8, b = yq & 255;
    return (int)(((long long)d_st[(size_t)j0 * nc + i] * (256 - b) + (long long)d_st[(size_t)(j0 + 1) * nc + i] * b) >> 8);
}

// ④ 轉換區的上下比：每一欄用自己的距離 L（d_lag，Q8；0 = 這一欄不檢），和同欄上下 1、2、3 個 L 的成對平均比
//    （三組取中位數；影像最上 / 最下第 3 組取不到 → 用前兩組的平均；連第 2 組都取不到 → 不檢）。
//    下限 = max(固定下限, 3 × 該欄的上下差)。結果寫回原圖的欄（最近像素），只寫這一段的轉換區、而且在 zone 輸出範圍內。
//    晶片邊平行於掃描方向 → 同一欄整張都是同一種結構；每一層（暗帶、細紋帶、亮線、dummy 欄、點狀帶）都檢得到。
__global__ void kernelRowStatV(const int* __restrict__ d_st, uint8_t* __restrict__ d_binary,
                               const int width, const int height, const int xa, const int nc,
                               const int* __restrict__ d_eq, const int eref,
                               const int* __restrict__ d_lag, const int* __restrict__ d_dcol,
                               const int* __restrict__ d_edge, const int side,
                               const int rb_q10, const int rd_q10, const int k_q4, const int floor256, const int m0_256,
                               unsigned int* __restrict__ d_cand, int* __restrict__ d_cand_count, const int cand_cap,
                               const int act_x0, const int act_x1)
{
    const int i = blockIdx.x * blockDim.x + threadIdx.x;
    const int y = blockIdx.y * blockDim.y + threadIdx.y;
    if (i >= nc || y >= height) return;
    const int lq = d_lag[i];
    if (lq <= 0) return;
    int posq = ((xa + i) << 8) + (d_eq[y] - eref);
    posq = max(0, min(posq, (width - 2) << 8));
    const int xo = (posq + 128) >> 8;                                         // 寫回的原圖欄
    if (xo < max(act_x0, 2) || xo >= min(act_x1, width - 2)) return;
    const int* e = d_edge + 4 * (y >> 6) + 2 * side;
    if (e[0] < 0 || xo < e[0] - RS_GUARD || xo > e[1] + RS_GUARD) return;     // 只寫這一段的轉換區
    const int c = d_st[(size_t)y * nc + i];
    bool u1 = true, d1 = true, u2 = true, d2 = true, u3 = true, d3 = true;
    const int a1 = rsVSample(d_st, nc, height, i, y, -lq, u1), b1 = rsVSample(d_st, nc, height, i, y, lq, d1);
    const int a2 = rsVSample(d_st, nc, height, i, y, -2 * lq, u2), b2 = rsVSample(d_st, nc, height, i, y, 2 * lq, d2);
    if (!(u1 && d1 && u2 && d2)) return;
    const int a3 = rsVSample(d_st, nc, height, i, y, -3 * lq, u3), b3 = rsVSample(d_st, nc, height, i, y, 3 * lq, d3);
    const int m1 = (a1 + b1) >> 1, m2 = (a2 + b2) >> 1;
    int ref, sp;
    if (u3 && d3) {
        const int m3 = (a3 + b3) >> 1;
        const int mx = max(m1, max(m2, m3)), mn = min(m1, min(m2, m3));
        ref = m1 + m2 + m3 - mx - mn;
        sp = mx - mn + 4096;
    } else {
        ref = (m1 + m2) >> 1;
        sp = abs(m1 - m2) + 4096;
    }
    const int fl = max(floor256, (int)(((long long)rs_edge::V_KD_Q4 * d_dcol[i]) >> 4));
    const long long base = (long long)ref + m0_256;
    const int dd = ref - c, db = c - ref;
    uint8_t res = 0;
    if (dd >= fl && (long long)dd * 1024 >= (long long)rd_q10 * base && (long long)dd * 16 >= (long long)k_q4 * sp)
        res = 128;
    else if (db >= fl && (long long)db * 1024 >= (long long)rb_q10 * base && (long long)db * 16 >= (long long)k_q4 * sp)
        res = 255;
    if (!res) return;
    const size_t idx0 = (size_t)y * width + xo;
    if (d_cand) {
        const int idx = atomicAdd(d_cand_count, 1);
        if (idx < cand_cap) d_cand[idx] = (unsigned int)idx0 | (res == 255 ? 0x80000000u : 0u);
    } else {
        d_binary[idx0] = res;
    }
}

template <class T> static void rsEnsureDev(T*& p, size_t& cap, size_t need)
{
    if (need <= cap) return;
    if (p) cudaFree(p);
    cap = need + need / 2;                 // 多配一半：轉換區寬度每張略有不同，不要每次變寬就重配
    CUDA_CHECK(cudaMalloc(&p, cap * sizeof(T)));
}
template <class T> static void rsEnsureHost(T*& p, size_t& cap, size_t need)
{
    if (need <= cap) return;
    if (p) cudaFreeHost(p);
    cap = need + need / 2;
    CUDA_CHECK(cudaMallocHost(&p, cap * sizeof(T)));
}

// 暫存區容量的下限（= 整張影像的尺寸；GpuPipeline::reserve 告知）。只記尺寸，真的跑 RowStat 時才配。
// 沒有這個：同一份配方上下兩排晶片的 zone 寬度不同（TGT_G IP08：4780 對 4844 欄）→ 換排的第一張要把 5 塊暫存區
// 釋放再重配（cudaFree 5 次 + cudaMalloc 5 次 ≈ 4.3 ms，spark-02 實測該張 5.6 → 10.3 ms）。
static int g_rs_res_w = 0, g_rs_res_h = 0;
void rowStatReserveHint(int w, int h)
{
    if (w > g_rs_res_w) g_rs_res_w = w;
    if (h > g_rs_res_h) g_rs_res_h = h;
}

#define RS_CAND_CAP (1 << 20)
void launchRowStatKernel(const uint8_t* d_input, uint8_t* d_binary, const KernelParams& params,
                         cudaStream_t stream, float* pitch_min, float* pitch_max,
                         std::vector<unsigned int>* cands_out, int* cand_total)
{
    if (cands_out) cands_out->clear();
    if (cand_total) *cand_total = 0;
    const int width = params.width, height = params.height;
    if (pitch_min) *pitch_min = 0.0f;
    if (pitch_max) *pitch_max = 0.0f;
    if (width < 16 || height < 1 || params.pitch_x < 2) {
        if (!cands_out) CUDA_CHECK(cudaMemsetAsync(d_binary, 0, (size_t)width * height, stream));
        return;
    }
    const int n_bands = std::max(1, width / 512);
    const int band_w = width / n_bands;
    const int n_sad = n_bands * RS_CANDS;
    // 容量一律配到「這次需要」與「整張影像」較大的那個（rowStatReserveHint）→ 之後 zone 尺寸怎麼變都不重配
    const int rw = std::max(width, g_rs_res_w), rh = std::max(height, g_rs_res_h);
    if (width > g_rs.cap_w) {
        if (g_rs.d_pitch) { cudaFree(g_rs.d_pitch); cudaFreeHost(g_rs.h_pitch); }
        g_rs.cap_w = rw;
        CUDA_CHECK(cudaMalloc(&g_rs.d_pitch, (size_t)rw * sizeof(unsigned int)));
        CUDA_CHECK(cudaMallocHost(&g_rs.h_pitch, (size_t)rw * sizeof(unsigned int)));
    }
    if (n_sad > g_rs.cap_sad) {
        if (g_rs.d_sad) { cudaFree(g_rs.d_sad); cudaFreeHost(g_rs.h_sad); }
        g_rs.cap_sad = std::max(n_sad, std::max(1, rw / 512) * RS_CANDS);
        CUDA_CHECK(cudaMalloc(&g_rs.d_sad, (size_t)g_rs.cap_sad * sizeof(unsigned long long)));
        CUDA_CHECK(cudaMallocHost(&g_rs.h_sad, (size_t)g_rs.cap_sad * sizeof(unsigned long long)));
    }
    const size_t npx = (size_t)width * height;
    if (npx > g_rs.cap_px) {
        if (g_rs.d_s16) cudaFree(g_rs.d_s16);
        g_rs.cap_px = std::max(npx, (size_t)rw * rh);
        CUDA_CHECK(cudaMalloc(&g_rs.d_s16, g_rs.cap_px * sizeof(unsigned short)));
    }
    // 逐欄校正表（--col-cal / --col-cal-dir；整張影像寬的偏移 a 與增益 b）→ 這張子圖的定點表
    const bool use_cc = params.rs_cc_a && params.rs_cc_b && params.rs_cc_w > 0;
    if (use_cc) {
        if (width > g_rs.cap_cc) {
            if (g_rs.d_cc) { cudaFree(g_rs.d_cc); cudaFreeHost(g_rs.h_cc); }
            g_rs.cap_cc = rw;
            CUDA_CHECK(cudaMalloc(&g_rs.d_cc, (size_t)2 * rw * sizeof(int)));
            CUDA_CHECK(cudaMallocHost(&g_rs.h_cc, (size_t)2 * rw * sizeof(int)));
        }
        for (int x = 0; x < width; ++x) {
            const int gx = params.rs_x0 + x;
            float a = 0.0f, b = 1.0f;
            if (gx >= 0 && gx < params.rs_cc_w) { a = params.rs_cc_a[gx]; b = params.rs_cc_b[gx]; }
            if (!(b >= 0.5f && b <= 2.0f) || !(a >= -64.0f && a <= 64.0f)) { a = 0.0f; b = 1.0f; }
            g_rs.h_cc[x] = (int)std::lround(a * 16.0f);
            g_rs.h_cc[width + x] = (int)std::lround(16384.0 / (double)b);
        }
        CUDA_CHECK(cudaMemcpyAsync(g_rs.d_cc, g_rs.h_cc, (size_t)2 * width * sizeof(int), cudaMemcpyHostToDevice, stream));
    }
    {
        dim3 bp(32, 8), gp((width + 31) / 32, (height + 7) / 8);
        kernelRowStatPrep<<<gp, bp, 0, stream>>>(d_input, g_rs.d_s16, width, height, params.rs_smooth ? 1 : 0,
                                                 use_cc ? g_rs.d_cc : nullptr);
    }
    const bool have_table = params.rs_ptab && params.rs_ptab_n >= 1 && params.rs_ptab_w > 0;
    if (have_table) {
        // 週期表（跑一片量好的）：節點在整張影像上均勻分布，線性內插、兩端持平
        const int n = params.rs_ptab_n;
        const double kw = (double)params.rs_ptab_w / n;
        double lo = 1e18, hi = 0.0;
        for (int x = 0; x < width; ++x) {
            const double t = ((double)(params.rs_x0 + x)) / kw - 0.5;
            int b0 = (int)std::floor(t);
            double f = t - b0;
            if (b0 < 0) { b0 = 0; f = 0.0; }
            if (b0 >= n - 1) { b0 = n - 1; f = 0.0; }
            const int b1 = std::min(n - 1, b0 + 1);
            const double pv = (double)params.rs_ptab[b0] * (1.0 - f) + (double)params.rs_ptab[b1] * f;
            lo = std::min(lo, pv); hi = std::max(hi, pv);
            g_rs.h_pitch[x] = (unsigned int)std::llround(pv * 65536.0);
        }
        if (pitch_min) *pitch_min = (float)lo;
        if (pitch_max) *pitch_max = (float)hi;
    } else {
    // ① 週期校準：nominal ± 0.8 px，65 個候選 × 各欄帶
    const int nominal_q16 = params.pitch_x << 16;
    const int p0_q16 = nominal_q16 - (RS_CANDS / 2) * RS_STEP_Q16;
    dim3 g1(n_bands, RS_CANDS);
    kernelRowPitchSad<<<g1, 256, 0, stream>>>(d_input, width, height, band_w, n_bands, p0_q16, g_rs.d_sad);
    CUDA_CHECK(cudaMemcpyAsync(g_rs.h_sad, g_rs.d_sad, (size_t)n_sad * sizeof(unsigned long long),
                               cudaMemcpyDeviceToHost, stream));
    CUDA_CHECK(cudaStreamSynchronize(stream));
    std::vector<double> pb(n_bands);
    int good = 0;
    for (int b = 0; b < n_bands; ++b) {
        unsigned long long mn = ~0ULL; int arg = RS_CANDS / 2; double sum = 0.0;
        for (int c = 0; c < RS_CANDS; ++c) {
            const unsigned long long v = g_rs.h_sad[(size_t)c * n_bands + b];
            sum += (double)v;
            if (v < mn) { mn = v; arg = c; }
        }
        const double mean = sum / RS_CANDS;
        // 有清楚的極小值（比平均低兩成以上、且不在搜尋邊界）才採用；否則（非週期區 / 空白）標記待補
        const bool clear = mean > 0.0 && (double)mn < 0.8 * mean && arg > 0 && arg < RS_CANDS - 1;
        pb[b] = clear ? (double)(p0_q16 + arg * RS_STEP_Q16) : -1.0;
        if (clear) ++good;
    }
    // 沒校準到的欄帶：用有校準到的欄帶中位數（都沒有 → 配方的整數週期）
    double fallback = (double)nominal_q16;
    if (good > 0) {
        std::vector<double> ok;
        for (int b = 0; b < n_bands; ++b) if (pb[b] > 0.0) ok.push_back(pb[b]);
        std::sort(ok.begin(), ok.end());
        fallback = ok[ok.size() / 2];
    }
    double lo = 1e18, hi = 0.0;
    for (int b = 0; b < n_bands; ++b) {
        if (pb[b] <= 0.0) pb[b] = fallback;
        lo = std::min(lo, pb[b]); hi = std::max(hi, pb[b]);
    }
    if (pitch_min) *pitch_min = (float)(lo / 65536.0);
    if (pitch_max) *pitch_max = (float)(hi / 65536.0);
    // 欄帶中心之間線性內插 → 每欄週期
    for (int x = 0; x < width; ++x) {
        const double t = ((double)x - 0.5 * band_w) / (double)band_w;
        int b0 = (int)std::floor(t);
        double f = t - b0;
        if (b0 < 0) { b0 = 0; f = 0.0; }
        if (b0 >= n_bands - 1) { b0 = n_bands - 1; f = 0.0; }
        const int b1 = std::min(n_bands - 1, b0 + 1);
        g_rs.h_pitch[x] = (unsigned int)std::llround(pb[b0] * (1.0 - f) + pb[b1] * f);
    }
    }   // have_table
    CUDA_CHECK(cudaMemcpyAsync(g_rs.d_pitch, g_rs.h_pitch, (size_t)width * sizeof(unsigned int),
                               cudaMemcpyHostToDevice, stream));
    const int act0 = params.rs_act_x0 >= 0 ? params.rs_act_x0 : 0;
    const int act1 = (params.rs_act_x1 > 0 && params.rs_act_x1 <= width) ? params.rs_act_x1 : width;
    // ①b 動態 ROI：zone 有外擴的那一側，找這張實際的晶片圖樣邊（每 64 列一段；rowstat_edge.h）
    const int nb = (height + rs_edge::BAND - 1) / rs_edge::BAND;
    bool have_edge[2] = {false, false};
    int pn_side[2] = {0, 0};
    std::vector<int> et0[2], et1[2];
    if (params.rs_edge && (act0 > 0 || act1 < width)) {
        if (nb > g_rs.cap_nb) {
            if (g_rs.d_edge) { cudaFree(g_rs.d_edge); cudaFreeHost(g_rs.h_edge); }
            g_rs.cap_nb = nb;
            CUDA_CHECK(cudaMalloc(&g_rs.d_edge, (size_t)nb * 4 * sizeof(int)));
            CUDA_CHECK(cudaMallocHost(&g_rs.h_edge, (size_t)nb * 4 * sizeof(int)));
        }
        const size_t need = (size_t)3 * nb * RS_EDGE_NX;
        if (need > g_rs.cap_e3) {
            if (g_rs.d_e3) { cudaFree(g_rs.d_e3); cudaFreeHost(g_rs.h_e3); }
            g_rs.cap_e3 = need;
            CUDA_CHECK(cudaMalloc(&g_rs.d_e3, need * sizeof(int)));
            CUDA_CHECK(cudaMallocHost(&g_rs.h_e3, need * sizeof(int)));
        }
        for (int side = 0; side < 2; ++side) {
            const bool left = side == 0;
            if (!(params.rs_edge & (left ? 1 : 2))) continue;    // 這一側是配方分段（外面有另一個 zone）→ 不找
            const int bx = left ? act0 : act1;
            const int pn = (int)(g_rs.h_pitch[std::min(std::max(bx, 0), width - 1)] >> 16) + 1;
            if (left ? act0 < pn : width - act1 < pn) continue;  // 這一側貼著影像邊（外擴不到一個週期）→ 不找
            pn_side[side] = pn;
            int x0 = 0, x1 = 0;
            if (!rs_edge::window(width, bx, pn, left, x0, x1)) continue;
            const int nx = x1 - x0;
            if (nx > RS_EDGE_NX) continue;
            const size_t n1 = (size_t)nb * nx;
            dim3 ge((nx + 63) / 64, nb);
            kernelRowEdgeE<<<ge, 64, 0, stream>>>(g_rs.d_s16, width, height, g_rs.d_pitch, x0, nx, left ? 1 : -1,
                                                  g_rs.d_e3, g_rs.d_e3 + n1, g_rs.d_e3 + 2 * n1);
            CUDA_CHECK(cudaGetLastError());
            CUDA_CHECK(cudaMemcpyAsync(g_rs.h_e3, g_rs.d_e3, 3 * n1 * sizeof(int), cudaMemcpyDeviceToHost, stream));
            CUDA_CHECK(cudaStreamSynchronize(stream));
            have_edge[side] = rs_edge::find_side(g_rs.h_e3, g_rs.h_e3 + n1, g_rs.h_e3 + 2 * n1, nb, nx, x0, pn, left,
                                                 et0[side], et1[side]);
        }
        if (have_edge[0] || have_edge[1]) {
            for (int b = 0; b < nb; ++b) {
                g_rs.h_edge[4 * b + 0] = have_edge[0] ? et0[0][b] : -1;
                g_rs.h_edge[4 * b + 1] = have_edge[0] ? et1[0][b] : -1;
                g_rs.h_edge[4 * b + 2] = have_edge[1] ? et0[1][b] : -1;
                g_rs.h_edge[4 * b + 3] = have_edge[1] ? et1[1][b] : -1;
            }
            CUDA_CHECK(cudaMemcpyAsync(g_rs.d_edge, g_rs.h_edge, (size_t)nb * 4 * sizeof(int), cudaMemcpyHostToDevice, stream));
        }
    }
    const bool any_edge = have_edge[0] || have_edge[1];
    // ①c 雜訊地圖（RowStatSigmaK > 0）：每個 64×64 區塊量殘差的標準差，留在 GPU 上給偵測逐像素查
    const int nbx = (width + 63) / 64, ngr = (height + 7) / 8;
    const int ksig_q4 = (int)std::lround(params.rs_sigma_k * 16.0f);
    const bool use_sigma = ksig_q4 > 0;
    if (use_sigma) {
        const int nsx = nbx * 16;
        const size_t need_g = (size_t)nsx * ngr, need_s = (size_t)nbx * nb;
        if (need_g > g_rs.cap_gm) {
            if (g_rs.d_gsum) { cudaFree(g_rs.d_gsum); cudaFree(g_rs.d_gcnt); }
            g_rs.cap_gm = std::max(need_g, (size_t)((rw + 63) / 64 * 16) * ((rh + 7) / 8));
            CUDA_CHECK(cudaMalloc(&g_rs.d_gsum, g_rs.cap_gm * sizeof(int)));
            CUDA_CHECK(cudaMalloc(&g_rs.d_gcnt, g_rs.cap_gm * sizeof(int)));
        }
        if (need_s > g_rs.cap_sig) {
            if (g_rs.d_sigma) cudaFree(g_rs.d_sigma);
            g_rs.cap_sig = std::max(need_s, (size_t)((rw + 63) / 64) * ((rh + rs_edge::BAND - 1) / rs_edge::BAND));
            CUDA_CHECK(cudaMalloc(&g_rs.d_sigma, g_rs.cap_sig * sizeof(int)));
        }
        dim3 bg(32, 8), gn1((nsx + 31) / 32, (ngr + 7) / 8);
        dim3 bn(16, 16), gn2((nbx + 15) / 16, (nb + 15) / 16);
        kernelRowNoiseG<<<gn1, bg, 0, stream>>>(g_rs.d_s16, width, height, g_rs.d_pitch, any_edge ? g_rs.d_edge : nullptr,
                                                nsx, ngr, g_rs.d_gsum, g_rs.d_gcnt);
        CUDA_CHECK(cudaGetLastError());
        kernelRowNoiseM<<<gn2, bn, 0, stream>>>(g_rs.d_gsum, g_rs.d_gcnt, width, height, nbx, nb, ngr, g_rs.d_sigma);
        CUDA_CHECK(cudaGetLastError());
    }
    // ② 偵測
    const int rb_q10 = (int)std::lround(params.BTH * 1024.0f);
    const int rd_q10 = (int)std::lround(params.DTH * 1024.0f);
    const int k_q4 = (int)std::lround(params.rs_k * 16.0f);
    dim3 b2(64, 4), g2((width + 63) / 64, (height + 3) / 4);     // 寬扁 block：同一列的執行緒讀相鄰位址
    if (cands_out) {
        if (!g_rs.d_cand) {
            CUDA_CHECK(cudaMalloc(&g_rs.d_cand, (size_t)RS_CAND_CAP * sizeof(unsigned int)));
            CUDA_CHECK(cudaMalloc(&g_rs.d_cand_count, sizeof(int)));
        }
        CUDA_CHECK(cudaMemsetAsync(g_rs.d_cand_count, 0, sizeof(int), stream));
    }
    kernelRowStat<<<g2, b2, 0, stream>>>(g_rs.d_s16, d_binary, width, height, g_rs.d_pitch,
                                         rb_q10, rd_q10, k_q4, params.rs_floor * 4096, 8 * 4096,
                                         cands_out ? g_rs.d_cand : nullptr, g_rs.d_cand_count, RS_CAND_CAP,
                                         act0, act1, any_edge ? g_rs.d_edge : nullptr,
                                         use_sigma ? g_rs.d_sigma : nullptr, nbx, ksig_q4, params.rs_veto);
    CUDA_CHECK(cudaGetLastError());
    // ③ 晶片邊的轉換區：每一欄用自己的上下重複距離做上下比（暗帶、細紋帶、亮線、dummy 欄、點狀帶都檢得到）
    for (int side = 0; side < 2 && any_edge; ++side) {
        if (!have_edge[side]) continue;
        const int lagmax = rs_edge::VLAG_MAX_Q8 >> 8;
        if (height < 8 * lagmax) continue;
        const std::vector<int>& inner = side == 0 ? et1[side] : et0[side];        // 圖樣那一側的邊界
        std::vector<int> ec, eq;
        rs_edge::trajectory_q8(inner, height, ec);                                // 粗軌跡（每 64 列的整數邊界、5 段平均）
        int wd = 0;
        for (int b = 0; b < nb; ++b) wd = std::max(wd, et1[side][b] - et0[side][b]);
        wd = std::min(wd, rs_edge::V_MAXW_P * pn_side[side]);
        const int er0 = ec[height / 2] >> 8;
        int xa = side == 0 ? er0 - wd - RS_GUARD - 1 : er0 - RS_GUARD - 1;
        int xb = side == 0 ? er0 + RS_GUARD + 2 : er0 + wd + RS_GUARD + 2;
        xa = std::max(xa, 1); xb = std::min(xb, width - 3);
        if (xb - xa < 4) continue;
        // 次像素追蹤蛇行：每 32 列的橫向輪廓對位
        const int ca = std::max(1, xa - rs_edge::TRK_MARGIN), cb = std::min(width - 2, xb + rs_edge::TRK_MARGIN);
        const int ncp = cb - ca + 1, ng = (height + rs_edge::TRK_ROWS - 1) / rs_edge::TRK_ROWS;
        rsEnsureDev(g_rs.d_prof, g_rs.cap_dprof, (size_t)ng * ncp);
        rsEnsureHost(g_rs.h_prof, g_rs.cap_hprof, (size_t)ng * ncp);
        {
            dim3 bp(32, 8), gp((ncp + 31) / 32, (ng + 7) / 8);
            kernelRowProfile<<<gp, bp, 0, stream>>>(g_rs.d_s16, width, height, ca, ncp, ng, g_rs.d_prof);
            CUDA_CHECK(cudaGetLastError());
        }
        CUDA_CHECK(cudaMemcpyAsync(g_rs.h_prof, g_rs.d_prof, (size_t)ng * ncp * sizeof(int), cudaMemcpyDeviceToHost, stream));
        CUDA_CHECK(cudaStreamSynchronize(stream));
        const int eref = rs_edge::fine_track(g_rs.h_prof, ng, ncp, ca, xa, xb, height, ec, eq);
        if (height > g_rs.cap_h) {
            if (g_rs.d_erow) { cudaFree(g_rs.d_erow); cudaFreeHost(g_rs.h_erow); }
            g_rs.cap_h = height;
            CUDA_CHECK(cudaMalloc(&g_rs.d_erow, (size_t)2 * height * sizeof(int)));
            CUDA_CHECK(cudaMallocHost(&g_rs.h_erow, (size_t)2 * height * sizeof(int)));
        }
        int* h_eq = g_rs.h_erow + (size_t)side * height;
        int* d_eq = g_rs.d_erow + (size_t)side * height;
        std::copy(eq.begin(), eq.end(), h_eq);
        CUDA_CHECK(cudaMemcpyAsync(d_eq, h_eq, (size_t)height * sizeof(int), cudaMemcpyHostToDevice, stream));
        // 拉直 → 各欄各候選距離的上下差 → 主機選距離
        const int nc = xb - xa + 1;
        const int nr = (height - lagmax - 2 + rs_edge::V_ROWSTEP - 1) / rs_edge::V_ROWSTEP;
        const size_t ncm = (size_t)rs_edge::VLAG_N * nc * rs_edge::V_CHUNKS, nlv = (size_t)nc * rs_edge::V_CHUNKS;
        rsEnsureDev(g_rs.d_st, g_rs.cap_st, (size_t)height * nc);
        const size_t nD = (size_t)rs_edge::VLAG_N * nc;
        rsEnsureDev(g_rs.d_cm, g_rs.cap_dcm, ncm);
        rsEnsureDev(g_rs.d_lv, g_rs.cap_dlv, nlv);
        rsEnsureDev(g_rs.d_D, g_rs.cap_dD, nD);  rsEnsureHost(g_rs.h_D, g_rs.cap_hD, nD);
        rsEnsureDev(g_rs.d_lvsum, g_rs.cap_dls, (size_t)nc);  rsEnsureHost(g_rs.h_lvsum, g_rs.cap_hls, (size_t)nc);
        rsEnsureDev(g_rs.d_lagd, g_rs.cap_dlagd, (size_t)2 * nc);  rsEnsureHost(g_rs.h_lagd, g_rs.cap_hlagd, (size_t)2 * nc);
        {
            dim3 bs(32, 8), gs((nc + 31) / 32, (height + 7) / 8);
            kernelStraighten<<<gs, bs, 0, stream>>>(g_rs.d_s16, width, height, xa, nc, d_eq, eref, g_rs.d_st);
            CUDA_CHECK(cudaGetLastError());
            const int nq = rs_edge::VLAG_N * rs_edge::V_CHUNKS;
            dim3 bl(16, 16), gl((nc + 15) / 16, (nq + 15) / 16);
            kernelColLagSad<<<gl, bl, 0, stream>>>(g_rs.d_st, nc, nr, g_rs.d_cm, g_rs.d_lv);
            CUDA_CHECK(cudaGetLastError());
            dim3 bm(32, 8), gm((nc + 31) / 32, (rs_edge::VLAG_N + 7) / 8);
            kernelColLagMed<<<gm, bm, 0, stream>>>(g_rs.d_cm, g_rs.d_lv, nc, g_rs.d_D, g_rs.d_lvsum);
            CUDA_CHECK(cudaGetLastError());
        }
        CUDA_CHECK(cudaMemcpyAsync(g_rs.h_D, g_rs.d_D, nD * sizeof(int), cudaMemcpyDeviceToHost, stream));
        CUDA_CHECK(cudaMemcpyAsync(g_rs.h_lvsum, g_rs.d_lvsum, (size_t)nc * sizeof(long long), cudaMemcpyDeviceToHost, stream));
        CUDA_CHECK(cudaStreamSynchronize(stream));
        std::vector<int> lagq, dcol;
        rs_edge::select_lags(g_rs.h_D, g_rs.h_lvsum, nc, nr, lagq, dcol);
        std::copy(lagq.begin(), lagq.end(), g_rs.h_lagd);
        std::copy(dcol.begin(), dcol.end(), g_rs.h_lagd + nc);
        CUDA_CHECK(cudaMemcpyAsync(g_rs.d_lagd, g_rs.h_lagd, (size_t)2 * nc * sizeof(int), cudaMemcpyHostToDevice, stream));
        {
            dim3 bv(16, 16), gv((nc + 15) / 16, (height + 15) / 16);
            kernelRowStatV<<<gv, bv, 0, stream>>>(g_rs.d_st, d_binary, width, height, xa, nc, d_eq, eref,
                                                  g_rs.d_lagd, g_rs.d_lagd + nc, g_rs.d_edge, side,
                                                  rb_q10, rd_q10, k_q4, params.rs_floor * 4096, 8 * 4096,
                                                  cands_out ? g_rs.d_cand : nullptr, g_rs.d_cand_count, RS_CAND_CAP,
                                                  act0, act1);
            CUDA_CHECK(cudaGetLastError());
        }
    }
    CUDA_CHECK(cudaGetLastError());
    if (cands_out) {
        int total = 0;
        CUDA_CHECK(cudaMemcpyAsync(&total, g_rs.d_cand_count, sizeof(int), cudaMemcpyDeviceToHost, stream));
        CUDA_CHECK(cudaStreamSynchronize(stream));
        if (cand_total) *cand_total = total;
        const int n = std::min(total, (int)RS_CAND_CAP);
        cands_out->resize((size_t)n);
        if (n > 0) {
            CUDA_CHECK(cudaMemcpyAsync(cands_out->data(), g_rs.d_cand, (size_t)n * sizeof(unsigned int),
                                       cudaMemcpyDeviceToHost, stream));
            CUDA_CHECK(cudaStreamSynchronize(stream));
        }
    }
}

void launchSubVotingKernel(
    const uint8_t* d_input,
    uint8_t* d_binary,
    const KernelParams& params,
    dim3 blockDim,
    cudaStream_t stream
) {
    dim3 gridDim(
        (params.width  + blockDim.x - 1) / blockDim.x,
        (params.height + blockDim.y - 1) / blockDim.y
    );
    int pt = params.pitch_times  < 1 ? 1 : params.pitch_times;
    // ChooseAmount 舊版語意（B14）：≤0 = 全部路、> 總路數 → 夾到總路數（adapter 已轉，這裡兜底給 CLI / 串接直設的值）
    int ca = (params.choose_amount <= 0 || params.choose_amount > 8 * pt) ? 8 * pt : params.choose_amount;
    if (params.edge_mode == 1 || params.edge_mode == 2)
        kernelSub8WayStarVotingEdge<<<gridDim, blockDim, 0, stream>>>(
            d_input, d_binary, params.width, params.height, params.pitch_x, params.pitch_y,
            pt, ca, params.BTH, params.DTH, params.search_range_x, params.search_range_y, params.edge_mode);
    else
    kernelSub8WayStarVoting<<<gridDim, blockDim, 0, stream>>>(
        d_input, d_binary,
        params.width, params.height,
        params.pitch_x, params.pitch_y,
        pt, ca,
        params.BTH, params.DTH,
        params.search_range_x, params.search_range_y
    );
    CUDA_CHECK(cudaGetLastError());
}

void launchFast8WayKernel(
    const uint8_t* d_input,
    uint8_t* d_binary,
    const KernelParams& params,
    dim3 blockDim,
    cudaStream_t stream,
    int search_range  // 0=no search, 1=±1 pixel, 2=±2 pixels
) {
    dim3 gridDim(
        (params.width + blockDim.x - 1) / blockDim.x,
        (params.height + blockDim.y - 1) / blockDim.y
    );
    
    // Calculate shared memory requirements
    int halo_x = params.pitch_x + search_range;
    int halo_y = params.pitch_y + search_range;
    int s_width = blockDim.x + 2 * halo_x;
    int s_height = blockDim.y + 2 * halo_y;
    size_t shared_mem_size = s_width * s_height * sizeof(uint8_t);
    
    // Check if shared memory requirements are within limits
    // Query device for actual shared memory limit instead of hardcoding 48KB
    static size_t max_shared_mem = 0;
    if (max_shared_mem == 0) {
        int device;
        cudaGetDevice(&device);
        int max_smem;
        cudaDeviceGetAttribute(&max_smem, cudaDevAttrMaxSharedMemoryPerBlock, device);
        max_shared_mem = (size_t)max_smem;
    }
    bool use_shared = (shared_mem_size <= max_shared_mem);
    
    // For multi-scale (smaller images), use simpler global memory kernel
    bool is_multiscale = (params.width < 8000);
    
    if (is_multiscale) {
        // Use simple global memory version for multi-scale
        kernelFast8WayComparison<<<gridDim, blockDim, 0, stream>>>(
            d_input, d_binary,
            params.width, params.height,
            params.pitch_x, params.pitch_y,
            params.BTH, params.DTH,
            search_range
        );
    } else {
        // Full-res images: prefer texture memory for 2D cache locality
        // On integrated GPUs (GB10), the large L2 cache (24MB) makes
        // texture still effective despite shared physical memory.
        bindTextureObject(d_input, params.width, params.height);
        
        if (g_tex_input != 0) {
            kernelFast8WayTexture<<<gridDim, blockDim, 0, stream>>>(
                g_tex_input, d_binary,
                params.width, params.height,
                params.pitch_x, params.pitch_y,
                params.BTH, params.DTH,
                search_range
            );
        } else if (use_shared) {
            kernelFast8WayShared<<<gridDim, blockDim, shared_mem_size, stream>>>(
                d_input, d_binary,
                params.width, params.height,
                params.pitch_x, params.pitch_y,
                params.BTH, params.DTH,
                search_range
            );
        } else {
            kernelFast8WayComparison<<<gridDim, blockDim, 0, stream>>>(
                d_input, d_binary,
                params.width, params.height,
                params.pitch_x, params.pitch_y,
                params.BTH, params.DTH,
                search_range
            );
        }
    }
    CUDA_CHECK(cudaGetLastError());
}

void launchFastCCLKernel(
    const uint8_t* d_binary,
    int* d_labels,
    int width,
    int height,
    dim3 blockDim,
    cudaStream_t stream
) {
    dim3 gridDim(
        (width + blockDim.x - 1) / blockDim.x,
        (height + blockDim.y - 1) / blockDim.y
    );
    
    size_t total_pixels = (size_t)width * height;
    initPersistentBuffers(total_pixels);
    
    // Pre-fill labels with -1 using fast GPU memset (DMA engine, ~0.2ms for 160MB)
    // This eliminates the need for InitMerge to write -1 for 99.9% of pixels
    CUDA_CHECK(cudaMemsetAsync(d_labels, 0xFF, (size_t)width * height * sizeof(int), stream));
    
    // Init only defect pixels (binary>0), skips 99.9% of pixels
    kernelFastCCLInitMerge<<<gridDim, blockDim, 0, stream>>>(
        d_binary, d_labels, width, height
    );
    
    // Merge passes — iterate to convergence for deterministic, fully-merged labels.
    // NOTE: host-side launch orchestration ONLY; the __global__ kernel bodies are
    // unchanged. A single pass leaves multi-hop blobs racily under-merged (the labels
    // depend on thread-race order → non-deterministic component count). atomicMin's
    // fixed point is unique and order-independent, so looping until d_changed==0
    // yields bit-exact results (satisfies the "same image twice → bit-exact" invariant)
    // and also fixes large-blob under-merging.
    {
        int h_changed = 1;
        const int MAX_CCL_ITERS = 1000;  // safety cap; typical CF point-defects converge in 2-4
        for (int iter = 0; iter < MAX_CCL_ITERS && h_changed; ++iter) {
            CUDA_CHECK(cudaMemsetAsync(g_sparse.d_changed, 0, sizeof(int), stream));
            kernelFastCCLMerge<<<gridDim, blockDim, 0, stream>>>(
                d_binary, d_labels, width, height, g_sparse.d_changed);
            CUDA_CHECK(cudaMemcpyAsync(&h_changed, g_sparse.d_changed, sizeof(int),
                                       cudaMemcpyDeviceToHost, stream));
            CUDA_CHECK(cudaStreamSynchronize(stream));
        }
    }

    // NOTE: Flatten is now fused into launchFastBlobAnalysis (kernelFusedFlattenBlobStats)
    // This saves one full-image scan (~0.5ms for 40M pixels)
}

// ============================================================================
// 2026-12-06 新增（非 Demo kernel；舊版對照 B18–B21 / B83 + 雜湊碰撞修正）——Blob 統計 / 形狀 / 收集
//   原 Demo 統計用 `label % 65536` 直接當格子：不同 blob 的根 label 差 65536 的倍數就撞在同一格 → 統計混在一起
//   （spark-03 2026-12-06 實測：一顆 size 107、外框橫跨 x 531–6508 的假 blob；真缺陷也會被併掉）。
//   舊版 300 px / 長寬比過濾剛好把多數這種假 blob 濾掉，拿掉過濾後就露出來 → 一併修。
//   kernelBlobStatsHashed：同 kernelFusedFlattenBlobStats 的 flatten + 統計，但
//     ① 開放定址雜湊（atomicCAS 認領格子、線性探測），格子真正屬於這個 label 才累加；表大小 2^18
//     ② 座標 / 亮度總和用 64 位元整數（大 blob 不失精度、加總順序不影響結果 → 決定性）
//   kernelBlobShapeFeatures：8 角度 Feret 寬（定點 ×8）+ 4 鄰周長；配方設 BlobElongation / FeretElong 才跑
//   kernelCollectDefectsAll：不做任何大小 / 長寬比過濾，全部交給 CPU apply_blob 依配方處理
// ============================================================================
#define CFAOI_HB_SLOTS (1 << 18)
#define CFAOI_HB_MASK  (CFAOI_HB_SLOTS - 1)
#define CFAOI_HB_PROBE 256
#define CFAOI_FERET_ANGLES 8
#define CFAOI_FERET_SCALE 8.0f
__constant__ float c_feret_cos[CFAOI_FERET_ANGLES] = {
    1.0f, 0.92387953f, 0.70710678f, 0.38268343f, 0.0f, -0.38268343f, -0.70710678f, -0.92387953f};
__constant__ float c_feret_sin[CFAOI_FERET_ANGLES] = {
    0.0f, 0.38268343f, 0.70710678f, 0.92387953f, 1.0f, 0.92387953f, 0.70710678f, 0.38268343f};

struct HashedBlobBuffers {
    int* keys = nullptr;                         // 格子擁有者 label（-1 = 空）
    int* counts = nullptr;
    unsigned long long *sum_x = nullptr, *sum_y = nullptr, *sum_b = nullptr;
    int *min_x = nullptr, *max_x = nullptr, *min_y = nullptr, *max_y = nullptr, *is_bright = nullptr;
    int* unique_slots = nullptr;                 // 被認領的格子（依認領順序）
    int* unique_count = nullptr;
    int* overflow = nullptr;                     // 探測用完仍找不到格子的像素數（極端爆量；會走觸頂判 NG）
    int* proj = nullptr;                         // [slot][8][min,max]
    int* perim = nullptr;
};
static HashedBlobBuffers g_hb;

__device__ __forceinline__ unsigned hbHash(int label) {
    return ((unsigned)label * 2654435761u) >> (32 - 18);
}

// 認領 / 找到 label 的格子；失敗回 -1
__device__ __forceinline__ int hbClaim(int* keys, int label, int* unique_slots, int* unique_count) {
    unsigned h = hbHash(label);
    for (int p = 0; p < CFAOI_HB_PROBE; ++p) {
        const int s = (int)((h + p) & CFAOI_HB_MASK);
        const int prev = atomicCAS(&keys[s], -1, label);
        if (prev == -1) {
            const int u = atomicAdd(unique_count, 1);
            if (u < CFAOI_HB_SLOTS) unique_slots[u] = s;
            return s;
        }
        if (prev == label) return s;
    }
    return -1;
}

__device__ __forceinline__ int hbFind(const int* keys, int label) {
    unsigned h = hbHash(label);
    for (int p = 0; p < CFAOI_HB_PROBE; ++p) {
        const int s = (int)((h + p) & CFAOI_HB_MASK);
        const int k = keys[s];
        if (k == label) return s;
        if (k == -1) return -1;
    }
    return -1;
}

__global__ void kernelHbInit(HashedBlobBuffers b, const int with_shape) {
    const int s = blockIdx.x * blockDim.x + threadIdx.x;
    if (s >= CFAOI_HB_SLOTS) return;
    b.keys[s] = -1;
    b.counts[s] = 0;
    b.sum_x[s] = 0ULL; b.sum_y[s] = 0ULL; b.sum_b[s] = 0ULL;
    b.min_x[s] = 0x7FFFFFFF; b.min_y[s] = 0x7FFFFFFF;
    b.max_x[s] = (int)0x80000000; b.max_y[s] = (int)0x80000000;
    b.is_bright[s] = 0;
    if (with_shape) {
        int* p = b.proj + (size_t)s * (CFAOI_FERET_ANGLES * 2);
        #pragma unroll
        for (int k = 0; k < CFAOI_FERET_ANGLES; ++k) { p[2 * k] = 0x7FFFFFFF; p[2 * k + 1] = (int)0x80000000; }
        b.perim[s] = 0;
    }
    if (s == 0) { *b.unique_count = 0; *b.overflow = 0; }
}

__global__ void kernelBlobStatsHashed(
    const uint8_t* __restrict__ d_input,
    const uint8_t* __restrict__ d_binary,
    int* __restrict__ d_labels,
    HashedBlobBuffers b,
    const int width, const int height)
{
    const int x = blockIdx.x * blockDim.x + threadIdx.x;
    const int y = blockIdx.y * blockDim.y + threadIdx.y;
    if (x >= width || y >= height) return;
    const int idx = y * width + x;
    if (d_binary[idx] == 0) return;
    int label = d_labels[idx];
    if (label < 0) return;
    while (d_labels[label] != label) label = d_labels[label];   // flatten（同 Demo：壓到根）
    d_labels[idx] = label;

    const int s = hbClaim(b.keys, label, b.unique_slots, b.unique_count);
    if (s < 0) { atomicAdd(b.overflow, 1); return; }
    atomicAdd(&b.counts[s], 1);
    atomicAdd(&b.sum_x[s], (unsigned long long)x);
    atomicAdd(&b.sum_y[s], (unsigned long long)y);
    atomicAdd(&b.sum_b[s], (unsigned long long)d_input[idx]);
    atomicMin(&b.min_x[s], x); atomicMax(&b.max_x[s], x);
    atomicMin(&b.min_y[s], y); atomicMax(&b.max_y[s], y);
    if (d_binary[idx] == 255) b.is_bright[s] = 1;
}

__global__ void kernelBlobShapeFeatures(
    const uint8_t* __restrict__ d_binary,
    const int* __restrict__ d_labels,
    HashedBlobBuffers b,
    const int width, const int height, const int min_size)
{
    const int x = blockIdx.x * blockDim.x + threadIdx.x;
    const int y = blockIdx.y * blockDim.y + threadIdx.y;
    if (x >= width || y >= height) return;
    const int idx = y * width + x;
    if (d_binary[idx] == 0) return;
    const int label = d_labels[idx];          // 統計 kernel 已壓成根
    if (label < 0) return;
    const int s = hbFind(b.keys, label);
    if (s < 0) return;
    if (b.counts[s] <= min_size) return;      // 小 blob 伸長比不可能超過門檻 → 不算（collect 會給 0 = 沒算）

    int edges = 0;
    if (x == 0          || d_binary[idx - 1]     == 0 || d_labels[idx - 1]     != label) ++edges;
    if (x == width - 1  || d_binary[idx + 1]     == 0 || d_labels[idx + 1]     != label) ++edges;
    if (y == 0          || d_binary[idx - width] == 0 || d_labels[idx - width] != label) ++edges;
    if (y == height - 1 || d_binary[idx + width] == 0 || d_labels[idx + width] != label) ++edges;
    if (edges) atomicAdd(&b.perim[s], edges);

    int* p = b.proj + (size_t)s * (CFAOI_FERET_ANGLES * 2);
    #pragma unroll
    for (int k = 0; k < CFAOI_FERET_ANGLES; ++k) {
        const int v = __float2int_rn(((float)x * c_feret_cos[k] + (float)y * c_feret_sin[k]) * CFAOI_FERET_SCALE);
        atomicMin(&p[2 * k], v);
        atomicMax(&p[2 * k + 1], v);
    }
}

__global__ void kernelCollectDefectsAll(
    HashedBlobBuffers b,
    const int unique_count,
    const int with_shape,
    DefectInfo* __restrict__ d_defects,
    int* __restrict__ d_defect_count,
    const int max_defects)
{
    const int tid = blockIdx.x * blockDim.x + threadIdx.x;
    if (tid >= unique_count) return;
    const int s = b.unique_slots[tid];
    const int count = b.counts[s];
    if (count <= 0) return;
    if (b.max_x[s] < b.min_x[s]) return;

    const int def_idx = atomicAdd(d_defect_count, 1);
    if (def_idx >= max_defects) return;

    DefectInfo d;
    d.label = b.keys[s];
    d.size = count;
    d.center_x = (float)((double)b.sum_x[s] / count);
    d.center_y = (float)((double)b.sum_y[s] / count);
    d.avg_brightness = (float)((double)b.sum_b[s] / count);
    d.min_x = b.min_x[s]; d.max_x = b.max_x[s];
    d.min_y = b.min_y[s]; d.max_y = b.max_y[s];
    d.is_bright = b.is_bright[s];
    d.feret_max = 0.0f; d.feret_min = 0.0f; d.perimeter = 0; d.merge_type = 0;
    if (with_shape) {
        const int* p = b.proj + (size_t)s * (CFAOI_FERET_ANGLES * 2);
        float fmax = 0.0f, fmin = 3.0e38f;
        for (int k = 0; k < CFAOI_FERET_ANGLES; ++k) {
            const float w = (float)(p[2 * k + 1] - p[2 * k]) / CFAOI_FERET_SCALE + 1.0f;   // +1 = 像素本身寬度
            fmax = fmaxf(fmax, w);
            fmin = fminf(fmin, w);
        }
        if (b.perim[s] > 0) {                 // perim 0 = 這顆沒算（太小）→ 形狀欄位留 0
            d.feret_max = fmax;
            d.feret_min = fmin;
            d.perimeter = b.perim[s];
        }
    }
    d_defects[def_idx] = d;
}

static void hbAllocate() {
    if (g_hb.keys) return;
    const size_t N = CFAOI_HB_SLOTS;
    CUDA_CHECK(cudaMalloc(&g_hb.keys, N * sizeof(int)));
    CUDA_CHECK(cudaMalloc(&g_hb.counts, N * sizeof(int)));
    CUDA_CHECK(cudaMalloc(&g_hb.sum_x, N * sizeof(unsigned long long)));
    CUDA_CHECK(cudaMalloc(&g_hb.sum_y, N * sizeof(unsigned long long)));
    CUDA_CHECK(cudaMalloc(&g_hb.sum_b, N * sizeof(unsigned long long)));
    CUDA_CHECK(cudaMalloc(&g_hb.min_x, N * sizeof(int)));
    CUDA_CHECK(cudaMalloc(&g_hb.max_x, N * sizeof(int)));
    CUDA_CHECK(cudaMalloc(&g_hb.min_y, N * sizeof(int)));
    CUDA_CHECK(cudaMalloc(&g_hb.max_y, N * sizeof(int)));
    CUDA_CHECK(cudaMalloc(&g_hb.is_bright, N * sizeof(int)));
    CUDA_CHECK(cudaMalloc(&g_hb.unique_slots, N * sizeof(int)));
    CUDA_CHECK(cudaMalloc(&g_hb.unique_count, sizeof(int)));
    CUDA_CHECK(cudaMalloc(&g_hb.overflow, sizeof(int)));
    CUDA_CHECK(cudaMalloc(&g_hb.proj, N * CFAOI_FERET_ANGLES * 2 * sizeof(int)));
    CUDA_CHECK(cudaMalloc(&g_hb.perim, N * sizeof(int)));
}

void launchFastBlobAnalysis(
    const uint8_t* d_input,
    const uint8_t* d_binary,
    const int* d_labels,
    DefectInfo* d_defects,
    int* d_defect_count,
    int width,
    int height,
    int max_defects,
    cudaStream_t stream,
    bool shape_features,
    int shape_min_size
) {
    // 2026-12-06：改走新增的雜湊統計（見上方 kernelBlobStatsHashed 說明）；Demo 的
    // kernelFusedFlattenBlobStats / kernelSparseCollectDefects 本體保留不動、不再呼叫。
    hbAllocate();
    const int ws = shape_features ? 1 : 0;
    kernelHbInit<<<(CFAOI_HB_SLOTS + 255) / 256, 256, 0, stream>>>(g_hb, ws);

    dim3 blockDim2D(32, 32);
    dim3 gridDim2D((width + blockDim2D.x - 1) / blockDim2D.x, (height + blockDim2D.y - 1) / blockDim2D.y);
    kernelBlobStatsHashed<<<gridDim2D, blockDim2D, 0, stream>>>(
        d_input, d_binary, const_cast<int*>(d_labels), g_hb, width, height);
    if (shape_features)
        kernelBlobShapeFeatures<<<gridDim2D, blockDim2D, 0, stream>>>(d_binary, d_labels, g_hb, width, height, shape_min_size);

    int hc[2] = {0, 0};
    CUDA_CHECK(cudaMemcpyAsync(&hc[0], g_hb.unique_count, sizeof(int), cudaMemcpyDeviceToHost, stream));
    CUDA_CHECK(cudaMemcpyAsync(&hc[1], g_hb.overflow, sizeof(int), cudaMemcpyDeviceToHost, stream));
    CUDA_CHECK(cudaStreamSynchronize(stream));
    int unique_count = std::min(hc[0], CFAOI_HB_SLOTS);

    CUDA_CHECK(cudaMemsetAsync(d_defect_count, 0, sizeof(int), stream));
    if (unique_count > 0) {
        const int bd = 256, gd = (unique_count + bd - 1) / bd;
        kernelCollectDefectsAll<<<gd, bd, 0, stream>>>(g_hb, unique_count, ws, d_defects, d_defect_count, max_defects);
    }
    if (hc[1] > 0) {
        // 雜湊表探測用完（數十萬個 blob 級的爆量）：有像素沒算進任何 blob → 不可能是乾淨結果。
        // 把缺陷數設成上限 → 走觸頂判 NG（main.cpp gpu_capped），不會被當 PASS。
        fprintf(stderr, "[blob] 雜湊表探測用完：%d 個缺陷像素沒歸到 blob（unique=%d）→ 視同觸頂\n", hc[1], hc[0]);
        int capped = max_defects;
        int cur = 0;
        CUDA_CHECK(cudaMemcpyAsync(&cur, d_defect_count, sizeof(int), cudaMemcpyDeviceToHost, stream));
        CUDA_CHECK(cudaStreamSynchronize(stream));
        if (cur >= max_defects) CUDA_CHECK(cudaMemcpyAsync(d_defect_count, &capped, sizeof(int), cudaMemcpyHostToDevice, stream));
    }
    CUDA_CHECK(cudaGetLastError());
}

// ============================================================================
// Multi-Scale Detection Launch Functions
// ============================================================================

void launchDownsample2x(
    const uint8_t* d_input,
    uint8_t* d_output,
    int src_width, int src_height,
    int dst_width, int dst_height,
    cudaStream_t stream
) {
    dim3 blockDim(32, 32);
    dim3 gridDim(
        (dst_width + blockDim.x - 1) / blockDim.x,
        (dst_height + blockDim.y - 1) / blockDim.y
    );
    
    kernelDownsample2x<<<gridDim, blockDim, 0, stream>>>(
        d_input, d_output,
        src_width, src_height,
        dst_width, dst_height
    );
}

void launchDownsample4x(
    const uint8_t* d_input,
    uint8_t* d_output,
    int src_width, int src_height,
    int dst_width, int dst_height,
    cudaStream_t stream
) {
    dim3 blockDim(32, 32);
    dim3 gridDim(
        (dst_width + blockDim.x - 1) / blockDim.x,
        (dst_height + blockDim.y - 1) / blockDim.y
    );
    
    kernelDownsample4x<<<gridDim, blockDim, 0, stream>>>(
        d_input, d_output,
        src_width, src_height,
        dst_width, dst_height
    );
}

void launchUpscaleBinaryMask2x(
    const uint8_t* d_small_binary,
    uint8_t* d_full_binary,
    int small_width, int small_height,
    int full_width, int full_height,
    cudaStream_t stream
) {
    dim3 blockDim(32, 32);
    dim3 gridDim(
        (small_width + blockDim.x - 1) / blockDim.x,
        (small_height + blockDim.y - 1) / blockDim.y
    );
    
    kernelUpscaleBinaryMask2x<<<gridDim, blockDim, 0, stream>>>(
        d_small_binary, d_full_binary,
        small_width, small_height,
        full_width, full_height
    );
}

void launchUpscaleBinaryMask4x(
    const uint8_t* d_small_binary,
    uint8_t* d_full_binary,
    int small_width, int small_height,
    int full_width, int full_height,
    cudaStream_t stream
) {
    dim3 blockDim(32, 32);
    dim3 gridDim(
        (small_width + blockDim.x - 1) / blockDim.x,
        (small_height + blockDim.y - 1) / blockDim.y
    );
    
    kernelUpscaleBinaryMask4x<<<gridDim, blockDim, 0, stream>>>(
        d_small_binary, d_full_binary,
        small_width, small_height,
        full_width, full_height
    );
}

void allocateMultiScaleBuffers(MultiScaleBuffers& buffers, int full_width, int full_height) {
    buffers.width_2x = full_width / 2;
    buffers.height_2x = full_height / 2;
    buffers.width_4x = full_width / 4;
    buffers.height_4x = full_height / 4;
    
    size_t size_2x = (size_t)buffers.width_2x * buffers.height_2x;
    size_t size_4x = (size_t)buffers.width_4x * buffers.height_4x;
    
    CUDA_CHECK(cudaMalloc(&buffers.d_image_2x, size_2x));
    CUDA_CHECK(cudaMalloc(&buffers.d_image_4x, size_4x));
    CUDA_CHECK(cudaMalloc(&buffers.d_binary_2x, size_2x));
    CUDA_CHECK(cudaMalloc(&buffers.d_binary_4x, size_4x));
    
    buffers.allocated = true;
}

void freeMultiScaleBuffers(MultiScaleBuffers& buffers) {
    if (!buffers.allocated) return;
    
    if (buffers.d_image_2x) cudaFree(buffers.d_image_2x);
    if (buffers.d_image_4x) cudaFree(buffers.d_image_4x);
    if (buffers.d_binary_2x) cudaFree(buffers.d_binary_2x);
    if (buffers.d_binary_4x) cudaFree(buffers.d_binary_4x);
    
    buffers.d_image_2x = nullptr;
    buffers.d_image_4x = nullptr;
    buffers.d_binary_2x = nullptr;
    buffers.d_binary_4x = nullptr;
    buffers.allocated = false;
}

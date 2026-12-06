// rs_emu — RowStat kernel 的 CPU 模擬執行（2026-12-06）
// 沒有 nvcc / GPU 的機器（DownGrab）用 g++ 直接編 ip/src/gpu/cuda_kernels.cu 的 RowStat 區段（原封不動，見 gen.py），
// 跑一個 zone 子圖、輸出候選像素與追到的邊 → 和 Python 原型（tools/eval/edge_dyn_proto.py）比對。改 kernel 先在這裡驗，再派 Spark。
// 用法：rs_emu <子圖.raw> <w> <h> <pitch_x> <pitch_y> <R> <K> <floor> <act_x0> <act_x1> <rs_x0> <edge 0–3> <輸出.bin> [週期表寬 週期...]
#include "cuda_kernels.h"
#define CUDA_CHECK(x) (void)(x)
#include "rowstat_edge.h"
#include <fstream>
#include <string>
#include "rs_seg.inc"
int main(int argc, char** argv)
{
    if (argc < 14) { std::fprintf(stderr, "參數不足\n"); return 2; }
    const int w = std::atoi(argv[2]), h = std::atoi(argv[3]);
    std::vector<uint8_t> img((size_t)w * h), bin((size_t)w * h);
    std::ifstream f(argv[1], std::ios::binary);
    f.read((char*)img.data(), (std::streamsize)img.size());
    if (!f) { std::fprintf(stderr, "讀不到影像\n"); return 2; }
    KernelParams p{};
    p.width = w; p.height = h; p.pitch_x = std::atoi(argv[4]); p.pitch_y = std::atoi(argv[5]);
    p.BTH = p.DTH = (float)std::atof(argv[6]); p.rs_k = (float)std::atof(argv[7]); p.rs_floor = std::atoi(argv[8]);
    p.rs_smooth = 1; p.rs_act_x0 = std::atoi(argv[9]); p.rs_act_x1 = std::atoi(argv[10]); p.rs_x0 = std::atoi(argv[11]);
    if (const char* pv = std::getenv("RS_VETO")) p.rs_veto = std::atoi(pv);                // 取樣相位否決（預設 1）
    if (const char* sk = std::getenv("RS_SIGMA_K")) p.rs_sigma_k = (float)std::atof(sk);   // 雜訊自適應下限（0 = 關）
    p.rs_edge = std::atoi(argv[12]);     // 0 = 不找邊、1 = 左、2 = 右、3 = 兩側
    std::vector<float> tab;
    if (argc > 15) { p.rs_ptab_w = std::atoi(argv[14]); for (int i = 15; i < argc; ++i) tab.push_back((float)std::atof(argv[i])); p.rs_ptab = tab.data(); p.rs_ptab_n = (int)tab.size(); }
    std::vector<float> cca, ccb;                                  // 逐欄校正表（RS_COLCAL=<IPnn.colcal>；整張影像寬）
    if (const char* cf = std::getenv("RS_COLCAL")) {
        std::ifstream fc(cf); std::string magic; int ver = 0, cw = 0;
        if (fc >> magic >> ver >> cw && magic == "CFAOI_COLCAL" && cw > 0) {
            cca.resize(cw); ccb.resize(cw);
            for (int i = 0; i < cw; ++i) fc >> cca[i] >> ccb[i];
            p.rs_cc_a = cca.data(); p.rs_cc_b = ccb.data(); p.rs_cc_w = cw;
        }
    }
    std::vector<unsigned int> cands; int total = 0; float pmin = 0, pmax = 0;
    launchRowStatKernel(img.data(), bin.data(), p, nullptr, &pmin, &pmax, &cands, &total);
    std::ofstream o(argv[13], std::ios::binary);
    o.write((const char*)cands.data(), (std::streamsize)(cands.size() * sizeof(unsigned int)));
    const int nb = (h + 63) / 64;
    std::printf("cands %d pitch %.3f-%.3f", total, pmin, pmax);
    if (g_rs.h_edge && p.rs_edge) {
        const int* e = g_rs.h_edge + 4 * (nb / 2);
        std::printf(" edge_mid L(%d,%d) R(%d,%d) first L(%d,%d) R(%d,%d)", e[0], e[1], e[2], e[3], g_rs.h_edge[0], g_rs.h_edge[1], g_rs.h_edge[2], g_rs.h_edge[3]);
    }
    std::printf("\n");
    return 0;
}

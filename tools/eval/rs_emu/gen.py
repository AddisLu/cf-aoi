#!/usr/bin/env python3
"""把 ip/src/gpu/cuda_kernels.cu 的 RowStat 區段（kernel + launchRowStatKernel）原封不動抽出來，
只把 kernel<<<grid, block, 0, stream>>>(args) 換成 CPU 模擬的 emu_launch(...) → 供 rs_emu.cpp 以 g++ 編譯。"""
import re, sys
src = open(sys.argv[1], encoding='utf-8').read()
a = src.index('#define RS_CANDS 65')
b = src.index('void launchRowStatKernel')
e = src.index('\n}\n', b) + 3
seg = src[a:e]
SYNC = {'kernelRowPitchSad', 'kernelColPitchSad'}
def rep(m):
    name, cfg, args = m.group(1), m.group(2), m.group(3)
    parts = [p.strip() for p in cfg.split(',')]
    return 'emu_launch(dim3(%s), dim3(%s), %s, [&]() { %s(%s); });' % (parts[0], parts[1], 'true' if name in SYNC else 'false', name, args)
seg, n = re.subn(r'(kernel\w+)<<<(.*?)>>>\((.*?)\);', rep, seg, flags=re.S)
open(sys.argv[2], 'w', encoding='utf-8').write('// 由 gen.py 自動產生（%d 個 kernel 呼叫）；不要手改\n' % n + seg)
print('kernel 呼叫', n)

// source_guard_verify — SourceSaveGuard 的離線驗證（純 CPU）。跑法：./source_guard_verify，預期全 PASS、exit 0。
#include <cstdio>
#include "image_source/source_save_guard.h"

struct Fake : SourceSaveGuard {
    Fake() : SourceSaveGuard("") {}
    uint64_t total = 4000, avail = 4000;
    bool disk(uint64_t& t, uint64_t& a) const override { t = total; a = avail; return true; }
};
static int fails = 0;
static void check(const char* n, bool ok) { printf("  %s  %s\n", ok ? "PASS" : "FAIL", n); fails += !ok; }
// 一趟：cams 支相機 × 58 張，每張 1 單位。回存了幾張。
static int run(Fake& g, const char* tok, int max, int cams = 3, uint32_t panel = 7, bool use_disk = false, int from = 0) {
    int n = 0;
    for (int s = from; s < 58; ++s) for (int c = 1; c <= cams; ++c)
        if (g.allow(true, tok, max, panel, c, s, 58, 1)) { ++n; if (use_disk) --g.avail; }
    return n;
}
int main() {
    { Fake g; check("片號都一樣，存滿 2 趟就停", run(g,"a",2)==174 && run(g,"a",2)==174 && run(g,"a",2)==0 && g.status().stopped=="limit" && g.status().passes==2);
      check("同一個 token 重送配方（換片號）→ 不重新計數", run(g,"a",2,3,8)==0);
      check("再按一次套用（換 token）→ 重新計數", run(g,"b",1)==174 && run(g,"b",1)==0); }
    { Fake g; int n=0; for (int i=0;i<5;++i) n+=run(g,"a",0); check("0 = 不限趟數", n==870); }
    { Fake g; g.avail=600+174*2+50; int a=run(g,"a",0,3,7,true), b=run(g,"a",0,3,7,true), c=run(g,"a",0,3,7,true);
      check("硬碟：放不下整趟就不開始（不留半趟）", a==174 && b==174 && c==0 && g.status().stopped=="disk" && g.avail>=600); }
    { Fake g; g.avail=600+20; int a=run(g,"a",0,3,7,true); check("第一趟就不夠 → 到保留線立刻停", a==20 && g.status().stopped=="disk" && g.avail==600); }
    { Fake g; g.allow(true,"a",1,7,1,0,58,1); g.allow(true,"a",1,7,1,3,58,1); check("中間掉張不算新的一趟", g.allow(true,"a",1,7,1,9,58,1) && g.status().passes==1); }
    { Fake g; run(g,"a",1); g.allow(false,"a",1,7,1,0,58,1); check("關掉 → 狀態清空", !g.status().on && g.status().passes==0); }
    printf(fails ? "%d 項失敗\n" : "全數通過\n", fails); return fails ? 1 : 0;
}

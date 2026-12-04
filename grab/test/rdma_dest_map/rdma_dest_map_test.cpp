// rdma_dest_map 解析測試（純邏輯，不需相機/RDMA）。建置與執行見同目錄 README.md。
#include "rdma_dest_map.h"
#include <cstdio>

static int g_fail = 0, g_n = 0;
#define CHECK(cond) do { ++g_n; if (!(cond)) { ++g_fail; printf("FAIL %s:%d  %s\n", __FILE__, __LINE__, #cond); } } while (0)

static bool parse(const char* txt, RdmaDestMap& m, std::string& err) {
    return rdma_dest_map_from_json(nlohmann::json::parse(txt), m, err);
}

int main() {
    RdmaDestMap m; std::string err;

    // 1. 規格範例：default + cams
    CHECK(parse(R"({"default":"192.168.17.1:18515","cams":{"0":"192.168.17.1:18515","5":"192.168.177.12:18515"}})", m, err));
    CHECK(m.default_dest == "192.168.17.1:18515");
    CHECK(m.cams.size() == 2 && m.cams[5] == "192.168.177.12:18515" && m.cams[0] == "192.168.17.1:18515");

    // 2. dests 陣列寫法 + 與 cams 並用（同台同目的地重複 OK）
    CHECK(parse(R"({"_note":"comment","dests":{"10.0.0.2:18515":[1,2,3]},"cams":{"3":"10.0.0.2:18515"}})", m, err));
    CHECK(m.default_dest.empty() && m.cams.size() == 3 && m.cams[2] == "10.0.0.2:18515");

    // 3. 空物件合法（等同沒分流）
    CHECK(parse("{}", m, err) && m.cams.empty() && m.default_dest.empty());

    // 4. 錯誤：同台兩個不同目的地
    CHECK(!parse(R"({"cams":{"3":"10.0.0.1:1"},"dests":{"10.0.0.2:1":[3]}})", m, err));
    CHECK(err.find("重複") != std::string::npos);
    // 5. 錯誤：目的地格式
    CHECK(!parse(R"({"cams":{"3":"10.0.0.1"}})", m, err));
    CHECK(!parse(R"({"cams":{"3":"10.0.0.1:abc"}})", m, err));
    CHECK(!parse(R"({"cams":{"3":"10.0.0.1:70000"}})", m, err));
    CHECK(!parse(R"({"default":":18515"})", m, err));
    CHECK(!parse(R"({"default":5})", m, err));
    // 6. 錯誤：cam_id 鍵非整數 / 越界 / 陣列內非整數
    CHECK(!parse(R"({"cams":{"CCD05":"10.0.0.1:1"}})", m, err));
    CHECK(!parse(R"({"cams":{"70000":"10.0.0.1:1"}})", m, err));
    CHECK(!parse(R"({"cams":{"-1":"10.0.0.1:1"}})", m, err));
    CHECK(!parse(R"({"dests":{"10.0.0.1:1":["5"]}})", m, err));
    // 7. 錯誤：未知鍵（打錯字不可默默忽略）、型別錯
    CHECK(!parse(R"({"cam":{"3":"10.0.0.1:1"}})", m, err));
    CHECK(err.find("未知") != std::string::npos);
    CHECK(!parse(R"({"cams":[1,2]})", m, err));
    CHECK(!parse(R"([1,2])", m, err));

    // 8. 檔案載入：不存在 / JSON 壞
    CHECK(!rdma_dest_map_load("/nonexistent/x.json", m, err));

    printf("%s（%d 項，失敗 %d）\n", g_fail ? "有失敗" : "全數通過", g_n, g_fail);
    return g_fail ? 1 : 0;
}

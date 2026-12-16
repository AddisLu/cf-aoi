"""CCD 模組化：名稱解析、全線排序、基準選擇。

全線 37 支由左到右：M1、M2、M3、C1（中間第 19 支）、M4、M5、M6；
每個模組 6 支，模組內畫面由左到右是 _6 → _1（M1、M3、M4 實測如此）。
實驗室一次只裝一個模組時，一切照舊（單一模組、基準 _4）。
"""
import re

MODULE_ORDER = ["M1", "M2", "M3", "C1", "M4", "M5", "M6"]   # 全線由左到右
REF_SUFFIX = 4          # 單一模組時的基準：結尾 _4
CENTER = "C1"           # 全線（多個模組）時的基準


def split_name(name):
    """'M4_6' → ('M4', 6)；'C1' → ('C1', None)；其他名稱 → (名稱, 結尾數字或 None)。"""
    if "_" in name:
        mod, tail = name.rsplit("_", 1)
        return mod, (int(tail) if tail.isdigit() else None)
    if name in MODULE_ORDER:
        return name, None
    # 沒有「模組_編號」格式（例如序號 0815-0003）：全部歸成同一組（""），只用結尾數字排序
    m = re.search(r"(\d+)$", name)
    return "", (int(m.group(1)) if m else None)


def module_of(name):
    return split_name(name)[0]


def _key(name):
    mod, num = split_name(name)
    rank = MODULE_ORDER.index(mod) if mod in MODULE_ORDER else len(MODULE_ORDER)
    # 模組內數字大的在左；認不得的名稱排最後、依名稱
    return (rank, mod if rank == len(MODULE_ORDER) else "", -(num if num is not None else 0), name)


def auto_order(names):
    """全線由左到右的順序：先依模組（M1…M3、C1、M4…M6），模組內 _6 → _1。"""
    return sorted(names, key=_key)


def modules(names):
    """出現的模組（由左到右），例如 ['M4'] 或 ['M1', …, 'C1', …, 'M6']。"""
    out = []
    for n in auto_order(names):
        m = module_of(n)
        if m not in out:
            out.append(m)
    return out


def members(names, mod):
    """某模組的相機（由左到右）。"""
    return [n for n in auto_order(names) if module_of(n) == mod]


def auto_ref(names):
    """基準：只有一個模組 → 該模組結尾 _4；多個模組 → 中間的 C1（沒有 C1 就取排列中間那支）。"""
    names = list(names)
    if not names:
        return ""
    mods = modules(names)
    order = auto_order(names)
    if len(mods) > 1:
        if CENTER in names:
            return CENTER
        return order[len(order) // 2]
    hit = [n for n in order if split_name(n)[1] == REF_SUFFIX]
    return hit[0] if hit else order[len(order) // 2]


def scope_label(names, mod=None):
    """下拉選單文字：'全線（37 支）' 或 'M4（6 支）'。"""
    if mod is None:
        return f"全線（{len(names)} 支）"
    return f"{mod}（{len(members(names, mod))} 支）"

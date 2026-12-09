"""drivers.py — 交換器驅動（可抽換）。

實驗室現在是廠商借用的 HPE 5945（Comware，console 線）；正式上線是 NVIDIA SN2201，
指令與連線方式都不同。所以交換器的動作全部走這層介面，上面的 plantctl 不認型號。

新增一台型號 = 在這裡多一個 class + 註冊一行，其餘程式不用改。
"""
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / 'tools' / 'triage'))


class DriverError(Exception):
    pass


class SwitchDriver:
    """所有驅動的共同介面。open() 回傳一個 context manager，裡面至少要有：

        .name                       交換器自己報的名字
        .ports()  -> {port: {...}}  埠況
        .macs()   -> {mac: port}    MAC 表
        .set_desc(port, text)       設定埠描述
        .set_speed(port, value)     設定速率（None = 自動協商）
        .set_edged(port, on)        STP edged-port
    """
    name = 'base'

    def __init__(self, spec):
        self.spec = spec

    def open(self):
        raise NotImplementedError


class ComwareDriver(SwitchDriver):
    """HPE FlexFabric 5945（Comware）— 經 USB console，重用 tools/triage/switch_console.py。

    注意：序列埠同時只能一個程式用；跑之前先確認沒有別的工具開著 console。
    """
    name = 'comware'

    def open(self):
        try:
            from switch_console import Switch, SwitchError
        except ImportError as e:
            raise DriverError(f'載不到 switch_console：{e}')
        try:
            sw = Switch(self.spec.get('console', '/dev/ttyUSB0'), self.spec.get('baud', 9600))
        except SwitchError as e:
            raise DriverError(str(e))
        return _ComwareSession(sw)


class _ComwareSession:
    def __init__(self, sw):
        self.sw = sw
        self.name = sw.name

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.sw.close()

    def cmd(self, line, wait=4.0):
        """直接下一行指令（唯讀查詢用的逃生口；設定請走下面的 set_* 方法）。"""
        return self.sw.cmd(line, wait)

    def ports(self):
        return self.sw.ports()

    def macs(self):
        return self.sw.macs()

    def serial(self):
        """機身序號（display device manuinfo；唯讀）。換交換機偵測用。"""
        return parse_manuinfo_serial(self.sw.cmd('display device manuinfo', 6))

    def port_config(self, port):
        return self.sw.cmd(f'display current-configuration interface {_long(port)}', 6)

    def set_desc(self, port, text):
        return self.sw._sys(f'interface {_long(port)}', f'description {text}', 'quit')

    def set_edged(self, port, on=True):
        cmd = 'stp edged-port' if on else 'undo stp edged-port'
        return self.sw._sys(f'interface {_long(port)}', cmd, 'quit')

    def set_speed(self, port, value):
        return self.sw.speed(_long(port), value)

    def save(self):
        out = self.sw.cmd('save force', 8)
        return out


def parse_manuinfo_serial(text):
    """Comware `display device manuinfo` → 第一個（機身 / 主控板）DEVICE_SERIAL_NUMBER；找不到回 ''。
    電源、風扇、光模組也各有序號，排在機身後面 → 只取第一個。"""
    import re
    m = re.search(r'DEVICE_SERIAL_NUMBER\s*:\s*(\S+)', text or '')
    return m.group(1) if m and m.group(1).upper() not in ('NONE', 'N/A') else ''


def _long(port):
    """ports() 回的是縮寫（HGE1/0/27），設定指令要全名（HundredGigE1/0/27）。"""
    table = {'HGE': 'HundredGigE', 'WGE': 'Twenty-FiveGigE', 'XGE': 'Ten-GigabitEthernet',
             'FGE': 'FortyGigE', 'GE': 'GigabitEthernet'}
    for short, full in table.items():
        if port.startswith(short) and not port.startswith(full):
            return full + port[len(short):]
    return port


class Sn2201Driver(SwitchDriver):
    """NVIDIA SN2201（Cumulus / NVUE）— 尚未到貨，佔位。

    到貨後在這裡實作：連線多半是 ssh 而不是 console，指令是 `nv set interface ...`。
    介面保持和 ComwareDriver 一樣，plantctl 不用改。
    """
    name = 'sn2201'

    def open(self):
        raise DriverError('SN2201 驅動尚未實作（交換器還沒到）。'
                          '到貨後在 tools/plant/drivers.py 的 Sn2201Driver 補上即可，上層不用改。')


class UnmanagedDriver(SwitchDriver):
    """非管理型交換機（控制網 1G，插上就通）：沒有 console 可讀。
    model.Plant.switches 已經把它濾掉，正常不會走到這裡；萬一有人直接拿 spec 來開，給一句看得懂的錯。"""
    name = 'none'

    def open(self):
        raise DriverError(f'{self.spec.get("id", "")} 是非管理型交換機（driver none），沒有 console / MAC 表可讀')


REGISTRY = {
    'comware': ComwareDriver,
    'comware5945': ComwareDriver,
    'sn2201': Sn2201Driver,
    'none': UnmanagedDriver,
    'unmanaged': UnmanagedDriver,
}


def get_driver(spec):
    key = (spec or {}).get('driver', '')
    cls = REGISTRY.get(key)
    if cls is None:
        raise DriverError(f'不認得的交換器 driver：{key!r}（有：{", ".join(sorted(REGISTRY))}）')
    return cls(spec)

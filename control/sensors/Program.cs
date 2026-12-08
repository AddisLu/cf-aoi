// CfAoiSensors：Control 本機硬體溫度感測（SYSTEM 排程常駐）。
// 用法：CfAoiSensors.exe [輸出路徑，預設 D:\cf-aoi\control\host_sensors.json] [--once] [--interval 秒]
// 只讀感測器，不改任何硬體設定（不控風扇、不改電壓）。
using System.Text.Json;
using System.Text.Json.Nodes;
using LibreHardwareMonitor.Hardware;

const string Release = "V.Sensors.2026.12.01";   // 發行版號（docs/VERSIONS.md）：2026 年 12 月第一版
var outPath = args.FirstOrDefault(a => !a.StartsWith("--")) ?? @"D:\cf-aoi\control\host_sensors.json";
bool once = args.Contains("--once");
int interval = 30;
var iv = Array.IndexOf(args, "--interval");
if (iv >= 0 && iv + 1 < args.Length && int.TryParse(args[iv + 1], out var n) && n >= 5) interval = n;

var computer = new Computer
{
    IsCpuEnabled = true, IsMotherboardEnabled = true, IsStorageEnabled = true,
    IsGpuEnabled = false, IsMemoryEnabled = false, IsNetworkEnabled = false, IsControllerEnabled = false,
};
computer.Open();

while (true)
{
    try { Write(Sample(computer), outPath); }
    catch (Exception ex) { Write(new JsonObject { ["at"] = Now(), ["error"] = ex.Message }, outPath); }
    if (once) break;
    Thread.Sleep(TimeSpan.FromSeconds(interval));
}
computer.Close();
return 0;

static double Now() => DateTimeOffset.UtcNow.ToUnixTimeMilliseconds() / 1000.0;

static JsonObject Sample(Computer c)
{
    var cpu = new JsonArray();
    var disks = new JsonArray();
    var board = new JsonArray();
    var fans = new JsonArray();
    foreach (var hw in c.Hardware)
    {
        hw.Update();
        foreach (var sub in hw.SubHardware) sub.Update();
        var all = hw.Sensors.Concat(hw.SubHardware.SelectMany(s => s.Sensors)).ToList();
        var temps = all.Where(s => s.SensorType == SensorType.Temperature && s.Value is > -40 and < 200).ToList();
        switch (hw.HardwareType)
        {
            case HardwareType.Cpu:
            {
                var pkg = temps.FirstOrDefault(s => s.Name.Contains("Package", StringComparison.OrdinalIgnoreCase))
                          ?? temps.FirstOrDefault(s => s.Name.Contains("Tctl", StringComparison.OrdinalIgnoreCase));
                // Intel 舊款「CPU Core #n」、Arrow Lake「P-Core #n / E-Core #n」；排除「Distance to TjMax」「Average」「Max」
                var cores = temps.Where(s => s.Name.Contains("Core", StringComparison.OrdinalIgnoreCase)
                                             && s.Name.Contains('#')
                                             && !s.Name.Contains("Distance", StringComparison.OrdinalIgnoreCase)).ToList();
                cpu.Add(new JsonObject
                {
                    ["name"] = hw.Name,
                    ["package"] = R(pkg?.Value),
                    ["core_max"] = R(cores.Count > 0 ? cores.Max(s => s.Value) : null),
                    ["sensors"] = temps.Count,
                });
                break;
            }
            case HardwareType.Storage:
                if (temps.Count > 0)
                    disks.Add(new JsonObject
                    {
                        ["name"] = hw.Name,
                        ["temp"] = R(temps.First().Value),       // 第一個 = 複合 / 主溫度
                        ["temp_max"] = R(temps.Max(s => s.Value)),
                        ["life_left"] = R(all.FirstOrDefault(s => s.SensorType == SensorType.Level
                                            && s.Name.Contains("Life", StringComparison.OrdinalIgnoreCase))?.Value),
                    });
                break;
            case HardwareType.Motherboard:
                foreach (var t in temps)
                    board.Add(new JsonObject { ["name"] = t.Name, ["temp"] = R(t.Value) });
                foreach (var f in all.Where(s => s.SensorType == SensorType.Fan && s.Value is not null))
                    fans.Add(new JsonObject { ["name"] = f.Name, ["rpm"] = R(f.Value) });
                break;
        }
    }
    return new JsonObject { ["at"] = Now(), ["version"] = Release, ["cpu"] = cpu, ["disks"] = disks, ["board"] = board, ["fans"] = fans };
}

static double? R(float? v) => v is null ? null : Math.Round(v.Value, 1);

static void Write(JsonObject o, string path)
{
    Directory.CreateDirectory(Path.GetDirectoryName(Path.GetFullPath(path))!);
    var tmp = path + ".tmp";
    File.WriteAllText(tmp, o.ToJsonString(new JsonSerializerOptions { WriteIndented = true }));
    File.Move(tmp, path, overwrite: true);
}

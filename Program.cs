using System.Diagnostics;
using System.Text.Json;
using System.Text.Json.Serialization;
using LibreHardwareMonitor.Hardware;

const int PollIntervalMilliseconds = 1500;

using var cancellation = new CancellationTokenSource();
Console.CancelKeyPress += (_, eventArgs) =>
{
    eventArgs.Cancel = true;
    cancellation.Cancel();
};

var computer = new Computer
{
    IsBatteryEnabled = true,
    IsCpuEnabled = true,
    IsGpuEnabled = true,
    IsMemoryEnabled = true,
    IsMotherboardEnabled = true,
    IsStorageEnabled = true,
    IsNetworkEnabled = true,
    IsPowerMonitorEnabled = true,
    IsPsuEnabled = true,
    IsControllerEnabled = true
};

var jsonOptions = new JsonSerializerOptions
{
    Converters = { new JsonStringEnumConverter() }
};

try
{
    computer.Open();
}
catch (Exception exception)
{
    LogError("Opening hardware monitor", exception);
}

while (!cancellation.IsCancellationRequested)
{
    var cycleStart = Stopwatch.GetTimestamp();

    try
    {
        foreach (var hardware in computer.Hardware)
        {
            UpdateHardware(hardware);
        }

        var snapshot = new PollSnapshot(
            DateTimeOffset.UtcNow,
            computer.Hardware.Select(CreateHardwareSnapshot).ToArray());

        Console.WriteLine(JsonSerializer.Serialize(snapshot, jsonOptions));
        Console.Out.Flush();
    }
    catch (Exception exception)
    {
        LogError("Collecting hardware snapshot", exception);
    }

    var remaining = TimeSpan.FromMilliseconds(PollIntervalMilliseconds) -
        Stopwatch.GetElapsedTime(cycleStart);

    if (remaining > TimeSpan.Zero)
    {
        try
        {
            await Task.Delay(remaining, cancellation.Token);
        }
        catch (OperationCanceledException) when (cancellation.IsCancellationRequested)
        {
            break;
        }
    }
}

try
{
    computer.Close();
}
catch (Exception exception)
{
    LogError("Closing hardware monitor", exception);
}

static void UpdateHardware(IHardware hardware)
{
    try
    {
        hardware.Update();
    }
    catch (Exception exception)
    {
        LogError($"Updating hardware '{hardware.Name}'", exception);
    }

    IHardware[] subHardware;
    try
    {
        subHardware = hardware.SubHardware;
    }
    catch (Exception exception)
    {
        LogError($"Enumerating child hardware for '{hardware.Name}'", exception);
        return;
    }

    foreach (var child in subHardware)
        UpdateHardware(child);
}

static HardwareSnapshot CreateHardwareSnapshot(IHardware hardware)
{
    var sensors = new List<SensorSnapshot>();
    try
    {
        foreach (var sensor in hardware.Sensors)
        {
            try
            {
                sensors.Add(new SensorSnapshot(
                    sensor.Name,
                    sensor.SensorType,
                    ReadSensorValue(sensor, "Value", static current => current.Value),
                    ReadSensorValue(sensor, "Min", static current => current.Min),
                    ReadSensorValue(sensor, "Max", static current => current.Max)));
            }
            catch (Exception exception)
            {
                LogError($"Reading a sensor on hardware '{hardware.Name}'", exception);
            }
        }
    }
    catch (Exception exception)
    {
        LogError($"Enumerating sensors on hardware '{hardware.Name}'", exception);
    }

    var childSnapshots = new List<HardwareSnapshot>();
    try
    {
        foreach (var child in hardware.SubHardware)
            childSnapshots.Add(CreateHardwareSnapshot(child));
    }
    catch (Exception exception)
    {
        LogError($"Enumerating child hardware for '{hardware.Name}'", exception);
    }

    return new HardwareSnapshot(
        hardware.Name,
        hardware.HardwareType,
        hardware.Identifier.ToString(),
        sensors,
        childSnapshots);
}

static float? ReadSensorValue(ISensor sensor, string propertyName, Func<ISensor, float?> read)
{
    try
    {
        var value = read(sensor);
        if (value.HasValue && !float.IsFinite(value.Value))
        {
            Console.Error.WriteLine(
                $"[{DateTimeOffset.UtcNow:O}] Sensor '{sensor.Name}' returned a non-finite {propertyName}; emitting null.");
            return null;
        }

        return value;
    }
    catch (Exception exception)
    {
        LogError($"Reading sensor {propertyName} for '{sensor.Name}'", exception);
        return null;
    }
}

static void LogError(string operation, Exception exception)
{
    Console.Error.WriteLine($"[{DateTimeOffset.UtcNow:O}] {operation} failed: {exception}");
}

internal sealed record PollSnapshot(
    DateTimeOffset TimestampUtc,
    IReadOnlyList<HardwareSnapshot> Hardware);

internal sealed record HardwareSnapshot(
    string Name,
    HardwareType Type,
    string Identifier,
    IReadOnlyList<SensorSnapshot> Sensors,
    IReadOnlyList<HardwareSnapshot> SubHardware);

internal sealed record SensorSnapshot(
    string Name,
    SensorType Type,
    float? Value,
    float? Min,
    float? Max);

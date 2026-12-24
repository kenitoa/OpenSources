using System;
using System.Runtime.InteropServices;
using System.Runtime.InteropServices.ComTypes;
using System.Text.RegularExpressions;
using System.Threading;

// Access controls on the active WebView2 device without opening a second video stream.
internal sealed class CameraTuning
{
    private const int Exposure = 4;
    private const int AutoExposurePriority = 19; // KSPROPERTY_CAMERACONTROL_AUTO_EXPOSURE_PRIORITY
    private const int Auto = 1;
    private const int Manual = 2;
    private const string Unavailable = "Windows 제어 불가";
    private const string RestoreFailed = "Windows 설정 복원 확인 불가";
    private IAMCameraControl camera;
    private EventWaitHandle ownership;
    private int? manualExposure;
    private int? originalPriority;
    private int priorityFlags;

    // Only the task queue calls this entry point. Driver errors must not abort WebView2.
    internal string Update(string message)
    {
        const string prefix = "camera-start:";
        try
        {
            if (message == "camera-stop") return Stop();
            if (message == "camera-dark" || message == "camera-light")
                return SetLowLight(message == "camera-dark");
            if (!message.StartsWith(prefix, StringComparison.Ordinal)) return null;

            string warning = Stop();
            if (warning != null) return warning;
            // Keep two app windows from restoring conflicting settings on the same PC.
            bool acquired;
            ownership = new EventWaitHandle(false, EventResetMode.ManualReset,
                                            @"Local\MotionCamera.DriverControl", out acquired);
            if (acquired) camera = FindCamera(message.Substring(prefix.Length));
            if (camera != null && EnableAutoExposure()) return SetLowLight(false);
        }
        catch (Exception error)
        {
            System.Diagnostics.Trace.TraceWarning("Camera control: {0}", error.Message);
        }
        return Stop() ?? Unavailable;
    }

    private bool EnableAutoExposure()
    {
        int value, mode, min, max, step, defaultValue, caps;
        if (camera.Get(Exposure, out value, out mode) != 0) return false;
        if (mode == Auto) return true;
        if (mode != Manual ||
            camera.GetRange(Exposure, out min, out max, out step, out defaultValue, out caps) != 0 ||
            (caps & Auto) == 0) return false;
        manualExposure = value;
        return camera.Set(Exposure, value, Auto) == 0 &&
            camera.Get(Exposure, out value, out mode) == 0 && mode == Auto;
    }

    private string SetLowLight(bool dark)
    {
        if (camera == null) return Unavailable;
        int value, mode;
        if (camera.Get(Exposure, out value, out mode) != 0 || mode != Auto) return Unavailable;
        // UVC defines a Boolean switch. Some drivers return an empty GetRange for it.
        int target = dark ? 1 : 0;
        if (camera.Get(AutoExposurePriority, out value, out mode) != 0 || (value != 0 && value != 1))
            return "Windows 자동 노출";
        if (value != target)
        {
            if (!originalPriority.HasValue)
            {
                originalPriority = value;
                priorityFlags = mode;
            }
            if (camera.Set(AutoExposurePriority, target, mode) != 0 ||
                camera.Get(AutoExposurePriority, out value, out mode) != 0 || value != target)
                return "Windows 자동 노출";
        }
        return dark ? "Windows 저조도 우선" : "Windows 프레임 우선";
    }

    private bool Restore(int property, int? original, int flags)
    {
        if (!original.HasValue) return true;
        int value, mode;
        for (int attempt = 0; attempt < 2; attempt++)
        {
            if (attempt > 0) Thread.Sleep(50);
            try
            {
                if (camera.Get(property, out value, out mode) == 0 && value == original && mode == flags)
                    return true;
                if (camera.Set(property, original.Value, flags) == 0 &&
                    camera.Get(property, out value, out mode) == 0 && value == original && mode == flags)
                    return true;
            }
            catch (Exception error)
            {
                System.Diagnostics.Trace.TraceWarning("Camera restore: {0}", error.Message);
            }
        }
        return false;
    }

    private string Stop()
    {
        try
        {
            // Restore priority while auto exposure is still enabled, then restore exposure.
            bool priorityRestored = Restore(AutoExposurePriority, originalPriority, priorityFlags);
            bool exposureRestored = Restore(Exposure, manualExposure, Manual);
            if (camera != null) Marshal.ReleaseComObject(camera);
            return priorityRestored && exposureRestored ? null : RestoreFailed;
        }
        catch (InvalidComObjectException) { return RestoreFailed; }
        finally
        {
            camera = null;
            originalPriority = null;
            manualExposure = null;
            if (ownership != null) ownership.Dispose();
            ownership = null;
        }
    }

    private static IAMCameraControl FindCamera(string label)
    {
        var enumerator = (ICreateDevEnum)Activator.CreateInstance(
            Type.GetTypeFromCLSID(new Guid("62BE5D10-60EB-11D0-BD3B-00A0C911CE86")));
        var category = new Guid("860BB310-5D01-11D0-BD3B-00A0C911CE86");
        IEnumMoniker items = null;
        IMoniker match = null;
        try
        {
            if (enumerator.CreateClassEnumerator(ref category, out items, 0) != 0) return null;
            var current = new IMoniker[1];
            while (items.Next(1, current, IntPtr.Zero) == 0)
            {
                try
                {
                    if (!Matches(current[0], label)) continue;
                    // WebView2 does not reveal the hardware path for identical cameras.
                    if (match != null) return null;
                    match = current[0];
                    current[0] = null;
                }
                finally
                {
                    if (current[0] != null) Marshal.ReleaseComObject(current[0]);
                }
            }
            if (match == null) return null;
            object filter;
            var filterId = new Guid("56A86895-0AD4-11CE-B03A-0020AF0BA770");
            match.BindToObject(null, null, ref filterId, out filter);
            var controls = filter as IAMCameraControl;
            if (controls == null) Marshal.ReleaseComObject(filter);
            return controls;
        }
        finally
        {
            if (match != null) Marshal.ReleaseComObject(match);
            if (items != null) Marshal.ReleaseComObject(items);
            Marshal.ReleaseComObject(enumerator);
        }
    }

    private static bool Matches(IMoniker device, string label)
    {
        object bag;
        Guid id = typeof(IPropertyBag).GUID;
        device.BindToStorage(null, null, ref id, out bag);
        try
        {
            object name, path;
            var properties = (IPropertyBag)bag;
            if (properties.Read("FriendlyName", out name, IntPtr.Zero) != 0) return false;
            if (String.Equals(label, name as string, StringComparison.OrdinalIgnoreCase)) return true;
            // Chromium commonly appends the USB vendor and product IDs to the label.
            var usb = Regex.Match(label, @" \(([0-9a-fA-F]{4}):([0-9a-fA-F]{4})\)$");
            if (!usb.Success || !String.Equals(label.Substring(0, usb.Index), name as string,
                                               StringComparison.OrdinalIgnoreCase)) return false;
            string hardware = "vid_" + usb.Groups[1].Value + "&pid_" + usb.Groups[2].Value;
            return properties.Read("DevicePath", out path, IntPtr.Zero) == 0 && path is string &&
                ((string)path).IndexOf(hardware, StringComparison.OrdinalIgnoreCase) >= 0;
        }
        finally { Marshal.ReleaseComObject(bag); }
    }

    [ComImport, Guid("29840822-5B84-11D0-BD3B-00A0C911CE86"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    private interface ICreateDevEnum
    {
        [PreserveSig] int CreateClassEnumerator(ref Guid category, out IEnumMoniker items, int flags);
    }

    [ComImport, Guid("55272A00-42CB-11CE-8135-00AA004BB851"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    private interface IPropertyBag
    {
        [PreserveSig] int Read([MarshalAs(UnmanagedType.LPWStr)] string name,
                               [MarshalAs(UnmanagedType.Struct)] out object value, IntPtr error);
    }

    [ComImport, Guid("C6E13370-30AC-11D0-A18C-00A0C9118956"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    private interface IAMCameraControl
    {
        [PreserveSig] int GetRange(int id, out int min, out int max, out int step, out int defaultValue, out int flags);
        [PreserveSig] int Set(int id, int value, int flags);
        [PreserveSig] int Get(int id, out int value, out int flags);
    }
}

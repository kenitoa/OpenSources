using System;
using System.Drawing;
using System.IO;
using System.Runtime.InteropServices;
using System.Threading.Tasks;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

[assembly: System.Reflection.AssemblyTitle("Motion Camera")]
[assembly: System.Reflection.AssemblyProduct("Motion Camera")]

internal sealed class MotionCamera : Form
{
    private const string Host = "motion-camera.example";
    private const string StartPage = "https://" + Host + "/index.html";
    private readonly WebView2 cameraView = new WebView2();
    private readonly CameraTuning tuning = new CameraTuning();
    private Task<string> tuningTask = Task.FromResult<string>(null);
    private bool cameraAllowed;
    private FormWindowState previousState;
    private Rectangle previousBounds;

    [DllImport("user32.dll")]
    private static extern bool SetProcessDpiAwarenessContext(IntPtr context);

    [DllImport("dwmapi.dll")]
    private static extern int DwmSetWindowAttribute(IntPtr handle, int attribute, ref int value, int size);

    [STAThread]
    private static void Main()
    {
        SetProcessDpiAwarenessContext(new IntPtr(-4));
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        Application.Run(new MotionCamera());
    }

    private MotionCamera()
    {
        Text = "Motion Camera";
        Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath);
        StartPosition = FormStartPosition.CenterScreen;
        BackColor = Color.FromArgb(12, 19, 31);
        var area = Screen.PrimaryScreen.WorkingArea;
        using (var graphics = Graphics.FromHwnd(IntPtr.Zero))
        {
            float scale = graphics.DpiX / 96f;
            Size = new Size(Math.Min((int)(1160 * scale), area.Width - 40),
                            Math.Min((int)(860 * scale), area.Height - 40));
        }
        MinimumSize = new Size(410, 480);
        cameraView.Dock = DockStyle.Fill;
        cameraView.DefaultBackgroundColor = BackColor;
        Controls.Add(cameraView);
    }

    protected override async void OnShown(EventArgs args)
    {
        base.OnShown(args);
        int dark = 1;
        DwmSetWindowAttribute(Handle, 20, ref dark, sizeof(int));
        try
        {
            string assets = Path.GetFullPath(Path.Combine(Application.StartupPath, "..", "web"));
            if (!File.Exists(Path.Combine(assets, "index.html")))
                throw new FileNotFoundException("Motion-Camera 폴더의 web 파일을 확인해 주세요.");

            string profile = Path.Combine(Environment.GetFolderPath(
                Environment.SpecialFolder.LocalApplicationData), "Motion Camera", "WebView2");
            var environment = await CoreWebView2Environment.CreateAsync(null, profile);
            if (IsDisposed) return;
            await cameraView.EnsureCoreWebView2Async(environment);
            if (IsDisposed) return;
            var browser = cameraView.CoreWebView2;
            browser.SetVirtualHostNameToFolderMapping(Host, assets, CoreWebView2HostResourceAccessKind.Deny);
            browser.Settings.AreDefaultContextMenusEnabled = false;
            browser.Settings.IsStatusBarEnabled = false;
            browser.Settings.IsZoomControlEnabled = false;
            browser.Settings.AreBrowserAcceleratorKeysEnabled = false;
            browser.NewWindowRequested += (sender, e) => e.Handled = true;
            browser.NavigationStarting += (sender, e) =>
            {
                e.Cancel = e.Uri != StartPage;
                if (!e.Cancel) ResetTuning();
            };
            browser.PermissionRequested += RequestCamera;
            browser.WebMessageReceived += CameraMessage;
            browser.ProcessFailed += (sender, e) =>
            {
                if (e.ProcessFailedKind == CoreWebView2ProcessFailedKind.BrowserProcessExited ||
                    e.ProcessFailedKind == CoreWebView2ProcessFailedKind.RenderProcessExited)
                    ResetTuning();
            };
            Resize += (sender, e) =>
            {
                if (WindowState == FormWindowState.Minimized)
                {
                    ResetTuning();
                    browser.PostWebMessageAsString("minimized");
                }
            };
            browser.ContainsFullScreenElementChanged += (sender, e) =>
                SetFullScreen(browser.ContainsFullScreenElement);
            browser.Navigate(StartPage);
        }
        catch (Exception error)
        {
            if (IsDisposed) return;
            MessageBox.Show(this, "Motion Camera를 열 수 없어요.\n" + error.Message,
                            Text, MessageBoxButtons.OK, MessageBoxIcon.Error);
            Close();
        }
    }

    private void RequestCamera(object sender, CoreWebView2PermissionRequestedEventArgs request)
    {
        request.State = CoreWebView2PermissionState.Deny;
        request.SavesInProfile = false;
        if (request.PermissionKind != CoreWebView2PermissionKind.Camera ||
            !request.Uri.StartsWith("https://" + Host + "/", StringComparison.Ordinal)) return;

        var pending = request.GetDeferral();
        BeginInvoke(new Action(() =>
        {
            using (pending)
            {
                var answer = MessageBox.Show(this,
                    "얼굴을 인식할 수 있도록 카메라 사용을 허용할까요?\n영상은 이 PC에서만 처리돼요.",
                    Text, MessageBoxButtons.YesNo, MessageBoxIcon.Question);
                ResetTuning();
                cameraAllowed = answer == DialogResult.Yes && WindowState != FormWindowState.Minimized;
                if (cameraAllowed) request.State = CoreWebView2PermissionState.Allow;
            }
        }));
    }

    private void CameraMessage(object sender, CoreWebView2WebMessageReceivedEventArgs e)
    {
        if (e.Source != StartPage || !cameraAllowed) return;
        string message;
        try { message = e.TryGetWebMessageAsString(); }
        catch (ArgumentException) { return; }
        if (message == "camera-stop") ResetTuning();
        else if (message != null && message.StartsWith("camera-", StringComparison.Ordinal))
            QueueTuning(message);
    }

    private void ResetTuning()
    {
        if (!cameraAllowed) return;
        cameraAllowed = false;
        QueueTuning("camera-stop");
    }

    // Serialize driver calls off the UI thread, including restoration between sessions.
    private async void QueueTuning(string message)
    {
        var operation = tuningTask.ContinueWith(_ => tuning.Update(message), TaskScheduler.Default);
        tuningTask = operation;
        string status = await operation;
        if (status == null || IsDisposed || Disposing || operation != tuningTask) return;
        try { cameraView.CoreWebView2.PostWebMessageAsString("native:" + status); }
        catch (InvalidOperationException) { ResetTuning(); }
        catch (COMException) { ResetTuning(); }
    }

    protected override void OnFormClosed(FormClosedEventArgs e)
    {
        ResetTuning();
        tuningTask.Wait();
        base.OnFormClosed(e);
    }

    private void SetFullScreen(bool enabled)
    {
        if (enabled)
        {
            previousState = WindowState;
            previousBounds = WindowState == FormWindowState.Normal ? Bounds : RestoreBounds;
            Rectangle screen = Screen.FromControl(this).Bounds;
            WindowState = FormWindowState.Normal;
            FormBorderStyle = FormBorderStyle.None;
            Bounds = screen;
        }
        else
        {
            FormBorderStyle = FormBorderStyle.Sizable;
            Bounds = previousBounds;
            WindowState = previousState;
        }
    }
}

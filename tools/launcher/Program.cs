// The installed and portable builds share the same isolated Python launch and UAC handoff.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using System.Windows.Forms;

internal static class Program
{
    private const string Name = "梦幻模拟战助手";
    private static readonly Encoding Utf8 = new UTF8Encoding(false);
    private static bool interactive;

    [STAThread]
    private static int Main(string[] args)
    {
        interactive = args.Length == 0;
        try
        {
#if PORTABLE
            string data = Path.GetDirectoryName(Assembly.GetExecutingAssembly().Location);
            bool smoke = false;
#else
            if (args.Length == 2 && args[0] == "--extract-only")
            {
                string output = Path.GetFullPath(args[1]);
                if (Directory.Exists(output) && Directory.GetFileSystemEntries(output).Length != 0)
                    throw new IOException("解包测试需要一个空目录。");
                WithTemporaryFolder(delegate(string temp) { Extract(temp, output, null); });
                return 0;
            }
            string data = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                                       "LangrisserAssistant");
            bool smoke = false, installOnly = false;
#endif
            string permissionRestart = null;
            for (int i = 0; i < args.Length; i++)
            {
                if (args[i] == "--smoke-test") smoke = true;
#if PORTABLE
                else if (args[i] == "--data-dir" && i + 1 < args.Length)
                {
                    // The elevated process must always use the very same extracted folder.
                    string requested = Path.GetFullPath(args[++i]);
                    if (!String.Equals(requested, data, StringComparison.OrdinalIgnoreCase))
                        throw new ArgumentException("绿色版只能使用启动程序所在目录。");
                }
#else
                else if (args[i] == "--install-only") installOnly = true;
                else if (args[i] == "--data-dir" && i + 1 < args.Length) data = Path.GetFullPath(args[++i]);
#endif
                else if (args[i] == "--permission-restart" && i + 1 < args.Length)
                {
                    permissionRestart = args[++i];
                    if (!System.Text.RegularExpressions.Regex.IsMatch(permissionRestart, @"\A[0-9a-f]{64}\z"))
                        throw new ArgumentException("配置校验值无效。");
                    interactive = true;
                }
                else throw new ArgumentException("无法识别启动参数。");
            }
            string root = Path.Combine(Path.GetFullPath(data), "app");
#if PORTABLE
            if (!File.Exists(Path.Combine(root, @"runtime\python.exe")) ||
                !File.Exists(Path.Combine(root, @"ui\__main__.py")))
                throw new FileNotFoundException("请先完整解压 ZIP，保留主程序旁的 app 文件夹，再双击启动。");
            using (File.Open(Path.Combine(data, "active-version.lock"), FileMode.OpenOrCreate,
                             FileAccess.Read, FileShare.Read))
                return Launch(root, smoke, permissionRestart);
#else
            string mutexName;
            using (SHA256 sha = SHA256.Create())
                mutexName = @"Local\MaaLangrisserFriend-" + Hex(sha.ComputeHash(Utf8.GetBytes(root.ToUpperInvariant())));
            FileStream session = null;
            using (Mutex mutex = new Mutex(false, mutexName))
            {
                try { mutex.WaitOne(); }
                catch (AbandonedMutexException) { /* Take over an interrupted installation. */ }
                try
                {
                    Directory.CreateDirectory(data);
                    string stamp = Path.Combine(data, "installed-version.txt");
                    string guard = Path.Combine(data, "active-version.lock");
                    if (!File.Exists(stamp) || File.ReadAllText(stamp).Trim() != PayloadId.Sha256
                        || !File.Exists(Path.Combine(root, @"runtime\python.exe")))
                    {
                        FileStream upgrade;
                        try { upgrade = File.Open(guard, FileMode.OpenOrCreate, FileAccess.ReadWrite, FileShare.None); }
                        catch (IOException e)
                        {
                            int code = e.HResult & 65535;
                            if (code != 32 && code != 33) throw;
                            throw new IOException("请关闭此目录下已打开的旧版任务界面，再打开新版助手。", e);
                        }
                        using (upgrade) { Install(root, data, stamp); }
                    }
                    if (!installOnly) session = File.Open(guard, FileMode.OpenOrCreate, FileAccess.Read, FileShare.Read);
                }
                finally { mutex.ReleaseMutex(); }
            }
            using (session) { return installOnly ? 0 : Launch(root, smoke, permissionRestart); }
#endif
        }
        catch (Exception error)
        {
            if (interactive) MessageBox.Show(error.Message, Name, MessageBoxButtons.OK, MessageBoxIcon.Error);
            else Console.Error.WriteLine(error.ToString());
            return 1;
        }
    }

#if !PORTABLE
    private static string Hex(byte[] value)
    {
        return BitConverter.ToString(value).Replace("-", "").ToLowerInvariant();
    }

    private static void WithTemporaryFolder(Action<string> action)
    {
        string parent = Path.GetFullPath(Path.GetTempPath());
        string work = Path.Combine(parent, "maa-friend-" + Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(work);
        try { action(work); }
        finally
        {
            // This folder is private to this invocation and contains only staged files.
            if (String.Equals(Path.GetDirectoryName(work), parent.TrimEnd('\\'), StringComparison.OrdinalIgnoreCase))
                try { Directory.Delete(work, true); } catch (IOException) { }
        }
    }

    private static string Destination(string root, string relative)
    {
        if (Path.IsPathRooted(relative) || relative.IndexOf(':') >= 0)
            throw new InvalidDataException("包内文件名无效。");
        string path = Path.GetFullPath(Path.Combine(root, relative));
        string prefix = Path.GetFullPath(root).TrimEnd('\\') + "\\";
        if (!path.StartsWith(prefix, StringComparison.OrdinalIgnoreCase))
            throw new InvalidDataException("包内文件路径越界。");
        return path;
    }

    private static Form Progress()
    {
        if (!interactive) return null;
        Form window = new Form { Text = Name, FormBorderStyle = FormBorderStyle.FixedDialog, ControlBox = false,
            StartPosition = FormStartPosition.CenterScreen, ClientSize = new Size(340, 78), ShowInTaskbar = true };
        window.Controls.Add(new Label { Text = "正在准备本机运行环境，完成后会打开任务界面。", AutoSize = true,
            Location = new Point(14, 12) });
        window.Controls.Add(new ProgressBar { Style = ProgressBarStyle.Marquee, Location = new Point(15, 42),
            Size = new Size(308, 14) });
        window.Show();
        Application.DoEvents();
        return window;
    }

    private static void Extract(string work, string output, Form progress)
    {
        string zip = Path.Combine(work, "payload.zip");
        WriteResource("application.7z", Path.Combine(work, "payload.7z"), PayloadId.Sha256);
        string tar = Path.Combine(Environment.SystemDirectory, "tar.exe");
        if (!File.Exists(tar) || !RunExtractor(tar, "-xf payload.7z -- payload.zip", work, progress)
            || !MatchesHash(zip, PayloadId.ZipSha256))
        {
            // Older Windows tar builds differ in codec support. Use the tiny upstream SDK decoder offline.
            File.Delete(zip);
            string decoder = Path.Combine(work, "decoder.exe");
            WriteResource("decoder.exe", decoder, PayloadId.DecoderSha256);
            if (!RunExtractor(decoder, "e payload.7z", work, progress) || !MatchesHash(zip, PayloadId.ZipSha256))
                throw new IOException("未能展开运行环境，请检查文件完整性和可用空间。");
        }
        Directory.CreateDirectory(output);
        using (FileStream file = File.OpenRead(zip))
        using (ZipArchive archive = new ZipArchive(file, ZipArchiveMode.Read))
        {
            foreach (ZipArchiveEntry entry in archive.Entries)
            {
                string name = entry.FullName;
                bool shuffled = name == "resource/model/ocr/det.onnx.byteplanes"
                             || name == "resource/model/ocr/rec.onnx.byteplanes";
                if (shuffled) name = name.Substring(0, name.Length - ".byteplanes".Length);
                string path = Destination(output, name);
                Directory.CreateDirectory(Path.GetDirectoryName(path));
                using (Stream source = entry.Open())
                using (FileStream target = new FileStream(path, FileMode.CreateNew, FileAccess.Write))
                {
                    if (shuffled) WriteModel(source, target, checked((int)entry.Length));
                    else source.CopyTo(target);
                }
                if (progress != null) Application.DoEvents();
            }
        }
    }

    private static void WriteModel(Stream source, Stream target, int length)
    {
        byte[] planes;
        using (BinaryReader reader = new BinaryReader(source)) planes = reader.ReadBytes(length);
        if (planes.Length != length) throw new EndOfStreamException();
        byte[] model = new byte[length];
        int count = length / 4;
        for (int lane = 0; lane < 4; lane++)
            for (int i = 0; i < count; i++) model[i * 4 + lane] = planes[lane * count + i];
        Array.Copy(planes, count * 4, model, count * 4, length % 4);
        target.Write(model, 0, length);
    }

    private static bool MatchesHash(string path, string expected)
    {
        if (!File.Exists(path)) return false;
        using (SHA256 sha = SHA256.Create())
        using (FileStream stream = File.OpenRead(path))
            return Hex(sha.ComputeHash(stream)) == expected;
    }

    private static void WriteResource(string name, string path, string expected)
    {
        using (Stream source = Assembly.GetExecutingAssembly().GetManifestResourceStream(name))
        using (FileStream target = File.Create(path)) { source.CopyTo(target); }
        if (!MatchesHash(path, expected)) throw new InvalidDataException("文件校验失败，请重新获取助手。");
    }

    private static bool RunExtractor(string tool, string arguments, string work, Form progress)
    {
        ProcessStartInfo start = new ProcessStartInfo(tool, arguments);
        start.WorkingDirectory = work; start.UseShellExecute = false; start.CreateNoWindow = true;
        using (Process process = Process.Start(start))
        {
            while (!process.WaitForExit(120)) if (progress != null) Application.DoEvents();
            return process.ExitCode == 0;
        }
    }

    private static bool UserFile(string relative)
    {
        return relative.Equals("config.json", StringComparison.OrdinalIgnoreCase)
            || relative.StartsWith(@"configs\", StringComparison.OrdinalIgnoreCase)
            || relative.StartsWith(@"runs\", StringComparison.OrdinalIgnoreCase);
    }

    private static void PublishFile(string source, string target, bool keepExisting)
    {
        string incoming = Path.Combine(Path.GetDirectoryName(target), "." + Guid.NewGuid().ToString("N") + ".tmp");
        try
        {
            File.Copy(source, incoming);
            for (int attempt = 0; ; attempt++)
            {
                try
                {
                    if (!File.Exists(target)) File.Move(incoming, target);
                    else if (!keepExisting) File.Replace(incoming, target, null);
                    return;
                }
                catch (IOException error)
                {
                    int code = error.HResult & 65535;
                    // ERROR_UNABLE_TO_REMOVE_REPLACED can be transient. Only retry
                    // that ReplaceFile failure while both original paths still exist.
                    bool intact = code == 1175 && File.Exists(incoming) && File.Exists(target);
                    if ((code != 32 && code != 33 && code != 5 && !intact) || attempt >= 5) throw;
                    Thread.Sleep(60 << attempt);
                }
            }
        }
        finally { File.Delete(incoming); }
    }

    private static void Install(string root, string data, string stamp)
    {
        using (Form progress = Progress())
        {
            WithTemporaryFolder(delegate(string work)
            {
                string staging = Path.Combine(work, "app");
                Extract(work, staging, progress);
                string index = Path.Combine(data, "installed-files.txt");
                HashSet<string> files = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
                // Invalidate the marker first. A later launch can finish an interrupted upgrade.
                File.Delete(stamp);
                foreach (string source in Directory.EnumerateFiles(staging, "*", SearchOption.AllDirectories))
                {
                    string relative = source.Substring(staging.Length + 1);
                    files.Add(relative);
                    string target = Destination(root, relative);
                    if (UserFile(relative) && File.Exists(target)) continue;
                    Directory.CreateDirectory(Path.GetDirectoryName(target));
                    PublishFile(source, target, UserFile(relative));
                    if (progress != null) Application.DoEvents();
                }
                // Remove only obsolete application files listed by our preceding installation.
                if (File.Exists(index))
                    foreach (string previous in File.ReadAllLines(index, Utf8))
                        if (!files.Contains(previous) && !UserFile(previous)) File.Delete(Destination(root, previous));
                File.WriteAllLines(index, files, Utf8);
                File.WriteAllText(stamp, PayloadId.Sha256, Utf8);
            });
        }
    }

#endif
    private static int Launch(string root, bool smoke, string permissionRestart)
    {
        string directory = Path.Combine(root, @"runs\launcher");
        string log = Path.Combine(directory, DateTime.UtcNow.ToString("yyyyMMdd-HHmmss-fff") + "-"
                                  + Process.GetCurrentProcess().Id + ".log");
        string arguments = "-B -s -X utf8 -m ui";
        if (smoke) arguments += " --smoke-test";
        if (permissionRestart != null) arguments += " --permission-restart " + permissionRestart;
        ProcessStartInfo start = new ProcessStartInfo(Path.Combine(root, @"runtime\python.exe"), arguments);
        start.WorkingDirectory = root; start.UseShellExecute = false; start.CreateNoWindow = true;
        start.EnvironmentVariables.Remove("PYTHONPATH"); start.EnvironmentVariables.Remove("PYTHONHOME");
#if PORTABLE
        start.EnvironmentVariables.Remove("MAAFW_BINARY_PATH");
        start.EnvironmentVariables.Remove("TCL_LIBRARY");
        start.EnvironmentVariables.Remove("TK_LIBRARY");
#endif
        start.EnvironmentVariables["PYTHONUTF8"] = "1"; start.EnvironmentVariables["PYTHONIOENCODING"] = "utf-8";
        start.EnvironmentVariables["LANGRISSER_RELEASE_LAUNCHER"] = Assembly.GetExecutingAssembly().Location;
        start.RedirectStandardOutput = true; start.RedirectStandardError = true;
        start.StandardOutputEncoding = Utf8; start.StandardErrorEncoding = Utf8;
        object logLock = new object();
        using (Process process = new Process())
        {
            process.StartInfo = start;
            DataReceivedEventHandler record = delegate(object sender, DataReceivedEventArgs e)
            {
                if (String.IsNullOrWhiteSpace(e.Data)) return;
                lock (logLock)
                {
                    try
                    {
                        Directory.CreateDirectory(directory);
                        File.AppendAllText(log, e.Data + Environment.NewLine, Utf8);
                    }
                    catch (IOException) { }
                    catch (UnauthorizedAccessException) { }
                }
            };
            process.OutputDataReceived += record; process.ErrorDataReceived += record;
            process.Start(); process.BeginOutputReadLine(); process.BeginErrorReadLine(); process.WaitForExit();
            if (process.ExitCode != 0) throw new IOException("任务界面未正常退出。" +
                (File.Exists(log) ? "详情见 " + log : "退出码 " + process.ExitCode));
            return 0;
        }
    }
}

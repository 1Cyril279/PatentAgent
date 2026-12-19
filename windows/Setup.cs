using System;
using System.Diagnostics;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Threading;
using System.Windows.Forms;

class Setup {
    static string home = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "PatentAgent");
    static string app = Path.Combine(home, "app");
    static string python = Path.Combine(app, @"python\pythonw.exe");
    static string args = "-I -B \"" + Path.Combine(app, "desktop.py") + "\"";

    static void Extract(string folder, ProgressBar progress) {
        foreach (string name in new [] {"runtime", "app"}) {
            using (var stream = Assembly.GetExecutingAssembly().GetManifestResourceStream(name))
            using (var archive = new ZipArchive(stream)) {
                int i = 0;
                foreach (var file in archive.Entries) {
                    string path = Path.Combine(folder, file.FullName);
                    Directory.CreateDirectory(Path.GetDirectoryName(path));
                    file.ExtractToFile(path);
                    if (++i % 100 == 0 && progress != null) {
                        progress.Value = name == "runtime" ? 95*i/archive.Entries.Count : 96;
                        Application.DoEvents();
                    }
                }
            }
        }
    }

    static void WaitForExit(string[] options) {
        bool update = options.Length == 2 && options[0] == "/update";
        if (update) {
            try {
                using (var process = Process.GetProcessById(int.Parse(options[1])))
                    if (!process.WaitForExit(60000)) throw new Exception("请先关闭 PatentAgent 后重试。");
            } catch (ArgumentException) {}
        }
        Mutex running;
        if (Mutex.TryOpenExisting("Local\\PatentAgent.Desktop", out running)) {
            running.Dispose();
            throw new Exception("请先关闭 PatentAgent 启动窗口。");
        }
    }

    static void Deploy() {
        Directory.CreateDirectory(home);
        var stage = Path.Combine(home, "new-" + Path.GetRandomFileName());
        var old = Path.Combine(home, "old-" + Path.GetRandomFileName());
        if (Directory.Exists(app) && !File.Exists(Path.Combine(app, "version.txt")))
            throw new Exception("安装目录已被其他文件占用：" + app);
        using (var form = new Form { Text="正在安装 PatentAgent，请稍候…", Width=440, Height=100,
                StartPosition=FormStartPosition.CenterScreen, ControlBox=false }) {
            var bar = new ProgressBar { Dock=DockStyle.Fill };
            form.Controls.Add(bar);
            form.Show();
            try {
                Extract(stage, bar);
                if (Directory.Exists(app)) Directory.Move(app, old);
                try {
                    Directory.Move(stage, app);
                    dynamic shell = Activator.CreateInstance(Type.GetTypeFromProgID("WScript.Shell"));
                    foreach (var place in new [] {Environment.SpecialFolder.DesktopDirectory, Environment.SpecialFolder.Programs}) {
                        dynamic shortcut = shell.CreateShortcut(Path.Combine(Environment.GetFolderPath(place), "PatentAgent.lnk"));
                        shortcut.TargetPath = python;
                        shortcut.Arguments = args;
                        shortcut.WorkingDirectory = home;
                        shortcut.Save();
                    }
                    bar.Value = 100;
                    Process.Start(new ProcessStartInfo(python, args) { WorkingDirectory=home });
                } catch {
                    if (Directory.Exists(app)) Directory.Move(app, stage);
                    if (Directory.Exists(old)) Directory.Move(old, app);
                    throw;
                }
                try { if (Directory.Exists(old)) Directory.Delete(old, true); } catch (IOException) {}
            } finally {
                if (Directory.Exists(stage)) Directory.Delete(stage, true);
            }
        }
    }

    [STAThread]
    static int Main(string[] options) {
        bool test = options.Length == 2 && options[0] == "/extract";
        try {
            if (test) { Extract(options[1], null); return 0; }
            Application.EnableVisualStyles();
            bool first;
            using (var installer = new Mutex(true, "Local\\PatentAgent.Setup", out first)) {
                if (!first) return 1;
                if (options.Length == 0 && MessageBox.Show("安装到 " + home + " 并创建快捷方式？\n请预留至少 2 GB 空间。", "PatentAgent", MessageBoxButtons.OKCancel) != DialogResult.OK) return 0;
                WaitForExit(options);
                Deploy();
            }
            return 0;
        } catch (Exception e) {
            if (test) Console.Error.WriteLine(e);
            else MessageBox.Show(e.Message, "安装失败");
            return 1;
        }
    }
}

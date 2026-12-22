using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Drawing.Imaging;
using System.IO;
using System.IO.Compression;
using System.Runtime.InteropServices;
using System.Text;
using System.Windows.Forms;

using NesCore.Input;
using NesCore.Storage;
using NesCore.Video;

namespace SerialAssist
{
    // ------------------------------------------------------------------
    // 画面控件：把 256x240 的位图按整数倍最近邻放大绘制，并且自己可以拿焦点
    // ------------------------------------------------------------------
    internal sealed class NesScreen : Control
    {
        public NesScreen(int scale)
        {
            SetStyle(ControlStyles.Selectable | ControlStyles.UserPaint |
                     ControlStyles.AllPaintingInWmPaint | ControlStyles.Opaque |
                     ControlStyles.DoubleBuffer, true);
            TabStop = true;
            Size = new Size(NesPanel.ScreenW * scale, NesPanel.ScreenH * scale);
            BackColor = Color.Black;
        }

        public Bitmap Frame;

        protected override bool IsInputKey(Keys keyData)
        {
            return true;   // 方向键不要被拿去切焦点
        }

        protected override void OnPaint(PaintEventArgs e)
        {
            e.Graphics.Clear(Color.Black);
            Bitmap b = Frame;
            if (b == null) return;
            e.Graphics.InterpolationMode = InterpolationMode.NearestNeighbor;
            e.Graphics.PixelOffsetMode = PixelOffsetMode.Half;
            e.Graphics.DrawImage(b, new Rectangle(0, 0, Width, Height),
                new Rectangle(0, 0, b.Width, b.Height), GraphicsUnit.Pixel);
        }
    }

    // ------------------------------------------------------------------
    // 极简 waveOut 播放器：只用 Win32 API，不依赖 NAudio
    // ------------------------------------------------------------------
    internal sealed class WaveOutPlayer : IDisposable
    {
        private const int WAVE_FORMAT_PCM = 1;
        private const int WHDR_DONE = 0x00000001;
        private const int MMSYSERR_NOERROR = 0;
        private const int BufferCount = 4;

        [StructLayout(LayoutKind.Sequential, Pack = 1)]
        private struct WAVEFORMATEX
        {
            public ushort wFormatTag;
            public ushort nChannels;
            public uint nSamplesPerSec;
            public uint nAvgBytesPerSec;
            public ushort nBlockAlign;
            public ushort wBitsPerSample;
            public ushort cbSize;
        }

        [StructLayout(LayoutKind.Sequential)]
        private struct WAVEHDR
        {
            public IntPtr lpData;
            public uint dwBufferLength;
            public uint dwBytesRecorded;
            public IntPtr dwUser;
            public uint dwFlags;
            public uint dwLoopCount;
            public IntPtr lpNext;
            public IntPtr reserved;
        }

        [DllImport("winmm.dll")]
        private static extern int waveOutOpen(out IntPtr hWaveOut, int uDeviceID,
            ref WAVEFORMATEX lpFormat, IntPtr dwCallback, IntPtr dwInstance, int dwFlags);

        [DllImport("winmm.dll")]
        private static extern int waveOutPrepareHeader(IntPtr hWaveOut, IntPtr lpWaveOutHdr, int uSize);

        [DllImport("winmm.dll")]
        private static extern int waveOutUnprepareHeader(IntPtr hWaveOut, IntPtr lpWaveOutHdr, int uSize);

        [DllImport("winmm.dll")]
        private static extern int waveOutWrite(IntPtr hWaveOut, IntPtr lpWaveOutHdr, int uSize);

        [DllImport("winmm.dll")]
        private static extern int waveOutReset(IntPtr hWaveOut);

        [DllImport("winmm.dll")]
        private static extern int waveOutClose(IntPtr hWaveOut);

        private readonly int bufferSamples;
        private readonly int headerSize;
        private readonly int flagsOffset;
        private readonly int dataBytes;
        private readonly IntPtr[] blocks = new IntPtr[BufferCount];
        private readonly short[] scratch;
        private IntPtr handle = IntPtr.Zero;
        private int next;

        public WaveOutPlayer(int sampleRate, int bufferSampleCount)
        {
            bufferSamples = bufferSampleCount;
            scratch = new short[bufferSamples];
            headerSize = Marshal.SizeOf(typeof(WAVEHDR));
            flagsOffset = (int)Marshal.OffsetOf(typeof(WAVEHDR), "dwFlags");
            dataBytes = bufferSamples * 2;

            WAVEFORMATEX fmt = new WAVEFORMATEX();
            fmt.wFormatTag = WAVE_FORMAT_PCM;
            fmt.nChannels = 1;
            fmt.nSamplesPerSec = (uint)sampleRate;
            fmt.nAvgBytesPerSec = (uint)(sampleRate * 2);
            fmt.nBlockAlign = 2;
            fmt.wBitsPerSample = 16;
            fmt.cbSize = 0;

            IntPtr h;
            int rc = waveOutOpen(out h, -1, ref fmt, IntPtr.Zero, IntPtr.Zero, 0);
            if (rc != MMSYSERR_NOERROR) return;   // 没有声卡就静音运行
            handle = h;

            for (int i = 0; i < BufferCount; i++)
            {
                IntPtr block = Marshal.AllocHGlobal(headerSize + dataBytes);
                blocks[i] = block;

                WAVEHDR hdr = new WAVEHDR();
                hdr.lpData = (IntPtr)(block.ToInt64() + headerSize);
                hdr.dwBufferLength = (uint)dataBytes;
                Marshal.StructureToPtr(hdr, block, false);

                waveOutPrepareHeader(handle, block, headerSize);
            }
        }

        public bool Ready { get { return handle != IntPtr.Zero; } }

        /// <summary>把队列里的采样灌进空闲缓冲区。</summary>
        public void Pump(Queue<short> queue)
        {
            if (handle == IntPtr.Zero) return;

            for (int i = 0; i < BufferCount; i++)
            {
                int idx = (next + i) % BufferCount;
                IntPtr block = blocks[idx];
                int flags = Marshal.ReadInt32(block, flagsOffset);
                if ((flags & WHDR_DONE) == 0) continue;      // 还在播
                if (queue.Count < bufferSamples) break;

                for (int n = 0; n < bufferSamples; n++)
                    scratch[n] = queue.Dequeue();

                Marshal.Copy(scratch, 0, (IntPtr)(block.ToInt64() + headerSize), bufferSamples);
                waveOutWrite(handle, block, headerSize);
                next = (idx + 1) % BufferCount;
            }
        }

        public void Dispose()
        {
            if (handle == IntPtr.Zero) return;

            waveOutReset(handle);
            for (int i = 0; i < BufferCount; i++)
            {
                if (blocks[i] == IntPtr.Zero) continue;
                for (int retry = 0; retry < 20; retry++)
                {
                    if (waveOutUnprepareHeader(handle, blocks[i], headerSize) == MMSYSERR_NOERROR)
                        break;
                    System.Threading.Thread.Sleep(10);
                }
                Marshal.FreeHGlobal(blocks[i]);
                blocks[i] = IntPtr.Zero;
            }
            waveOutClose(handle);
            handle = IntPtr.Zero;
        }
    }

    // ------------------------------------------------------------------
    // NES 区域：模拟器本体 + 工具条 + 画面 + 声音
    // 内核是 vendored 的 NesCore（MIT，colinvella/EmuNes）
    // ------------------------------------------------------------------
    public class NesPanel : Panel
    {
        public const int ScreenW = 256;
        public const int ScreenH = 240;

        private const int ToolH = 26;
        private const int Gap = 6;
        private const int InfoH = 54;

        /// <summary>工具条 + 画面 + 信息行一共要多高（外框按这个高度决定放大倍数）。</summary>
        public static int ContentHeight(int scale)
        {
            return ToolH + Gap + ScreenH * scale + Gap + InfoH;
        }

        private const int SampleRate = 44100;
        private const int BufferSamples = 1024;
        private const int MaxQueuedSamples = BufferSamples * 8;

        // 内置演示 ROM：raw deflate + base64（生成脚本见 README 的说明）
        private const string DemoRomBase64 =
                    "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" +
        "deNC7P8D";

        private readonly int scale;
        private readonly NesScreen screen;
        private readonly Label info;
        private readonly Button btnOpen;
        private readonly Button btnDemo;
        private readonly Button btnReset;
        private readonly Button btnPause;
        private readonly Button btnMute;
        private readonly Button btnKeys;

        private readonly byte[] pixels = new byte[ScreenW * ScreenH * 4];
        private readonly Bitmap bitmap;
        private readonly Queue<short> samples = new Queue<short>();

        // 手柄按键：A B Select Start Up Down Left Right
        private readonly bool[] buttons = new bool[8];

        // 按键映射：下标和 buttons[] / ActionNames[] 一致，可以在「按键设置」里改
        private static readonly string[] ActionNames = { "A", "B", "Select", "Start", "上", "下", "左", "右" };
        private static readonly Keys[] DefaultKeys = {
            Keys.X, Keys.Z, Keys.ShiftKey, Keys.Enter,
            Keys.Up, Keys.Down, Keys.Left, Keys.Right
        };
        private readonly Keys[] keymap = new Keys[8];

        private NesCore.Console nes;
        private Joypad pad;
        private WaveOutPlayer audio;
        private Timer timer;
        private Stopwatch clock;
        private long lastTicks;
        private bool paused;
        private bool muted;
        private bool failed;
        private string romName = "";
        private int frameCount;

        public NesPanel(int scaleFactor)
        {
            scale = scaleFactor;
            BorderStyle = BorderStyle.None;
            BackColor = SystemColors.Control;

            bitmap = new Bitmap(ScreenW, ScreenH, PixelFormat.Format32bppRgb);
            screen = new NesScreen(scale);
            screen.Frame = bitmap;
            Array.Copy(DefaultKeys, keymap, keymap.Length);

            btnOpen = MakeButton("打开 ROM");
            btnDemo = MakeButton("演示 ROM");
            btnReset = MakeButton("重置");
            btnPause = MakeButton("暂停");
            btnMute = MakeButton("静音");
            btnKeys = MakeButton("按键设置");

            btnOpen.Click += OnOpenRom;
            btnDemo.Click += (s, e) => { LoadDemo(); screen.Focus(); };
            btnReset.Click += (s, e) => { ResetConsole(); screen.Focus(); };
            btnPause.Click += (s, e) => { SetPaused(!paused); screen.Focus(); };
            btnMute.Click += (s, e) => { SetMuted(!muted); screen.Focus(); };
            btnKeys.Click += OnKeyMap;

            info = new Label
            {
                AutoSize = false,
                TextAlign = ContentAlignment.MiddleCenter,
                ForeColor = Color.DimGray
            };

            Controls.AddRange(new Control[] { btnOpen, btnDemo, btnReset, btnPause, btnMute, btnKeys, screen, info });

            timer = new Timer { Interval = 15 };
            timer.Tick += OnTick;
            clock = new Stopwatch();

            LayoutPanel();
            LoadDefault();
        }

        /// <summary>
        /// 打开面板时先找程序目录 / 当前目录下的本地 ROM（默认 mario.nes），
        /// 找到就加载它，找不到（或加载失败）才用内置演示 ROM。
        /// 本地 ROM 只是「读」，不会被打进 exe、也不会进仓库。
        /// </summary>
        public void LoadDefault()
        {
            string path = FindLocalRom();
            if (path != null)
            {
                LoadRomFile(path);
                if (!failed) return;
            }
            LoadDemo();
        }

        private static string FindLocalRom()
        {
            string[] dirs;
            try
            {
                dirs = new string[] {
                    AppDomain.CurrentDomain.BaseDirectory,
                    Environment.CurrentDirectory
                };
            }
            catch { return null; }

            foreach (string dir in dirs)
            {
                if (string.IsNullOrEmpty(dir)) continue;
                foreach (string name in LocalRomNames)
                {
                    try
                    {
                        string p = Path.Combine(dir, name);
                        if (File.Exists(p)) return p;
                    }
                    catch { }
                }
            }
            return null;
        }

        private Button MakeButton(string text)
        {
            return new Button { Text = text, Height = 26 };
        }

        protected override void OnSizeChanged(EventArgs e)
        {
            base.OnSizeChanged(e);
            if (btnOpen != null) LayoutPanel();
        }

        private void LayoutPanel()
        {
            int pad = 8;
            int toolH = ToolH;
            int gap = Gap;
            int infoH = InfoH;
            int screenW = ScreenW * scale;
            int screenH = ScreenH * scale;
            int contentH = toolH + gap + screenH + gap + infoH;
            int top = Math.Max(pad, (Height - contentH) / 2);

            int count = 6;
            int bw = (screenW - gap * (count - 1)) / count;
            Button[] bar = new Button[] { btnOpen, btnDemo, btnReset, btnPause, btnMute, btnKeys };
            for (int i = 0; i < bar.Length; i++)
            {
                bar[i].Location = new Point(pad + i * (bw + gap), top);
                bar[i].Size = new Size(bw, toolH);
            }

            screen.Location = new Point(pad, top + toolH + gap);
            info.Location = new Point(pad, screen.Bottom + gap);
            info.Size = new Size(screenW, infoH);
        }

        /// <summary>打开面板时优先找的本地 ROM（放在程序目录或当前目录即可，不内嵌）。</summary>
        public static readonly string[] LocalRomNames = { "mario.nes" };

        // ---------------- ROM ----------------

        public void LoadDemo()
        {
            try
            {
                byte[] rom = Inflate(Convert.FromBase64String(DemoRomBase64));
                LoadRom(rom, "演示 ROM");
            }
            catch (Exception ex)
            {
                Fail("演示 ROM 加载失败: " + ex.Message);
            }
        }

        public void LoadRomFile(string path)
        {
            try
            {
                LoadRom(File.ReadAllBytes(path), Path.GetFileName(path));
            }
            catch (Exception ex)
            {
                Fail("ROM 加载失败: " + ex.Message);
            }
        }

        private void LoadRom(byte[] rom, string name)
        {
            Cartridge cartridge;
            using (MemoryStream ms = new MemoryStream(rom))
            using (BinaryReader reader = new BinaryReader(ms))
                cartridge = new Cartridge(reader);

            if (nes == null)
            {
                nes = new NesCore.Console();
                nes.Video.WritePixel = OnWritePixel;
                nes.Video.ShowFrame = OnShowFrame;
                nes.Audio.SampleRate = SampleRate;
                nes.Audio.WriteSample = OnWriteSample;

                pad = new Joypad();
                pad.A = () => buttons[0];
                pad.B = () => buttons[1];
                pad.Select = () => buttons[2];
                pad.Start = () => buttons[3];
                pad.Up = () => buttons[4];
                pad.Down = () => buttons[5];
                pad.Left = () => buttons[6];
                pad.Right = () => buttons[7];
                nes.ConnectController(1, pad);
            }

            nes.LoadCartridge(cartridge);
            nes.Reset();

            current = cartridge;
            romName = name;
            failed = false;
            paused = false;
            btnPause.Text = "暂停";
            samples.Clear();
            Array.Clear(pixels, 0, pixels.Length);
            frameCount = 0;
            fpsElapsed = 0;
            fpsFrames = 0;
            fpsText = "-- FPS";
            UpdateInfo(cartridge);
        }

        private static byte[] Inflate(byte[] raw)
        {
            using (MemoryStream src = new MemoryStream(raw))
            using (DeflateStream ds = new DeflateStream(src, CompressionMode.Decompress))
            using (MemoryStream dst = new MemoryStream())
            {
                byte[] chunk = new byte[8192];
                int n;
                while ((n = ds.Read(chunk, 0, chunk.Length)) > 0)
                    dst.Write(chunk, 0, n);
                return dst.ToArray();
            }
        }

        private string fpsText = "-- FPS";
        private Cartridge current;
        private double fpsElapsed;
        private int fpsFrames;

        private void UpdateInfo(Cartridge cartridge)
        {
            string mapper = cartridge.Map != null ? cartridge.Map.Name : ("mapper " + cartridge.MapperId);
            info.ForeColor = Color.DimGray;
            info.Text = romName + " · " + mapper + " · " + fpsText + "\r\n" + MappingText();
        }

        private void Fail(string message)
        {
            failed = true;
            info.ForeColor = Color.Firebrick;
            info.Text = message;
        }

        // ---------------- 运行 ----------------

        public void Start()
        {
            if (timer == null) return;
            if (audio == null)
            {
                try { audio = new WaveOutPlayer(SampleRate, BufferSamples); }
                catch { audio = null; }
            }
            clock.Reset();
            clock.Start();
            lastTicks = 0;
            timer.Start();
            screen.Focus();
        }

        public void Stop()
        {
            if (timer != null) timer.Stop();
            if (clock != null) clock.Stop();
            if (audio != null)
            {
                audio.Dispose();
                audio = null;
            }
            samples.Clear();
            Array.Clear(buttons, 0, buttons.Length);
        }

        private void SetPaused(bool value)
        {
            paused = value;
            btnPause.Text = paused ? "继续" : "暂停";
        }

        private void SetMuted(bool value)
        {
            muted = value;
            btnMute.Text = muted ? "取消静音" : "静音";
            if (muted) samples.Clear();
        }

        private void ResetConsole()
        {
            if (nes == null || nes.Cartridge == null) return;
            nes.Reset();
            samples.Clear();
            SetPaused(false);
        }

        private void OnTick(object sender, EventArgs e)
        {
            long now = clock.ElapsedTicks;
            double delta = (now - lastTicks) / (double)Stopwatch.Frequency;
            lastTicks = now;
            if (delta > 0.05) delta = 0.05;      // 卡顿后不要一次补太多帧
            if (delta <= 0) return;

            if (!paused && !failed && nes != null && nes.Cartridge != null)
            {
                try
                {
                    nes.Run(delta);
                }
                catch (Exception ex)
                {
                    Fail("运行出错: " + ex.Message);
                }
            }

            if (!muted && audio != null && audio.Ready)
            {
                while (samples.Count > MaxQueuedSamples) samples.Dequeue();
                audio.Pump(samples);
            }

            if (!paused)
            {
                fpsElapsed += delta;
                if (fpsElapsed >= 0.5)
                {
                    fpsText = (int)Math.Round(fpsFrames / fpsElapsed) + " FPS";
                    fpsElapsed = 0;
                    fpsFrames = 0;
                    if (current != null && !failed) UpdateInfo(current);
                }
            }
        }

        private void OnWritePixel(byte x, byte y, Colour colour, PixelType pixelType)
        {
            int offset = (y * ScreenW + x) * 4;
            pixels[offset] = colour.Blue;
            pixels[offset + 1] = colour.Green;
            pixels[offset + 2] = colour.Red;
        }

        private void OnShowFrame()
        {
            frameCount++;
            fpsFrames++;
            Rectangle rect = new Rectangle(0, 0, ScreenW, ScreenH);
            BitmapData data = bitmap.LockBits(rect, ImageLockMode.WriteOnly, PixelFormat.Format32bppRgb);
            try
            {
                Marshal.Copy(pixels, 0, data.Scan0, pixels.Length);
            }
            finally
            {
                bitmap.UnlockBits(data);
            }
            screen.Invalidate();
        }

        private void OnWriteSample(float value)
        {
            if (muted) return;
            if (value > 1f) value = 1f;
            else if (value < -1f) value = -1f;
            samples.Enqueue((short)(value * 30000f));
        }

        // ---------------- 按键 ----------------

        public bool HandleKey(Keys key, bool down)
        {
            int index = -1;
            for (int i = 0; i < keymap.Length; i++)
            {
                if (keymap[i] == key) { index = i; break; }
            }
            if (index < 0) return false;
            buttons[index] = down;
            return true;
        }

        // ---------------- 按键映射 ----------------

        /// <summary>按键的显示名（界面和信息行里用）。</summary>
        public static string KeyName(Keys key)
        {
            switch (key)
            {
                case Keys.None: return "无";
                case Keys.Enter: return "Enter";
                case Keys.ShiftKey: return "Shift";
                case Keys.ControlKey: return "Ctrl";
                case Keys.Menu: return "Alt";
                case Keys.Space: return "空格";
                case Keys.Up: return "↑";
                case Keys.Down: return "↓";
                case Keys.Left: return "←";
                case Keys.Right: return "→";
                case Keys.Back: return "Backspace";
                case Keys.Delete: return "Delete";
                case Keys.Tab: return "Tab";
                case Keys.Escape: return "Esc";
                case Keys.OemMinus: return "-";
                case Keys.Oemplus: return "=";
                case Keys.Oemcomma: return ",";
                case Keys.OemPeriod: return ".";
                case Keys.OemQuestion: return "/";
                case Keys.Oemtilde: return "`";
                case Keys.OemOpenBrackets: return "[";
                case Keys.OemCloseBrackets: return "]";
                case Keys.OemPipe: return "\\";
                case Keys.OemQuotes: return "'";
                case Keys.OemSemicolon: return ";";
            }
            if (key >= Keys.D0 && key <= Keys.D9) return ((char)('0' + (key - Keys.D0))).ToString();
            if (key >= Keys.NumPad0 && key <= Keys.NumPad9) return "小键盘" + (key - Keys.NumPad0);
            return key.ToString();
        }

        /// <summary>当前映射的一行文字（信息行第二、三行用）。</summary>
        public string MappingText()
        {
            StringBuilder sb = new StringBuilder();
            for (int i = 0; i < keymap.Length; i++)
            {
                if (i == 4) sb.Append("\r\n");
                else if (i > 0) sb.Append("  ");
                sb.Append(ActionNames[i]).Append("=").Append(KeyName(keymap[i]));
            }
            return sb.ToString();
        }

        /// <summary>把某个动作改成另一个键；这个键如果已经被别的动作占着，两边对调。</summary>
        public void SetKey(int action, Keys key)
        {
            if (action < 0 || action >= keymap.Length) return;
            if (key == Keys.None) return;
            for (int i = 0; i < keymap.Length; i++)
            {
                if (i != action && keymap[i] == key)
                {
                    keymap[i] = keymap[action];
                    break;
                }
            }
            keymap[action] = key;
            RefreshInfo();
        }

        public void ResetKeys()
        {
            Array.Copy(DefaultKeys, keymap, keymap.Length);
            RefreshInfo();
        }

        public Keys GetKey(int action)
        {
            if (action < 0 || action >= keymap.Length) return Keys.None;
            return keymap[action];
        }

        private void RefreshInfo()
        {
            if (current != null && !failed) UpdateInfo(current);
        }

        private void OnKeyMap(object sender, EventArgs e)
        {
            using (KeyMapDialog dlg = new KeyMapDialog(this))
                dlg.ShowDialog(FindForm());
            screen.Focus();
        }

        // 「按键设置」对话框：每行一个动作，点「修改」后按下手柄要用的键
        private sealed class KeyMapDialog : Form
        {
            private readonly NesPanel owner;
            private readonly Label[] values = new Label[8];
            private readonly Button[] edits = new Button[8];
            private int capturing = -1;

            public KeyMapDialog(NesPanel panel)
            {
                owner = panel;
                Text = "NES Key Mapping";
                FormBorderStyle = FormBorderStyle.FixedDialog;
                StartPosition = FormStartPosition.CenterParent;
                MinimizeBox = false;
                MaximizeBox = false;
                ShowInTaskbar = false;

                int pad = 12;
                int width = 330;
                int rowH = 28;
                int y = pad;

                Label hint = new Label
                {
                    Text = "点「修改」后按下手柄要用的键（Esc 取消）",
                    AutoSize = false,
                    Size = new Size(width - pad * 2, 20),
                    Location = new Point(pad, y),
                    ForeColor = Color.DimGray
                };
                Controls.Add(hint);
                y += 28;

                for (int i = 0; i < 8; i++)
                {
                    Label name = new Label
                    {
                        Text = ActionNames[i],
                        AutoSize = false,
                        Size = new Size(80, 22),
                        Location = new Point(pad, y + 3),
                        TextAlign = ContentAlignment.MiddleLeft
                    };
                    values[i] = new Label
                    {
                        AutoSize = false,
                        Size = new Size(130, 22),
                        Location = new Point(pad + 86, y + 3),
                        TextAlign = ContentAlignment.MiddleLeft,
                        BorderStyle = BorderStyle.FixedSingle
                    };
                    edits[i] = new Button
                    {
                        Text = "修改",
                        Size = new Size(80, 24),
                        Location = new Point(pad + 226, y + 1)
                    };
                    int index = i;
                    edits[i].Click += delegate(object s, EventArgs e) { BeginCapture(index); };
                    Controls.Add(name);
                    Controls.Add(values[i]);
                    Controls.Add(edits[i]);
                    y += rowH;
                }

                Button reset = new Button
                {
                    Text = "恢复默认",
                    Size = new Size(90, 26),
                    Location = new Point(pad, y + 8)
                };
                reset.Click += delegate(object s, EventArgs e)
                {
                    CancelCapture();
                    owner.ResetKeys();
                    RefreshValues();
                };
                Button close = new Button
                {
                    Text = "关闭",
                    Size = new Size(90, 26),
                    Location = new Point(width - pad - 90, y + 8)
                };
                close.Click += delegate(object s, EventArgs e) { Close(); };
                Controls.Add(reset);
                Controls.Add(close);

                ClientSize = new Size(width, y + 8 + 26 + pad);
                AcceptButton = close;
                RefreshValues();
            }

            private void BeginCapture(int index)
            {
                capturing = index;
                for (int i = 0; i < edits.Length; i++)
                    edits[i].Text = (i == index) ? "请按键…" : "修改";
                edits[index].Focus();
            }

            private void CancelCapture()
            {
                capturing = -1;
                for (int i = 0; i < edits.Length; i++) edits[i].Text = "修改";
            }

            private void RefreshValues()
            {
                for (int i = 0; i < values.Length; i++)
                    values[i].Text = KeyName(owner.keymap[i]);
            }

            // 捕获状态下所有按键都归对话框：Esc 取消，其余的记成新的映射
            protected override bool ProcessCmdKey(ref Message msg, Keys keyData)
            {
                if (capturing < 0) return base.ProcessCmdKey(ref msg, keyData);

                Keys code = keyData & Keys.KeyCode;
                if (code == Keys.Escape)
                {
                    CancelCapture();
                    return true;
                }
                owner.SetKey(capturing, code);
                CancelCapture();
                RefreshValues();
                return true;
            }
        }

        private void OnOpenRom(object sender, EventArgs e)
        {
            using (OpenFileDialog dlg = new OpenFileDialog())
            {
                dlg.Title = "Open NES ROM";
                dlg.Filter = "NES ROM (*.nes)|*.nes|All files (*.*)|*.*";
                if (dlg.ShowDialog(FindForm()) != DialogResult.OK)
                {
                    screen.Focus();
                    return;
                }
                LoadRomFile(dlg.FileName);
            }
            screen.Focus();
        }

        protected override void Dispose(bool disposing)
        {
            if (disposing)
            {
                Stop();
                if (timer != null) { timer.Dispose(); timer = null; }
                if (bitmap != null) bitmap.Dispose();
            }
            base.Dispose(disposing);
        }
    }
}

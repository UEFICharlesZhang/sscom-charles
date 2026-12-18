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
            "7c+/axNhGMDx595r2gzCxdqmNYTylvqDSBFFVCwB30UIQRyqQUfH/Al1EWfhxbUVAiVT3pTb7SBc" +
            "tthBbhFcBMdMoUvV1CG+16QVXJwchO/n7rnnfZ/nfe/ee/TgcSkI5MzW5/b47brS/i78PHk4saJt" +
            "oN19O6v9ZFa35f2znp3Tg686PXL6tLwr2/V6JbQibR2L+AUH6fd+spIO3Fq2Jpls3ZpsNelRW9y4" +
            "JWqQHrvnVpSbsYHyb1LKvbKhcm+sGJe3gXGBXTTO2CXjG6Ldij/Nw05Se13brvle0fhNRdPO+1SQ" +
            "uGjq1wtykH6LC1IJDsNhqLKROgw/TkYzviYno7yvidoN2jOxKH+SOFTLL971Wv7juVZ2lpZSA6+f" +
            "5NMvTtkFE8+LzWW/m9PDeRlqibV8WEhLvqJluCrxqlTmOvtJzyqz3+/Z0DQ7zW7TmOj86s2oeOVO" +
            "dLFyL7qwditavHw7Kl3biMrr1Wjp6l1pdMdZTJNMU2Oaun/tn1u+dKNae7K3Wf5U3tzbGI1GP3wc" +
            "CwAAAAAAAAAAAAAAAAAAAAAAAAAAAADgP7OXSPK0N576s3tab3Qn1zQ1fq+fxssTMt7ZGWch1Wxa" +
            "lbMMAAAAAAAAAAAAAAD+uV8=";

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
